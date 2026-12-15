"""CalculiX export uses the evaluated design and requires valid mechanical inputs."""
from types import SimpleNamespace

import numpy as np
import pytest

from optimizer.config import ConfigError
from optimizer.engineering_ccx import mechanics_template, write_calculix
from optimizer.voxel_map import VoxelBackend
from tests.cad_fixtures import box_mesh, cad_backend


@pytest.fixture
def design():
    inner, cfg = cad_backend(
        {"manufacturing": {"design_voxel_size_mm": 2}},
        mesh=box_mesh(n=(2, 2, 2), chip=(0, 2)),
    )
    backend = VoxelBackend(inner, cfg)
    v = np.linspace(0, 0.7, backend.n_vox)
    evaluation = backend.evaluate(v, need_grad=False, apply_filter=False)
    return SimpleNamespace(backend=backend, cell_v=evaluation.fields["vd_phys"], fields=evaluation.fields)


def _block(deck, title):
    return deck.split(title + "\n", 1)[1].split("*", 1)[0].strip().splitlines()


def test_deck_preserves_nodal_thermal_load_and_cell_identity(tmp_path, design):
    target = tmp_path / "thermal_stress.inp"
    report = write_calculix(target, design, mechanics_template())
    inner = design.backend.inner
    deck = target.read_text()
    temp = np.array([row.split(",") for row in _block(deck, "*TEMPERATURE")], dtype=float)
    np.testing.assert_equal(temp[:, 0], np.arange(1, inner.n_nodes + 1))
    np.testing.assert_allclose(temp[:, 1], inner.temperature, rtol=1e-12)
    connectivity = np.array([row.split(",") for row in _block(deck, "*ELEMENT,TYPE=C3D4")], dtype=int)
    np.testing.assert_equal(connectivity[:, 0], np.arange(1, inner.n_cells + 1))
    np.testing.assert_equal(np.sort(connectivity[:, 1:] - 1, axis=1), np.sort(inner.cells, axis=1))
    xyz = inner.mesh.points_mm[connectivity[:, 1:] - 1]
    assert np.all(np.linalg.det(xyz[:, 1:] - xyz[:, :1]) > 0)
    assert report["reoriented_tetrahedra"] > 0
    assert report["is_demonstration"] and "DEMONSTRATION" in deck
    assert "*EXPANSION,ZERO=2.931500000000e+02" in deck
    assert "2.600000000000e-06" in deck  # chip CTE in 1/K


def test_coordinate_support_and_entity_override(tmp_path, design):
    target = tmp_path / "thermal_stress.inp"
    mechanics = mechanics_template()
    report = write_calculix(target, design, mechanics)
    mechanics["material_basis"] = "user_supplied"
    mechanics["materials"]["by_entity"]["1"] = {
        "youngs_modulus_GPa": 52, "poisson_ratio": .3, "cte_ppm": 3,
    }
    mechanics["support"] = {
        "mode": "coordinates",
        "constraints": [
            {"point_mm": row["point_mm"], "dofs": row["dofs"], "tolerance_mm": 1e-3}
            for row in report["resolved_supports"]
        ],
    }
    accepted = write_calculix(target, design, mechanics)
    assert accepted["resolved_supports"] == report["resolved_supports"]
    assert not accepted["is_demonstration"]
    assert "5.200000000000e+04,3.000000000000e-01" in target.read_text()
    mechanics["support"]["constraints"].pop()
    with pytest.raises(ConfigError, match="six rigid-body motions"):
        write_calculix(target, design, mechanics)


@pytest.mark.parametrize("failure", ["missing_material", "fraction_coverage", "stale_temperature"])
def test_export_rejects_invalid_inputs_before_creating_target(tmp_path, design, failure):
    target = tmp_path / "thermal_stress.inp"
    mechanics = mechanics_template()
    if failure == "missing_material":
        del mechanics["materials"]["by_role"]["chip"]
        expected = r"1 \(chip\)"
    elif failure == "fraction_coverage":
        mechanics["materials"]["by_role"]["heatsink"]["table"][-1]["volume_fraction"] = 0.3
        expected = "table coverage"
    else:
        design.backend.inner.temperature += 1
        expected = "nodal temperature"
    with pytest.raises(ConfigError, match=expected):
        write_calculix(target, design, mechanics)
    assert not target.exists()
