"""OpenCascade-based conversion from flattened 3MF meshes to STEP."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import gc
import os
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4

import numpy as np

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_Sewing,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Message import Message, Message_Alarm
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shape
from OCP.gp import gp_Pnt

from .three_mf import BuildGroup, MeshInstance, load_3mf


ProgressCallback = Callable[[str], None]


@dataclass(frozen=True)
class ConversionOptions:
    sew: bool = True
    make_solids: bool = True
    tolerance_mm: float = 0.001
    schema: str = "AP214"
    split_build_items: bool = False
    merge_coplanar_faces: bool = True
    triangle_budget: int = 100_000

    def validate(self) -> None:
        if self.tolerance_mm <= 0:
            raise ValueError("缝合公差必须大于 0 mm")
        if self.schema not in {"AP203", "AP214", "AP242DIS"}:
            raise ValueError("STEP schema 必须是 AP203、AP214 或 AP242DIS")
        if self.triangle_budget < 0 or 0 < self.triangle_budget < 4:
            raise ValueError("三角面预算必须为 0（禁用）或不小于 4")


@dataclass(frozen=True)
class ConversionReport:
    input_path: Path
    output_path: Path
    output_paths: tuple[Path, ...]
    unit: str
    build_items: int
    model_documents: int
    mesh_instances: int
    input_triangles: int
    written_faces: int
    skipped_degenerate_triangles: int
    closed_solids: int
    open_shells: int


@dataclass
class _ShapeStats:
    written_faces: int = 0
    skipped: int = 0
    solids: int = 0
    open_shells: int = 0


def split_output_directory(output_path: str | Path) -> Path:
    """Return the directory used by split mode for a requested output path."""
    requested = Path(output_path).expanduser().resolve()
    if requested.suffix.lower() in {".step", ".stp"}:
        return requested.parent / f"{requested.stem}_parts"
    return requested


def _safe_part_name(group: BuildGroup) -> str:
    name = re.sub(r"[^\w.-]+", "_", group.name, flags=re.UNICODE).strip("._")
    if not name:
        name = f"object_{group.object_id}"
    return f"{group.index:03d}_{name[:100]}.step"


def _allocate_triangle_targets(
    instances: tuple[MeshInstance, ...],
    budget: int,
) -> dict[int, int]:
    counts = np.asarray([len(instance.triangles) for instance in instances], dtype=np.int64)
    total = int(counts.sum())
    if budget <= 0 or total <= budget:
        return {id(instance): int(count) for instance, count in zip(instances, counts)}

    count = len(instances)
    minimum = min(1000, max(4, budget // max(1, 4 * count)))
    base = np.minimum(counts, minimum)
    remaining = max(0, budget - int(base.sum()))
    capacity = counts - base
    if int(capacity.sum()) == 0:
        targets = base
    else:
        exact_add = capacity * (remaining / int(capacity.sum()))
        additions = np.minimum(capacity, np.floor(exact_add).astype(np.int64))
        targets = base + additions
        leftover = budget - int(targets.sum())
        order = np.argsort(-(exact_add - additions))
        for index in order:
            if leftover <= 0:
                break
            if targets[index] < counts[index]:
                targets[index] += 1
                leftover -= 1
    return {
        id(instance): int(target)
        for instance, target in zip(instances, targets)
    }


def _simplify_instance(
    instance: MeshInstance,
    target_count: int,
) -> MeshInstance:
    source_count = len(instance.triangles)
    if target_count >= source_count:
        return instance
    try:
        import pymeshlab
    except ImportError as exc:
        raise RuntimeError(
            "高面数模型需要 pymeshlab 执行拓扑保持减面；请重新运行 install.command"
        ) from exc

    vertices = np.ascontiguousarray(instance.vertices_mm, dtype=np.float64)
    triangles = np.ascontiguousarray(instance.triangles, dtype=np.int32)
    mesh_set = pymeshlab.MeshSet()
    mesh_set.add_mesh(
        pymeshlab.Mesh(vertex_matrix=vertices, face_matrix=triangles),
        instance.name,
    )
    try:
        mesh_set.meshing_decimation_quadric_edge_collapse(
            targetfacenum=int(target_count),
            preserveboundary=True,
            preservenormal=True,
            preservetopology=True,
            optimalplacement=True,
            autoclean=True,
        )
    except Exception as exc:
        raise RuntimeError(f"对象 {instance.name!r} 的拓扑保持减面失败: {exc}") from exc
    simplified = mesh_set.current_mesh()
    output_vertices = np.ascontiguousarray(
        simplified.vertex_matrix(),
        dtype=np.float64,
    ).copy()
    output_triangles = np.ascontiguousarray(
        simplified.face_matrix(),
        dtype=np.int32,
    ).copy()
    if len(output_vertices) == 0 or len(output_triangles) == 0:
        raise RuntimeError(f"对象 {instance.name!r} 减面后为空")
    result = MeshInstance(
        object_id=instance.object_id,
        name=instance.name,
        vertices_mm=output_vertices,
        triangles=output_triangles,
    )
    del simplified, mesh_set
    gc.collect()
    return result


def _triangle_area_squared(a, b, c) -> float:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    return cx * cx + cy * cy + cz * cz


def _make_face(a, b, c) -> TopoDS_Shape:
    polygon = BRepBuilderAPI_MakePolygon()
    polygon.Add(gp_Pnt(float(a[0]), float(a[1]), float(a[2])))
    polygon.Add(gp_Pnt(float(b[0]), float(b[1]), float(b[2])))
    polygon.Add(gp_Pnt(float(c[0]), float(c[1]), float(c[2])))
    polygon.Close()
    if not polygon.IsDone():
        raise ValueError("无法从三角形创建闭合线框")
    face_maker = BRepBuilderAPI_MakeFace(polygon.Wire())
    if not face_maker.IsDone():
        raise ValueError("无法从三角形创建平面")
    return face_maker.Face()


def _compound(shapes: list[TopoDS_Shape]) -> TopoDS_Shape:
    if len(shapes) == 1:
        return shapes[0]
    builder = BRep_Builder()
    result = TopoDS_Compound()
    builder.MakeCompound(result)
    for shape in shapes:
        builder.Add(result, shape)
    return result


def _solidify_closed_shells(shape: TopoDS_Shape, stats: _ShapeStats) -> TopoDS_Shape:
    shells: list[TopoDS_Shape] = []
    explorer = TopExp_Explorer(shape, TopAbs_SHELL)
    while explorer.More():
        shells.append(TopoDS.Shell_s(explorer.Current()))
        explorer.Next()
    if not shells:
        return shape

    results: list[TopoDS_Shape] = []
    for generic_shell in shells:
        shell = TopoDS.Shell_s(generic_shell)
        if BRep_Tool.IsClosed_s(shell):
            maker = BRepBuilderAPI_MakeSolid(shell)
            solid = maker.Solid()
            if maker.IsDone() and BRepCheck_Analyzer(solid).IsValid():
                results.append(solid)
                stats.solids += 1
                continue
        results.append(shell)
        stats.open_shells += 1
    return _compound(results)


def _instance_shape(
    instance: MeshInstance,
    options: ConversionOptions,
    stats: _ShapeStats,
) -> TopoDS_Shape:
    faces: list[TopoDS_Shape] = []
    # Use a scale-aware but very conservative threshold. Exact duplicate
    # indices and numerically zero-area triangles cannot form OCC faces.
    area_threshold_squared = max(options.tolerance_mm * 1e-6, 1e-12) ** 4
    for triangle in instance.triangles:
        if len(set(triangle)) < 3:
            stats.skipped += 1
            continue
        a, b, c = (instance.vertices_mm[index] for index in triangle)
        if _triangle_area_squared(a, b, c) <= area_threshold_squared:
            stats.skipped += 1
            continue
        try:
            faces.append(_make_face(a, b, c))
        except (ValueError, RuntimeError):
            stats.skipped += 1
    if not faces:
        raise ValueError(f"对象 {instance.name!r} 不包含可写出的有效三角面")
    stats.written_faces += len(faces)

    if not options.sew:
        result = _compound(faces)
    else:
        sewing = BRepBuilderAPI_Sewing(options.tolerance_mm, True, True, True, False)
        for face in faces:
            sewing.Add(face)
        sewing.Perform()
        result = sewing.SewedShape()
        if result.IsNull():
            result = _compound(faces)
        elif options.make_solids:
            result = _solidify_closed_shells(result, stats)
    if options.merge_coplanar_faces and options.sew:
        # Triangulated CAD exports often contain thousands of adjacent planar
        # triangles. Merge same-domain faces before retaining or writing the
        # shape; this cuts both BRep memory and STEP entity count substantially.
        unifier = ShapeUpgrade_UnifySameDomain(result, True, True, False)
        unifier.Build()
        optimized = unifier.Shape()
        if not optimized.IsNull() and BRepCheck_Analyzer(optimized).IsValid():
            result = optimized
    return result


def _configured_writer(options: ConversionOptions) -> STEPControl_Writer:
    Interface_Static.SetCVal_s("write.step.schema", options.schema)
    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    return STEPControl_Writer()


@contextmanager
def _quiet_occ_messages():
    # OCC prints a large transfer table to stdout at its default Info level.
    # The application has its own progress messages, so keep only alarms and
    # failures during the transfer, then restore the process-wide settings.
    printers = Message.DefaultMessenger_s().Printers()
    printer_levels = [
        (printers.Value(index), printers.Value(index).GetTraceLevel())
        for index in range(1, printers.Size() + 1)
    ]
    try:
        for printer, _level in printer_levels:
            printer.SetTraceLevel(Message_Alarm)
        yield
    finally:
        for printer, level in printer_levels:
            printer.SetTraceLevel(level)


def _transfer_shape(
    writer: STEPControl_Writer,
    shape: TopoDS_Shape,
) -> None:
    transfer_status = writer.Transfer(shape, STEPControl_AsIs)
    if transfer_status != IFSelect_RetDone:
        raise RuntimeError(f"OpenCascade 无法将几何体传递给 STEP 写入器: {transfer_status}")


def _write_transferred_model(writer: STEPControl_Writer, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_name(f".{output.name}.{uuid4().hex}.tmp.step")
    try:
        write_status = writer.Write(str(temporary_output))
        if write_status != IFSelect_RetDone or not temporary_output.is_file():
            raise RuntimeError(f"STEP 文件写入失败: {write_status}")
        os.replace(temporary_output, output)
    finally:
        temporary_output.unlink(missing_ok=True)


def _write_step(shape: TopoDS_Shape, output: Path, options: ConversionOptions) -> None:
    with _quiet_occ_messages():
        writer = _configured_writer(options)
        _transfer_shape(writer, shape)
        _write_transferred_model(writer, output)


def convert_3mf_to_step(
    input_path: str | Path,
    output_path: str | Path,
    options: ConversionOptions | None = None,
    progress: ProgressCallback | None = None,
) -> ConversionReport:
    """Convert *input_path* into a faceted STEP file and return statistics."""
    options = options or ConversionOptions()
    options.validate()
    notify = progress or (lambda _message: None)
    requested_output = Path(output_path).expanduser().resolve()

    notify("正在读取 3MF…")
    model = load_3mf(input_path)
    all_instances = model.instances
    notify(
        f"发现 {len(model.build_groups)} 个 Build 项、{len(all_instances)} 个网格实例，"
        f"共 {model.triangle_count} 个三角面"
    )
    triangle_targets = _allocate_triangle_targets(
        all_instances,
        options.triangle_budget,
    )

    def prepared_instance(instance: MeshInstance) -> MeshInstance:
        target = triangle_targets[id(instance)]
        if target >= len(instance.triangles):
            return instance
        notify(
            f"正在拓扑保持减面：{instance.name} "
            f"{len(instance.triangles)} → 目标 {target}"
        )
        simplified = _simplify_instance(instance, target)
        notify(f"减面完成：{instance.name} → {len(simplified.triangles)} 个三角面")
        return simplified

    stats = _ShapeStats()
    output_paths: list[Path] = []
    instance_index = 0

    if options.split_build_items:
        output = split_output_directory(requested_output)
        output.mkdir(parents=True, exist_ok=True)
        for group_index, group in enumerate(model.build_groups, start=1):
            group_shapes: list[TopoDS_Shape] = []
            for instance in group.instances:
                instance_index += 1
                instance = prepared_instance(instance)
                notify(
                    f"正在转换实例 {instance_index}/{len(all_instances)}："
                    f"{group.name}"
                )
                group_shapes.append(_instance_shape(instance, options, stats))
            part_output = output / _safe_part_name(group)
            notify(
                f"正在写入 {group_index}/{len(model.build_groups)}：{part_output.name}"
            )
            group_shape = _compound(group_shapes)
            _write_step(group_shape, part_output, options)
            output_paths.append(part_output)
            group_shapes.clear()
            del group_shape
            gc.collect()
    else:
        output = requested_output
        if output.suffix.lower() not in {".step", ".stp"}:
            output = output.with_suffix(".step")
        shapes: list[TopoDS_Shape] = []
        for instance in all_instances:
            instance_index += 1
            instance = prepared_instance(instance)
            notify(f"正在转换 {instance_index}/{len(all_instances)}：{instance.name}")
            shapes.append(_instance_shape(instance, options, stats))
        notify("正在写入 STEP…")
        _write_step(_compound(shapes), output, options)
        output_paths.append(output)

    notify("转换完成")
    return ConversionReport(
        input_path=model.source,
        output_path=output,
        output_paths=tuple(output_paths),
        unit=model.unit,
        build_items=len(model.build_groups),
        model_documents=model.model_document_count,
        mesh_instances=len(all_instances),
        input_triangles=model.triangle_count,
        written_faces=stats.written_faces,
        skipped_degenerate_triangles=stats.skipped,
        closed_solids=stats.solids,
        open_shells=stats.open_shells,
    )
