"""The steady CHT audit uses recorded iterations and requires independent evidence."""
from contextlib import nullcontext
from threading import Event

import pytest

from optimizer.cht import solver
from optimizer.cht.convergence import ResidualHistory, WINDOW
from optimizer.cht.duct import port_balance
from optimizer.cht.setup import CP_AIR, fluid


def solver_step(step, final=0.002, fields=("h", "p_rgh", "Ux", "Uy", "Uz")):
    return (f"Time = {step}\n" + "".join(
        f"  Solving for {field}, Initial residual = 0.001, Final residual = {final}, No Iterations 1\n"
        for field in fields
    ) + "ExecutionTime = 20 s\n").encode()


def test_residual_window_requires_every_completed_iteration_and_equation():
    log = ResidualHistory()
    for step in range(1, WINDOW):
        log.consume(solver_step(step))
    last = solver_step(WINDOW)
    log.consume(last[:-4])
    assert log.maximum(WINDOW) is None
    log.consume(last[-4:])
    assert log.maximum(WINDOW)["h_initial"] == 0.001
    assert max(log.maximum(WINDOW).values()) == 0.002
    log.consume(solver_step(WINDOW + 1, fields=("h", "p_rgh", "Ux", "Uy")))
    assert log.maximum(WINDOW + 1) is None


def test_mpi_reconstructs_final_fields_before_the_audit(tmp_path, monkeypatch):
    executable = tmp_path / "solver binary"
    executable.touch()

    class CompletedProcess:
        returncode = 0

        def poll(self):
            return self.returncode

    def run(command, stdout, stderr):
        script = command[-1]
        assert script.index("decomposePar -allRegions -time 0") < script.index("mpirun")
        assert "-np 6 '/case/solver binary' -parallel && exec reconstructPar -allRegions -latestTime" in script
        for step in range(1, WINDOW + 1):
            stdout.write(solver_step(step))
        stdout.write(f"Reconstructing fields\nTime = {WINDOW}\nEnd\n".encode())
        stdout.flush()
        return nullcontext(CompletedProcess())

    monkeypatch.setattr(solver.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(solver.subprocess, "Popen", run)
    outcome = solver.solve(tmp_path, {"materials": {"Chip": {"power_W": 20}}},
                           {"iterations": WINDOW}, Event(), lambda _: None,
                           ranks=6, executable=executable)
    assert outcome.iteration == WINDOW
    assert outcome.stop_reason == "iteration_limit"
    assert outcome.residuals["h_initial"] == 0.001


def write_samples(run, group, filename, rows):
    output = run / "postProcessing" / group / "0" / filename
    output.parent.mkdir(parents=True)
    output.write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))


def test_duct_heat_and_mass_accounting_uses_signed_port_fluxes():
    ambient, mass = 298.15, 0.0006
    # A warm exhaust transports sensible heat out. Net outward radiation is positive.
    balance = port_balance(-mass, mass, mass * 5, -0.4, 0.12, ambient)
    assert balance["port_direction_ok"] and balance["port_mass_error"] == 0
    assert balance["port_enthalpy_W"] == pytest.approx(CP_AIR * mass * 5)
    assert balance["port_diffusion_W"] > 0
    assert balance["port_heat_W"] == pytest.approx(balance["port_enthalpy_W"] + balance["port_diffusion_W"] + 0.12)
    # Unequal mass flows at ambient alone must not create a fictitious heat flow.
    leak = port_balance(-mass, 0.97 * mass, -0.03 * mass * ambient, 0., 0., ambient)
    assert leak["port_enthalpy_W"] == pytest.approx(0, abs=1e-12)
    assert leak["port_mass_error"] == pytest.approx(0.03)
    assert not port_balance(mass, -mass, 0, 0, 0, ambient)["port_direction_ok"]


@pytest.mark.parametrize("radiation", [False, True])
def test_duct_inlet_rate_and_radiation_surroundings(tmp_path, radiation):
    patches = {"inlet": {}, "outlet": {}, "ductWall": {}, "airToLid": {"sampleRegion": "lid"}}
    state = {"air": "air", "farfield": "ductWall", "flow_ports": ["inlet", "outlet"],
             "inlet_area_m2": 1.584e-4, "materials": {"lid": {"epsilon": 0.12}}}
    settings = {"gravity": [0, 0, -9.81], "radiation": radiation, "ambient_K": 298.15,
                "inlet_velocity_m_s": 3.048}
    fluid(tmp_path, patches, state, settings)
    fields = tmp_path / "0/air"
    assert "volumetricFlowRate 0.0004828032;" in (fields / "U").read_text()
    assert "outlet { type zeroGradient;" in (fields / "T").read_text()
    assert "outlet { type prghPressure;" in (fields / "p_rgh").read_text()
    assert (fields / "ductRoomT").is_file() == radiation
    assert (fields / "IDefault").read_text().count("T ductRoomT;") == (2 if radiation else 0)
    assert ("radiationModel fvDOM;" in (tmp_path / "constant/air/radiationProperties").read_text()) == radiation


@pytest.mark.parametrize("failing_check", [None, "steady_peaks", "energy_balance", "residuals"])
def test_final_audit_checks_actual_checkpoint_and_all_thresholds(tmp_path, monkeypatch, failing_check):
    end, limit = 107, 1200
    state = {"air": "Air", "materials": {"Chip": {"power_W": 1}}, "mesh_sha256": "mesh"}
    settings = {"iterations": limit, "monitors": ["Chip"], "radiation": True,
                "peak_tolerance_K": 0.5, "energy_tolerance": 0.025, "residual_tolerance": 0.003}
    write_samples(tmp_path, "Chip/peak_Chip", "fieldMinMax.dat", [
        (step, 329, 331 if step == end and failing_check == "steady_peaks" else 330)
        for step in range(1, end + 1)
    ])
    write_samples(tmp_path, "Air/thegoHeatSolid", "surfaceFieldValue.dat", [
        (step, 0.6 if step == 75 and failing_check == "energy_balance" else 0.75, -0.25)
        for step in range(5, end + 1, 5)
    ])
    write_samples(tmp_path, "Air/thegoHeatFar", "surfaceFieldValue.dat", [
        (step, -0.75, 0.25) for step in range(5, end + 1, 5)
    ])

    def transfer(study, case, iteration, state, settings):
        assert iteration == end
        return {"solid_out_W": 1, "farfield_out_W": 1}

    monkeypatch.setattr(solver, "transfer_wall", transfer)
    outcome = solver.SolveOutcome(end, "threshold_stop", {"h_initial": 0.004 if failing_check == "residuals" else 0.002})
    result = solver.audit(tmp_path, tmp_path, state, settings, outcome)
    assert result["iteration"] == end
    assert result["iteration_limit"] == limit
    assert result["accepted"] == (failing_check is None)
    assert {name for name, passed in result["checks"].items() if not passed} == (
        {failing_check} if failing_check else set()
    )
