"""Read-only regression against N001-RX. Supply a Thego analysis folder to opt in."""

import os
from pathlib import Path

import numpy as np
import pytest

from gui.analyzer import ccx

HISTORICAL_B = {
    "TIM1_A / RX_Lid_Cu": (4.95, 10.85, 16.73, 27.43),
    "TIM1_A / EIC_A": (4.95, 11.20, 17.31, 27.72),
    "TIM1_B / RX_Lid_Cu": (4.24, 8.17, 15.22, 27.26),
    "TIM1_B / EIC_B": (4.24, 8.46, 13.89, 32.13),
}
# Independent pure copper DAT / input-deck recovery on the 177-step transfer.
COPPER_A = {
    "TIM1_A / RX_Lid_Cu": (1.29126, 10.76043, 19.23363, 23.83718),
    "TIM1_A / EIC_A": (1.29126, 10.81417, 23.53719, 35.47368),
    "TIM1_B / RX_Lid_Cu": (1.23023, 10.69351, 19.18119, 23.45637),
    "TIM1_B / EIC_B": (1.23023, 10.74668, 23.98296, 37.79821),
}


@pytest.mark.parametrize("sample", ["THEGO_ANALYZER_CCX_SAMPLE", "THEGO_ANALYZER_CCX_A"])
def test_n001_rx_bonded_interfaces(sample):
    if not os.environ.get(sample):
        pytest.skip("Set " + sample + " to the local N001-RX analysis folder")
    path = Path(os.environ[sample]).resolve(strict=True)
    src = dict(folder=path, case_dir=path.parents[1], stage="result", case=path.parents[1].name)
    info = ccx.describe(src)
    assert info["metrics"]["nodes"] == 18359 and info["metrics"]["elements"] == 90119
    assert info["metrics"]["stress_free_K"] == 293.15 and info["conditions"]["basis"] == "demo"
    interfaces = {r["label"]: r for r in info["regions"] if r["kind"] == "interface"}
    nodes = faces = 0
    historical = sample == "THEGO_ANALYZER_CCX_SAMPLE"
    for label, expected in (HISTORICAL_B if historical else COPPER_A).items():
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
