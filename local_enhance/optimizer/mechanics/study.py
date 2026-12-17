"""One-way coupled design studies. A candidate is never a CFD verdict."""

import json
from types import SimpleNamespace

import numpy as np

from ..cht.optimization import strict_design
from ..cht.setup import prepare
from ..cht.shared_mesh import require
from ..cht.solver import Cancelled, audit, solve
from ..cht.temperature_transfer import from_checkpoint
from . import deck, results, solver
from .design import partition, recipes


def check(stop):
    if stop.is_set():
        raise Cancelled("Cancelled by operator.")


def evaluate_field(backend, field):
    ev = backend.evaluate(field, need_grad=False, apply_filter=False)
    return SimpleNamespace(backend=backend, fields=ev.fields, cell_v=ev.fields["vd_phys"])


def write_candidate(folder, design, kind):
    b = design.backend
    np.savetxt(
        folder / f"vd_final_{kind}.csv",
        np.column_stack([b.centre, b.V, design.cell_v, design.fields["T"], design.fields["kappa"]]),
        delimiter=",",
        fmt="%.17g",
        header="x,y,z,V,vd,T,kappa",
        comments="",
    )


def verify_cfd(folder, design, files, spec, stop, progress):
    require(files.link, "Independent verification needs a linked CHT study.")
    study = files.study
    state = files.read(study / "binding.json")
    require(
        state.get("mesh_kind") != "shared-tet", "Independent Problem 3 verification requires a strict CHT mesh."
    )
    base, a = files.checkpoint("baseline")
    snap = files.read(base / "input-snapshot.json")
    state["materials"] = snap["materials"]
    cfg = dict(snap["conditions"], iterations=spec.cfd_steps)
    for name in cfg["design"]:
        for key in ("C", "V"):
            files.track(base / str(a["iteration"]) / name / key)
    files.track(study / "mother.npz")
    k, vol = strict_design(study, folder, "problem3", state, cfg, a["iteration"])
    work = folder / "cfd"
    progress("Building independent OpenFOAM case")
    prepare(study, work, state, cfg, k)
    (work / "input-snapshot.json").write_text(json.dumps(dict(snap, conditions=cfg), indent=2))
    progress(f"OpenFOAM v2512 · up to {spec.cfd_steps} iterations")
    outcome = solve(work, state, cfg, stop, progress)
    report = audit(study, work, state, cfg, outcome, allow_short_segment=True)
    report.update(vol)
    (work / "thermal-audit.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    backend = design.backend
    nodes, mapping = from_checkpoint(backend, study, work, state, report, cfg["design"], design.fields["kappa"])
    backend.temperature = nodes
    design.fields["T"] = nodes[backend.cells].mean(axis=1)
    return dict(
        iteration=report["iteration"],
        accepted=report["accepted"],
        peak_K=report["peak_K"],
        checks=report["checks"],
        mapping=mapping,
        energy_error=report["energy_error"],
        **vol,
    )


def constraints(m, spec, budget):
    checks = {"budget": m["diamond_mm3"] <= budget + 1e-7}
    if spec.kind in ("problem1", "problem3"):
        checks["junction"] = m["peak_K"] <= spec.limit_K
    if spec.kind == "problem3":
        checks.update(
            lid=m["vm_MPa"] <= spec.max_vm,
            chip=m["principal_MPa"] <= spec.max_principal,
            warp=m["warpage_um"] <= spec.max_warp,
        )
    return checks


def merit(m, spec, budget):
    violation = sum(
        max(0, x - 1)
        for x in [
            m["peak_K"] / spec.limit_K,
            m["vm_MPa"] / spec.max_vm,
            m["principal_MPa"] / spec.max_principal,
            m["warpage_um"] / spec.max_warp,
            m["diamond_mm3"] / budget,
        ]
    )
    return (violation > 1e-10, violation, m["peak_K"], m["diamond_mm3"])


def coupled_search(b, spec, values, info, solve_trial, stop, progress):
    """Constrained pattern search with a stress-driven redistribution step."""
    trials = []

    def sample(v):
        check(stop)
        if any(np.array_equal(v, u) for u, _ in trials):
            return
        progress(f"Problem 3 · coupled candidate {len(trials) + 1}")
        m, folder = solve_trial(v, len(trials))
        trials.append((v, m))
        info.setdefault("coupled", []).append(
            {"metrics": m, "checks": constraints(m, spec, info["budget_mm3"])}
        )
        return folder

    folders = [sample(v) for v in values]

    def best():
        return min(range(len(trials)), key=lambda i: merit(trials[i][1], spec, info["budget_mm3"]))

    group, _ = partition(b, spec)
    weight = np.bincount(group, weights=b.V_design * 1e9)
    levels = np.array(info["levels"])
    # Test both signs along the measured mechanical response. Use whole groups
    # and report secants because discrete recipe changes are not differentiable.
    i = best()
    base = trials[i][0]
    with np.load(folders[i] / "fields.npz", allow_pickle=False) as data:
        score = np.bincount(group, weights=b.V_design * 1e9 * data["vm"][b.hs]) / weight
    x = levels[np.searchsorted(levels, base[np.unique(group, return_index=True)[1]])]
    pair = []
    for sign in (-1, 1):
        order = np.argsort(sign * score)
        idx = np.searchsorted(levels, x)
        remaining = info["budget_mm3"] - float(x @ weight)
        taken = 0
        for k in order:
            if idx[k] > 0:
                remaining += weight[k] * (levels[idx[k]] - levels[idx[k] - 1])
                idx[k] -= 1
                taken += 1
                if taken >= max(1, len(x) // 12):
                    break
        for k in order[::-1]:
            if idx[k] + 1 < len(levels):
                cost = weight[k] * (levels[idx[k] + 1] - levels[idx[k]])
                if cost <= remaining + 1e-10:
                    idx[k] += 1
                    remaining -= cost
        candidate = levels[idx][group]
        folder = sample(candidate)
        if folder is not None:
            folders.append(folder)
            pair.append(trials[-1][1])
    if len(pair) == 2:
        info["redistribution_response"] = {
            k: pair[1][k] - pair[0][k]
            for k in ("peak_K", "vm_MPa", "principal_MPa", "warpage_um", "diamond_mm3")
        }
    info["winner"] = best()
    return trials[best()][0]


# Small linear studies can afford an independent direct solution. For large meshes
# the iterative result is available as an unqualified sensitivity study only.
DIRECT_CHECK_NODES = 10_000


def linear_study(path, design, settings, cores, stop, progress):
    """Keep the selected solver's raw files and the authoritative deck paired."""
    small = len(design.backend.mesh.points_mm) <= DIRECT_CHECK_NODES
    require(small or settings.basis == "demo", "Large iterative studies are for sensitivity checks only.")
    attempt = path / "iterative" if small else path
    if small:
        attempt.mkdir()
    assembly = deck.write(attempt / "solve.inp", design, settings)
    engine = solver.solve(attempt, cores, stop, progress, timeout=5400)
    engine["convergence"] = solver.convergence((attempt / "solve.log").read_text(errors="replace"))
    if not small:
        engine["qualification"] = "Iterative sensitivity only. No independent direct check."
        return assembly, engine
    trial, stress, _ = results.read(attempt, assembly, 1)
    check(stop)
    progress("Checking the small model with the default direct solver")
    direct = settings.model_copy(update={"linear_solver": "default"})
    authoritative = deck.write(path / "solve.inp", design, direct)
    reference = solver.solve(path, cores, stop, progress)
    displacement, tensor, _ = results.read(path, authoritative, 1)
    delta = float(np.max(np.abs(displacement - trial)))
    reference["iterative_check"] = dict(engine=engine, max_displacement_difference_mm=delta,
                                         max_stress_difference_MPa=float(np.max(np.abs(tensor-stress))),
                                         displacement_within_1e_7_mm=delta <= 1e-7)
    reference["qualification"] = "Small model · default direct result retained."
    return authoritative, reference


def run(folder, files, design, request, stop, progress, cloud=None):
    b = design.backend
    settings, spec = request.settings, request.search
    ref = files.summary["verified_final"].get("V_design_parts_mm3") if files.summary else None
    if getattr(design, "report", {}).get("load_check") == "verified_native_mechanical_replay":
        ref = design.report["plate_volume_mm3"]
    if ref is None:
        ref = sum(
            part["volume_mm3"]
            for part in files.read(files.case / "step.json")["solids"]
            if part["id"] in b.design_regions
        )
    budget = ref * spec.percent / 100
    info = {"reference_mm3": ref, "budget_mm3": budget}

    def structural(path, thermal, remote=False):
        check(stop)
        path.mkdir(exist_ok=True)
        if settings.linear_solver == "iterative_cholesky":
            require(not remote, "Iterative Cholesky is a local option.")
            assembly, engine = linear_study(path, thermal, settings, request.cores, stop, progress)
        else:
            assembly = deck.write(path / "solve.inp", thermal, settings)
            engine = cloud(path) if remote else solver.solve(path, request.cores, stop, progress)
        check(stop)
        progress("Checking nodes, elements and load steps")
        metrics = results.evaluate(path, assembly, b, settings)
        metrics["fraction_percent"] = metrics["diamond_mm3"] / ref * 100
        return metrics, engine

    if spec.kind != "saved":
        require(request.source == "final", "New designs require the original steady FEM parent.")
        require(files.summary is not None, "Open a Thego optimisation first.")
        if spec.kind in ("copper", "uniform"):
            fill = 0.0 if spec.kind == "copper" else spec.percent / 100
            require(
                spec.kind == "copper" or b.cfg.allowed_fractions(fill),
                "Uniform fraction outside the permitted range.",
            )
            field = np.full(b.n_design, fill)
        else:
            values, info = recipes(b, spec, ref, stop, progress)
            field = values[0]
            if spec.kind == "problem3":

                def trial(v, k):
                    path = folder / f"trial-{k}"
                    m, _ = structural(path, evaluate_field(b, v))
                    return m, path

                field = coupled_search(b, spec, values, info, trial, stop, progress)
        design = evaluate_field(b, field)
    write_candidate(folder, design, spec.kind)
    metrics, engine = structural(folder, design, cloud is not None)
    if spec.kind.startswith("problem"):
        require(np.isin(design.cell_v[b.hs], info["levels"]).all(), "Final recipe is not manufacturable.")
        group, _ = partition(b, spec)
        _, first = np.unique(group, return_index=True)
        info["final_mirror_residual"] = float(np.max(abs(field - field[first][group])))
        require(info["final_mirror_residual"] < 1e-12, "Final mirrored groups differ.")
    report = {
        "prediction": metrics,
        "engine": engine,
        "search": info,
        "verification": None,
        "verdict": "analysis",
    }
    if spec.kind.startswith("problem"):
        checks = constraints(metrics, spec, budget)
        report.update(checks=checks, verdict="predicted" if all(checks.values()) else "infeasible")
        if spec.kind == "problem3" and all(checks.values()):
            original = info["coupled"][info["winner"]]["metrics"]
            require(
                all(
                    np.isclose(metrics[k], original[k], rtol=1e-5, atol=1e-6)
                    for k in ("peak_K", "vm_MPa", "warpage_um", "principal_MPa")
                ),
                "Final recipe did not reproduce.",
            )
        if spec.verify and all(checks.values()):
            check(stop)
            verification = verify_cfd(folder, design, files, spec, stop, progress)
            progress("Rechecking stresses using the independent CFD temperatures")
            observed, engine2 = structural(folder / "recheck", design)
            checked = constraints(
                dict(observed, peak_K=verification["peak_K"], diamond_mm3=verification["strict_diamond_mm3"]),
                spec,
                budget,
            )
            verification.update(metrics=observed, engine=engine2, constraints=checked)
            report.update(
                verification=verification,
                verdict="verified" if verification["accepted"] and all(checked.values()) else "unverified",
            )
    check(stop)
    files.verify()
    return report
