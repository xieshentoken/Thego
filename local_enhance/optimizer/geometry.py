"""Parametric chip / TIM1 / finned heat-sink geometry on a block-structured lattice.

The geometry is described by breakpoints along x, y, z.  Every box of the
breakpoint lattice ("segment box") is either empty (air, not meshed) or belongs
to exactly one zone (chip, tim1, heatsink).  The *same* layout drives

* the Python reference finite-volume backend (tensor-product grid with an
  active-cell mask), and
* the OpenFOAM ``blockMeshDict`` (one hex block per non-empty segment box,
  with the zone name as the block's cellZone).

so that both backends discretise exactly the same problem.

Coordinate system: x across the fins, y along the fins (air-flow direction),
z vertical.  The chip bottom is at z = 0; x/y are centred on the base.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import Config, ConfigError

ZONE_NONE, ZONE_CHIP, ZONE_TIM, ZONE_HS = 0, 1, 2, 3
ZONE_NAMES = {ZONE_CHIP: "chip", ZONE_TIM: "tim1", ZONE_HS: "heatsink"}

PATCH_EXTERIOR, PATCH_CHIP_BOTTOM = 0, 1
PATCH_NAMES = {PATCH_EXTERIOR: "exterior", PATCH_CHIP_BOTTOM: "chipBottom"}


@dataclass
class Layout:
    breaks: tuple[np.ndarray, np.ndarray, np.ndarray]  # breakpoints per axis (m)
    nseg: tuple[list[int], list[int], list[int]]  # cells per segment per axis
    seg_zone: np.ndarray  # (nsx, nsy, nsz) zone id of each segment box
    # key planes / extents (m)
    z_chip_top: float
    z_tim_top: float
    z_base_top: float
    z_top: float
    base_size: tuple[float, float]
    chip_box: tuple[float, float, float, float]  # x0, x1, y0, y1
    fin_height: float
    fins: tuple = ()  # ((x0, x1), ...) of every fin, m

    @property
    def fin_gap(self) -> float:
        """Clear spacing between neighbouring fins (m); 0 without fins."""
        if len(self.fins) < 2:
            return 0.0
        return float(self.fins[1][0] - self.fins[0][1])

    def nodes(self, axis: int) -> np.ndarray:
        b, n = self.breaks[axis], self.nseg[axis]
        parts = [np.linspace(b[i], b[i + 1], n[i] + 1)[:-1] for i in range(len(n))]
        parts.append(np.array([b[-1]]))
        return np.concatenate(parts)

    def cell_zone(self) -> np.ndarray:
        z = self.seg_zone
        for ax in range(3):
            z = np.repeat(z, self.nseg[ax], axis=ax)
        return z.astype(np.int8)


def _merge(vals: list[float], tol: float) -> np.ndarray:
    vals = sorted(vals)
    out = [vals[0]]
    for v in vals[1:]:
        if v - out[-1] > tol:
            out.append(v)
    return np.array(out)


def _segments(b: np.ndarray, h: float) -> list[int]:
    return [max(1, int(math.ceil((b[i + 1] - b[i]) / h - 1e-6))) for i in range(len(b) - 1)]


def build_layout(cfg: Config) -> Layout:
    L = cfg.L
    g = cfg["geometry"]
    msh = cfg["mesh"]
    W, D = (float(v) * L for v in g["base"]["size"])
    tb = float(g["base"]["thickness"]) * L
    nf = int(g["fins"]["count"])
    tf = float(g["fins"]["thickness"]) * L
    hf = float(g["fins"]["height"]) * L if nf > 0 else 0.0
    cx, cy = (float(v) * L for v in g["chip"]["size"])
    ox, oy = (float(v) * L for v in g["chip"].get("offset", [0.0, 0.0]))
    tc = float(g["chip"]["thickness"]) * L
    tt = float(g["tim1"]["thickness"]) * L
    h = float(msh["cell_size"]) * L
    cz = msh["cells_z"]

    for name, v in (("base size", min(W, D)), ("base thickness", tb), ("chip size", min(cx, cy)),
                    ("chip thickness", tc), ("tim1 thickness", tt), ("cell_size", h)):
        if v <= 0.0:
            raise ConfigError(f"geometry: {name} must be > 0")
    x0c, x1c, y0c, y1c = ox - cx / 2, ox + cx / 2, oy - cy / 2, oy + cy / 2
    if x0c < -W / 2 - 1e-12 or x1c > W / 2 + 1e-12 or y0c < -D / 2 - 1e-12 or y1c > D / 2 + 1e-12:
        raise ConfigError("geometry: chip footprint must lie inside the heat-sink base")

    fins: list[tuple[float, float]] = []
    if nf >= 2:
        if tf <= 0.0 or hf <= 0.0:
            raise ConfigError("geometry: fin thickness and height must be > 0")
        pitch = (W - tf) / (nf - 1)
        if pitch <= tf * (1 + 1e-9):
            raise ConfigError("geometry: fins overlap (count * thickness too large for base width)")
        fins = [(-W / 2 + i * pitch, -W / 2 + i * pitch + tf) for i in range(nf)]

    tol = 1e-9 * max(W, D)
    xs = [-W / 2, W / 2, x0c, x1c] + [e for f in fins for e in f]
    ys = [-D / 2, D / 2, y0c, y1c]
    bx, by = _merge(xs, tol), _merge(ys, tol)
    z1, z2, z3 = tc, tc + tt, tc + tt + tb
    bz = [0.0, z1, z2, z3] + ([z3 + hf] if fins else [])
    bz = np.array(bz)

    nsx, nsy = _segments(bx, h), _segments(by, h)
    nsz = [int(cz["chip"]), int(cz["tim1"]), int(cz["base"])] + ([int(cz["fins"])] if fins else [])
    if min(nsz) < 1:
        raise ConfigError("mesh.cells_z entries must be >= 1")

    xc = 0.5 * (bx[:-1] + bx[1:])
    yc = 0.5 * (by[:-1] + by[1:])
    in_chip = (xc[:, None] > x0c) & (xc[:, None] < x1c) & (yc[None, :] > y0c) & (yc[None, :] < y1c)
    in_fin = np.zeros(len(xc), dtype=bool)
    for a, b in fins:
        in_fin |= (xc > a) & (xc < b)
    seg_zone = np.zeros((len(xc), len(yc), len(bz) - 1), dtype=np.int8)
    seg_zone[:, :, 0] = np.where(in_chip, ZONE_CHIP, ZONE_NONE)
    seg_zone[:, :, 1] = np.where(in_chip, ZONE_TIM, ZONE_NONE)
    seg_zone[:, :, 2] = ZONE_HS
    if fins:
        seg_zone[:, :, 3] = np.where(in_fin[:, None], ZONE_HS, ZONE_NONE)

    return Layout(breaks=(bx, by, bz), nseg=(nsx, nsy, nsz), seg_zone=seg_zone,
                  z_chip_top=z1, z_tim_top=z2, z_base_top=z3, z_top=float(bz[-1]),
                  base_size=(W, D), chip_box=(x0c, x1c, y0c, y1c), fin_height=hf,
                  fins=tuple(fins))


def power_density(cfg: Config, centres: np.ndarray, volumes: np.ndarray, zone: np.ndarray) -> np.ndarray:
    """Volumetric heat source q''' per cell (W/m^3), conserving Q_chip exactly on the mesh.

    A fraction of Q_chip may be concentrated in rectangular hotspots (xy, through
    the full chip thickness); the remainder is spread uniformly over the chip.
    """
    L = cfg.L
    pw = cfg["power"]
    Q = float(pw["Q_chip"])
    chip = zone == ZONE_CHIP
    if not chip.any():
        raise ConfigError("mesh contains no chip cells")
    q = np.zeros(len(volumes))
    rest = Q
    for i, hs in enumerate(pw.get("hotspots", [])):
        frac = float(hs["fraction"])
        c = [float(v) * L for v in hs["center"]]
        s = [float(v) * L for v in hs["size"]]
        m = chip & (np.abs(centres[:, 0] - c[0]) <= s[0] / 2) & (np.abs(centres[:, 1] - c[1]) <= s[1] / 2)
        if not m.any():
            raise ConfigError(f"hotspot {i} contains no chip cell centre - refine the mesh or enlarge it")
        q[m] += frac * Q / volumes[m].sum()
        rest -= frac * Q
    q[chip] += rest / volumes[chip].sum()
    return q
