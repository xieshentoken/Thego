"""Opt-in example sensitivity references. No automatic material assignment or writes."""

from math import expm1

import numpy as np
from scipy.integrate import quad, trapezoid

from .composite import effective
from .model import Material

REF = 298.15
GRID = tuple(REF + 5 * i for i in range(26))
DKI = "https://kupfer.de/wp-content/uploads/2019/11/Cu-ETP.pdf"
KEMPER = "https://www.kemper-group.com/en-uk/rolled-products/alloys/cu-etp/"
NIST_CU = "https://tsapps.nist.gov/srmext/certificates/archives/736.pdf p.1 annealed pure copper"
NIST_SI = "https://trc.nist.gov/cryogenics/materials/Silicon/Silicon.htm"
SI = "https://sense.fas.sfu.ca/internal/Si_elastic.pdf §3.2 Hall, linear slopes [9]"
E6 = "https://e6cvd.com/media/wysiwyg/pdf/Diamond_Handbook_2024.pdf pp.4,19"
MIX = "Mori–Tanaka E,ν; Turner K=140/443 GPa; perfect bond; 80% extrapolation"
BEND = "https://doi.org/10.3390/ma12030475 Fig.8b"
# Independent coupons, never feed a flexural stress to a uniaxial criterion.
COUPONS = [
    dict(fraction=0.4, interface=coating, flexural_MPa=value, source=BEND, process="SPS")
    for coating, value in [("uncoated", 48.62), ("ZrC/Zr", 255.95)]
]


def reference(name, state, rows, sources, strengths=None, *, zero=REF, **options):
    evidence = {}
    limits = {}
    rows = list(rows)
    low = min(t for t, _, _ in rows)
    for key, (grade, source) in sources.items():
        evidence[key] = dict(grade=grade, condition=state, source=source, valid_K=[low, GRID[-1]])
    for key, (points, source, grade) in (strengths or {}).items():
        limits[key] = dict(points=points, source=source)
        evidence[key] = dict(
            grade=grade, condition=state, source=source, valid_K=[points[0][0], points[-1][0]]
        )
    return Material(
        name="Reference · " + name,
        source=state,
        quality="estimate",
        rows=[dict(K=t, fraction=v, E_GPa=e, nu=n, cte_ppm=a) for t, v, (e, n, a) in rows],
        converted_reference_K=zero,
        evidence=evidence,
        allowables=limits,
        **options,
    )


def copper_cte(t):
    # SRM 736 derivative is relative to L293, so also rebase the denominator.
    x = [293, 300, 320, 340, 360, 380, 400, 420, 440]
    y = [16.64, 16.71, 16.90, 17.07, 17.22, 17.38, 17.53, 17.68, 17.82]

    def length(k):
        knots = [293, *(v for v in x if 293 < v < k), k]
        return trapezoid(np.interp(knots, x, y), knots)

    rate = np.interp(t, x, y) if t == REF else (length(t) - length(REF)) / (t - REF)
    return rate / (1 + length(REF) * 1e-6)


def copper():
    # Read from DKI Fig 4.3.1 at 25/100/200 °C (graph resolution about ±3 MPa).
    graph = DKI + "#page=8 soft, digitized ±3 MPa; screening only"
    limits = {
        k: (list(zip([REF, 373.15, 473.15], values)), graph, "C")
        for k, values in [("yield", [60, 54, 50]), ("tension", [220, 205, 180])]
    }
    result = {}
    for name, e, strengths in [
        ("soft", 110, limits),
        ("cold worked", None, {}),
        ("R240 H65", 115, (180, 240)),
        ("R290 H90", 115, (250, 290)),
    ]:
        temps = GRID
        if isinstance(strengths, tuple):
            temps = (293.15, *GRID)
            strengths = {
                k: ([(293.15, v)], KEMPER + " room-temperature minimum, nominal 20°C", "B")
                for k, v in zip(("yield", "tension"), strengths)
            }
        state = "Cu-ETP " + name + " · " + ("fixed E proxy" if e else "cold worked E(T)") + " · screening"
        esrc = DKI + "#page=4" if e != 115 else "example Cu-ETP reference, temper-specific E unknown"
        rows = [
            (t, 0, (e or np.interp(t, [293.15, 373.15, 473.15], [130, 126, 122]), 0.34, copper_cte(t)))
            for t in temps
        ]
        result[name] = reference(
            "Cu-ETP " + name,
            state,
            rows,
            {
                "E_GPa": ("C" if e else "B", esrc),
                "nu": ("C", "example copper constant ν"),
                "cte_ppm": ("C", NIST_CU),
            },
            strengths,
        )
    return result


def silicon_alpha(t):
    # Only the 298–423 K branch of the NIST fit. erf(0.1*(T-200)) rounds to 1.
    if not GRID[0] <= t <= GRID[-1]:
        raise ValueError("Outside example silicon fit.")
    return 0.01 * (472.374 - 35879.6 / t - 1.24191e7 / t**2 + 1.25972e9 / t**3)


def secant(alpha, t, zero=REF):
    if t == zero:
        return alpha(t)
    return expm1(quad(alpha, zero, t, points=[300, 400])[0] * 1e-6) * 1e6 / (t - zero)


def cubic(t):
    c11, c12, c44 = np.array([165.64, 63.94, 79.51]) * (1 - np.array([94, 98, 83]) * 1e-6 * (t - REF))
    return engineering_constants(c11, c12, c44)


def engineering_constants(c11, c12, c44):
    return (c11 - c12) * (c11 + 2 * c12) / (c11 + c12), c12 / (c11 + c12), c44


def silicon():
    return reference(
        "Si [100] isotropic",
        "Single crystal, [100] isotropic projection",
        [(t, 0, (*cubic(t)[:2], secant(silicon_alpha, t))) for t in GRID],
        {"E_GPa": ("C", SI), "nu": ("C", SI), "cte_ppm": ("B", NIST_SI)},
    )


def diamond_alpha(x):
    return np.interp(x, [200, 300, 400, 500], [0.37, 1.07, 1.81, 2.46])


def particle(t):
    return 1050, 0.1, secant(diamond_alpha, t)


def diamond():
    return reference(
        "CVD Diamond",
        "CVD bulk reference, fixed E and ν, variable expansion",
        [(t, 0, particle(t)) for t in GRID],
        {"E_GPa": ("C", E6), "nu": ("C", "example diamond constant ν"), "cte_ppm": ("B", E6)},
    )


def composite(variable):
    rows = []
    for t in GRID if variable else [REF]:
        cu = (115, 0.34, copper_cte(t) if variable else 16.5)
        dia = particle(t) if variable else (1050, 0.1, 1.1)
        for v in (0, 0.2, 0.4, 0.45, 0.6, 0.8, 1):
            wc, wd = (1 - v) * 140, v * 443
            rows.append((t, v, (*effective(cu, dia, v)[:2], (cu[2] * wc + dia[2] * wd) / (wc + wd))))
    source = (
        MIX
        + " · Cu 115/.34, diamond 1050/.1 · "
        + (NIST_CU + " / " + E6 if variable else "Constant model 16.5/1.1 ppm/K")
    )
    return reference(
        "Cu-Diamond " + ("T" if variable else "fixed"),
        MIX,
        rows,
        {k: ("D", source) for k in ("E_GPa", "nu", "cte_ppm")},
        composite_max=0.8,
    )


def diamond_constants(t):
    if not 300 <= t <= 1600:
        raise ValueError("Outside single-crystal diamond stiffness fit.")
    delta = (t * t - 300**2) * 1e-6
    return engineering_constants(1080.4 - 29 * delta, 127 - 3 * delta, 576.6 - 22 * delta)


def crystal(*, carbon=False):
    # Keep separate from CVD and from the 298.15 K example particle model.
    grid = (300.0, *GRID[1:]) if carbon else GRID
    elastic = diamond_constants if carbon else cubic
    alpha = diamond_alpha if carbon else silicon_alpha
    src = "https://doi.org/10.1134/S0025654425602721 §8 Eq. 8.1" if carbon else SI
    columns = []
    for t in grid:
        e, n, g = elastic(t)
        columns.append(dict(K=t, E2_GPa=e, E3_GPa=e, nu13=n, nu23=n, G12_GPa=g, G13_GPa=g, G23_GPa=g))
    base = {k: v for k, v in columns[0].items() if k != "K"}
    return reference(
        "Diamond cubic · T0 300 K" if carbon else "Si cubic",
        "Crystal [100] and [010] along X and Y until oriented",
        [(t, 0, (*elastic(t)[:2], secant(alpha, t, grid[0]))) for t in grid],
        {
            **{k: ("B", src) for k in ["E_GPa", "nu", *base]},
            "cte_ppm": ("C", E6) if carbon else ("B", NIST_SI),
        },
        zero=grid[0],
        orthotropic=base,
        orthotropic_T=columns,
        orientation=dict(axis1=[1, 0, 0], axis2=[0, 1, 0]),
    )


def library():
    return {
        **copper(),
        "crystal": crystal(),
        "silicon": silicon(),
        "diamond": diamond(),
        "diamond crystal": crystal(carbon=True),
        "composite": composite(True),
        "fixed": composite(False),
    }
