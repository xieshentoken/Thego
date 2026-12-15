"""OpenFOAM backend: drives the custom ``gradThermalOptFoam`` solver.

Per evaluation (one optimisation iteration):

1. write the raw design field ``0/vd`` and ``system/optimizationDict``
   (projection steepness/levels, filter on/off, adjoint on/off);
2. run ``gradThermalOptFoam`` which performs Steps A-C (Helmholtz filter,
   projection, kappa(v_d), primal conduction + radiation, adjoint, exact
   sensitivities chained back through projection and filter);
3. read ``1/{T,kappa,vdFilt,vdPhys,lambda,dTKSdvd,dVdvd}`` and
   ``optResults.dat`` (T_KS, T_max, V_dia).

The case (blockMeshDict, schemes, solution controls) is generated from the
same :class:`~optimizer.geometry.Layout` as the Python reference backend.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from contextlib import contextmanager
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .backend import Backend, Evaluation
from .cht.foam_data import patch_values
from .config import Config
from .exterior import exterior_bc
from .energy import ledger, surface_rates, transient_rates
from .geometry import PATCH_CHIP_BOTTOM, PATCH_EXTERIOR, PATCH_NAMES, ZONE_CHIP, ZONE_HS, ZONE_TIM, ZONE_NAMES, Layout, build_layout, power_density
from .openfoam_io import (DIM_TEMPERATURE, DIMLESS, foam_file, read_internal_field, read_key_values,
                          read_table, write_vol_scalar_field)
from .projection import MultiLevelProjection, design_processing
from .vtk_export import write_vtk_hex

PATCHES = [PATCH_NAMES[PATCH_EXTERIOR], PATCH_NAMES[PATCH_CHIP_BOTTOM]]


class OpenFOAMError(RuntimeError):
    pass


# ============================================================ case generation
def block_mesh_dict(layout: Layout) -> str:
    bx, by, bz = layout.breaks
    nsx, nsy, nsz = layout.nseg
    zone = layout.seg_zone
    used: dict[tuple[int, int, int], int] = {}
    verts: list[tuple[float, float, float]] = []

    def vid(a: int, b: int, c: int) -> int:
        key = (a, b, c)
        if key not in used:
            used[key] = len(verts)
            verts.append((bx[a], by[b], bz[c]))
        return used[key]

    blocks, bottom = [], []
    for i in range(len(nsx)):
        for j in range(len(nsy)):
            for k in range(len(nsz)):
                zid = int(zone[i, j, k])
                if zid == 0:
                    continue
                v = [vid(i, j, k), vid(i + 1, j, k), vid(i + 1, j + 1, k), vid(i, j + 1, k),
                     vid(i, j, k + 1), vid(i + 1, j, k + 1), vid(i + 1, j + 1, k + 1), vid(i, j + 1, k + 1)]
                blocks.append(f"    hex ({' '.join(map(str, v))}) {ZONE_NAMES[zid]} "
                              f"({nsx[i]} {nsy[j]} {nsz[k]}) simpleGrading (1 1 1)")
                if k == 0:
                    bottom.append(f"            ({v[0]} {v[3]} {v[2]} {v[1]})")
    vlines = "\n".join(f"    ({x:.12g} {y:.12g} {z:.12g})" for x, y, z in verts)
    body = f"""convertToMeters 1;

vertices
(
{vlines}
);

blocks
(
{chr(10).join(blocks)}
);

edges
(
);

boundary
(
    {PATCH_NAMES[PATCH_CHIP_BOTTOM]}
    {{
        type wall;
        faces
        (
{chr(10).join(bottom)}
        );
    }}
);

defaultPatch
{{
    name {PATCH_NAMES[PATCH_EXTERIOR]};
    type wall;
}}

mergePatchPairs
(
);
"""
    return foam_file("dictionary", "blockMeshDict", body)


CONTROL_DICT = foam_file("dictionary", "controlDict", """application     gradThermalOptFoam;
startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         1;
deltaT          1;
writeControl    timeStep;
writeInterval   1;
purgeWrite      0;
writeFormat     ascii;
writePrecision  17;
writeCompression off;
timeFormat      general;
timePrecision   6;
runTimeModifiable false;
""")

FV_SCHEMES = foam_file("dictionary", "fvSchemes", """ddtSchemes      { default steadyState; }
gradSchemes     { default Gauss linear; }
divSchemes      { default none; }
laplacianSchemes { default Gauss linear corrected; }
interpolationSchemes { default linear; }
snGradSchemes   { default corrected; }
""")

FV_SOLUTION = foam_file("dictionary", "fvSolution", """solvers
{
    "(T|lambda)"
    {
        // D5: GAMG copes with thin TIM1 layers (aspect ratio ~20, conductivity jump ~200x)
        solver          GAMG;
        smoother        GaussSeidel;
        tolerance       1e-13;
        relTol          0;
        maxIter         2000;
        nCellsInCoarsestLevel 10;
    }
    "(vdFilt|sensFilt)"
    {
        solver          PCG;
        preconditioner  DIC;
        tolerance       1e-14;
        relTol          0;
        maxIter         10000;
    }
}
""")


TABLE_POINTS = 401


def _table(name: str, v: np.ndarray, f: np.ndarray, df: np.ndarray,
           pure_value: float | None = None, binary_only: bool = False) -> str:
    fmt = lambda a: " ".join(f"{x:.17g}" for x in a)  # noqa: E731
    endpoint = f"\n    pureDiamond {pure_value:.17g};" if pure_value is not None else ""
    if binary_only:
        endpoint += "\n    binaryOnly true;"
    return f"""{name}
{{
    v   ({fmt(v)});
    f   ({fmt(f)});
    df  ({fmt(df)});{endpoint}
}}"""


def material_tables(cfg: Config) -> str:
    """Composite kappa(v) and rho_cp(v) as C1 cubic-Hermite tables (values + exact derivatives).

    Every composite model (HJ, DEM, sample, LFA, porosity) reaches the C++ solver this way;
    the solver's sensitivities are exact for the interpolant it evaluates.
    """
    mat = cfg.material
    cap = cfg.composite_v_max
    constant = cap == 0.
    binary_only = constant and cfg.allow_pure_diamond
    knots = np.array([0., 1.]) if constant else np.linspace(0., cap, TABLE_POINTS)
    tables = []
    for name, prop, deriv in (("kappaTable", mat.kappa, mat.dkappa),
                              ("capacityTable", mat.rho_cp, mat.drho_cp)):
        values = np.full(2, prop(0.)) if constant else prop(knots)
        slopes = np.zeros(2) if constant else deriv(knots)
        tables.append(_table(name, knots, values, slopes,
                             float(prop(1.)) if cfg.allow_pure_diamond else None, binary_only))
    return "\n".join(tables)


def analysis_block(cfg: Config) -> str:
    """Transient settings: step end times, mean power scale per step, KS time weights, start."""
    if not cfg.transient:
        return "transient       false;"
    t = cfg.time_points()
    s = cfg.step_power_scale(t)
    a = cfg.analysis
    fmt = lambda arr: " ".join(f"{x:.15g}" for x in arr)  # noqa: E731
    return f"""transient       true;
times           ({fmt(t)});
powerScale      ({fmt(s)});
steadyStart     {'true' if a.get('initial_condition', 'uniform') == 'steady' else 'false'};
TInit           {cfg.T_init:.12g};
baselineScale   {float(a.get('baseline_power_scale', 0.0)):.12g};
ksTimeScale     {cfg.ks_time_scale(t):.12g};
ksWindowStart   {float(a.get('ks_window_start', 0.0)):.12g};
rhoCpChip       {cfg.chip_material.rho_cp():.12g};
rhoCpTim        {cfg.tim_material.rho_cp():.12g};"""


def optimization_dict(cfg: Config, proj: MultiLevelProjection | None, *, apply_filter: bool,
                      compute_adjoint: bool, ks_beta: float | None = None) -> str:
    m = cfg.material
    active = proj is not None and proj.active
    apply_filter = apply_filter and cfg.composite_v_max > 0.
    levels = proj.levels if proj is not None else tuple(cfg.levels)
    limit = (f"\ncompositeMax    {cfg.composite_v_max:.17g};" if "composite_v_max" in cfg.opt else "")
    body = f"""// Material model ({m.model}, SI units): tabulated kappa(v), rho_cp(v) below
kCu             {m.k_cu:.12g};
kChip           {cfg.k_chip:.12g};
kTim            {cfg.k_tim_eff:.12g};
vMax            {cfg.v_max:.17g};{limit}
{material_tables(cfg)}

// Analysis
{analysis_block(cfg)}

// Helmholtz PDE filter  -r^2 lap(vf) + vf = vd  (r in m)
applyFilter     {'true' if apply_filter else 'false'};
filterRadius    {cfg.filter_radius:.12g};

// Multi-level smoothed Heaviside projection
projection
{{
    active      {'true' if active else 'false'};
    beta        {float(proj.beta) if active else 0.0:.12g};
    eta         {proj.eta if proj is not None else 0.5:.12g};
    levels      ({' '.join(f'{v:.17g}' for v in levels)});
}}

// KS aggregation of the chip temperature
ksBeta          {cfg.ks_beta if ks_beta is None else ks_beta:.12g};
ksForm          {cfg.ks_form};

// Exterior radiation ambient
TAmb            {cfg.T_amb:.12g};

computeAdjoint  {'true' if compute_adjoint else 'false'};
nonlinearTol    {float(cfg['solver']['nonlinear_tol']):.12g};
maxNonlinearIter {int(cfg['solver']['max_nonlinear_iter'])};
"""
    return foam_file("dictionary", "optimizationDict", body)


def write_case_dicts(cfg: Config, case: Path) -> None:
    """Write all mesh-independent case dictionaries (no OpenFOAM call needed)."""
    (case / "system").mkdir(parents=True, exist_ok=True)
    (case / "constant").mkdir(parents=True, exist_ok=True)
    (case / "system" / "blockMeshDict").write_text(block_mesh_dict(build_layout(cfg)))
    (case / "system" / "controlDict").write_text(CONTROL_DICT)
    (case / "system" / "fvSchemes").write_text(FV_SCHEMES)
    (case / "system" / "fvSolution").write_text(FV_SOLUTION)
    (case / "system" / "optimizationDict").write_text(
        optimization_dict(cfg, None, apply_filter=True, compute_adjoint=True))


# ================================================================== backend
class OpenFOAMBackend(Backend):
    comparison_source = "OpenFOAM solid conduction · prescribed boundary"

    @contextmanager
    def uniform_workspace(self):
        """Each solve rewrites time 0/1, the optimisation dictionary and native output files."""
        with TemporaryDirectory(prefix="thego-uniform-") as directory:
            reference = copy(self)
            reference.case = Path(directory)
            for item in ("0", "constant", "system"):
                shutil.copytree(self.case / item, reference.case / item)
            if (self.case / "1/T").is_file():
                shutil.copyfile(self.case / "1/T", reference.case / "0/T")
            yield reference

    def __init__(self, cfg: Config, case_dir: Path):
        self.cfg = cfg
        self.case = Path(case_dir).resolve()
        of = cfg["openfoam"]
        self.exe_solver = of["solver"]
        self.exe_blockmesh = of["blockMesh"]
        self.exe_foamtovtk = of["foamToVTK"]
        for exe in (self.exe_solver, self.exe_blockmesh):
            if shutil.which(exe) is None:
                raise OpenFOAMError(
                    f"'{exe}' not found on PATH. Source your OpenFOAM environment and compile the "
                    "solver (cd solver/gradThermalOptFoam && wmake), or use --backend python.")
        mat = cfg.material
        changing_fixed_cp = not all(m.heat.constant for m in (cfg.chip_material, cfg.tim_material))
        if mat.kappa_T_dependent or mat.cp_T_dependent or changing_fixed_cp:
            raise OpenFOAMError("Temperature-dependent properties (kd_T_exponent, kCu_T_coeff, polynomial c_p) "
                                "currently require the Python backend.")
        self.ks_beta = cfg.ks_beta
        self.layout = build_layout(cfg)
        self._prepare()

    # ------------------------------------------------------------ helpers
    def _run(self, *args: str, log: str) -> None:
        cmd = list(args) + ["-case", str(self.case)]
        with open(self.case / f"log.{log}", "w") as fh:
            res = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
        if res.returncode != 0:
            tail = (self.case / f"log.{log}").read_text().splitlines()[-30:]
            raise OpenFOAMError(f"{' '.join(cmd)} failed (exit {res.returncode}):\n" + "\n".join(tail))

    def _prepare(self) -> None:
        cfg, case = self.cfg, self.case
        if case.exists():
            shutil.rmtree(case)
        write_case_dicts(cfg, case)
        self._run(self.exe_blockmesh, log="blockMesh")
        self._run(self.exe_solver, "-writeMeshInfo", log="meshInfo")

        cells = read_table(case / "meshInfo" / "cells.dat")  # cx cy cz V zoneId
        self.centre = cells[:, :3]
        self.V = cells[:, 3]
        self.zone = cells[:, 4].astype(int)
        self.n_cells = len(self.V)
        self.hs = np.nonzero(self.zone == ZONE_HS)[0]
        self.chip = np.nonzero(self.zone == ZONE_CHIP)[0]
        self.V_design = self.V[self.hs]

        # boundary data in OpenFOAM face order
        pdata = {p: read_table(case / "meshInfo" / f"patch_{p}.dat") for p in PATCHES}
        centre = np.vstack([pdata[p][:, :3] for p in PATCHES])
        normal = np.vstack([pdata[p][:, 3:6] for p in PATCHES])
        code = np.concatenate([np.full(len(pdata[p]), c) for c, p in zip((PATCH_EXTERIOR, PATCH_CHIP_BOTTOM), PATCHES)])
        h, Tref, eps = exterior_bc(cfg, self.layout, centre, normal, code)
        self.patch_counts = {p: len(pdata[p]) for p in PATCHES}
        self.surface = (np.concatenate([pdata[p][:, 6] for p in PATCHES]), code, h, Tref, eps)
        splits = np.cumsum([len(pdata[p]) for p in PATCHES])[:-1]
        hP, TP, eP = (dict(zip(PATCHES, np.split(a, splits))) for a in (h, Tref, eps))

        q = power_density(cfg, self.centre, self.V, self.zone)
        self.q = q
        nodes = [self.layout.nodes(a) for a in range(3)]
        self.nodes = tuple(nodes)
        self.ijk = np.stack([np.clip(np.searchsorted(nodes[a], self.centre[:, a]) - 1, 0, len(nodes[a]) - 2)
                             for a in range(3)], axis=1)
        zero = "zeroGradient"
        Ta = cfg.T_amb
        z0 = case / "0"
        write_vol_scalar_field(z0 / "qVol", "qVol", "[1 -1 -3 0 0 0 0]", q, {p: {"type": zero} for p in PATCHES})
        for name, data, dims in (("hExt", hP, "[1 0 -3 -1 0 0 0]"), ("TrefExt", TP, DIM_TEMPERATURE),
                                 ("epsExt", eP, DIMLESS)):
            write_vol_scalar_field(z0 / name, name, dims, 0.0,
                                   {p: {"type": "calculated", "value": data[p]} for p in PATCHES})
        mixed = lambda ref: {"type": "mixed", "refValue": float(ref), "refGradient": 0.0,
                             "valueFraction": 0.0, "value": float(ref)}  # noqa: E731
        write_vol_scalar_field(z0 / "T", "T", DIM_TEMPERATURE, Ta + 10.0, {p: mixed(Ta + 10.0) for p in PATCHES})
        write_vol_scalar_field(z0 / "lambda", "lambda", "[-1 -2 3 1 0 0 0]", 0.0, {p: mixed(0.0) for p in PATCHES})
        self._write_vd(np.zeros(self.n_design))

    def _write_vd(self, x: np.ndarray) -> None:
        vd = np.zeros(self.n_cells)
        vd[self.hs] = x
        write_vol_scalar_field(self.case / "0" / "vd", "vd", DIMLESS, vd, {p: {"type": "zeroGradient"} for p in PATCHES})

    def energy_ledger(self, ev):
        sources = {"Chip": float(self.q @ self.V)}
        if ev.transient is not None:
            return transient_rates("foam", sources, "total", ev.transient)
        area, patch, h, tref, eps = self.surface
        tf = ev.boundary_temperature
        if tf is None:
            return ledger("foam", sources["Chip"], None, {}, sources=sources, status="partial")
        ext = self.cfg["exterior"]
        kind = "forced-air" if ext["model"] == "correlation" and ext["U_air"] > 0 else "convection"
        conv = area * h * (tf - tref)
        rad = area * eps * 5.670374419e-8 * (tf**4 - self.cfg.T_amb**4) if eps.any() else None
        return surface_rates("foam", sources, kind, conv, rad, patch, PATCH_NAMES)

    # ----------------------------------------------------------- evaluate
    def evaluate(self, x, proj: MultiLevelProjection | None = None, *, need_grad=True, apply_filter=True):
        x = np.asarray(x, dtype=float)
        if x.shape != (self.n_design,):
            raise ValueError(f"design vector must have shape ({self.n_design},), got {x.shape}")
        apply_filter, proj = design_processing(self.cfg, x, apply_filter, proj)
        out = self.case / "1"
        if (out / "T").exists():  # warm start from the previous solution
            shutil.copy(out / "T", self.case / "0" / "T")
        if out.exists():
            shutil.rmtree(out)
        self._write_vd(x)
        (self.case / "system" / "optimizationDict").write_text(
            optimization_dict(self.cfg, proj, apply_filter=apply_filter, compute_adjoint=need_grad,
                              ks_beta=self.ks_beta))
        self._run(self.exe_solver, log="gradThermalOptFoam")

        res = read_key_values(self.case / "optResults.dat")
        if self.cfg.v_max == 1. and res.get("pureDiamondEndpoint") != 1:
            raise OpenFOAMError("This 100 vol% case requires the pure-diamond endpoint. "
                                "Rebuild gradThermalOptFoam with wmake and retry.")
        if ("composite_v_max" in self.cfg.opt and self.cfg.allow_pure_diamond
                and res.get("separateCompositeLimit") != 1):
            raise OpenFOAMError("Rebuild gradThermalOptFoam with wmake to use independent composite and insert limits.")
        rd = lambda name: read_internal_field(out / name, self.n_cells)  # noqa: E731
        vd_raw = np.zeros(self.n_cells)
        vd_raw[self.hs] = x
        fields = {"T": rd("T"), "kappa": rd("kappa"), "vd_raw": vd_raw,
                  "vd_filt": rd("vdFilt"), "vd_phys": rd("vdPhys"), "zone": self.zone.astype(float)}
        fields["q"] = self.q
        ev = Evaluation(T_ks=res["T_KS"], T_max=res["T_max"], V_dia=res["V_dia"],
                        vd_phys=fields["vd_phys"][self.hs], fields=fields)
        fields.update(self._property_fields(ev.vd_phys, fields["T"]))
        if not apply_filter and not self.cfg.transient:
            # Capture this evaluation's patch field before another candidate overwrites 1/T.
            try:
                text = (out / "T").read_text()
                ev.boundary_temperature = np.concatenate(
                    [patch_values(text, p, count) for p, count in self.patch_counts.items()])
            except ValueError as exc:
                logging.getLogger("optimizer").warning("Cannot separate wall heat at %s: %s", out / "T", exc)
        if self.cfg.transient:
            if (out / "T_end").exists():
                fields["T_end"] = rd("T_end")
            tr = read_table(self.case / "transientTrace.dat")  # t s T_max T_KS Q_out
            t = np.concatenate([[0.0], tr[:, 0]])
            dt = np.diff(t)
            ev.transient = {"t": tr[:, 0], "power_scale": self.cfg.power_scale(tr[:, 0]), "step_power_scale": tr[:, 1],
                            "T_max_trace": tr[:, 2], "T_ks_trace": tr[:, 3], "t_peak": float(res["t_peak"]),
                            "energy_in": float(np.sum(dt * tr[:, 1]) * float(self.q @ self.V)),
                            "energy_out": float(np.sum(dt * tr[:, 4])), "Q_out_trace": tr[:, 4],
                            "energy_stored": float(res.get("energy_stored", np.nan))}
        if need_grad:
            fields["lambda"] = rd("lambda")
            ev.dTks_dx = rd("dTKSdvd")[self.hs]
            ev.dV_dx = rd("dVdvd")[self.hs]
            sens = np.zeros(self.n_cells)
            sens[self.hs] = ev.dTks_dx
            fields["dTKS_dvd"] = sens
        return ev

    def _property_fields(self, vp: np.ndarray, T: np.ndarray) -> dict:
        cfg, mat = self.cfg, self.cfg.material
        rho = np.zeros(self.n_cells)
        rho_cp = np.zeros(self.n_cells)
        cte = np.zeros(self.n_cells)
        for zone, m in ((ZONE_CHIP, cfg.chip_material), (ZONE_TIM, cfg.tim_material)):
            idx = self.zone == zone
            rho[idx], rho_cp[idx], cte[idx] = m.rho_value, m.rho_cp(), m.cte
        rho[self.hs], rho_cp[self.hs], cte[self.hs] = mat.rho(vp), mat.rho_cp(vp), mat.cte(vp)
        cp = np.divide(rho_cp, rho, out=np.zeros_like(rho_cp), where=rho > 0)
        return {"rho": rho, "cp": cp, "rho_cp": rho_cp, "cte_ppm": cte * 1e6}

    def design_adjacency(self):
        """Face-adjacent design cells on the block lattice (same mesh as the Python backend)."""
        nodes, ijk = self.nodes, self.ijk[self.hs]
        shape = tuple(len(n) - 1 for n in nodes)
        flat = np.ravel_multi_index(tuple(ijk.T), shape)
        lookup = {int(f): i for i, f in enumerate(flat)}
        widths = [np.diff(n) for n in nodes]
        a_list, b_list, area = [], [], []
        for ax in range(3):
            o1, o2 = [k for k in range(3) if k != ax]
            nb = ijk.copy()
            nb[:, ax] += 1
            ok = nb[:, ax] < shape[ax]
            for i in np.flatnonzero(ok):
                j = lookup.get(int(np.ravel_multi_index(tuple(nb[i]), shape)))
                if j is not None:
                    a_list.append(i)
                    b_list.append(j)
                    area.append(widths[o1][ijk[i, o1]] * widths[o2][ijk[i, o2]])
        return np.array(a_list, dtype=np.int64), np.array(b_list, dtype=np.int64), np.array(area)

    def export_vtk(self, path: Path, ev: Evaluation, x=None) -> Path:
        """D5: the same legacy VTK file and field names as the Python backend.

        OpenFOAM cells are mapped onto the block lattice (identical mesh). When foamToVTK is
        available the native VTK tree is also copied next to it as ``<name>_foam/``.
        """
        out = write_vtk_hex(Path(path), self.nodes, self.ijk, ev.fields)
        if shutil.which(self.exe_foamtovtk) is not None:
            try:
                self._run(self.exe_foamtovtk, "-latestTime", log="foamToVTK")
                dest = Path(path).with_name(Path(path).stem + "_foam")
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(self.case / "VTK", dest)
            except OpenFOAMError as exc:
                logging.getLogger("optimizer").warning("foamToVTK failed (legacy VTK still written): %s", exc)
        return out
