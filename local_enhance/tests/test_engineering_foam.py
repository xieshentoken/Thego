"""Validate the geometry, physical fields, and run contract of the native thermal case."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from optimizer.cad_mesh import CadMesh, tetrahedron_faces
from optimizer.cht.foam_data import field_values, mesh_list, patches
from optimizer.engineering_foam import CAPACITY_SCALE, write_openfoam
from optimizer.openfoam_io import read_internal_field, read_patch_values
from optimizer.voxel_map import VoxelBackend

from .cad_fixtures import box_mesh, cad_backend


@pytest.fixture
def exported(tmp_path):
    mesh = box_mesh(n=(3, 3, 3), chip=(1, 2))
    faces, _, _ = tetrahedron_faces(mesh)
    xyztop = mesh.points_mm[faces, 2]
    wet = faces[(xyztop == xyztop.max()).all(axis=1)]
    mesh = CadMesh(mesh.points_mm, mesh.tetrahedra, mesh.entity, wet)
    boundary = tmp_path / "wet-wall.csv"
    boundary.write_text("x,y,z,h,Tref\n0,0,0.004,600,300\n0.006,0,0.004,1000,308\n")
    parts = {1: {"role": "chip", "power_W": 0.5}, 2: {"role": "heatsink"}, 3: {"role": "fluid"}}
    cad, cfg = cad_backend({
        "cad": {"mesh_size_mm": 1, "parts": {str(tag): part for tag, part in parts.items()}},
        "exterior": {"model": "csv", "csv": str(boundary)},
        "manufacturing": {"design_voxel_size_mm": 2.0, "min_voxel_fill": 0.0, "rve_policy": "off"},
    }, parts=parts, mesh=mesh)
    backend = VoxelBackend(cad, cfg)
    v = np.linspace(0, 0.5, backend.n_vox)
    ev = backend.evaluate(v, need_grad=False, apply_filter=False)
    design = SimpleNamespace(backend=backend, fields=ev.fields, cell_v=ev.fields["vd_phys"],
                             metrics={"T_max_K": ev.T_max})
    target = tmp_path / "portable"
    manifest = write_openfoam(target, design)
    boundary.unlink()
    return target, manifest, design


def test_openfoam_preserves_cells_interfaces_and_frozen_conditions(exported):
    path, meta, design = exported
    inner = design.backend.inner
    mesh = path / "constant" / "polyMesh"

    np.testing.assert_allclose(mesh_list(mesh / "points"), inner.points)
    owners = mesh_list(mesh / "owner", dtype=np.int64).ravel()
    neighbours = mesh_list(mesh / "neighbour", dtype=np.int64).ravel()
    internal_owners = owners[:len(neighbours)]
    assert (internal_owners < neighbours).all()
    np.testing.assert_array_equal(
        np.column_stack([internal_owners, neighbours]), inner.contacts[np.lexsort(inner.contacts.T[::-1])],
    )
    entity = inner.mesh.entity
    assert (entity[internal_owners] != entity[neighbours]).sum() == len(inner.interfaces)
    assert meta["material_interface_face_count"] == len(inner.interfaces)

    for name, expected in (
        ("DT", design.fields["kappa"] / CAPACITY_SCALE),
        ("qVol", inner.q),
        ("diamondVolumeFraction", design.cell_v),
        ("femCellT", design.fields["T"]),
    ):
        np.testing.assert_allclose(read_internal_field(path / "0" / name, inner.n_cells), expected)
    assert np.dot(inner.V, inner.q) == pytest.approx(meta["heat_input_W"])
    assert meta["heat_input_W"] == pytest.approx(0.5)
    assert meta["fluid_solved"] is False

    patch = patches(mesh / "boundary")["wetWall"]
    start, count = int(patch["startFace"]), int(patch["nFaces"])
    h = read_patch_values(path / "0" / "hExt", "wetWall", count)
    tref = read_patch_values(path / "0" / "TrefExt", "wetWall", count)
    assert set(h) == {600, 1000}
    assert set(tref) == {300, 308}
    tf = (path / "0" / "T").read_text()
    np.testing.assert_allclose(field_values(tf, "refValue", count), tref)
    delta = 0.004 - inner.centre[owners[start:start + count], 2]
    kappa = design.fields["kappa"][owners[start:start + count]]
    np.testing.assert_allclose(field_values(tf, "valueFraction", count), h / (h + kappa / delta))


@pytest.mark.skipif(not shutil.which("laplacianFoam"), reason="OpenCFD OpenFOAM is unavailable")
def test_openfoam_allrun_closes_energy_without_thego(exported):
    path, _, design = exported
    result = subprocess.run([str(path / "Allrun")], cwd=path.parent, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    stats = np.genfromtxt(path / "thermal-check.tsv", names=True)
    assert stats["heat_input_W"] == pytest.approx(0.5)
    assert stats["wall_heat_out_W"] == pytest.approx(0.5, abs=6e-6)
    assert stats["chip_cell_peak_K"] == pytest.approx(
        max(design.fields["T"][design.backend.inner.chip]), abs=0.5,
    )
