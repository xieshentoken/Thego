"""Read-only energy views. Bind each view to one saved result, never to live settings."""
from __future__ import annotations

import csv
import logging
import math
import re
from pathlib import Path

from fastapi import HTTPException

from optimizer.energy import finite, ledger, powers, reconciles, total
from .cases import read_case_config
from .run_history import read_checkpoint
from .cht_derivation import same_thermal_inputs

log = logging.getLogger(__name__)


def _optional(path):
    if path.is_symlink() or not path.is_file():
        return {}
    value = read_case_config(path)
    return value if isinstance(value, dict) else {}


def _object(value):
    return value if isinstance(value, dict) else {}


def _snapshot(folder, audit, binding):
    snap = _optional(folder / "input-snapshot.json")
    mesh = snap.get("mesh_sha256")
    if not mesh or mesh != audit.get("mesh_sha256") or (binding and mesh != binding.get("mesh_sha256")):
        return {}
    if "materials" in snap:
        return snap
    # Shared tetrahedral verification saves only the exact baseline reference.
    if folder.name in ("verify-problem1", "verify-problem2") and snap.get("baseline_iteration"):
        base = folder.parent / "baseline"
        if not base.is_symlink():
            original = _optional(base / "audit.json")
            parent = _optional(base / "input-snapshot.json")
            if (original.get("iteration") == snap["baseline_iteration"]
                    and original.get("mesh_sha256") == parent.get("mesh_sha256") == mesh):
                return parent
    return {}


def _convection(snap, audit):
    mode = _object(snap.get("operating")).get("mode")
    if mode in ("liquid", "forced-air", "natural-convection", "mixed-convection"):
        return mode
    settings = _object(snap.get("conditions"))
    if "port_enthalpy_W" in audit or (finite(settings.get("inlet_velocity_m_s")) or 0) > 0:
        return "forced-air"
    gravity = settings.get("gravity")
    if (isinstance(gravity, list) and len(gravity) == 3 and any(finite(g) for g in gravity)
            and "mass_flow_kg_s" not in audit):
        return "natural-convection"
    return "convection"


def _boundaries(audit, kind, radiation):
    if "mass_flow_kg_s" in audit:
        key = {"liquid": "liquid-enthalpy", "forced-air": "air-enthalpy"}.get(kind, "enthalpy")
        return {key: audit.get("boundary_heat_W")}
    out = {}
    duct = "port_enthalpy_W" in audit
    if duct:
        out.update({"air-enthalpy": audit["port_enthalpy_W"], "diffusion": audit.get("port_diffusion_W")})
        if radiation:
            out["port-radiation"] = audit.get("port_radiation_W")
    if duct and "outer_convection_W" not in audit:
        out["duct-wall"] = audit.get("duct_wall_out_W")
    else:
        out["outer-convection"] = audit.get("outer_convection_W", audit.get("farfield_convection_W"))
        if radiation:
            out["outer-radiation"] = audit.get("outer_radiation_W", audit.get("farfield_radiation_W"))
    return out


def _sources(snap, power):
    materials = _object(snap.get("materials"))
    values = {key: finite(_object(item).get("power_W")) for key, item in materials.items()}
    if not reconciles(values, power):
        return {}
    return {key: value for key, value in values.items() if value}


def _region_heat(folder, audit, binding, kind, radiation):
    # Shared-tet checkpoints store signed patch integrals. Older strict meshes
    # save one already-integrated value per triangle, not a heat flux density.
    groups = {}
    wet = _object(audit.get("wet_wall"))
    if wet:
        for name, patch in wet.items():
            patch = _object(patch)
            groups[name] = [finite(patch.get("convection_W")), finite(patch.get("radiation_W"))]
    else:
        wall = folder / "wet-wall.csv"
        if not wall.is_file() or wall.is_symlink() or wall.stat().st_size > 256 * 1024**2:
            return {}
        names = {tag: key for key, tag in _object(binding.get("tags")).items() if type(tag) is int}
        try:
            with wall.open(encoding="utf-8") as file:
                reader = csv.DictReader(file)
                if not {"entity", "q_conv_W", "q_rad_W"}.issubset(reader.fieldnames or []):
                    return {}
                for row in reader:
                    tag = float(row["entity"])
                    if not tag.is_integer():
                        return {}
                    sums = groups.setdefault(names.get(tag, f"Entity {int(tag)}"), [0., 0.])
                    sums[0] += float(row["q_conv_W"])
                    sums[1] += float(row["q_rad_W"])
        except (OSError, ValueError, TypeError, csv.Error) as exc:
            log.warning("Cannot read wall heat for %s: %s", folder.name, type(exc).__name__)
            return {}
    for i, key in enumerate(("convection_W", "radiation_W")):
        if not reconciles({k: finite(v[i]) for k, v in groups.items()}, finite(audit.get(key))):
            return {}
    return {k: {kind: conv, **({"radiation": rad} if radiation else {}), "net": conv + rad}
            for k, (conv, rad) in groups.items()}


def _checkpoint_data(root, run, *, include_regions=True):
    folder = (root / run["path"]).parent
    audit = read_case_config(folder / "audit.json")
    if audit.get("iteration") != run["iteration"] or (folder / "audit.json").stat().st_mtime != run["mtime"]:
        raise HTTPException(409, "Checkpoint changed. Reopen this result.")
    binding = _optional(folder.parent / "binding.json")
    snap = _snapshot(folder, audit, binding)
    conditions = _object(snap.get("conditions"))
    operating = _object(snap.get("operating"))
    kind = _convection(snap, audit)
    radiation = conditions.get("radiation") is not False or bool(run["radiation_W"])
    terms = {kind: run["convection_W"]}
    if radiation:
        terms["radiation"] = run["radiation_W"]
    status = ("reference" if run["reference_only"] else "test" if run["accepted_for_test"] and not run["accepted"]
              else "accepted" if run["accepted"] and run["checks"].get("energy_balance") is True
              else "unverified")
    matched = binding if snap else {}
    regions = _region_heat(folder, audit, matched, kind, radiation) if include_regions else {}
    row = ledger("cht", run["input_power_W"], run["solid_out_W"], terms,
                 sources=_sources(snap, run["input_power_W"]), regions=regions,
                 boundary_W=run["farfield_out_W"], boundaries=_boundaries(audit, kind, radiation), status=status)
    row.update(case=run["case"], study=run["study"], stage=run["stage"], iteration=run["iteration"], name=run["name"],
               source=run["source"], peak_K=run["T_max"], window_error=finite(audit.get("window_energy_error")),
               tolerance=finite(conditions.get("energy_tolerance")), heat_check=run["checks"].get("energy_balance"),
               inlet_K=finite(operating.get("inlet_K", operating.get("ambient_K"))),
               outlet_K=finite(audit.get("outlet_K")), flow_L_min=finite(operating.get("flow_L_min")))
    if row["status"] == "accepted":
        if (not row["input_W"] or row["input_W"] < 0 or not reconciles(row["terms_W"], row["solid_W"])
                or not reconciles(row["boundaries_W"], row["boundary_W"])):
            row["status"] = "partial"
        elif row["tolerance"] is not None and max(
                abs(row[k] - row["input_W"]) / row["input_W"] for k in ("solid_W", "boundary_W")
        ) > row["tolerance"]:
            row["status"] = "unverified"
    return row, snap


def _comparison(root, run, current, snap):
    folder = Path(run["path"]).parent
    if (folder.name != run["stage"] or current["status"] != "accepted" or not snap
            or not current["sources_W"]):
        return []
    stages = _optional(root / folder.parent / "stages.json")
    rows = []
    for stage in ("baseline", "verify-problem1", "verify-problem2"):
        entry = _object(stages.get(stage))
        if entry.get("status") != "done":
            continue
        path = (folder.parent / stage / "audit.json").as_posix()
        try:
            if stage == run["stage"]:
                row, candidate = current, snap
            else:
                row, candidate = _checkpoint_data(root, read_checkpoint(root, path), include_regions=False)
        except HTTPException as exc:
            log.info("Skipping unavailable %s comparison (%s)", stage, exc.status_code)
            continue
        if (row["status"] != "accepted" or row["iteration"] != _object(entry.get("result")).get("iteration")
                or not same_thermal_inputs(root / folder.parent, candidate, snap)
                or row["input_W"] != current["input_W"]
                or not reconciles(row["terms_W"], row["solid_W"])):
            continue
        if stage != "baseline":
            if not rows:
                return []
            audit = read_case_config(root / path)
            delta = finite(audit.get("cooling_from_baseline_K"))
            if (audit.get("baseline_iteration", rows[0]["iteration"]) != rows[0]["iteration"]
                    or delta is None or not math.isclose(rows[0]["peak_K"] - row["peak_K"], delta, abs_tol=1e-6)):
                continue
        rows.append({k: row[k] for k in ("stage", "iteration", "terms_W", "peak_K", "solid_W", "boundary_W")})
    if len(rows) < 2 or not any(r["stage"] == run["stage"] for r in rows):
        return []
    return rows


def checkpoint_energy(root: Path, path: str, iteration: int, mtime: float | None = None):
    run = read_checkpoint(root, path)
    if run["iteration"] != iteration or (mtime is not None and mtime != run["mtime"]):
        raise HTTPException(409, "Checkpoint changed. Reopen this result.")
    row, snap = _checkpoint_data(root, run)
    row["comparison"] = _comparison(root, run, row, snap)
    return row



def _validated_trace(data):
    # Result ZIPs may come from outside the application. Keep only finite series
    # with a shared, strictly increasing grid and verifiable duration averages.
    trace = _object(data.get("trace"))
    times = trace.get("t_s")
    if not isinstance(times, list) or not times:
        return None
    prev = 0.
    steps = []
    for time in times:
        if finite(time) is None or time <= prev:
            return None
        steps.append(time - prev)
        prev = time

    def valid_series(array, average):
        if (not isinstance(array, list) or len(array) != len(times) or finite(average) is None
                or any(finite(v) is None for v in array)):
            return False
        measured = sum(dt * q for dt, q in zip(steps, array, strict=True)) / times[-1]
        return math.isclose(average, measured, rel_tol=1e-6, abs_tol=1e-7)

    keys = ("input_W", "solid_W", "storage_W")
    if any(not valid_series(trace.get(k), data.get(k)) for k in keys):
        return None
    series = _object(trace.get("terms_W"))
    terms = _object(data.get("terms_W"))
    if not terms or any(not valid_series(series.get(k), value) for k, value in terms.items()):
        return None
    if any(not math.isclose(sum(series[k][i] for k in terms), v, rel_tol=1e-6, abs_tol=1e-7)
           for i, v in enumerate(trace["solid_W"])):
        return None
    return {"t_s": times, **{k: trace[k] for k in keys},
            "terms_W": {key: series[key] for key in data["terms_W"]}}


def _legacy_sources(config):
    """Mirror the saved STEP power override rule in CadBackend._power_density."""
    parts = _object(_object(config.get("cad")).get("parts"))
    overrides = {k: v for k, v in parts.items() if _object(v).get("power_W") is not None}
    sources = {f"Part {key}": finite(item["power_W"]) for key, item in overrides.items()}
    if not any(item.get("role") == "chip" for item in overrides.values()):
        sources["Chip"] = finite(_object(config.get("power")).get("Q_chip"))
    return sources if total(sources) is not None else {}


def _design_result(summary, config):
    raw = _object(summary.get("thermal_energy"))
    origins = {"frozen": "FEM · Frozen wall", "fv": "Finite volume", "fem": "STEP FEM",
               "foam": "OpenFOAM · Solid conduction"}
    origin = raw.get("origin")
    if raw.get("version") == 1 and isinstance(origin, str) and origin in origins:
        region = {k: _object(v) for k, v in _object(raw.get("regions_W")).items()}
        row = ledger(origin, raw.get("input_W"), raw.get("solid_W"), _object(raw.get("terms_W")),
                     sources=_object(raw.get("sources_W")), regions=region)
        row["source"] = origins[origin]
        if raw.get("transient") is True:
            trace = _validated_trace(raw)
            row.update(transient=True, storage_W=finite(raw.get("storage_W")), trace=trace,
                       derived=raw.get("derived") is True, energy_J=powers(_object(raw.get("energy_J"))))
            if not trace:
                row["status"] = "partial"
        if not reconciles(row["terms_W"], row["solid_W"]):
            row["status"] = "partial"
        if not reconciles(row["sources_W"], row["input_W"]):
            row["sources_W"] = {}
        return row

    # Older transient summaries only saved integrated Joules.
    transient = _object(summary.get("transient"))
    if transient:
        times = transient.get("t_s")
        end = finite(times[-1]) if isinstance(times, list) and times else None
        scale = {key: finite(transient.get("energy_" + key + "_J")) for key in ("in", "out", "stored")}
        def average(key):
            return scale[key] / end if end and end > 0 and scale[key] is not None else None
        row = ledger("legacy", average("in"), average("out"), {}, status="partial")
        row.update(transient=True, storage_W=average("stored"), source="Saved interval totals",
                   energy_J=dict(input=scale["in"], solid=scale["out"], storage=scale["stored"]))
        return row
    frozen = bool(summary.get("baseline_transfer"))
    saved = _object(summary.get("verified_final"))
    sources = {} if frozen else _legacy_sources(config)
    power = finite(saved.get("heat_generated_W"))
    if power is None:
        power = finite(_object(config.get("power")).get("Q_chip")) if frozen else total(sources)
    if not reconciles(sources, power):
        sources = {}
    loss = finite(saved.get("heat_removed_W"))
    terms = {key: finite(saved[key + "_W"]) for key in ("convection", "radiation") if key + "_W" in saved}
    if not terms and loss is not None:
        terms["effective" if frozen else "total"] = loss
    complete = len(terms) == 2 and reconciles(terms, loss) and power is not None
    row = ledger("frozen" if frozen else "legacy", power, loss, terms, sources=sources,
                 status="model" if complete else "partial")
    row["source"] = "Saved FEM · Frozen wall" if frozen else "Saved design"
    return row


def _linked_verification(root, job, transfer):
    study = transfer.get("study_id")
    if not isinstance(study, str) or not re.fullmatch("[0-9a-f]{12}", study):
        return None
    case = job.cfg.path.parent.name
    relative = Path("cases") / case / "cht-workflow" / study
    base = read_checkpoint(root, (relative / "baseline/audit.json").as_posix())
    if (not base["accepted"] or transfer.get("CFD_iteration") != base["iteration"]
            or transfer.get("CFD_peak_K") != base["T_max"]):
        return None
    stages = _optional(root / relative / "stages.json")
    entry = _object(stages.get(job.mode))
    result = _object(entry.get("result"))
    final = _object(job.summary.get("verified_final"))
    expected = job.out_dir / f"summary_{job.mode}.json"
    recorded_path = f"results/{expected.parent.name}/{expected.name}"
    if (entry.get("status") != "done" or expected.parent.parent.name != "results"
            or expected.parent.parent.parent.resolve() != (root / "cases" / case).resolve()
            or result.get("summary") != recorded_path or result.get("accepted") is not True
            or any(finite(final.get(k)) is None or final[k] != result.get(k) for k in ("T_max", "V_dia_mm3"))):
        return None
    path = (relative / ("verify-" + job.mode) / "audit.json").as_posix()
    run = read_checkpoint(root, path)
    if not run["accepted"] or run["reference_only"]:
        return None
    snapshot = _optional((root / path).parent / "input-snapshot.json")
    if snapshot.get("source_design", recorded_path) != recorded_path:
        return None
    verified = checkpoint_energy(root, path, run["iteration"], run["mtime"])
    return verified if verified["comparison"] else None


def design_energy(root, job):
    if job.status != "done" or not job.summary or job.mode not in ("problem1", "problem2"):
        raise HTTPException(409, "Open a completed thermal design.")
    row = _design_result(job.summary, job.cfg.raw if job.saved_settings else {})
    row["name"] = "Problem 1" if job.mode == "problem1" else "Problem 2"
    row["case"] = job.cfg.path.parent.name if job.cfg.path else None
    row["run"] = job.out_dir.name
    transfer = _object(job.summary.get("baseline_transfer"))
    if transfer:
        try:
            verification = _linked_verification(root, job, transfer)
        except HTTPException as exc:
            log.info("No linked verification for this saved design (%s)", exc.status_code)
            verification = None
        if verification:
            row["verification"] = verification
            if not row["sources_W"] and reconciles(verification["sources_W"], row["input_W"]):
                row["sources_W"] = verification["sources_W"]
    return row

