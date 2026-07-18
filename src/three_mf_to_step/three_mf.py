"""Small, dependency-free reader for the 3MF Core mesh format.

The reader intentionally focuses on geometry needed for STEP conversion:
model units, mesh objects, component objects, build items and their affine
transforms. Materials and textures are appearance data and are not required
to construct the faceted STEP geometry.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from pathlib import Path
import math
import posixpath
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile

import numpy as np


class ThreeMFError(ValueError):
    """Raised when a 3MF archive cannot be interpreted safely."""


# Standard 3x4 affine matrix in column-vector form:
# x' = a*x + b*y + c*z + tx (and likewise for y/z).
Transform = tuple[
    float, float, float, float,
    float, float, float, float,
    float, float, float, float,
]

IDENTITY: Transform = (
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
)

UNIT_TO_MM = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}


@dataclass(frozen=True)
class Mesh:
    vertices: np.ndarray
    triangles: np.ndarray


@dataclass(frozen=True)
class Component:
    object_id: int
    transform: Transform = IDENTITY
    model_path: str | None = None


@dataclass(frozen=True)
class ObjectResource:
    object_id: int
    name: str
    mesh: Mesh | None = None
    components: tuple[Component, ...] = ()


@dataclass(frozen=True)
class BuildItem:
    object_id: int
    transform: Transform = IDENTITY
    model_path: str | None = None


@dataclass(frozen=True)
class MeshInstance:
    object_id: int
    name: str
    vertices_mm: np.ndarray
    triangles: np.ndarray


@dataclass(frozen=True)
class BuildGroup:
    index: int
    object_id: int
    name: str
    instances: tuple[MeshInstance, ...]

    @property
    def triangle_count(self) -> int:
        return sum(len(instance.triangles) for instance in self.instances)


@dataclass(frozen=True)
class ThreeMFModel:
    source: Path
    unit: str
    unit_scale_mm: float
    build_groups: tuple[BuildGroup, ...]
    model_document_count: int = 1

    @property
    def instances(self) -> tuple[MeshInstance, ...]:
        return tuple(
            instance
            for group in self.build_groups
            for instance in group.instances
        )

    @property
    def triangle_count(self) -> int:
        return sum(group.triangle_count for group in self.build_groups)


@dataclass(frozen=True)
class _ModelDocument:
    member: str
    unit: str
    unit_scale_mm: float
    objects: dict[int, ObjectResource]
    build_items: tuple[BuildItem, ...]


@dataclass
class _StreamingObject:
    object_id: int
    name: str
    vertices: array
    triangles: array
    components: list[Component]
    has_mesh: bool = False


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str):
    return (child for child in element if _local_name(child.tag) == name)


def _first_child(element: ET.Element, name: str) -> ET.Element | None:
    return next(_children(element, name), None)


def _attribute_by_local_name(element: ET.Element, name: str) -> str | None:
    """Read either a core or namespaced attribute by its local name."""
    return next(
        (value for key, value in element.attrib.items() if _local_name(key) == name),
        None,
    )


def _required_int(element: ET.Element, attribute: str, context: str) -> int:
    raw = element.get(attribute)
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ThreeMFError(f"{context} 缺少有效的 {attribute!r} 整数属性") from exc


def _required_float(element: ET.Element, attribute: str, context: str) -> float:
    raw = element.get(attribute)
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ThreeMFError(f"{context} 缺少有效的 {attribute!r} 数值属性") from exc
    if not math.isfinite(value):
        raise ThreeMFError(f"{context} 的 {attribute!r} 不是有限数值")
    return value


def parse_transform(raw: str | None) -> Transform:
    """Parse the row-vector matrix representation used by the 3MF spec."""
    if raw is None or not raw.strip():
        return IDENTITY
    try:
        values = tuple(float(value) for value in raw.split())
    except ValueError as exc:
        raise ThreeMFError(f"无效的 3MF transform: {raw!r}") from exc
    if len(values) != 12 or not all(math.isfinite(value) for value in values):
        raise ThreeMFError("3MF transform 必须由 12 个有限数值组成")

    # 3MF stores translation in the last row and transforms row vectors.
    # Convert that layout to the conventional 3x4 column-vector affine form.
    return (
        values[0], values[3], values[6], values[9],
        values[1], values[4], values[7], values[10],
        values[2], values[5], values[8], values[11],
    )


def compose(parent: Transform, child: Transform) -> Transform:
    """Return an affine transform equivalent to parent(child(point))."""
    p = parent
    c = child
    return (
        p[0] * c[0] + p[1] * c[4] + p[2] * c[8],
        p[0] * c[1] + p[1] * c[5] + p[2] * c[9],
        p[0] * c[2] + p[1] * c[6] + p[2] * c[10],
        p[0] * c[3] + p[1] * c[7] + p[2] * c[11] + p[3],
        p[4] * c[0] + p[5] * c[4] + p[6] * c[8],
        p[4] * c[1] + p[5] * c[5] + p[6] * c[9],
        p[4] * c[2] + p[5] * c[6] + p[6] * c[10],
        p[4] * c[3] + p[5] * c[7] + p[6] * c[11] + p[7],
        p[8] * c[0] + p[9] * c[4] + p[10] * c[8],
        p[8] * c[1] + p[9] * c[5] + p[10] * c[9],
        p[8] * c[2] + p[9] * c[6] + p[10] * c[10],
        p[8] * c[3] + p[9] * c[7] + p[10] * c[11] + p[11],
    )


def apply_transform(transform: Transform, vertex: tuple[float, float, float]):
    x, y, z = vertex
    t = transform
    return (
        t[0] * x + t[1] * y + t[2] * z + t[3],
        t[4] * x + t[5] * y + t[6] * z + t[7],
        t[8] * x + t[9] * y + t[10] * z + t[11],
    )


def _find_model_member(archive: zipfile.ZipFile) -> str:
    names = archive.namelist()
    canonical = next(
        (name for name in names if name.lower().lstrip("/") == "3d/3dmodel.model"),
        None,
    )
    if canonical:
        return canonical

    # Respect the OPC root relationship when a producer uses another path.
    rels_name = next((name for name in names if name.lower().lstrip("/") == "_rels/.rels"), None)
    if rels_name:
        try:
            root = ET.fromstring(archive.read(rels_name))
        except ET.ParseError as exc:
            raise ThreeMFError("3MF 的 OPC 关系文件不是有效 XML") from exc
        for relation in root:
            if "3dmodel" not in (relation.get("Type") or "").lower():
                continue
            target = (relation.get("Target") or "").replace("\\", "/")
            normalized = posixpath.normpath(target).lstrip("/")
            if normalized.startswith("../"):
                raise ThreeMFError("3MF 模型关系包含不安全的上级路径")
            match = next((name for name in names if name.lower().lstrip("/") == normalized.lower()), None)
            if match:
                return match

    fallback = next((name for name in names if name.lower().endswith(".model")), None)
    if fallback:
        return fallback
    raise ThreeMFError("压缩包中未找到 3MF .model 文件")


def _parse_mesh(mesh_element: ET.Element, object_id: int) -> Mesh:
    vertices_element = _first_child(mesh_element, "vertices")
    triangles_element = _first_child(mesh_element, "triangles")
    if vertices_element is None or triangles_element is None:
        raise ThreeMFError(f"对象 {object_id} 的 mesh 缺少 vertices 或 triangles")

    vertices = np.asarray(tuple(
        (
            _required_float(vertex, "x", f"对象 {object_id} 顶点"),
            _required_float(vertex, "y", f"对象 {object_id} 顶点"),
            _required_float(vertex, "z", f"对象 {object_id} 顶点"),
        )
        for vertex in _children(vertices_element, "vertex")
    ), dtype=np.float64)
    triangles = np.asarray(tuple(
        (
            _required_int(triangle, "v1", f"对象 {object_id} 三角形"),
            _required_int(triangle, "v2", f"对象 {object_id} 三角形"),
            _required_int(triangle, "v3", f"对象 {object_id} 三角形"),
        )
        for triangle in _children(triangles_element, "triangle")
    ), dtype=np.int32)
    if len(vertices) == 0 or len(triangles) == 0:
        raise ThreeMFError(f"对象 {object_id} 的 mesh 为空")
    max_index = len(vertices) - 1
    if np.any(triangles < 0) or np.any(triangles > max_index):
        raise ThreeMFError(f"对象 {object_id} 的三角形引用了不存在的顶点")
    return Mesh(vertices=vertices, triangles=triangles)


def _parse_resources(root: ET.Element, member: str = "3D/3dmodel.model") -> dict[int, ObjectResource]:
    resources_element = _first_child(root, "resources")
    if resources_element is None:
        raise ThreeMFError("3MF 模型缺少 resources")

    objects: dict[int, ObjectResource] = {}
    for object_element in _children(resources_element, "object"):
        object_id = _required_int(object_element, "id", "object")
        if object_id in objects:
            raise ThreeMFError(f"重复的对象 ID: {object_id}")
        name = object_element.get("name") or f"Object {object_id}"
        mesh_element = _first_child(object_element, "mesh")
        components_element = _first_child(object_element, "components")
        mesh = _parse_mesh(mesh_element, object_id) if mesh_element is not None else None
        components: tuple[Component, ...] = ()
        if components_element is not None:
            components = tuple(
                Component(
                    object_id=_required_int(component, "objectid", f"对象 {object_id} component"),
                    transform=parse_transform(component.get("transform")),
                    model_path=_attribute_by_local_name(component, "path"),
                )
                for component in _children(components_element, "component")
            )
        if mesh is None and not components:
            # Non-geometric resources from extensions are legal; they simply
            # cannot be used as a buildable geometry object.
            continue
        objects[object_id] = ObjectResource(object_id, name, mesh, components)
    if not objects:
        raise ThreeMFError(f"3MF 模型部件 {member!r} 中没有可转换的网格或组件对象")
    return objects


def _parse_build(root: ET.Element, objects: dict[int, ObjectResource]) -> tuple[BuildItem, ...]:
    build_element = _first_child(root, "build")
    if build_element is None or not any(True for _ in _children(build_element, "item")):
        # Some exporters omit build. Converting every mesh resource is a useful
        # and deterministic fallback. Production sub-models also commonly
        # contain an empty build because they are reached through p:path.
        return tuple(BuildItem(object_id) for object_id, obj in objects.items() if obj.mesh)
    items = tuple(
        BuildItem(
            object_id=_required_int(item, "objectid", "build item"),
            transform=parse_transform(item.get("transform")),
            model_path=_attribute_by_local_name(item, "path"),
        )
        for item in _children(build_element, "item")
    )
    return items


def _read_model_document(
    archive: zipfile.ZipFile,
    member: str,
) -> _ModelDocument:
    """Stream one .model part without materializing its large XML tree."""
    objects: dict[int, ObjectResource] = {}
    build_items: list[BuildItem] = []
    current_object: _StreamingObject | None = None
    unit = "millimeter"
    saw_model_root = False
    build_depth = 0

    try:
        with archive.open(member) as stream:
            for event, element in ET.iterparse(stream, events=("start", "end")):
                tag = _local_name(element.tag)
                if event == "start":
                    if not saw_model_root:
                        if tag != "model":
                            raise ThreeMFError(f"模型部件 {member!r} 的根节点不是 model")
                        saw_model_root = True
                        unit = (element.get("unit") or "millimeter").lower()
                        if unit not in UNIT_TO_MM:
                            raise ThreeMFError(
                                f"模型部件 {member!r} 使用了不支持的单位: {unit}"
                            )
                    elif tag == "object":
                        object_id = _required_int(element, "id", f"模型部件 {member!r} object")
                        current_object = _StreamingObject(
                            object_id=object_id,
                            name=element.get("name") or f"Object {object_id}",
                            vertices=array("d"),
                            triangles=array("i"),
                            components=[],
                        )
                    elif tag == "mesh" and current_object is not None:
                        current_object.has_mesh = True
                    elif tag == "build":
                        build_depth += 1
                    continue

                if tag == "vertex" and current_object is not None:
                    current_object.vertices.extend(
                        (
                            _required_float(element, "x", f"对象 {current_object.object_id} 顶点"),
                            _required_float(element, "y", f"对象 {current_object.object_id} 顶点"),
                            _required_float(element, "z", f"对象 {current_object.object_id} 顶点"),
                        )
                    )
                elif tag == "triangle" and current_object is not None:
                    current_object.triangles.extend(
                        (
                            _required_int(element, "v1", f"对象 {current_object.object_id} 三角形"),
                            _required_int(element, "v2", f"对象 {current_object.object_id} 三角形"),
                            _required_int(element, "v3", f"对象 {current_object.object_id} 三角形"),
                        )
                    )
                elif tag == "component" and current_object is not None:
                    current_object.components.append(
                        Component(
                            object_id=_required_int(
                                element,
                                "objectid",
                                f"对象 {current_object.object_id} component",
                            ),
                            transform=parse_transform(element.get("transform")),
                            model_path=_attribute_by_local_name(element, "path"),
                        )
                    )
                elif tag == "object" and current_object is not None:
                    if current_object.object_id in objects:
                        raise ThreeMFError(
                            f"模型部件 {member!r} 中存在重复对象 ID: {current_object.object_id}"
                        )
                    mesh: Mesh | None = None
                    if current_object.has_mesh:
                        vertices = np.frombuffer(
                            current_object.vertices,
                            dtype=np.float64,
                        ).reshape(-1, 3)
                        triangles = np.frombuffer(
                            current_object.triangles,
                            dtype=np.int32,
                        ).reshape(-1, 3)
                        if len(vertices) == 0 or len(triangles) == 0:
                            raise ThreeMFError(
                                f"模型部件 {member!r} 的对象 {current_object.object_id} mesh 为空"
                            )
                        if np.any(triangles < 0) or np.any(triangles >= len(vertices)):
                            raise ThreeMFError(
                                f"对象 {current_object.object_id} 的三角形引用了不存在的顶点"
                            )
                        mesh = Mesh(vertices=vertices, triangles=triangles)
                    if mesh is not None or current_object.components:
                        objects[current_object.object_id] = ObjectResource(
                            object_id=current_object.object_id,
                            name=current_object.name,
                            mesh=mesh,
                            components=tuple(current_object.components),
                        )
                    current_object = None
                elif tag == "item" and build_depth:
                    build_items.append(
                        BuildItem(
                            object_id=_required_int(element, "objectid", "build item"),
                            transform=parse_transform(element.get("transform")),
                            model_path=_attribute_by_local_name(element, "path"),
                        )
                    )
                elif tag == "build":
                    build_depth = max(0, build_depth - 1)
                element.clear()
    except KeyError as exc:
        raise ThreeMFError(f"无法读取外部模型部件: {member}") from exc
    except ET.ParseError as exc:
        raise ThreeMFError(f"模型部件 {member!r} 不是有效 XML") from exc

    if not saw_model_root:
        raise ThreeMFError(f"模型部件 {member!r} 是空文档")
    if not objects:
        raise ThreeMFError(f"3MF 模型部件 {member!r} 中没有可转换的网格或组件对象")
    if not build_items:
        build_items = [
            BuildItem(object_id)
            for object_id, obj in objects.items()
            if obj.mesh is not None
        ]
    return _ModelDocument(
        member=member,
        unit=unit,
        unit_scale_mm=UNIT_TO_MM[unit],
        objects=objects,
        build_items=tuple(build_items),
    )


def _metadata_object_names(archive: zipfile.ZipFile) -> dict[int, str]:
    """Read optional Bambu/Orca object names for useful split filenames."""
    member = next(
        (
            name
            for name in archive.namelist()
            if name.lower().lstrip("/") == "metadata/model_settings.config"
        ),
        None,
    )
    if member is None:
        return {}
    try:
        root = ET.fromstring(archive.read(member))
    except (ET.ParseError, KeyError):
        return {}
    names: dict[int, str] = {}
    for object_element in _children(root, "object"):
        try:
            object_id = int(object_element.get("id", ""))
        except ValueError:
            continue
        for metadata in _children(object_element, "metadata"):
            if metadata.get("key") == "name" and metadata.get("value"):
                names[object_id] = metadata.get("value", "")
                break
    return names


def _resolve_model_member(
    archive_members: dict[str, str],
    current_member: str,
    target: str,
) -> str:
    """Resolve a Production Extension p:path inside the OPC package."""
    clean_target = unquote(target.split("#", 1)[0]).replace("\\", "/")
    if clean_target.startswith("/"):
        normalized = posixpath.normpath(clean_target).lstrip("/")
    else:
        normalized = posixpath.normpath(
            posixpath.join(posixpath.dirname(current_member), clean_target)
        ).lstrip("/")
    if not normalized or normalized == ".." or normalized.startswith("../"):
        raise ThreeMFError(f"外部 .model 路径不安全: {target!r}")
    member = archive_members.get(normalized.lower())
    if member is None:
        raise ThreeMFError(f"3MF 压缩包中不存在外部模型部件: {target}")
    if not member.lower().endswith(".model"):
        raise ThreeMFError(f"Production path 未指向 .model 文件: {target}")
    return member


def load_3mf(path: str | Path) -> ThreeMFModel:
    """Load Core and Production Extension model parts from a 3MF archive."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ThreeMFError(f"输入文件不存在: {source}")

    try:
        with zipfile.ZipFile(source) as archive:
            root_member = _find_model_member(archive)
            archive_members = {
                name.lower().lstrip("/"): name
                for name in archive.namelist()
                if not name.endswith("/")
            }
            document_cache: dict[str, _ModelDocument] = {}

            def read_document(member: str) -> _ModelDocument:
                cache_key = member.lower().lstrip("/")
                cached = document_cache.get(cache_key)
                if cached is not None:
                    return cached
                document = _read_model_document(archive, member)
                document_cache[cache_key] = document
                return document

            root_document = read_document(root_member)
            metadata_names = _metadata_object_names(archive)
            groups: list[BuildGroup] = []

            def referenced_document(
                current: _ModelDocument,
                model_path: str | None,
            ) -> _ModelDocument:
                if not model_path:
                    return current
                member = _resolve_model_member(
                    archive_members,
                    current.member,
                    model_path,
                )
                document = read_document(member)
                # Production components are defined in one shared coordinate
                # system. Reject mixed-unit packages rather than silently
                # applying an ambiguous affine scale.
                if document.unit != root_document.unit:
                    raise ThreeMFError(
                        f"外部模型部件 {member!r} 的单位 {document.unit!r} "
                        f"与主模型单位 {root_document.unit!r} 不一致"
                    )
                return document

            def expand(
                document: _ModelDocument,
                object_id: int,
                transform: Transform,
                stack: tuple[tuple[str, int], ...],
                instances: list[MeshInstance],
            ) -> None:
                key = (document.member.lower(), object_id)
                if key in stack:
                    chain = " -> ".join(
                        f"{posixpath.basename(member)}#{item_id}"
                        for member, item_id in (*stack, key)
                    )
                    raise ThreeMFError(f"组件引用形成循环: {chain}")
                obj = document.objects.get(object_id)
                if obj is None:
                    raise ThreeMFError(
                        f"模型部件 {document.member!r} 中不存在或无法转换对象 ID: {object_id}"
                    )
                if obj.mesh is not None:
                    matrix = np.asarray(
                        (
                            transform[0:3],
                            transform[4:7],
                            transform[8:11],
                        ),
                        dtype=np.float64,
                    )
                    translation = np.asarray(
                        (transform[3], transform[7], transform[11]),
                        dtype=np.float64,
                    )
                    scaled_vertices = (
                        obj.mesh.vertices @ matrix.T + translation
                    ) * root_document.unit_scale_mm
                    instances.append(
                        MeshInstance(
                            obj.object_id,
                            obj.name,
                            scaled_vertices,
                            obj.mesh.triangles,
                        )
                    )
                next_stack = (*stack, key)
                for component in obj.components:
                    target_document = referenced_document(document, component.model_path)
                    expand(
                        target_document,
                        component.object_id,
                        compose(transform, component.transform),
                        next_stack,
                        instances,
                    )

            for index, item in enumerate(root_document.build_items, start=1):
                item_document = referenced_document(root_document, item.model_path)
                root_object = item_document.objects.get(item.object_id)
                group_name = metadata_names.get(item.object_id)
                if not group_name:
                    group_name = root_object.name if root_object else f"Object {item.object_id}"
                instances: list[MeshInstance] = []
                expand(item_document, item.object_id, item.transform, (), instances)
                if instances:
                    groups.append(
                        BuildGroup(
                            index=index,
                            object_id=item.object_id,
                            name=group_name,
                            instances=tuple(instances),
                        )
                    )
    except zipfile.BadZipFile as exc:
        raise ThreeMFError("输入文件不是有效的 3MF/ZIP 压缩包") from exc

    if not groups:
        raise ThreeMFError("3MF build 未产生任何网格实例")
    return ThreeMFModel(
        source=source,
        unit=root_document.unit,
        unit_scale_mm=root_document.unit_scale_mm,
        build_groups=tuple(groups),
        model_document_count=len(document_cache),
    )
