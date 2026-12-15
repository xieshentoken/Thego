"""Restart eligibility and radiation audit use native fields and the new segment only."""

import json

import pytest

from gui.checkpoint_actions import (
    Launch,
    RadiationDraft,
    checkpoints,
    prepare,
    air_contacts,
    checkpoint_record,
    draft_path,
)
from gui.run_history import available_from_audit
from optimizer.cht.continuation import direction_fields, manifest
from optimizer.cht.radiation_audit import intensity_window


@pytest.fixture
def checkpoint(tmp_path):
    stage = tmp_path / "study/baseline"
    region = stage / "constant/air"
    region.mkdir(parents=True)
    (region / "radiationProperties").write_text(
        "radiationModel fvDOM; nTheta 1; nPhi 1; solverFreq 4;"
    )
    binding = {
        "tags": {"air": 1, "chip": 2},
        "air": "air",
        "hex_counts": {"air": 2, "chip": 2},
    }
    snap = {"conditions": {"radiation": True}, "materials": {"chip": {"power_W": 6}}}
    (stage.parent / "binding.json").write_text(json.dumps(binding))
    (stage / "input-snapshot.json").write_text(json.dumps(snap))
    (stage.parent / "continuation.json").write_text(
        json.dumps({"source_step": 129, "source_total": 200, "method": "continue"})
    )
    for name in binding["tags"]:
        mesh = stage / "constant" / name / "polyMesh"
        mesh.mkdir(parents=True)
        (mesh / "boundary").write_text(
            "FoamFile {version 2;} 1 ( wall { type wall; nFaces 1; startFace 1; } )"
        )
    for name in [
        "chip/T",
        *(
            "air/" + s
            for s in [
                "T",
                "U",
                "p",
                "p_rgh",
                "rho",
                "phi",
                "G",
                "qr",
                "qin",
                *direction_fields(stage, "air"),
            ]
        ),
    ]:
        target = stage / "100" / name
        target.parent.mkdir(exist_ok=True, parents=True)
        vector = target.name == "U"
        kind = (
            "volVectorField"
            if vector
            else "surfaceScalarField"
            if target.name == "phi"
            else "volScalarField"
        )
        val = "(0 0 0)" if vector else "1"
        target.write_text(
            f"FoamFile {{ class {kind}; object {target.name}; }}\ninternalField uniform {val};\n"
            f"boundaryField\n{{\nwall {{ type calculated; value uniform {val}; }}\n}}\n"
        )
    return stage, binding, snap


def test_manifest_requires_every_ray_but_new_radiation_can_initialize_it(checkpoint):
    stage, binding, snap = checkpoint
    assert len(manifest(stage, binding, snap, 100)) == 14
    (stage / "100/air/ILambda_2_0").unlink()
    with pytest.raises(ValueError, match="ILambda_2_0"):
        manifest(stage, binding, snap, 100)
    assert len(manifest(stage, binding, snap, 100, restore_radiation=False)) == 7


def test_only_air_contact_surfaces_require_emissivity(tmp_path):
    boundary = tmp_path / "mesh/constant/air/polyMesh/boundary"
    boundary.parent.mkdir(parents=True)
    boundary.write_text(
        "FoamFile {version 2;} 2 ( far { type patch; nFaces 2; startFace 3; } "
        "air_sink { type mappedWall; nFaces 1; startFace 5; sampleRegion sink; } )"
    )
    binding = {"air": "air", "farfield": "far", "solids": ["die", "sink"]}
    assert air_contacts(tmp_path, binding) == ["sink"]
    boundary.write_text(
        boundary.read_text().replace("sampleRegion sink", "sampleRegion deleted")
    )
    with pytest.raises(ValueError, match="air_sink"):
        air_contacts(tmp_path, binding)


def test_material_draft_distinguishes_explicit_zero_and_missing(tmp_path):
    checksum = "a" * 64
    draft = RadiationDraft(
        study="b" * 12,
        checkpoint="baseline",
        source_hash=checksum,
        source_step=1600,
        emissivity={"lid": 0.0},
        property_source="",
    )
    assert draft.emissivity == {"lid": 0.0}
    assert draft_path(tmp_path, draft.study, draft.checkpoint, checksum) != draft_path(
        tmp_path, draft.study, "baseline-archive-bb325833", checksum
    )


@pytest.mark.parametrize(
    "fault",
    [
        "missing flux",
        "truncated",
        "wrong patch",
        "non-finite boundary",
        "wrong internal size",
    ],
)
def test_manifest_rejects_damaged_native_fields(checkpoint, fault):
    stage, binding, snap = checkpoint
    path = stage / "100/air/phi"
    text = path.read_text()
    if fault == "missing flux":
        path.unlink()
    else:
        replacement = {
            "truncated": text.rstrip()[:-1],
            "wrong patch": text.replace("wall {", "unknown {"),
            "non-finite boundary": text.replace("value uniform 1", "value uniform nan"),
            "wrong internal size": text.replace(
                "internalField uniform 1",
                "internalField nonuniform List<scalar> 2 (1 1)",
            ),
        }[fault]
        path.write_text(replacement)
    with pytest.raises(ValueError):
        manifest(stage, binding, snap, 100)


def test_unaudited_save_counts_steps_without_inheriting_acceptance(checkpoint):
    stage, _, _ = checkpoint
    record, key = checkpoint_record(stage, 100)
    assert record["cumulative_iteration"] == 300 and record["accepted"] is False
    assert checkpoint_record(stage)[1] == key
    (stage / "audit.json").write_text(json.dumps({"iteration": 100, "accepted": True}))
    assert checkpoint_record(stage, 100)[1] != key


def test_interrupted_write_falls_back_to_previous_complete_time(checkpoint):
    stage, _, _ = checkpoint
    (stage / "101/air").mkdir(parents=True)
    record, key = checkpoint_record(stage)
    assert record["iteration"] == 100 and not record["accepted"]
    field = stage / "100/chip/T"
    field.write_text(field.read_text().replace("uniform 1;", "uniform 2;"))
    assert checkpoint_record(stage)[1] != key
    with pytest.raises(ValueError, match="Missing"):
        checkpoint_record(stage, 101)


def test_parallel_recovery_requires_every_rank_and_completed_iteration(
    checkpoint, monkeypatch
):
    from optimizer.cht import recovery

    stage, binding, snap = checkpoint
    (stage / "100").rename(stage / "saved-fixture")
    for rank, times in enumerate(((100, 101, 102), (100, 102))):
        for step in times:
            (stage / f"processor{rank}" / str(step)).mkdir(parents=True)
    (stage / "solver.log").write_text(
        "Time = 100\nExecutionTime = 20 s\nTime = 101\nExecutionTime = 21 s\nTime = 102\n"
    )

    def reconstruct(work, time, foam):
        assert time == 100
        (work / "saved-fixture").rename(work / str(time))

    monkeypatch.setattr(recovery, "reconstruct", reconstruct)
    monkeypatch.setattr(recovery, "transfer_wall", lambda *args, **kwargs: {})
    assert (
        recovery.latest_recoverable(
            stage, binding, snap["conditions"], 2, None, lambda _: None
        )
        == 100
    )


def test_recovered_converged_length_stays_unassessed(checkpoint, monkeypatch):
    from optimizer.cht import solver

    stage, binding, _ = checkpoint
    binding.update(materials={"chip": {"power_W": 6}}, mesh_sha256="example")
    monkeypatch.setattr(
        solver,
        "transfer_wall",
        lambda *args, **kwargs: {"solid_out_W": 6, "farfield_out_W": 6},
    )
    conditions = {
        "monitors": ["chip"],
        "radiation": True,
        "iterations": 300,
        "energy_tolerance": 0.025,
        "peak_tolerance_K": 0.5,
    }
    result = solver.audit(
        stage.parent,
        stage,
        binding,
        conditions,
        solver.SolveOutcome(100, "cancelled_checkpoint", None),
        allow_short_segment=True,
    )
    assert result["interruption_status"] == "cancelled"
    assert (
        result["window_energy_error"] is None
        and not any(result["checks"].values())
        and not result["accepted"]
    )


@pytest.mark.parametrize(
    "fault", ["none", "missed direction", "stale", "bad residual", "singular retry"]
)
def test_window_requires_every_direction_and_fresh_updates(checkpoint, fault):
    stage, _, _ = checkpoint
    rays = direction_fields(stage, "air")
    with (stage / "solver.log").open("w") as out:
        for step in range(1, 122):
            print(f"Time = {step}", file=out)
            if step % 4 == 0 and (fault != "stale" or step != 100):
                for ray in sorted(rays):
                    if (
                        ray == "ILambda_1_0"
                        and step == 56
                        and fault == "missed direction"
                    ):
                        continue
                    residual = (
                        "nan" if fault == "bad residual" and step == 16 else "1e-10"
                    )
                    print(
                        f"Solving for {ray}, Initial residual = 0.1, Final residual = {residual}, No Iterations 3",
                        file=out,
                    )
                    if fault == "singular retry" and step == 16:
                        print(f"Solving for {ray}:  solution singularity", file=out)
            print("ExecutionTime = 1 s", file=out)
    assert intensity_window(stage, "air", 100, rays)["passed"] == (fault == "none")


def test_short_segment_publishes_restartable_fields_without_passing_audit(
    checkpoint, monkeypatch
):
    from optimizer.cht import solver

    stage, binding, _ = checkpoint
    (stage / "100").rename(stage / "4")
    binding.update(materials={"chip": {"power_W": 6}}, mesh_sha256="example")
    transfer = {"solid_out_W": 6.0, "farfield_out_W": 6.0}
    monkeypatch.setattr(solver, "transfer_wall", lambda *args, **kwargs: transfer)
    settings = {
        "monitors": ["chip"],
        "radiation": True,
        "iterations": 4,
        "energy_tolerance": 0.025,
        "peak_tolerance_K": 0.5,
    }
    result = solver.audit(
        stage.parent,
        stage,
        binding,
        settings,
        solver.SolveOutcome(4, "iteration_limit", None),
        allow_short_segment=True,
    )
    assert result["accepted"] is False and not any(result["checks"].values())
    assert result["window_energy_error"] is None and result["peak_K"] == 1
    assert checkpoint_record(stage, 4)[0]["accepted"] is False

@pytest.mark.parametrize("unsupported", [{"flow_ports": {"inlet": "inlet", "outlet": "outlet"}},
                                         {"mesh_kind": "shared-tet"}])
def test_unsupported_mesh_keeps_audit_without_a_continuation_action(checkpoint, tmp_path, unsupported):
    from uuid import uuid4

    stage, binding, _ = checkpoint
    case = tmp_path / "case"
    study = case / "cht-workflow" / "abcdef123456"
    study.parent.mkdir(parents=True)
    stage.parent.rename(study)
    work = study / "baseline"
    (work / "audit.json").write_text(json.dumps({"iteration": 100, "accepted": False}))
    assert available_from_audit(work, 100)
    assert not available_from_audit(work, 101)
    (study / "binding.json").write_text(json.dumps({**binding, **unsupported}))
    assert not available_from_audit(work, 100)
    assert checkpoints(case) == []
    _, source_hash = checkpoint_record(work)
    request = Launch(study=study.name, checkpoint="baseline", source_hash=source_hash,
                     request_id=uuid4(), action="continue", location="local",
                     steps=1, save_every=1, runtime_limit_h=1)
    with pytest.raises(ValueError, match="strict mesh without inlet or outlet"):
        prepare(case, request)
    assert list(study.parent.iterdir()) == [study]
