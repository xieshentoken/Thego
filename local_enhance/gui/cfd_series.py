"""Compare separately accepted standalone grids. Only like-for-like runs get deltas."""
from pathlib import Path
import re

from fastapi import HTTPException, Request
from pydantic import Field

from optimizer.cht.cfd_setup import signature
from optimizer.cht.liquid_input import InputModel
from .cad_cases import case_folder
from .cases import CASE_LOCK, atomic_json, read_case_config
from .cases import require_workbench_origin
from .projects import ProjectStore


class Study(InputModel):
    current: str = Field(pattern="^[a-f0-9]{12}$")
    target: str = Field(pattern="^[a-f0-9]{12}$")


def results(study: Path, step, parts, active):
    binding = read_case_config(study/"binding.json")
    if binding.get("study_type") != "standalone" or binding["source_sha256"] != step:
        return None
    spec = read_case_config(study/"operating.json")
    draft = read_case_config(study/"setup.json")
    settings = read_case_config(study/"shared-config.json")["cad"]["parts"]
    path = study/"stages.json"
    stage = read_case_config(path).get("baseline", {}) if path.exists() else {}
    monitors = [k for k in binding["solids"] if settings[str(binding["tags"][k])].get("power_W")]
    accepted = (study/"mesh-accepted.json").is_file()
    row = dict(id=study.name, cells=sum(binding["cell_counts"].values()), mode=spec["mode"],
               watts=sum(x.get("power_W", 0) for x in spec["solids"].values()), monitors=monitors,
               status="running" if active == study else stage.get("status", "ready" if accepted else "review"),
               compatible=draft["parts_sha"] == parts, mesh=binding["mesh_sha256"],
               temperature_K=spec.get("ambient_K", spec.get("inlet_K")),
               flow=spec.get("flow_L_min", spec.get("inlet_velocity_m_s")))
    if row["status"] != "done":
        return row
    audit = read_case_config(study/"baseline/audit.json")
    snapshot = read_case_config(study/"baseline/input-snapshot.json")
    if (not audit.get("accepted") or not audit.get("checks") or not all(audit["checks"].values()) or
            not accepted or audit != stage.get("result") or audit.get("accepted_for_test") or
            audit.get("reference_only") or snapshot["operating"] != spec or
            snapshot["mesh_sha256"] != binding["mesh_sha256"] or audit["mesh_sha256"] != binding["mesh_sha256"]):
        return dict(row, status="unverified")
    physics = {k: v for k, v in spec.items() if k not in ("mesh", "notes")}
    group = signature([step, physics, snapshot["materials"], sorted(snapshot["conditions"]["monitors"])])
    return dict(row, group=group, peak_K=audit["peak_K"], pressure_Pa=audit.get("pressure_drop_Pa"),
                iteration=audit["iteration"], energy=max(audit["energy_error"].values()),
                y_plus=audit.get("wall_y_plus"))


def comparison(rows):
    previous = {}
    for row in sorted(rows, key=lambda r: r.get("cells", 0)):
        if "group" not in row:
            continue
        base = previous.get(row["group"])
        if base and base["cells"] < row["cells"] and base["mesh"] != row["mesh"]:
            change = (row["peak_K"] - base["peak_K"])
            row.update(compared_to=base["id"], delta_K=change, delta_percent=100*change/base["peak_K"])
            if base.get("pressure_Pa") and row.get("pressure_Pa") is not None:
                row["pressure_percent"] = 100*(row["pressure_Pa"] / base["pressure_Pa"] - 1)
        previous[row["group"]] = row
    return sorted(rows, key=lambda r: (r.get("group", ""), r.get("cells", 0)))


def install(router, workflow):
    @router.get("/{case}/setup/series")
    def series(case: str):
        folder = case_folder(workflow.root(), case)
        step = read_case_config(folder/"step.json")["sha256"]
        parts = signature(read_case_config(folder/"config.json")["cad"])
        rows = []
        root = folder/"cht-workflow"
        active = workflow.active
        for marker in root.glob("*/setup.json"):
            study = marker.parent
            if study.is_symlink() or marker.is_symlink() or not re.fullmatch("[a-f0-9]{12}", study.name):
                continue
            if not (study/"mesh-review.json").is_file():
                continue
            try:
                row = results(study, step, parts, active.study if active else None)
                if row:
                    rows.append(row)
            except (KeyError, TypeError, ValueError, OSError, HTTPException):
                rows.append(dict(id=study.name, status="incomplete"))
        return {"rows": comparison(rows)}

    @router.post("/{case}/setup/select")
    def select(case: str, body: Study, request: Request):
        require_workbench_origin(request)
        with workflow.lock, CASE_LOCK:
            folder = case_folder(workflow.root(), case)
            ProjectStore(workflow.root()).writable_case(case)
            current = workflow.current(folder)
            if workflow.busy() or workflow.regular_busy() or not current or current.name != body.current:
                raise HTTPException(409, "The active study changed or a job is running.")
            target = current.parent/body.target
            if target.is_symlink() or not (target/"mesh-review.json").is_file():
                raise HTTPException(409, "Select a reviewed CFD study.")
            binding = read_case_config(target/"binding.json")
            if (binding.get("study_type") != "standalone"
                    or binding["source_sha256"] != read_case_config(folder/"step.json")["sha256"]):
                raise HTTPException(409, "Standalone CFD requires the same STEP.")
            atomic_json(current.parent/"current.json", {"id": body.target})
            return {"id": body.target}
