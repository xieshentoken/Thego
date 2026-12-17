import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optimizer.config import load_config  # noqa: E402

COARSE = {
    "name": "coarse_test",
    "geometry": {
        "base": {"size": [20.0, 20.0], "thickness": 3.0},
        "fins": {"count": 3, "thickness": 2.0, "height": 6.0},
        "chip": {"size": [8.0, 8.0], "thickness": 0.5},
        "tim1": {"thickness": 0.05},
    },
    "mesh": {"cell_size": 2.0, "cells_z": {"chip": 1, "tim1": 1, "base": 2, "fins": 2}},
    "power": {"Q_chip": 10.0, "hotspots": [{"center": [1.0, 1.0], "size": [3.0, 3.0], "fraction": 0.5}]},
    "optimization": {
        "filter_radius": 2.0,
        "problem1": {"max_iter": 8},
        "problem2": {"continuous_iter": 4, "beta_schedule": [4.0, 16.0], "iter_per_beta": 3},
    },
    "solver": {"nonlinear_tol": 1e-10},
}


def coarse_cfg(**overrides):
    from optimizer.config import _deep_merge

    return load_config(None, _deep_merge(COARSE, overrides))


@pytest.fixture
def cfg():
    return coarse_cfg()


@pytest.fixture
def isolated_trash(monkeypatch, tmp_path):
    """Never use a developer's real Trash in the automated suite."""
    from gui import system_trash

    def send(path):
        destination = tmp_path / "MockTrash"
        destination.mkdir(exist_ok=True)
        path.rename(destination / path.name)

    monkeypatch.setattr(system_trash, "native_move", send)
