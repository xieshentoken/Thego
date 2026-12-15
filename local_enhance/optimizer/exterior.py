"""Stage 0: frozen exterior-flow boundary data h(x), T_ref(x), emissivity(x) on Gamma_ext.

Because the external heat-sink geometry is fixed, the air side is "frozen":
h(x) and T_ref(x) are computed once and reused in every optimisation
iteration (spec 3.2).  Providers:

``uniform``
    constant h and T_ref = T_in on all exterior faces.
``correlation`` (default)
    local forced-convection flat-plate correlation along the flow axis
    (laminar Nu_s = 0.332 Re_s^0.5 Pr^1/3, turbulent 0.0296 Re_s^0.8 Pr^1/3)
    with a bulk air-temperature rise T_ref(s) from a global energy balance.
``csv``
    map h, T_ref from an external CFD run (e.g. a baseline
    ``chtMultiRegionSimpleFoam`` case sampled on the heat-sink wall) given as
    CSV columns ``x,y,z,h,Tref`` in SI units, by nearest face centre.

Underside faces (base bottom, chip/TIM side walls) get ``h_bottom``; the chip
bottom (board side) gets ``h_chip_bottom`` (default 0 = adiabatic) and no
radiation.

Radiation (``exterior.radiation_view_factor``)
    Faces radiate to the ambient with an effective emissivity eps*F, where F is
    the view factor to the surroundings.  ``"channel"`` (default) uses 2D
    crossed-string view factors for the faces inside a fin channel of clear gap
    s and fin height H (facing fins exchange almost no net radiation):

        fin wall -> channel opening : F_w = (H + s - sqrt(H^2 + s^2)) / (2H)
        channel floor -> opening    : F_b = sqrt(1 + (H/s)^2) - H/s

    and F = 1 for exposed faces (fin tips, outer fin sides, ends, underside).
    ``"one"`` keeps the legacy F = 1 everywhere.  The fin-channel ends are
    ignored, which is slightly conservative (less radiation).

Air heating
    The bulk air-temperature rise uses the open channel cross-section
    (W - n_fins * t_fin) * H.  ``exterior.velocity_basis = "channel"`` (default)
    means U_air is the speed inside the channels; ``"approach"`` means U_air is
    the free-stream speed ahead of the heat sink, so the in-channel speed used
    for h is U_air * W / (W - n_fins * t_fin) and the mass flow is rho*U_air*W*H.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .config import Config, ConfigError
from .geometry import PATCH_CHIP_BOTTOM, Layout

_AIR = {"k": 0.0263, "nu": 1.59e-5, "Pr": 0.707, "rho": 1.177, "cp": 1007.0, "Re_crit": 5.0e5}
_AXES = {"x": 0, "y": 1, "z": 2}


def channel_view_factors(gap: float, height: float) -> tuple[float, float]:
    """2D crossed-string view factors to the opening of a fin channel (gap s, height H).

    Returns (F_wall, F_floor): from one fin wall, and from the channel floor (base).
    """
    if gap <= 0.0 or height <= 0.0:
        return 1.0, 1.0
    s, H = gap, height
    F_wall = (H + s - np.hypot(H, s)) / (2.0 * H)
    F_floor = np.hypot(1.0, H / s) - H / s
    return float(F_wall), float(F_floor)


def radiation_view_factor(layout: Layout, centre: np.ndarray, normal: np.ndarray) -> np.ndarray:
    """View factor to the ambient per boundary face for a plate-fin layout (see module doc)."""
    F = np.ones(len(centre))
    if len(layout.fins) < 2:
        return F
    F_wall, F_floor = channel_view_factors(layout.fin_gap, layout.fin_height)
    W = layout.base_size[0]
    tol = 1e-9 * max(W, layout.z_top)
    x, z = centre[:, 0], centre[:, 2]
    in_fin_band = (z > layout.z_base_top + tol) & (z < layout.z_top - tol)
    side = np.abs(normal[:, 0]) > 0.5
    inner = (np.abs(x) < W / 2 - tol)  # outer sides of the two edge fins are fully exposed
    F[side & in_fin_band & inner] = F_wall
    on_floor = (normal[:, 2] > 0.5) & (np.abs(z - layout.z_base_top) < tol)
    in_fin = np.zeros(len(x), dtype=bool)
    for a, b in layout.fins:
        in_fin |= (x > a - tol) & (x < b + tol)
    F[on_floor & ~in_fin] = F_floor
    return F


def exterior_bc(cfg: Config, layout: Layout | None, centre: np.ndarray, normal: np.ndarray,
                patch: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (h, T_ref, emissivity) per boundary face."""
    ext = cfg["exterior"]
    n = len(centre)
    T_in = float(ext["T_in"])
    eps0 = float(ext["emissivity"]) if ext.get("radiation", True) else 0.0
    model = ext["model"]

    h = np.zeros(n)
    Tref = np.full(n, T_in)
    eps = np.full(n, eps0)

    if model == "uniform":
        h[:] = float(ext["h_uniform"])
    elif model == "correlation":
        if layout is None:
            raise ConfigError("The fin correlation requires a parametric layout.")
        air = {**_AIR, **ext.get("air", {})}
        ax = _AXES[ext.get("flow_axis", "y")]
        if ax == 2:
            raise ConfigError("exterior.flow_axis must be 'x' or 'y'")
        U = float(ext["U_air"])
        width = layout.base_size[1 - ax]
        # D4: the air flows through the fin channels only (height = fin height, never the base);
        # a plate without fins has no channel: no bulk heating unless a duct height is given
        if layout.fins:
            height = layout.fin_height
        else:
            duct = ext.get("duct_height_mm")
            height = float(duct) * 1e-3 if duct else 0.0
        blocked = sum(b - a for a, b in layout.fins) if (ax == 1 and layout.fins) else 0.0
        A_open = (width - blocked) * height
        if ext.get("velocity_basis", "channel") == "approach":
            mass_flow = air["rho"] * U * width * height
            U = U * width / (width - blocked)  # in-channel speed drives h
        else:
            mass_flow = air["rho"] * U * A_open
        lo = float(layout.breaks[ax][0])
        Lflow = float(layout.breaks[ax][-1] - lo)
        s_min = 0.5 * float(cfg["mesh"]["cell_size"]) * cfg.L
        s = np.maximum(centre[:, ax] - lo, s_min)
        Re = U * s / air["nu"]
        pr3 = air["Pr"] ** (1.0 / 3.0)
        Nu = np.where(Re < air["Re_crit"], 0.332 * np.sqrt(Re) * pr3, 0.0296 * Re ** 0.8 * pr3)
        h[:] = np.maximum(Nu * air["k"] / s, float(ext["h_min"]))
        # bulk air temperature rise through the fin channels (global energy balance)
        dT_bulk = float(cfg["power"]["Q_chip"]) / (mass_flow * air["cp"]) if mass_flow > 0 else 0.0
        Tref[:] = T_in + dT_bulk * np.clip((centre[:, ax] - lo) / Lflow, 0.0, 1.0)
        under = centre[:, 2] < layout.z_tim_top + 1e-9 * layout.z_top
        h[under] = float(ext["h_bottom"])
        Tref[under] = T_in
    elif model == "csv":
        from scipy.spatial import cKDTree

        p = Path(ext["csv"])
        if not p.is_absolute():
            p = cfg.base_dir / p
        data = np.loadtxt(p, delimiter=",", skiprows=1, ndmin=2)
        if data.shape[1] < 5:
            raise ConfigError(f"{p}: expected columns x,y,z,h,Tref")
        _, idx = cKDTree(data[:, :3]).query(centre)
        h[:] = data[idx, 3]
        Tref[:] = data[idx, 4]
    else:
        raise ConfigError(f"unknown exterior.model '{model}' (uniform|correlation|csv)")

    if layout is not None and ext.get("radiation_view_factor", "channel") == "channel":
        eps *= radiation_view_factor(layout, centre, normal)

    cb = patch == PATCH_CHIP_BOTTOM
    h[cb] = float(ext["h_chip_bottom"])
    Tref[cb] = float(ext["T_amb"])
    eps[cb] = 0.0
    return h, Tref, eps
