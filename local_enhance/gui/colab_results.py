"""Freeze Thego inputs and publish validated Colab results in their original case."""
from __future__ import annotations

from hashlib import sha256
import math
import re
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import HTTPException

from optimizer.cad_mesh import METADATA, RUN_MESH, SOURCE
from optimizer.cht.binding import MESH_FILES
from optimizer.cht.optimization import has_junction_target, junction_limit
from optimizer.cht.step_materials import snapshot as material_snapshot
from optimizer.cht.workflow import STAGES, freeze_study_budget, validate_conditions
from optimizer.colab_packet import file_hash, json_bytes, pack, unpack

from .cases import atomic_json, case_config_path, read_case_config
from .cht_results import POSTPROCESSOR, pvpython
from .cht_workflow import DiamondOptimization, baseline_config, diamond_controls
from .colab_snapshot import SNAPSHOTS, freeze_config
from .projects import ProjectStore
from .run_history import ARTIFACTS, MODES, find_run, read_checkpoint

WORKER_SOURCE = Path(__file__).resolve().parents[1] / "optimizer"
CFD_STAGES = tuple(stage for stage in STAGES if stage not in MODES)


def study_inputs(case: Path, study: Path, conditions: dict | None, *,
                 optimization: DiamondOptimization | None = None, frozen=False) -> tuple[dict, dict]:
    if (study / "derived.json").exists():
        from .cht_derivation import verify_branch
        verify_branch(study.resolve())
    binding = read_case_config(study / "binding.json")
    if binding.get("mesh_kind") == "shared-tet":
        raise ValueError("Shared STEP mesh studies run locally or with OpenFOAM baseline only.")
    meta = read_case_config(case / METADATA)
    if file_hash(case / SOURCE) != binding["source_sha256"] or meta.get("sha256") != binding["source_sha256"]:
        raise ValueError("The STEP source changed. Bind matching meshes first.")
    stages_file = study / "stages.json"
    stages = read_case_config(stages_file) if stages_file.is_file() else {}
    accepted = {key: info["result"] for key, info in stages.items() if key in STAGES
                and info.get("status") == "done" and info.get("result", {}).get("accepted") is True}
    if frozen and "baseline" not in accepted:
        raise ValueError("An accepted copper baseline is required.")
    if not frozen and set(accepted) == set(STAGES):
        raise ValueError("All stages of this study are already complete. Open its results in Runs.")
    continuation = (study / "continuation.json").is_file() and "baseline" not in accepted
    if continuation:
        raw, settings, materials = (read_case_config(study / key) for key in SNAPSHOTS)
    elif "baseline" in accepted:
        if optimization is not None and not frozen:
            raise ValueError("This study uses the optimization limits frozen at baseline.")
        raw, settings, materials = (read_case_config(study / key) for key in SNAPSHOTS)
        if frozen:
            audit = read_case_config(study / "baseline/audit.json")
            if not audit.get("accepted") or any(audit.get(k) != accepted["baseline"].get(k) for k in ("iteration", "peak_K")):
                raise ValueError("The accepted baseline and its saved audit differ.")
            accepted = {"baseline": accepted["baseline"]}
            raw = baseline_config(raw, optimization)
    else:
        if conditions is None:
            raise ValueError("Save the STEP parts and enter the conditions in OpenFOAM verification workflow.")
        raw = baseline_config(read_case_config(case / "config.json"), optimization)
        settings = freeze_study_budget(conditions, meta, binding)
        if not has_junction_target(settings) or settings["budget_mm3"] is None:
            raise ValueError("Enter both optimisation limits for the strict mesh study.")
        materials = material_snapshot(raw, meta, binding, settings)
    validate_conditions(case, study, {**binding, "materials": materials}, settings, raw)
    records = dict(zip(SNAPSHOTS, (freeze_config(raw), settings, materials)))
    strict = study / "strict.tar.gz"
    prefix = f"case/cht-workflow/{study.name}/"
    mesh_files = ("mother.npz", "binding.json") if frozen else ("strict.tar.gz", "mother.npz", "wall-geometry.npz", "binding.json")
    files = {prefix + name: study / name for name in mesh_files}
    if continuation:
        lineage = read_case_config(study/"continuation.json")
        names = ["continuation.json","conservative-v2512.tar.gz",*("warm/"+k for k in lineage["fields"])]
        names.extend("partition/"+name for name in lineage.get("partition",{}))
        if lineage["source_radiation"] and lineage["method"] == "continue":
            names += ["warm/radiationProperties","warm/boundaryRadiationProperties"]
        files.update({prefix + name:study/name for name in names})
    files[prefix + "accepted.json"] = json_bytes(accepted)
    files.update({prefix + name: json_bytes(value) for name, value in records.items()})
    if file_hash(strict) != binding["mesh_sha256"]:
        raise ValueError("The strict mesh no longer matches the binding.")
    if "baseline" in accepted:
        iteration = accepted["baseline"]["iteration"]
        cell_fields = [] if frozen else [f"{iteration}/{region}/{field}" for region in settings["design"] for field in ("C", "V")]
        for name in ("frozen-wall.npz", "wet-wall.csv", *cell_fields):
            files[prefix + f"baseline/{name}"] = study / "baseline" / name
        for mode in MODES:
            if mode in accepted and f"verify-{mode}" not in accepted:
                path = find_run(case.parent.parent, f"cases/{case.name}/{accepted[mode]['summary']}")
                name = path.parent / f"vd_final_{mode}.csv"
                # calculate() resolves the directory relative to the frozen case.
                files[f"case/{name.relative_to(case).as_posix()}"] = name
    return {"records": records, "accepted": list(accepted), "binding": file_hash(study / "binding.json")}, files


def prepare_inputs(case: Path, directory: Path, job: dict, raw: dict | None, study: Path | None,
                   conditions: dict | None, *, optimization: DiamondOptimization | None = None, recipe=None, parent=None) -> None:
    files = {}
    if (case / METADATA).is_file():
        files[f"case/{METADATA}"] = case / METADATA
        job["geometry"] = read_case_config(case / METADATA)["sha256"]
    if job["identity"].get("scope") == "shared-verify":
        from .colab_verification import verification_inputs
        frozen, inputs = verification_inputs(case, study, job["identity"]["mode"])
        job.update(frozen)
        files.update(inputs)
    elif job["identity"].get("scope") == "shared-baseline":
        from .colab_shared import baseline_inputs
        if not study or not conditions:
            raise ValueError("Missing shared baseline conditions.")
        frozen, inputs = baseline_inputs(case, study, conditions, optimization)
        job.update(frozen)
        files.update(inputs)
    elif study:
        frozen, inputs = study_inputs(case, study, conditions, optimization=optimization, frozen=job["identity"].get("scope") == "frozen")
        job.update(frozen)
        files.update(inputs)
    else:
        config = freeze_config(raw)
        if config.get("cad"):
            files[f"case/{SOURCE}"] = case / SOURCE
            if file_hash(case / SOURCE) != job.get("geometry"):
                raise ValueError("The STEP source does not match its metadata.")
        boundary = config["exterior"]
        if boundary["model"] == "csv":
            source = (case / boundary["csv"]).resolve(strict=True)
            path = directory / "input-wall.csv"
            shutil.copyfile(source, path)
            files["case/input-wall.csv"] = path
            boundary["csv"] = "input-wall.csv"
        job["problem_config"] = sha256(json_bytes(config)).hexdigest()
        files["case/config.json"] = json_bytes(config)
        if recipe:
            _, parent, sources = recipe
            job["recipe_source"] = parent["continuous_design"]["sha256"]
            files["case/recipe-parent.json"] = json_bytes(parent)
            files.update({f"case/{name}": source for name, source in sources.items()})
    if job["identity"].get("scope") == "shared-baseline":
        from .colab_restart import pack_shared
        packet = pack_shared(directory, job, study, files, parent)
    else:
        packet = pack(directory / "input.zip", job["identity"], files)
    job["packet_files"] = {name: item["sha256"] for name, item in packet["files"].items()}
    with ZipFile(directory / "worker.zip", "w", compression=ZIP_DEFLATED) as runner:
        for path in sorted(WORKER_SOURCE.rglob("*.py")):
            runner.write(path, path.relative_to(WORKER_SOURCE.parent).as_posix())
        if job["identity"].get("scope") == "shared-verify":
            for name in ("build.sh", "read_design_alpha.H"):
                path = WORKER_SOURCE / "cht/native" / name
                runner.write(path, path.relative_to(WORKER_SOURCE.parent).as_posix())


def check_origin(root: Path, job: dict) -> tuple[Path, Path | None]:
    identity = job["identity"]
    case = case_config_path(root, identity["case"]).parent
    study_id = identity["study"]
    if study_id is not None and not re.fullmatch(r"[0-9a-f]{12}", study_id):
        raise ValueError("The returned study ID is not valid.")
    study = case / "cht-workflow" / study_id if study_id else None
    if job.get("geometry") and (read_case_config(case / METADATA).get("sha256") != job["geometry"]
                                or file_hash(case / SOURCE) != job["geometry"]):
        raise ValueError("The returned result does not match the original STEP file.")
    if study and (study.is_symlink() or study.parent.is_symlink() or file_hash(study / "binding.json") != job["binding"]):
        raise ValueError("The returned result does not match the original mesh binding.")
    return case, study


def stage_record(study: Path, stage: str, result: dict) -> None:
    path = study / "stages.json"
    phases = read_case_config(path) if path.is_file() else {}
    phases[stage] = {"status": "done" if result["accepted"] else "unverified", "result": result}
    if result.get("interruption_status"):
        phases[stage].update(status=result["interruption_status"], error=result["interruption_reason"])
    atomic_json(path, phases)


def check_cfd(stage: str, work: Path, study: Path, records: dict, *, resume_from=0) -> dict:
    audit = read_case_config(work / "audit.json")
    settings = records["conditions.json"]
    binding = read_case_config(study / "binding.json")
    if audit.get("interruption_status") and (stage != "baseline" or not (study / "continuation.json").is_file()):
        raise ValueError("A recovered save requires its continuation study.")
    expected = {"mesh_sha256": binding["mesh_sha256"], "conditions": settings,
                "materials": records["materials-snapshot.json"]}
    shared = binding.get("mesh_kind") == "shared-tet"
    start = resume_from
    verification = shared and stage in ("verify-problem1", "verify-problem2")
    if verification:
        from .colab_verification import validate_writeback
        start = validate_writeback(work, study, stage, binding, settings, audit)
    elif shared:
        if stage != "baseline":
            raise ValueError("Unexpected shared return.")
        expected["operating"] = read_case_config(study / "operating.json")
    expected_checks = {"energy_balance", "residuals", "steady_peaks"}
    if shared and binding.get("has_ports"):
        expected_checks.update(("mass_balance", "steady_pressure"))
    elif binding.get("flow_ports"):
        expected_checks.add("duct_flow")
    if (not verification and read_case_config(work / "input-snapshot.json") != expected) or audit.get("mesh_sha256") != binding["mesh_sha256"]:
        raise ValueError("The returned OpenFOAM input differs from the submitted study.")
    if stage == "verify-problem1" and settings.get("copper_rise_reduction_percent") is not None:
        limit = junction_limit(settings, read_case_config(study / "baseline/audit.json"))
        if audit.get("temperature_limit_K") != limit:
            raise ValueError("The returned OpenFOAM junction limit differs from the accepted copper baseline.")
    if stage == "verify-problem2" and settings.get("budget_percent") is not None:
        if (audit.get("budget_mm3"), audit.get("V_design_parts_mm3")) != (
                settings["budget_mm3"], settings["design_parts_mm3"]):
            raise ValueError("The returned OpenFOAM verification used a different diamond budget.")
    iteration, peak, checks = audit.get("iteration"), audit.get("peak_K"), audit.get("checks")
    if (type(iteration) is not int or not start < iteration <= start + settings["iterations"]
            or audit.get("resume_from_iteration", 0) != resume_from
            or type(peak) not in (int, float) or not math.isfinite(peak) or peak <= 0 or not isinstance(checks, dict)
            or set(checks) != expected_checks
            or not all(type(value) is bool for value in checks.values())
            or audit.get("accepted") is not all(checks.values())):
        raise ValueError("The returned OpenFOAM audit is incomplete or inconsistent.")
    for region in binding["tags"]:
        field_dir = work / str(iteration) / region
        fields = ("T", "U", "p") if region == binding["air"] else ("T",)
        if not all((field_dir / name).is_file() for name in fields):
            raise ValueError(f"The returned OpenFOAM checkpoint is missing fields for {region}.")
        mesh = Path("constant") / region / "polyMesh"
        for name in set(MESH_FILES) - {"boundary"}:
            if file_hash(work / mesh / name) != file_hash(study / "mesh" / mesh / name):
                kind = "shared" if shared else "strict"
                raise ValueError(f"The returned {kind} mesh changed in region {region}.")
    if stage == "baseline" and not all((work / name).is_file() for name in ("wet-wall.csv", "frozen-wall.npz")):
        raise ValueError("The returned baseline is missing its frozen wall transfer.")
    if shared:
        from .colab_shared import verify_audit
        verify_audit(work, binding, expected, audit)
    if stage == "baseline" and (study/"continuation.json").is_file():
        from optimizer.cht.continuation import SOURCE_HASH, verify_restart_mesh
        from optimizer.cht.radiation_audit import recheck
        verify_restart_mesh(study, work, binding)
        lineage=read_case_config(study/"continuation.json")
        receipt=read_case_config(work/"system/continuation-receipt.json")
        if any(receipt.get(k)!=v for k,v in lineage.items()) or receipt.get("source_sha256")!=SOURCE_HASH:
            raise ValueError("The returned segment used different restart fields or conservative solver")
        audit["local_reaudit"] = recheck(study,work,binding,expected,audit)
    audit["source"] = "OpenFOAM v2512 · Colab"
    atomic_json(work / "audit.json", audit)
    return audit


def import_stage(root: Path, directory: Path, job: dict, stage: str, bundle: Path, validate_run) -> dict:
    identity = job["identity"]
    case, study = check_origin(root, job)
    if identity.get("scope") == "shared-verify":
        from .colab_verification import check_parents
        check_parents(case, study, job, stage)
    if identity.get("scope") == "shared-baseline":
        if stage != "baseline" or not study or file_hash(study/"operating.json") != job["operating_sha256"]:
            raise ValueError("Shared baseline identity or operating file changed.")
    run = stage in MODES
    publish_study = None if identity.get("scope") == "frozen" else study
    if identity.get("scope") == "frozen" and not run:
        raise ValueError("Only optimisation results belong to a frozen-baseline run.")
    if not run and (not study or stage not in CFD_STAGES):
        raise ValueError("Unexpected Colab return stage.")
    target = case / "results" / f"colab-{identity['job']}-{stage}" if run else study / stage
    receipt = {**identity, "stage": stage, "input": job["request"]["input"]["sha256"]}
    if not target.is_symlink() and (target / "colab-return.json").is_file():
        if read_case_config(target / "colab-return.json") == receipt:
            return describe_return(root, case, publish_study, stage, target)
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("The result destination is linked outside the original study.")
    if identity.get("scope") in ("shared-baseline", "shared-verify") and target.exists():
        raise ValueError("A different shared result appeared during the cloud run.")
    if target.exists() and (run or stage in job["accepted"]):
        raise ValueError(f"The original destination already contains a different accepted {stage} result.")
    with TemporaryDirectory(prefix=".colab-import-", dir=root) as scratch:
        staged = Path(scratch)
        unpack(bundle, staged, receipt)
        if run:
            summary_path = staged / f"summary_{stage}.json"
            summary = read_case_config(summary_path)
            if job.get("recipe_source") and (summary.get("recipe_variant") is not True
                    or summary.get("continuous_design", {}).get("sha256") != job["recipe_source"]):
                raise ValueError("The returned recipes do not match the submitted continuous design.")
            if summary.get("continuous_design") and file_hash(staged / f"continuous_{stage}.npz") != summary["continuous_design"]["sha256"]:
                raise ValueError("The returned continuous design fingerprint differs.")
            if summary.get("mode") != stage or not isinstance(summary.get("verified_final"), dict):
                raise ValueError("The returned optimisation does not contain a verified design.")
            if study and summary.get("baseline_transfer", {}).get("study_id") != study.name:
                raise ValueError("The returned optimisation belongs to a different baseline study.")
            config = read_case_config(staged / "config.json")
            if not study and sha256(json_bytes(freeze_config(config))).hexdigest() != job["problem_config"]:
                raise ValueError("The returned optimization configuration differs from the frozen input.")
            if study:
                if (study/"derived.json").is_file():
                    origin = read_case_config(study/"derived.json")
                    summary["baseline_transfer"].update(baseline_study_id=origin["baseline"],
                                                        baseline_audit_sha256=origin["audit_sha256"])
                frozen = job["records"]["config-snapshot.json"]
                settings = job["records"]["conditions.json"]
                if stage == "problem1" and settings.get("copper_rise_reduction_percent") is not None:
                    limit = junction_limit(settings, read_case_config(study / "baseline/audit.json"))
                    if (summary["verified_final"].get("K_j") != limit
                            or config["optimization"]["problem1"]["K_j"] != limit):
                        raise ValueError("The returned optimisation used a different relative junction limit.")
                if "composite_v_max" in frozen.get("optimization", {}):
                    if (diamond_controls(config.get("optimization", {})) != diamond_controls(frozen["optimization"])
                            or config.get("output", {}).get("quantize_levels") != frozen.get("output", {}).get("quantize_levels")):
                        raise ValueError("The returned material recipes differ from the frozen study.")
            if stage == "problem2":
                if study:
                    settings = job["records"]["conditions.json"]
                    budget = settings if settings.get("budget_percent") is not None else None
                else:
                    spec = config.get("optimization", {}).get("problem2", {}).get("V_budget")
                    budget = spec if isinstance(spec, dict) and "design_percent" in spec else None
                verified = summary["verified_final"]
                if budget is not None and (verified.get("V_budget_mm3"), verified.get("V_design_parts_mm3")) != (
                        budget["budget_mm3"], budget["design_parts_mm3"]):
                    raise ValueError("The returned optimization used a different diamond budget.")
            if not study and (directory / "input-wall.csv").is_file():
                shutil.copyfile(directory / "input-wall.csv", staged / "input-wall.csv")
                config["exterior"]["csv"] = (target / "input-wall.csv").relative_to(case).as_posix()
                atomic_json(staged / "config.json", config)
            summary["files"] = {key: (target / pattern.format(stage)).relative_to(case).as_posix()
                                for key, pattern in ARTIFACTS.items() if (staged / pattern.format(stage)).is_file()}
            summary["execution"] = {"location": "colab", "job": identity["job"], "study": identity["study"]}
            atomic_json(summary_path, summary)
            validate_run(summary_path, case / "config.json")
        else:
            check_cfd(stage, staged, study, job["records"], resume_from=identity.get("resume_from", 0))
        if study and "baseline" not in job["accepted"]:
            for name, data in job["records"].items():
                current = study / name
                if not current.is_file() or read_case_config(current) != data:
                    atomic_json(current, data)
        atomic_json(staged / "colab-return.json", receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        archived = target.with_name(f"{stage}-archive-{identity['job']}") if target.exists() else None
        if archived:
            if archived.exists() or archived.is_symlink():
                raise ValueError("The previous checkpoint is already archived.")
            target.rename(archived)
        try:
            staged.rename(target)
        except OSError:
            if archived and not target.exists():
                archived.rename(target)
            raise
    return describe_return(root, case, publish_study, stage, target)


def describe_return(root: Path, case: Path, study: Path | None, stage: str, target: Path) -> dict:
    path = target / (f"summary_{stage}.json" if stage in MODES else "audit.json")
    if study:
        if stage in MODES:
            summary = read_case_config(path)
            result = {**summary["verified_final"], "source": "Thego · Colab", "accepted": True,
                      "summary": path.relative_to(case).as_posix(), "peak_K": summary["verified_final"]["T_max"],
                      "replay": summary["baseline_transfer"]}
        else:
            result = read_case_config(path)
        stage_record(study, stage, result)
    return {"path": path.relative_to(root.resolve()).as_posix(), "project_id": ProjectStore(root).owner(case.name),
            "kind": "design" if stage in MODES else "checkpoint"}


def prepare_fields(root: Path, path: str) -> dict:
    audit = read_checkpoint(root, path)
    if not audit["has_fields"]:
        result = subprocess.run([pvpython(), "--no-mpi", "--disable-registry", str(POSTPROCESSOR),
                                 "checkpoint", str(root / path)], capture_output=True, text=True, timeout=300)
        if result.returncode:
            details = (result.stderr or result.stdout).strip().splitlines()
            raise ValueError("Could not prepare the CFD fields. " + (details[-1] if details else "ParaView failed."))
    return read_checkpoint(root, path)
