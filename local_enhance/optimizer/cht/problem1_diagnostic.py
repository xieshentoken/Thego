"""Save the thermal fields already evaluated by a CHT Problem 1 attempt."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
import time
import uuid

import numpy as np

from optimizer.backend import Evaluation
from optimizer.config import Config
from optimizer.mma_driver import IterRecord, OptResult, TEMPERATURE_TOLERANCE_K

from .binding import digest

DIRECTORY = "problem1-diagnostic"
FEM_SOURCE = "Thego FEM · frozen OpenFOAM wall"


@dataclass
class SavedField:
    view: dict
    temperature: np.ndarray
    diamond: np.ndarray

    @classmethod
    def from_evaluation(cls, key, label, evaluation: Evaluation, **extra):
        return cls(
            {"key": key, "label": label, "kind": "fem", "source": FEM_SOURCE,
             "peak_K": evaluation.T_max, "T_KS_K": evaluation.T_ks,
             "V_dia_mm3": evaluation.V_dia * 1e9, **extra},
            evaluation.fields["T"].copy(),
            evaluation.fields["vd_phys"].copy(),
        )

    @classmethod
    def from_final(cls, summary, target: Path):
        final = summary["verified_final"]
        diamond, temperature = np.loadtxt(
            target / "vd_final_problem1.csv", delimiter=",", skiprows=1, usecols=(4, 5), ndmin=2,
        ).T
        return cls(
            {"key": "candidate", "label": "Final evaluated design", "kind": "fem", "source": FEM_SOURCE,
             "peak_K": final["T_max"], "T_KS_K": final["T_KS"], "V_dia_mm3": final["V_dia_mm3"]},
            temperature,
            diamond,
        )

    def write(self, folder: Path, cells: int) -> None:
        if (self.temperature.shape != (cells,) or not np.all(np.isfinite(self.temperature) & (self.temperature > 0))
                or self.diamond.shape != (cells,) or not np.all((self.diamond >= 0) & (self.diamond <= 1))):
            raise ValueError("The diagnostic thermal fields do not match the saved mother mesh.")
        np.savez_compressed(folder / (self.view["key"] + ".npz"), T=self.temperature, vd=self.diamond)


class Problem1Diagnostic:
    def __init__(self, case: Path, study: Path, cfg: Config, cells: int, baseline: dict, baseline_iteration: int,
                 workflow_test: bool):
        self.case, self.study, self.cfg, self.cells = case, study, cfg, cells
        self.baseline = baseline
        self.baseline_iteration = baseline_iteration
        self.workflow_test = workflow_test
        self.limit: float | None = None
        self.references: list[SavedField] = []
        self.candidate: SavedField | None = None
        self.candidate_rank = (float("inf"),) * 3

    def uniform(self, limit: float, fraction: float, copper: Evaluation, best: Evaluation) -> None:
        self.limit = limit
        levels = self.cfg["output"].get("quantize_levels")
        # Stage 0 can use the composite cap as its thermal bound even when the final grades are narrower.
        recipe_allowed = bool(self.cfg.allowed_fractions(fraction)) and (not levels or fraction in levels)
        uniform_label = "Best uniform fill" if recipe_allowed else "Best uniform thermal bound"
        self.references = [
            SavedField.from_evaluation("copper", "Pure copper FEM replay", copper, fraction=0.0),
            SavedField.from_evaluation("uniform", uniform_label, best,
                                       fraction=fraction, recipe_allowed=recipe_allowed),
        ]

    def iteration(self, record: IterRecord, evaluation: Evaluation) -> None:
        if self.limit is None or not np.isfinite(evaluation.T_max):
            return
        excess = evaluation.T_max - (self.limit + TEMPERATURE_TOLERANCE_K)
        rank = (max(0.0, excess), evaluation.V_dia, evaluation.T_max)
        if rank < self.candidate_rank and np.all(self.cfg.allowed_fractions(evaluation.vd_phys)):
            self.candidate = SavedField.from_evaluation("candidate", "Best recorded iteration", evaluation,
                                                        iteration=record.iter, phase=record.phase)
            self.candidate_rank = rank

    def precheck_failed(self, reason: str) -> None:
        if not self.references:
            return
        uniform = self.references[1].view
        status = "ks_margin" if uniform["peak_K"] <= self.limit else "precheck_unmet"
        self._publish(status, reason.splitlines()[0], uniform["peak_K"], self.references,
                      stop_reason="ks_smoothing_margin" if status == "ks_margin" else "uniform_fill_above_limit")

    def final_failed(self, summary: dict, target: Path, result: OptResult) -> None:
        final = summary["verified_final"]
        reason = {
            "iteration_limit": "The iteration limit was reached.",
            "converged": "The optimisation converged.",
            "endpoint_search": "The discrete insert search finished.",
            "uniform_recipe": "The uniform recipe was evaluated.",
        }.get(result.stop_reason, "The optimisation finished.")
        if final["T_max"] > self.limit + TEMPERATURE_TOLERANCE_K:
            reason += " The final design exceeded the peak junction temperature limit."
        if not final["local_fraction"]["within_bounds"]:
            reason += " The final design exceeded the local recipe limits."
        candidate = self.candidate or SavedField.from_final(summary, target)
        path = (target / "summary_problem1.json").relative_to(self.case).as_posix()
        history = [{"iter": r.iter, "phase": r.phase, "T_max_K": r.T_max, "T_KS_K": r.T_KS,
                    "V_dia_mm3": r.V_dia_mm3} for r in result.history]
        self._publish("final_unmet", reason, final["T_max"], [*self.references, candidate],
                      stop_reason=result.stop_reason or "final_constraint",
                      original_run=f"cases/{self.case.name}/{path}", iterations=history)

    def _publish(self, status: str, reason: str, peak: float, fields: list[SavedField], **detail) -> None:
        folder = self.study / DIRECTORY
        mother = self.study / "mother.npz"
        if self.study.is_symlink() or folder.is_symlink() or mother.is_symlink():
            raise ValueError("The diagnostic archive and mother mesh must use the original study paths.")
        folder.mkdir(exist_ok=True)
        generation = uuid.uuid4().hex
        manifest = {
            "version": 1, "generation": generation, "status": status, "reason": reason,
            "case": self.case.name, "study": self.study.name,
            "temperature_limit_K": self.limit, "peak_K": peak, "over_limit_K": max(0.0, peak - self.limit),
            "baseline_iteration": self.baseline_iteration, "workflow_test": self.workflow_test,
            "baseline_accepted": self.baseline["accepted"], "recorded_at": time.time(),
            "mother_sha256": digest(mother), "views": [field.view for field in fields], **detail,
        }
        with tempfile.TemporaryDirectory(prefix=".publish-", dir=folder) as temp:
            staging = Path(temp)
            snapshots = staging / generation
            snapshots.mkdir()
            (snapshots / "config.json").write_text(json.dumps(self.cfg.raw, allow_nan=False), encoding="utf-8")
            for field in fields:
                field.write(snapshots, self.cells)
            pointer = staging / "manifest.json"
            pointer.write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf-8")
            # The previous generation remains readable until the manifest points at complete new fields.
            snapshots.rename(folder / generation)
            pointer.replace(folder / pointer.name)
