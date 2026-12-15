"""Backend interface shared by the Python reference solver and the OpenFOAM solver.

A backend owns the mesh and evaluates, for a raw design vector ``x`` (diamond
volume fraction on the heat-sink cells, before filtering):

    Step A  x -> Helmholtz filter -> x~ -> multi-level projection -> v_d -> kappa
    Step B  primal conduction solve with frozen h(x), T_ref(x), radiation
    Step C  adjoint solve and exact discrete sensitivities, chained back to x

and returns T_KS, T_max, V_dia and dT_KS/dx, dV_dia/dx.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import Config
from .materials import CompositeMaterial
from .projection import MultiLevelProjection


def python_size_warning(cfg, n_unknowns: int) -> str | None:
    """Warn before the Python backend's sparse direct solver hits its scaling cliff.

    Measured on 3D 7-point operators with scipy's SuperLU: fill-in grows ~N^1.55 and
    factorisation time ~N^2.2 (about 2-3 GB and ~3 min per factorisation at 100k unknowns),
    and a design evaluation factorises several times (Newton + adjoint).
    """
    limit = int(cfg["solver"].get("python_cell_warning", 40000))
    if n_unknowns <= limit:
        return None
    return (f"The Python backend with {n_unknowns:,} unknowns exceeds the recommended {limit:,}. "
            "Its direct solver slows down steeply with mesh size (about 3 min per factorisation and "
            "several factorisations per iteration at 100k cells). Use the OpenFOAM backend or a coarser "
            "mesh (mesh.cell_size).")


@dataclass
class Evaluation:
    T_ks: float
    T_max: float
    V_dia: float  # diamond volume  sum_i V_i v_d,i  (m^3)
    dTks_dx: np.ndarray | None = None  # w.r.t. raw design variables
    dV_dx: np.ndarray | None = None
    vd_phys: np.ndarray | None = None  # physical v_d on design cells
    fields: dict[str, np.ndarray] = field(default_factory=dict)  # full-mesh cell fields for export
    # transient runs: t, power_scale, step_power_scale, T_max_trace, T_ks_trace, t_peak, energy_in
    transient: dict | None = None
    # Keep the actual nodal/patch solution until finalization. Cell averages lose boundary detail.
    boundary_temperature: np.ndarray | None = None


class Backend(ABC):
    #: volumes of the design (heat-sink) cells, m^3
    V_design: np.ndarray
    #: total number of mesh cells
    n_cells: int

    comparison_source = "Thego solid conduction"

    @contextmanager
    def uniform_workspace(self):
        """Share the mesh; give reference solves their own replace-on-solve warm state and counters."""
        yield copy(self)

    def comparison_physics_id(self) -> str | None:
        return None

    @property
    def n_design(self) -> int:
        return len(self.V_design)

    @property
    def V_hs(self) -> float:
        return float(self.V_design.sum())

    def design_materials(self, cfg: Config) -> dict[str, CompositeMaterial]:
        return {"": cfg.material}

    #: effective KS sharpness (Stage 0 may tighten it, see mma_driver.prechecks)
    ks_beta: float = 5.0

    def configure_ks_beta(self, beta: float, *, max_bias_K: float | None = None) -> float:
        """Set the KS sharpness used by every later evaluation and return it."""
        self.ks_beta = float(beta)
        return self.ks_beta

    def cell_design(self, v: np.ndarray) -> np.ndarray:
        """Design vector -> values on the design cells (identity unless voxels are used)."""
        return np.asarray(v, dtype=float)

    def cell_material_amounts(self, cfg: Config, vd: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per design cell, return solid material volume (m³), filler mass and matrix mass (kg)."""
        mat = cfg.material
        v = self.cell_design(vd)
        solid = (1.0 - mat.porosity(v)) * self.V_design
        return solid, solid * v * mat.rho_d, solid * (1.0 - v) * mat.rho_Cu

    def material_masses(self, cfg: Config, vd: np.ndarray) -> tuple[float, float]:
        _, filler, matrix = self.cell_material_amounts(cfg, vd)
        return float(filler.sum()), float(matrix.sum())

    @abstractmethod
    def evaluate(self, x: np.ndarray, proj: MultiLevelProjection | None = None, *,
                 need_grad: bool = True, apply_filter: bool = True) -> Evaluation:
        """Evaluate design ``x``.  With ``apply_filter=False`` and no projection,
        ``x`` is used directly as the physical field (final verification)."""

    @abstractmethod
    def export_vtk(self, path: Path, ev: Evaluation, x: np.ndarray) -> Path:
        """Write the evaluation fields for ParaView; return the written path."""
