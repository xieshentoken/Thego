"""Regression checks for STEP material bodies and native geometry at a design limit."""

from collections import Counter
import csv
from types import SimpleNamespace

import numpy as np
import pytest

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import read_metadata, run_worker
from optimizer.cad_setup import cad_setup
from optimizer.config import load_config
from optimizer.engineering_step import _partition, _solid_boundary, _StepWriter, write_step
from optimizer.voxel_map import VoxelBackend

from .cad_fixtures import box_mesh
from .test_step_cases import write_step as write_source


def reopen(path):
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("reopen")
        gmsh.model.occ.importShapes(str(path), highestDimOnly=True)
        gmsh.model.occ.synchronize()
        return {gmsh.model.getEntityName(dim, tag).split("/")[-1]: (
            gmsh.model.occ.getMass(dim, tag), gmsh.model.getBoundingBox(dim, tag)
        ) for dim, tag in gmsh.model.getEntities(3)}
    finally:
        gmsh.finalize()


def test_step_reopens_material_shell_with_void(tmp_path):
    mesh = box_mesh(n=(3, 3, 4), size_mm=(3.0, 3.0, 4.0), chip=(0, 3))
    cell_centres = mesh.points_mm[mesh.tetrahedra].mean(axis=1)
    centre_cube = ((cell_centres > [1, 1, 2]) & (cell_centres < [2, 2, 3])).all(axis=1)
    fraction = np.where(centre_cube, 0.5, 0)
    part = np.ones(len(mesh.tetrahedra), dtype=int)
    labels, triangles, owner = _partition(mesh.points_mm, mesh.tetrahedra, part, fraction)
    volumes = Counter(labels)
    output = tmp_path / "cavity.step"
    with output.open("w") as stream:
        writer = _StepWriter(stream)
        for region, tets in volumes.items():
            boundary = _solid_boundary(mesh.points_mm, triangles[owner == region], tets / 6)
            assert len(boundary.cavity_faces) == int(tets > 6)
            writer.solid(f"region_{region}", mesh.points_mm, boundary)
        writer.finish()
    assert {key: volume for key, (volume, _) in reopen(output).items()} == pytest.approx({
        f"region_{region}": count / 6 for region, count in volumes.items()
    })


def test_step_hybrid_sections_match_evaluated_materials(tmp_path):
    source = tmp_path / "source.step"
    write_source(source, [(0, 0, 0, 3, 3, 1), (0, 0, 1, 3, 3, 3)])
    run_worker("inspect", source, tmp_path)
    cfg = load_config(None, {
        "optimization": {"v_max": 1., "problem2": {"levels": [0., .5, 1.]}},
        "manufacturing": {"design_voxel_size_mm": 1},
        "exterior": {"model": "uniform", "h_uniform": 100.0, "radiation": False},
        "cad": {"mesh_size_mm": 1.0, "parts": {
            "1": {"role": "chip"},
            "2": {"role": "heatsink", "design_z_max_mm": 2.42, "material": {"porosity_max": 0.05}},
        }},
    })
    mesh = box_mesh(n=(3, 3, 4), size_mm=(3.0, 3.0, 4.0), chip=(0, 3))
    cad = CadBackend(cfg, cad_setup(cfg, read_metadata(tmp_path)), mesh)
    backend = VoxelBackend(cad, cfg)
    design_v = np.linspace(0.25, 0.5, backend.n_vox)
    design_v[-2:] = [np.nextafter(1., 0.), 1.]
    evaluation = backend.evaluate(design_v, None, need_grad=False, apply_filter=False)
    design = SimpleNamespace(
        backend=backend, cfg=cfg, v=design_v, case=tmp_path, cell_v=evaluation.fields["vd_phys"],
        fields=evaluation.fields, metrics={"volume_mm3": evaluation.V_dia * 1e9,
                                            "mass_g": backend.material_masses(cfg, design_v)[0] * 1e3},
    )
    report = write_step(tmp_path, design)
    shapes = reopen(tmp_path / report["file"])
    assert len(shapes) == report["solid_count"]
    assert sum(volume for volume, _ in shapes.values()) == pytest.approx(36.0, abs=1e-7)
    upper_volume, upper_bounds = shapes["P002_NativeMatrix0001"]
    assert upper_volume == pytest.approx(9 * (4 - 2.42), abs=1e-7)
    assert upper_bounds[2] == pytest.approx(2.42, abs=1e-6)
    assert all(bounds[5] <= 2.42 + 1e-6 for name, (_, bounds) in shapes.items() if "DiamondComposite" in name)
    with (tmp_path / report["region_table"]).open() as region_file:
        regions = list(csv.DictReader(region_file))
    pure = [row for row in regions if row["solid_id"].endswith("_PureDiamond")]
    assert pure and all(row["solid_id"] in shapes for row in pure)
    assert all(float(row["diamond_volume_fraction"]) == 1. and float(row["matrix_mass_g"]) == 0. for row in pure)
    assert any(row["solid_id"].endswith("_DiamondComposite")
               and float(row["diamond_volume_fraction"]) == np.nextafter(1., 0.) for row in regions)
    assert report["diamond_volume_mm3"] == pytest.approx(design.metrics["volume_mm3"])
    assert report["diamond_solid_volume_mm3"] < report["diamond_volume_mm3"]
    assert report["diamond_mass_g"] == pytest.approx(design.metrics["mass_g"])
