from __future__ import annotations

import tempfile
from pathlib import Path
import multiprocessing as mp
import queue
import unittest
import zipfile

import numpy as np

from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer

from three_mf_to_step.converter import (
    ConversionOptions,
    _ShapeStats,
    _instance_shape,
    _simplify_instance,
    convert_3mf_to_step,
)
from three_mf_to_step.gui import _conversion_worker
from three_mf_to_step.three_mf import MeshInstance, load_3mf


MODEL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="inch" xml:lang="zh-CN"
 xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <resources>
    <object id="1" type="model" name="四面体">
      <mesh>
        <vertices>
          <vertex x="0" y="0" z="0"/>
          <vertex x="1" y="0" z="0"/>
          <vertex x="0" y="1" z="0"/>
          <vertex x="0" y="0" z="1"/>
        </vertices>
        <triangles>
          <triangle v1="0" v2="2" v3="1"/>
          <triangle v1="0" v2="1" v3="3"/>
          <triangle v1="1" v2="2" v3="3"/>
          <triangle v1="2" v2="0" v3="3"/>
        </triangles>
      </mesh>
    </object>
    <object id="2" type="model" name="组件">
      <components>
        <component objectid="1" transform="1 0 0 0 1 0 0 0 1 1 2 3"/>
      </components>
    </object>
  </resources>
  <build>
    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 10 0 0"/>
  </build>
</model>
"""

EXTERNAL_ROOT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter"
 xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
 xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
  <resources>
    <object id="2" type="model"><components>
      <component p:path="/3D/Objects/part.model" objectid="1"
       transform="1 0 0 0 1 0 0 0 1 1 0 0"/>
    </components></object>
    <object id="3" type="model"><components>
      <component p:path="/3D/Objects/part.model" objectid="1"/>
    </components></object>
  </resources>
  <build>
    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 10 0 0"/>
    <item objectid="3" transform="1 0 0 0 1 0 0 0 1 20 0 0"/>
  </build>
</model>
"""

EXTERNAL_PART_XML = MODEL_XML.replace('unit="inch"', 'unit="millimeter"').replace(
    """    <object id="2" type="model" name="组件">
      <components>
        <component objectid="1" transform="1 0 0 0 1 0 0 0 1 1 2 3"/>
      </components>
    </object>
""",
    "",
).replace(
    """  <build>
    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 10 0 0"/>
  </build>
""",
    "<build/>",
)

MODEL_SETTINGS_XML = """<config>
  <object id="2"><metadata key="name" value="第一个部件"/></object>
  <object id="3"><metadata key="name" value="第二个部件"/></object>
</config>"""


def write_3mf(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("3D/3dmodel.model", MODEL_XML)


def write_external_3mf(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("3D/3dmodel.model", EXTERNAL_ROOT_XML)
        archive.writestr("3D/Objects/part.model", EXTERNAL_PART_XML)
        archive.writestr("Metadata/model_settings.config", MODEL_SETTINGS_XML)


class ConversionTests(unittest.TestCase):
    @staticmethod
    def _cube_instance() -> MeshInstance:
        vertices = np.asarray(
            (
                (0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0),
                (0, 0, 10), (10, 0, 10), (10, 10, 10), (0, 10, 10),
            ),
            dtype=np.float64,
        )
        triangles = np.asarray(
            (
                (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
                (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
                (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
            ),
            dtype=np.int32,
        )
        return MeshInstance(1, "cube", vertices, triangles)

    def test_topology_preserving_decimation_honors_budget(self):
        simplified = _simplify_instance(self._cube_instance(), 8)
        self.assertEqual(len(simplified.triangles), 8)
        edges = np.vstack(
            (
                simplified.triangles[:, [0, 1]],
                simplified.triangles[:, [1, 2]],
                simplified.triangles[:, [2, 0]],
            )
        )
        edges.sort(axis=1)
        _unique_edges, counts = np.unique(edges, axis=0, return_counts=True)
        self.assertTrue(np.all(counts == 2))

    def test_coplanar_triangle_optimization_reduces_cube_to_six_faces(self):
        shape = _instance_shape(self._cube_instance(), ConversionOptions(), _ShapeStats())
        explorer = TopExp_Explorer(shape, TopAbs_FACE)
        face_count = 0
        while explorer.More():
            face_count += 1
            explorer.Next()
        self.assertEqual(face_count, 6)

    def test_loads_units_components_and_transforms(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "fixture.3mf"
            write_3mf(source)
            model = load_3mf(source)
            self.assertEqual(model.unit, "inch")
            self.assertEqual(model.triangle_count, 4)
            self.assertEqual(len(model.instances), 1)
            self.assertIsInstance(model.instances[0].vertices_mm, np.ndarray)
            self.assertEqual(model.instances[0].triangles.dtype, np.int32)
            self.assertAlmostEqual(model.instances[0].vertices_mm[0][0], 11 * 25.4)
            self.assertAlmostEqual(model.instances[0].vertices_mm[0][1], 2 * 25.4)
            self.assertAlmostEqual(model.instances[0].vertices_mm[0][2], 3 * 25.4)

    def test_writes_readable_step_solid(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "fixture.3mf"
            output = Path(directory) / "fixture.step"
            write_3mf(source)
            report = convert_3mf_to_step(
                source,
                output,
                ConversionOptions(tolerance_mm=0.0001),
            )
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 100)
            self.assertEqual(report.written_faces, 4)
            self.assertEqual(report.skipped_degenerate_triangles, 0)
            self.assertEqual(report.closed_solids, 1)
            reader = STEPControl_Reader()
            self.assertEqual(reader.ReadFile(str(output)), IFSelect_RetDone)
            self.assertGreater(reader.NbRootsForTransfer(), 0)
            self.assertGreater(reader.TransferRoots(), 0)
            shape = reader.OneShape()
            solids = TopExp_Explorer(shape, TopAbs_SOLID)
            self.assertTrue(solids.More())

    def test_production_external_models_and_split_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "external.3mf"
            output = Path(directory) / "assembly.step"
            write_external_3mf(source)
            model = load_3mf(source)
            self.assertEqual(model.model_document_count, 2)
            self.assertEqual(len(model.build_groups), 2)
            self.assertEqual(len(model.instances), 2)
            self.assertEqual(model.triangle_count, 8)
            self.assertEqual(model.build_groups[0].name, "第一个部件")
            self.assertAlmostEqual(model.build_groups[0].instances[0].vertices_mm[0][0], 11)
            self.assertAlmostEqual(model.build_groups[1].instances[0].vertices_mm[0][0], 20)

            report = convert_3mf_to_step(
                source,
                output,
                ConversionOptions(split_build_items=True, tolerance_mm=0.0001),
            )
            self.assertTrue(report.output_path.is_dir())
            self.assertEqual(report.build_items, 2)
            self.assertEqual(len(report.output_paths), 2)
            self.assertTrue(all(path.is_file() for path in report.output_paths))
            self.assertIn("第一个部件", report.output_paths[0].name)

    def test_conversion_worker_process_returns_report(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "worker.3mf"
            output = Path(directory) / "worker.step"
            write_3mf(source)
            context = mp.get_context("spawn")
            events = context.Queue()
            process = context.Process(
                target=_conversion_worker,
                args=(str(source), str(output), ConversionOptions(), events),
            )
            process.start()
            process.join(timeout=30)
            self.assertFalse(process.is_alive())
            self.assertEqual(process.exitcode, 0)
            received = []
            try:
                while True:
                    received.append(events.get_nowait())
            except queue.Empty:
                pass
            events.close()
            self.assertTrue(any(event == "done" for event, _payload in received))
            self.assertTrue(output.is_file())


if __name__ == "__main__":
    unittest.main()
