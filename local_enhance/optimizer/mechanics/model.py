"""Mechanical properties, face identities and boundary checks for solid STEP runs."""

from collections import defaultdict
from hashlib import sha256
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..cad_mesh import tetrahedron_faces
from ..cht.shared_mesh import require
from ..engineering_ccx import demo_restraints

Positive = Annotated[float, Field(gt=0)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Row(Input):
    fraction: float = Field(ge=0, le=1)
    K: Positive
    E_GPa: Positive
    nu: float
    cte_ppm: float


class Orthotropic(Input):
    """Material axes default to global STEP axes. Rows provide E1 and nu12."""
    E2_GPa: Positive
    E3_GPa: Positive
    nu13: float
    nu23: float
    G12_GPa: Positive
    G13_GPa: Positive
    G23_GPa: Positive
    cte2_ppm: float | None = Field(None, exclude_if=lambda v: v is None)
    cte3_ppm: float | None = Field(None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def axes(self):
        require((self.cte2_ppm is None) == (self.cte3_ppm is None), "Supply both transverse CTEs.")
        return self


class DirectionalRow(Orthotropic):
    K: Positive


Vector = tuple[float, float, float]


class Orientation(Input):
    axis1: Vector
    axis2: Vector

    def matrix(self):
        a, b = np.array([self.axis1, self.axis2])
        norms = np.linalg.norm([a, b], axis=1)
        require(np.isfinite(norms).all() and min(norms) > 1e-12, "Directions must be nonzero.")
        x, y = a/norms[0], b/norms[1]
        require(abs(x @ y) < 1e-7, "Local axes must be perpendicular.")
        z = np.cross(x, y)
        return np.array([x, np.cross(z, x), z])

    @model_validator(mode="after")
    def validate_axes(self):
        self.matrix()
        return self


class Norton(Input):
    A: Positive
    n: float = Field(ge=1,le=20)


class Evidence(Input):
    grade: Literal["A", "B", "C", "D"]
    source: str = Field(min_length=1, max_length=1400)
    condition: str = Field(min_length=1, max_length=300)
    valid_K: tuple[Positive, Positive]

    @model_validator(mode="after")
    def check(self):
        require(self.condition.strip() and self.source.strip() and self.valid_K[0] <= self.valid_K[1],
                "Specify condition, source and ordered temperature bounds.")
        return self


class StrengthLimit(Input):
    valid_K: tuple[Positive, Positive] | None = Field(None, exclude_if=lambda v: v is None)
    source: str = Field(min_length=1, max_length=300)
    points: list[tuple[Positive, Positive]] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def ordered(self):
        require(self.source.strip() and all(a[0] < b[0] for a,b in zip(self.points, self.points[1:])),
                "Provide a source and increasing strength temperatures (K, MPa).")
        if self.valid_K is not None:
            require(len(self.points) == 1 and self.valid_K[0] <= self.points[0][0] <= self.valid_K[1],
                    "Only a constant limit can specify an interval containing its measurement.")
        return self

    @property
    def bounds(self):
        return self.valid_K or (self.points[0][0], self.points[-1][0])

    def covers(self, low, high):
        a, b = self.bounds
        return a - 1e-9 <= low <= high <= b + 1e-9


StrengthKind = Literal["yield", "tension", "compression",
                       "tension1", "tension2", "tension3", "compression1", "compression2",
                       "compression3", "shear12", "shear13", "shear23"]


class Material(Input):
    evidence: dict[str, Evidence] = Field(default_factory=dict, max_length=40, exclude_if=lambda v: not v)

    allowables: dict[StrengthKind, StrengthLimit] = Field(
        default_factory=dict, exclude_if=lambda v: not v)
    quality: Literal["estimate", "reference"] | None = Field(None, exclude_if=lambda v: v is None)
    revision: str | None = Field(None, pattern="^[a-f0-9]{64}$", exclude_if=lambda v: v is None)
    property_sources: dict[str, Annotated[str, Field(max_length=1400)]] = Field(
        default_factory=dict, max_length=32, exclude_if=lambda v: not v)

    name: str = Field(min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=300)
    strength_MPa: Positive | None = None
    rows: list[Row] = Field(min_length=1, max_length=500)
    orthotropic: Orthotropic | None = Field(default=None,exclude_if=lambda v:v is None)
    orthotropic_T: list[DirectionalRow] = Field(default_factory=list, max_length=500, exclude_if=lambda v: not v)
    orientation: Orientation | None = Field(None, exclude_if=lambda v: v is None)
    norton: Norton | None = Field(default=None,exclude_if=lambda v:v is None)
    composite_max: float | None = Field(None, gt=0, lt=1, exclude_if=lambda v: v is None)
    cte_conversion: str | None = Field(default=None, max_length=240, exclude_if=lambda v: v is None)
    converted_reference_K: Positive | None = Field(default=None,exclude_if=lambda v:v is None)
    hardening_T: list[tuple[Positive, float, Positive]] = Field(default_factory=list,max_length=1000,exclude_if=lambda v:not v)
    plastic: list[tuple[Positive, float]] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_table(self):
        require(self.name.strip() and self.source.strip(), "Name the material and its source.")
        require(
            len(self.rows)
            == len({r.K for r in self.rows}) * len({r.fraction for r in self.rows})
            == len({(r.K, r.fraction) for r in self.rows}),
            "Complete the fraction × temperature table.",
        )
        if not self.orthotropic:
            require(all(-1 < row.nu < .5 for row in self.rows), "Isotropic Poisson ratio must be between -1 and 0.5.")
        if self.evidence:
            keys = {"E_GPa", "nu", "cte_ppm", *self.allowables}
            if self.orthotropic:
                keys.update(self.orthotropic.model_dump())
            if self.hardening_T or self.plastic:
                keys.add("hardening")
            require(keys <= self.evidence.keys(),
                    "Supply evidence for E_GPa, nu, cte_ppm and each strength criterion.")
            require(self.evidence.keys() <= keys, "Remove evidence for properties no longer in the card.")
            for key, item in self.evidence.items():
                low, high = item.valid_K
                require(key.strip() and len(key) <= 64, "Invalid evidence key.")
                if key == "hardening" and self.hardening_T:
                    require(all(low <= t <= high for _,_,t in self.hardening_T), "Hardening outside evidence range.")
                elif key in self.allowables:
                    a, b = self.allowables[key].bounds
                    require(low <= a <= b <= high, "Strength outside evidence range.")
                else:
                    require(all(low <= row.K <= high for row in self.rows), "Table outside evidence range.")
        if self.composite_max is not None:
            fractions = {r.fraction for r in self.rows}
            require({0., self.composite_max, 1.} <= fractions
                    and not any(self.composite_max < v < 1 for v in fractions),
                    "Keep the composite grid separate from the pure insert.")
        if self.orthotropic or self.norton:
            require(not (self.orthotropic and self.norton) and not self.plastic and not self.hardening_T,
                    "Choose one advanced model without plastic hardening.")
        require(self.orthotropic or not any(k[-1].isdigit() for k in self.allowables),
                "Axis-specific criteria require an orthotropic material.")
        require(self.orthotropic or not (self.orientation or self.orthotropic_T),
                "Orientation and directional rows require an orthotropic model.")
        if self.orthotropic:
            by_temp = {v.K:v for v in self.orthotropic_T}
            if by_temp:
                require([v.K for v in self.orthotropic_T] == sorted({r.K for r in self.rows})
                        and len(self.rows) == len(by_temp), "Match each directional temperature to one elastic row.")
                require(self.orthotropic.model_dump() == self.orthotropic_T[0].model_dump(exclude={"K"}),
                        "The base direction properties must match the first temperature.")
                require(len({v.cte2_ppm is None for v in by_temp.values()}) == 1,
                        "Supply directional expansion at every temperature or none.")
            for r in self.rows:
                a = by_temp.get(r.K, self.orthotropic)
                e=r.E_GPa
                compliance=np.array([[1/e,-r.nu/e,-a.nu13/e],
                                     [-r.nu/e,1/a.E2_GPa,-a.nu23/a.E2_GPa],
                                     [-a.nu13/e,-a.nu23/a.E2_GPa,1/a.E3_GPa]])
                require(np.linalg.eigvalsh(compliance).min()>0,"Orthotropic compliance must be positive definite.")
        if self.hardening_T:
            require(not self.plastic, "Use a single hardening model.")
            groups={}
            times = [p[2] for p in self.hardening_T]
            require(times == sorted(times), "Group hardening by increasing temperature.")
            for stress,strain,t in self.hardening_T:
                groups.setdefault(t,[]).append((stress,strain))
            require(len(groups)>=2 and list(groups)==sorted(groups),"Use ordered hardening temperatures.")
            for group in groups.values():
                y,s=np.array(group).T
                require(s[0]==0 and (np.diff(s)>0).all() and (np.diff(y)>=0).all(),"Check hardening curve.")
        if self.plastic:
            y, strain = np.array(self.plastic).T
            require(
                strain[0] == 0 and (np.diff(strain) > 0).all() and (np.diff(y) >= 0).all(),
                "Plastic data require increasing plastic strain from zero and non-decreasing yield stress.",
            )
        return self

    def curves(self, fractions, temperatures):
        rows = sorted(self.rows, key=lambda r: (r.K, r.fraction))
        temp, x = sorted({r.K for r in rows}), sorted({r.fraction for r in rows})
        for key, item in self.evidence.items():
            if key not in self.allowables:
                require(item.valid_K[0] <= min(temperatures) and max(temperatures) <= item.valid_K[1],
                        f"{self.name}: {key} outside evidence range.")
        if self.hardening_T:
            require(min(temperatures)>=self.hardening_T[0][2] and max(temperatures)<=self.hardening_T[-1][2],
                    "Plastic data do not cover the loaded temperatures.")
        if len(temp) > 1:
            require(
                min(temperatures) >= temp[0] and max(temperatures) <= temp[-1],
                f"{self.name}: material temperatures do not cover the loads and reference.",
            )
        require(
            fractions.min() >= x[0] - 1e-12 and fractions.max() <= x[-1] + 1e-12,
            f"{self.name}: fraction outside the material table.",
        )
        if self.composite_max is not None:
            require(np.all((fractions <= self.composite_max + 1e-12) | (fractions == 1.)),
                    "Outside composite range. Pure inserts require exactly 100%.")
        values = np.array([[r.E_GPa * 1000, r.nu, r.cte_ppm * 1e-6] for r in rows]).reshape(
            len(temp), len(x), 3
        )
        table = np.stack([[np.interp(fractions, x, prop) for prop in slab.T] for slab in values])
        return temp, table.transpose(2, 0, 1)


class Support(Input):
    face: str
    type: Literal["fixed", "displacement", "normal", "symmetry", "pressure", "preload"]
    axis: int = Field(default=2, ge=0, le=2)
    value: float = 0
    opposite: str | None = None


class Interface(Input):
    slave: int
    master: int
    friction: float = Field(ge=0, le=2, default=0)
    stiffness: Positive
    stick: Positive = 10000


class LoadIdentity(Input):
    path: str = Field(min_length=1, max_length=1024)
    source: str = Field(min_length=1, max_length=50)
    iteration: int | None = None


class Settings(Input):
    linear_solver: Literal["default", "iterative_cholesky"] = Field(
        "default", exclude_if=lambda v: v == "default")
    parent: LoadIdentity | None = Field(None, exclude_if=lambda v: v is None)
    basis: Literal["demo", "engineering"] = "demo"
    reference_K: Positive = 293.15
    materials: dict[int, Material]
    supports: list[Support] = Field(default_factory=list, max_length=100)
    contact: Interface | None = None
    steps: list[Positive] = Field(default=[1.0], min_length=1, max_length=10)
    lid_face: str
    mesh: str

    @model_validator(mode="after")
    def check(self):
        if self.linear_solver != "default":
            require(self.steps == [1.] and self.contact is None and
                    not any(m.norton or m.plastic or m.hardening_T for m in self.materials.values()),
                    "Iterative Cholesky requires a single linear elastic step without contact.")
        if any(m.norton for m in self.materials.values()):
            require(self.steps==[1.] and self.contact is None and
                    all(not (m.orthotropic or m.plastic or m.hardening_T) for m in self.materials.values()),
                    "Norton requires one 1-second hold without contact, orthotropy or plasticity.")
        require(self.steps[-1] == 1 and (np.diff(self.steps) > 0).all(), "Load factors must increase to 1.")
        require(
            self.basis == "demo"
            or (
                self.supports
                and all(not m.source.strip().lower().startswith("demo") for m in self.materials.values())
            ),
            "Engineering runs need actual material sources and explicit mounting restraints.",
        )
        return self


def mesh_id(grid):
    h = sha256()
    for a, dtype in [(grid.points_mm, "<f8"), (grid.tetrahedra, "<i8"), (grid.entity, "<i8")]:
        h.update(np.ascontiguousarray(a, dtype=dtype))
    return h.hexdigest()


def faces(grid):
    """Keep material interfaces selectable for flatness measurements, not exterior loads."""
    exterior, owner, pairs = tetrahedron_faces(grid)
    ids = np.flatnonzero(grid.entity[pairs[:, 0]] != grid.entity[pairs[:, 1]])
    a, b = grid.tetrahedra[pairs[ids].T]
    shared = a[(a[:, :, None] == b[:, None, :]).any(axis=2)].reshape(-1, 3)
    tri = np.vstack([exterior, shared, shared])
    cell = np.r_[owner, pairs[ids, 0], pairs[ids, 1]]
    p = grid.points_mm[tri]
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    centre = p.mean(axis=1)
    n[((centre - grid.points_mm[grid.tetrahedra[cell]].mean(axis=1)) * n).sum(axis=1) < 0] *= -1
    n /= np.linalg.norm(n, axis=1)[:, None]
    axis = np.argmax(abs(n), axis=1)
    patches = defaultdict(list)
    for i, (tag, k) in enumerate(zip(grid.entity[cell], axis)):
        scope = "outer" if i < len(owner) else "bond"
        if abs(n[i, k]) > 1 - 1e-10:
            name = f"{tag}:{scope}:{'XYZ'[k]}{'+' if n[i, k] > 0 else '-'}:{centre[i, k]:.7f}"
        else:
            name = f"{tag}:{scope}:triangle:{i}"
        patches[name].append(i)
    return tri, dict(patches)


def preview(grid, meta, parts):
    tri, patches = faces(grid)
    names = {p["id"]: p["name"] for p in meta["solids"]}
    mats = {}
    for tag in map(int, np.unique(grid.entity)):
        role = parts[str(tag)]["role"]
        E, nu, a = {"chip": (130, 0.28, 2.6), "tim1": (4, 0.3, 20)}.get(role, (110, 0.34, 16.5))
        rows = [{"fraction": 0, "K": 293.15, "E_GPa": E, "nu": nu, "cte_ppm": a}]
        if role == "heatsink":
            rows.append({"fraction": 1, "K": 293.15, "E_GPa": 270, "nu": 0.2, "cte_ppm": 1.5})
        mats[tag] = {
            "name": names.get(tag, str(tag)),
            "source": "Demo · illustrative",
            "quality": "estimate",
            "rows": rows,
            "plastic": [],
        }
    return {
        "mesh": mesh_id(grid),
        "points": grid.points_mm.tolist(),
        "triangles": tri.tolist(),
        "patches": patches,
        "materials": mats,
        "design": [int(t) for t, p in parts.items() if p["role"] == "heatsink"],
    }


def restraints(points, triangles, patches, supports, demo):
    fixed, forces = {}, np.zeros_like(points, dtype=float)
    if not supports and demo:
        ext = [i for name, group in patches.items() if ":outer:" in name for i in group]
        for node, axes in demo_restraints(points, np.unique(triangles[ext])).items():
            fixed.update({(int(node), int(axis)): 0.0 for axis in axes})

    def surface(key):
        require(key in patches and ":outer:" in key, "Reselect an external face on this mesh.")
        return triangles[patches[key]]

    def apply(tri, total, vector=None):
        p = points[tri]
        area = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]) / 2
        force = (
            -total * area
            if vector is None
            else vector * np.linalg.norm(area, axis=1)[:, None] / np.linalg.norm(area, axis=1).sum()
        )
        np.add.at(forces, tri.ravel(), np.repeat(force / 3, 3, axis=0))

    for s in supports:
        tri = surface(s.face)
        if s.type == "pressure":
            apply(tri, s.value)
            continue
        if s.type == "preload":
            other = surface(s.opposite)

            def centre(t):
                p = points[t]
                return np.average(
                    p.mean(axis=1),
                    axis=0,
                    weights=np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1),
                )

            line = centre(other) - centre(tri)
            require(
                s.value > 0 and np.linalg.norm(line) > 1e-8,
                "Select two distinct bearing faces and a positive force.",
            )
            vector = s.value * line / np.linalg.norm(line)
            apply(tri, 0, vector)
            apply(other, 0, -vector)
            continue
        axes = [1, 2, 3] if s.type == "fixed" else [s.axis + 1]
        if s.type in ("normal", "symmetry"):
            code = s.face.split(":")[2][0]
            require(code in "XYZ", "Normal support requires an axis-aligned planar face.")
            axes = ["XYZ".index(code) + 1]
        value = s.value if s.type == "displacement" else 0.0
        for node in np.unique(tri):
            for axis in axes:
                require(
                    fixed.setdefault((int(node), axis), value) == value, "Conflicting displacement restraints."
                )
    require(fixed, "No displacement restraints.")
    rigid = []
    for node, axis in fixed:
        e = np.eye(3)[axis - 1]
        rigid.append(np.r_[e, np.cross(points[node], e)])
    require(np.linalg.matrix_rank(rigid) == 6, "Constrain all six rigid motions.")
    return fixed, forces
