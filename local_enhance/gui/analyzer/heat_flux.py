"""Conductive heat flux reconstructed from archived temperatures (coordinates in mm)."""

import re

import numpy as np

from optimizer.cht.air_setup import conductivity
from optimizer.cht.analyzer_mesh import face_geometry, read_field
from optimizer.cht.coolant import property_at
from optimizer.cht.foam_data import field_values
from optimizer.cht.shared_mesh import require

UNIT = "W/m²"
FIELD = "T_flux"
NODAL_NOTE = ("Conductive q = −k∇T · mapped C3D4 temperature gradients, volume averaged "
              "at nodes within each body · undeformed coordinates.")


def _solve(matrix, rhs):
    try:
        return np.linalg.solve(matrix, rhs[..., None])[..., 0]
    except np.linalg.LinAlgError as exc:
        raise ValueError("Degenerate temperature-gradient stencil.") from exc


def axes(material):
    k = np.asarray(material["k"], float)
    require(k.shape == (3,) and np.isfinite(k).all() and (k > 0).all(),
            "Missing or invalid axial thermal conductivity.")
    return k


def _flux(gradient, k):
    k = np.asarray(k, float)
    require(k.shape in ((), (3,), (len(gradient), 1), gradient.shape)
            and np.isfinite(k).all() and (k > 0).all(), "Invalid thermal conductivity.")
    return -1000 * gradient * k  # K/mm to K/m


def nodal(points, cells, temperature, volumes, kappa, material):
    """One body at a time: never blend heat-flow directions across a material interface."""
    require(kappa.shape == (len(cells),) and np.isfinite(kappa).all() and (kappa > 0).all(),
            "Missing or invalid element conductivity.")
    k = axes(material)
    xyz = points[cells]
    t = temperature[cells]
    gradient = _solve(xyz[:, 1:] - xyz[:, :1], t[:, 1:] - t[:, :1])
    # The transfer stores the scalar reference for orthotropic fixed materials.
    flux = _flux(gradient, k if np.ptp(k) else kappa[:, None])
    total = np.zeros_like(points, dtype=float)
    weight = np.zeros(len(points))
    for ids in cells.T:
        np.add.at(total, ids, volumes[:, None] * flux)
        np.add.at(weight, ids, volumes)
    require((weight > 0).all(), "Unconnected node in heat flux field.")
    return total / weight[:, None]


def has_material(s, name):
    try:
        axes(s.snapshot["materials"][name])
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def available(s, name):
    if s.is_fluid(name):
        operating = s.snapshot.get("operating", {})
        if operating.get("mode") == "liquid":
            return "k_W_mK" in operating
        return operating.get("mode") in ("forced-air", "natural-convection", "radiation") or (
            not operating and s.snapshot.get("materials", {}).get(name, {}).get("name") == "Air")
    if not has_material(s, name):
        return False
    if s.work.name.startswith("verify-"):
        design = s.conditions.get("design")
        if not isinstance(design, list):
            return False
        if name in design:
            return s.raw(name, "betavSolid", optional=True, check=False) is not None
    return True


def native(s, name, mesh, temperature):
    """Inverse-distance-squared least squares on each cell's incident faces."""
    require(available(s, name), "Missing saved conductivity for heat flux.")
    if s.is_fluid(name):
        spec = s.snapshot.get("operating", {})
        k = property_at(spec, "k", temperature) if spec.get("mode") == "liquid" else conductivity(temperature)
        k = np.broadcast_to(k, temperature.shape)[:, None]
        source = "molecular conduction only, excluding advection and turbulent transport"
    elif s.work.name.startswith("verify-") and name in s.conditions["design"]:
        k = read_field(s.raw(name, "betavSolid"), len(temperature))[:, None]
        source = "checkpoint design conductivity field"
    else:
        k = axes(s.snapshot["materials"][name])
        source = "checkpoint conductivity in model axes"

    faces, owner, neighbor = mesh.addressing
    normal = np.zeros((len(temperature), 3, 3))
    rhs = np.zeros_like(mesh.xyz)

    def accumulate(ids, direction, difference, other=None):
        square = np.einsum("ij,ij->i", direction, direction)
        require((square > 0).all(), "Coincident temperature samples.")
        scaled = direction / square[:, None]
        lhs = scaled[:, :, None] * direction[:, None, :]
        load = scaled * difference[:, None]
        for row in (ids, other):
            if row is not None:
                np.add.at(normal, row, lhs)
                np.add.at(rhs, row, load)

    for start in range(0, len(neighbor), 65536):
        sl = slice(start, min(start + 65536, len(neighbor)))
        a, b = owner[sl], neighbor[sl]
        accumulate(a, mesh.xyz[b] - mesh.xyz[a], temperature[b] - temperature[a], b)

    boundary = s.raw(name, "T").read_text().split("boundaryField", 1)[-1]
    for patch, meta in s.groups(name).items():
        start, count = int(meta["startFace"]), int(meta["nFaces"])
        sl = slice(start, start + count)
        ids = owner[sl]
        centres, _, normals = face_geometry(mesh.points, faces[sl])
        block = re.search(rf"(?m)^\s*{re.escape(patch)}\s*\{{([^{{}}]*)\}}", boundary)
        require(block, f"Missing temperature boundary {patch}.")
        if re.search(r"\btype\s+(zeroGradient|symmetryPlane|symmetry)\s*;", block[1]):
            # On nonorthogonal cells the centre-to-face line is not the normal.
            accumulate(ids, normals, np.zeros(count))
        else:
            values = field_values(block[1], "value", count)
            accumulate(ids, centres - mesh.xyz[ids], values - temperature[ids])
    return _flux(_solve(normal, rhs), k), f"Conductive q = −k∇T · cell least squares with boundary T · {source}"
