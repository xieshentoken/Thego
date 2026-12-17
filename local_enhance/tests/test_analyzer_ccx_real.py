"""Read-only regression against example assembly. Supply a Thego analysis folder to opt in."""

import os
from pathlib import Path

import numpy as np
import pytest

from gui.analyzer import ccx

from .analyzer_reference import reference


@pytest.mark.parametrize("sample", ["THEGO_ANALYZER_CCX_SAMPLE", "THEGO_ANALYZER_CCX_A"])
def test_reference_bonded_interfaces(sample):
    if not os.environ.get(sample):
        pytest.skip("Set " + sample + " to the local example assembly analysis folder")
    path = Path(os.environ[sample]).resolve(strict=True)
    src = dict(folder=path, case_dir=path.parents[1], stage="result", case=path.parents[1].name)
    info = ccx.describe(src)
    assert info["metrics"]["nodes"] == 18359 and info["metrics"]["elements"] == 90119
    assert info["metrics"]["stress_free_K"] == 293.15 and info["conditions"]["basis"] == "demo"
    interfaces = {r["label"]: r for r in info["regions"] if r["kind"] == "interface"}
    nodes = faces = 0
    historical = sample == "THEGO_ANALYZER_CCX_SAMPLE"
    expected_rows = reference("mechanical")["HISTORICAL_B" if historical else "COPPER_A"]
    assert len(expected_rows) == 4
    for label, expected in expected_rows.items():
        item = interfaces[label]
        assert item["coverage"] == 1
        q = ccx.load(src, item["id"], "normal").validate()
        assert "Single layer" in q.note and "Edge peaks" in q.note
        if historical:
            assert q.extras["residual_N"].max() <= 1e-6
        # Compare each side's traction independently, including DAT rounding.
        assert (q.extras["residual_N"] / q.weights).max() < 1e-4
        other = ccx.load(src, item["id"], "normal", 1).validate()
        np.testing.assert_allclose(q.values, other.values, atol=1e-4, rtol=0)
        np.testing.assert_allclose(q.vectors, -other.vectors, atol=1e-4, rtol=0)
        assert abs(q.weights.sum() - 18.36) <= 1e-6
        nodes += len(q.xyz)
        faces += len(q.triangles)
        assert np.abs(q.vectors[:, 2]).max() <= 1e-8
        shear = np.linalg.norm(q.vectors, axis=1)
        order = shear.argsort()
        i = np.searchsorted(q.weights[order].cumsum(), q.weights.sum() * 0.95)
        actual = (
            np.average(q.values, weights=q.weights),
            np.average(shear, weights=q.weights),
            shear[order[i]],
            shear.max(),
        )
        np.testing.assert_allclose(actual, expected, atol=0.01, rtol=0)
    assert nodes == 1799 and faces == 3286
