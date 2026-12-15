"""Export a linear thermoelastic CalculiX model from a verified steady STEP solution."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from .cad_fem import CadBackend
from .cad_setup import ROLE_ZONE
from .config import ConfigError
from .geometry import ZONE_HS

Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Positive = Annotated[Number, Field(gt=0)]
Fraction = Annotated[Number, Field(ge=0, le=1)]
Poisson = Annotated[Number, Field(gt=-1, lt=0.5)]
SolidRole = Literal["chip", "tim1", "heatsink", "fixed"]
Degree = Annotated[int, Field(strict=True, ge=1, le=3)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _MaterialPoint(_Input):
    volume_fraction: Fraction
    youngs_modulus_GPa: Positive
    poisson_ratio: Poisson
    cte_ppm: Number | None = None


class _Material(_Input):
    youngs_modulus_GPa: Positive | None = None
    poisson_ratio: Poisson | None = None
    table: list[_MaterialPoint] | None = Field(default=None, min_length=2)
    cte_ppm: Number | None = None
    cte_source: Literal["thermal_model"] | None = None

    @model_validator(mode="after")
    def validate_properties(self):
        constants = (self.youngs_modulus_GPa, self.poisson_ratio)
        if self.table is None:
            if any(value is None for value in constants):
                raise ValueError("enter Young's modulus and Poisson ratio, or a fraction table")
        else:
            if any(value is not None for value in constants):
                raise ValueError("enter either constant elastic properties or a fraction table")
            fractions = [row.volume_fraction for row in self.table]
            if any(lo >= hi for lo, hi in zip(fractions, fractions[1:])):
                raise ValueError("table volume fractions must be strictly increasing")
        row_cte = [row.cte_ppm is not None for row in self.table or []]
        if any(row_cte) and not all(row_cte):
            raise ValueError("provide CTE at every table point")
        if sum((self.cte_ppm is not None, self.cte_source is not None, any(row_cte))) != 1:
            raise ValueError("provide exactly one CTE source: cte_ppm, CTE table column, or thermal_model")
        return self


class _Materials(_Input):
    by_role: dict[SolidRole, _Material] = Field(default_factory=dict)
    by_entity: dict[Annotated[int, Field(gt=0)], _Material] = Field(default_factory=dict)


class _CoordinateConstraint(_Input):
    point_mm: tuple[Number, Number, Number]
    tolerance_mm: Positive
    dofs: list[Degree] = Field(min_length=1, max_length=3)


class _CoordinateSupport(_Input):
    mode: Literal["coordinates"]
    constraints: list[_CoordinateConstraint] = Field(min_length=1)


class _DemoSupport(_Input):
    mode: Literal["demo_3_2_1"]


class _Mechanics(_Input):
    stress_free_temperature_K: Positive
    material_basis: Literal["user_supplied", "demonstration"] = "user_supplied"
    materials: _Materials
    support: Annotated[_CoordinateSupport | _DemoSupport, Field(discriminator="mode")]


def mechanics_template() -> dict:
    """Illustrative values for explicit selection in the export form."""
    return {
        "material_basis": "demonstration",
        "stress_free_temperature_K": 293.15,
        "materials": {
            "by_role": {
                "chip": {"youngs_modulus_GPa": 130, "poisson_ratio": 0.28, "cte_ppm": 2.6},
                "tim1": {"youngs_modulus_GPa": 4, "poisson_ratio": 0.3, "cte_ppm": 20},
                "fixed": {"youngs_modulus_GPa": 110, "poisson_ratio": 0.34, "cte_ppm": 16.5},
                "heatsink": {
                    "table": [
                        {"volume_fraction": 0, "youngs_modulus_GPa": 110, "poisson_ratio": 0.34},
                        {"volume_fraction": 1, "youngs_modulus_GPa": 270, "poisson_ratio": 0.2},
                    ],
                    "cte_source": "thermal_model",
                },
            },
            "by_entity": {},
        },
        "support": {"mode": "demo_3_2_1"},
    }


@dataclass(frozen=True)
class _Snapshot:
    points: np.ndarray
    cells: np.ndarray
    temperature: np.ndarray
    fraction: np.ndarray
    reoriented: int


def structural_snapshot(inner: CadBackend, design) -> _Snapshot:
    if inner.cfg.transient:
        raise ConfigError("CalculiX export requires a verified steady STEP temperature field.")
    points = np.asarray(inner.mesh.points_mm, dtype=float)
    cells = np.asarray(inner.cells).copy()
    vertices = points[cells]
    det = np.linalg.det(vertices[:, 1:] - vertices[:, :1])
    if np.any(~np.isfinite(det) | (det == 0)):
        raise ConfigError("The STEP mesh contains invalid or degenerate tetrahedra.")
    reversed_cells = det < 0
    cells[reversed_cells, 1:3] = cells[reversed_cells, 1:3][:, ::-1]
    if len(np.unique(cells)) != len(points):
        raise ConfigError("The STEP mesh contains nodes without attached tetrahedra.")
    a, b = inner.contacts.T
    adjacency = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(cells), len(cells)))
    if connected_components(adjacency.tocsr(), directed=False, return_labels=False) != 1:
        raise ConfigError("CalculiX export requires a solid assembly connected through tetrahedron faces.")

    temperature = np.asarray(inner.temperature)
    if (temperature.shape != (len(points),) or np.any(~np.isfinite(temperature) | (temperature <= 0))
            or not np.allclose(temperature[inner.cells].mean(axis=1), design.fields["T"],
                               rtol=0, atol=1e-8)):
        raise ConfigError("The nodal temperature does not match the verified STEP solution.")
    fraction = np.asarray(design.cell_v)
    if (fraction.shape != (len(cells),) or np.any(~np.isfinite(fraction) | (fraction < 0) | (fraction > 1))
            or not np.array_equal(fraction, design.fields["vd_phys"])):
        raise ConfigError("The material fractions do not match the verified STEP solution.")
    return _Snapshot(points, cells, temperature, fraction, int(np.count_nonzero(reversed_cells)))


def _properties(inner: CadBackend, design, fraction: np.ndarray, materials: _Materials) -> np.ndarray:
    entity = inner.mesh.entity
    zones = np.where(inner.heatsink, ZONE_HS, inner.zone)
    roles = {zone: role for role, zone in ROLE_ZONE.items()}
    tags = set(map(int, np.unique(entity)))
    unknown = materials.by_entity.keys() - tags
    if unknown:
        raise ConfigError(f"CalculiX material references missing STEP solids: {', '.join(map(str, sorted(unknown)))}.")
    properties = np.empty((len(fraction), 3))
    missing = []
    for tag in sorted(tags):
        indices = np.flatnonzero(entity == tag)
        role = roles[int(zones[indices[0]])]
        rule = materials.by_entity.get(tag, materials.by_role.get(role))
        if rule is None:
            missing.append(f"{tag} ({role})")
            continue
        v = fraction[indices]
        if rule.table is None:
            modulus, poisson = rule.youngs_modulus_GPa, rule.poisson_ratio
        else:
            domain = [p.volume_fraction for p in rule.table]
            if v.min() < domain[0] or v.max() > domain[-1]:
                raise ConfigError(f"STEP solid {tag} needs material table coverage of fractions "
                                  f"{v.min():.8g} to {v.max():.8g}.")
            modulus = np.interp(v, domain, [p.youngs_modulus_GPa for p in rule.table])
            poisson = np.interp(v, domain, [p.poisson_ratio for p in rule.table])
        if rule.cte_source == "thermal_model":
            if role != "heatsink":
                raise ConfigError(f"STEP solid {tag} ({role}) needs explicit thermal expansion values.")
            cte = np.asarray(design.fields["cte_ppm"])[indices]
        elif rule.cte_ppm is not None:
            cte = rule.cte_ppm
        else:
            cte = np.interp(v, domain, [p.cte_ppm for p in rule.table])
        properties[indices, 0] = np.asarray(modulus) * 1e3  # GPa -> N/mm²
        properties[indices, 1] = poisson
        properties[indices, 2] = np.asarray(cte) * 1e-6  # ppm/K -> 1/K
    if missing:
        raise ConfigError(f"Enter CalculiX mechanical properties for STEP solids {', '.join(missing)}.")
    if not np.isfinite(properties).all():
        raise ConfigError("CalculiX mechanical properties exceed the finite numeric range.")
    return properties


def demo_restraints(points: np.ndarray, exterior: np.ndarray) -> dict[int, set[int]]:
    surface = points[exterior]
    a = np.lexsort(surface.T[::-1])[0]
    relative = surface - surface[a]
    b = np.argmax(np.einsum("ij,ij->i", relative, relative))
    free_axis = int(np.argmax(np.abs(relative[b]))) + 1
    area = np.abs(np.cross(relative[b], relative))
    c, normal_axis = np.unravel_index(np.argmax(area), area.shape)
    return {int(exterior[a]): {1, 2, 3}, int(exterior[b]): {1, 2, 3} - {free_axis},
            int(exterior[c]): {int(normal_axis) + 1}}


def _coordinate_restraints(points: np.ndarray, exterior: np.ndarray,
                           support: _CoordinateSupport) -> dict[int, set[int]]:
    tree = cKDTree(points[exterior])
    requests = support.constraints
    distances, hits = tree.query([row.point_mm for row in requests], k=2)
    restraints: dict[int, set[int]] = defaultdict(set)
    for row, (distance, next_distance), (hit, _) in zip(requests, distances, hits):
        if distance > row.tolerance_mm:
            raise ConfigError(f"No exterior STEP node within {row.tolerance_mm:g} mm of {row.point_mm}.")
        if np.isclose(distance, next_distance, rtol=1e-12, atol=1e-12):
            raise ConfigError(f"STEP support point {row.point_mm} is equidistant from exterior nodes.")
        restraints[int(exterior[hit])].update(row.dofs)
    return restraints


def _restraints(inner: CadBackend, points: np.ndarray, support: _DemoSupport | _CoordinateSupport) -> dict:
    exterior = np.unique(inner.faces)
    if isinstance(support, _CoordinateSupport):
        restraints = _coordinate_restraints(points, exterior, support)
    else:
        restraints = demo_restraints(points, exterior)
    ids = np.array(sorted(restraints))
    positions = (points[ids] - points[ids].mean(axis=0)) / np.ptp(points, axis=0).max()
    axes = np.eye(3)
    rigid = []
    for node, offset in zip(ids, positions):
        for dof in sorted(restraints[node]):
            axis = axes[dof - 1]
            rigid.append(np.r_[axis, np.cross(offset, axis)])
    if np.linalg.matrix_rank(rigid, tol=1e-10) != 6:
        raise ConfigError("CalculiX supports must constrain all six rigid-body motions.")
    return restraints


def _number(value) -> str:
    # Numeric data must fit CalculiX's 20-character floating point fields.
    return f"{value:.12e}"


def _write_deck(stream, snapshot: _Snapshot, constants: np.ndarray, material_ids: np.ndarray,
                restraints: dict, mechanics: _Mechanics, demo: bool) -> None:
    def line(value: str):
        stream.write(value + "\n")

    reference = _number(mechanics.stress_free_temperature_K)
    line("*HEADING")
    line("Thego STEP thermal stress | " + ("DEMONSTRATION" if demo else "USER-SUPPLIED INPUTS"))
    line("** N, mm, MPa, K. Steady nodal temperatures. See the package manifest for provenance.")
    line("** Small-strain isotropic elasticity. Shared nodes represent perfectly bonded solids.")
    line("** Fixed translational point restraints. Check stresses near the constrained nodes.")
    line("*NODE,NSET=ALL_NODES")
    for node, xyz in enumerate(snapshot.points, 1):
        line(f"{node}," + ",".join(map(_number, xyz)))
    line("*ELEMENT,TYPE=C3D4")
    for element, connectivity in enumerate(snapshot.cells + 1, 1):
        line(f"{element}," + ",".join(map(str, connectivity)))

    order = np.argsort(material_ids, kind="stable") + 1
    stops = np.r_[0, np.cumsum(np.bincount(material_ids))]
    for group, ((modulus, poisson, expansion), start, stop) in enumerate(
            zip(constants, stops[:-1], stops[1:]), 1):
        name = f"M{group}"
        element_set = f"ES{group}"
        line(f"*ELSET,ELSET={element_set}")
        for offset in range(start, stop, 12):
            line(",".join(map(str, order[offset:min(stop, offset + 12)])))
        line(f"*MATERIAL,NAME={name}")
        line("*ELASTIC")
        line(f"{_number(modulus)},{_number(poisson)}")
        line(f"*EXPANSION,ZERO={reference}")
        line(_number(expansion))
        line(f"*SOLID SECTION,ELSET={element_set},MATERIAL={name}")

    line("*INITIAL CONDITIONS,TYPE=TEMPERATURE")
    line(f"ALL_NODES,{reference}")
    line("*BOUNDARY")
    for node, dofs in sorted(restraints.items()):
        for dof in sorted(dofs):
            line(f"{node + 1},{dof},{dof},0.")
    line("*STEP")
    line("*STATIC")
    line("*TEMPERATURE")
    for node, value in enumerate(snapshot.temperature, 1):
        line(f"{node},{_number(value)}")
    line("*NODE FILE")
    line("U,NT")
    line("*EL FILE")
    line("S,E")
    line("*END STEP")


def write_calculix(target: Path, design, mechanics) -> dict:
    """Write a self-contained .inp and report the material, load and support assumptions."""
    try:
        model = _Mechanics.model_validate(mechanics)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(map(str, first["loc"])) or "mechanics"
        raise ConfigError(f"CalculiX {location}: {first['msg']}") from exc

    inner = getattr(design.backend, "inner", design.backend)
    if not isinstance(inner, CadBackend):
        raise ConfigError("CalculiX export requires a STEP solid mesh.")
    if target.suffix.lower() != ".inp":
        raise ConfigError("The CalculiX filename must end in .inp.")
    snapshot = structural_snapshot(inner, design)
    properties = _properties(inner, design, snapshot.fraction, model.materials)
    constants, material_ids = np.unique(properties, axis=0, return_inverse=True)
    restraints = _restraints(inner, snapshot.points, model.support)
    demo = model.material_basis == "demonstration" or model.support.mode == "demo_3_2_1"
    staged = None
    try:
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=target.parent, delete=False) as stream:
            staged = Path(stream.name)
            _write_deck(stream, snapshot, constants, material_ids, restraints, model, demo)
        staged.replace(target)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)

    return {
        "file": target.name,
        "job_name": target.stem,
        "analysis": "steady_one_way_linear_thermoelasticity",
        "is_demonstration": demo,
        "basis": model.model_dump(mode="json"),
        "units": {"length": "mm", "force": "N", "stress": "MPa", "temperature": "K", "cte": "1/K"},
        "nodes": len(snapshot.points),
        "elements": len(snapshot.cells),
        "element_type": "C3D4",
        "reoriented_tetrahedra": snapshot.reoriented,
        "material_groups": len(constants),
        "nodal_temperature_K": [float(np.min(snapshot.temperature)), float(np.max(snapshot.temperature))],
        "resolved_supports": [
            {"node": node + 1, "point_mm": snapshot.points[node].tolist(), "dofs": sorted(dofs)}
            for node, dofs in sorted(restraints.items())
        ],
        "assumptions": [
            "Small-strain isotropic elasticity with one-way temperature transfer.",
            "Shared mesh nodes model perfect bonds between solid bodies.",
            "Point restraints can create local stress concentrations. Assess support and mesh sensitivity.",
        ],
    }
