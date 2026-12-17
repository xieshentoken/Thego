"""Shared-grid mesh preparation, thermal audits and CHT job stages."""
from __future__ import annotations

import json
import re
from pathlib import Path
import shutil
import sys
import time
import uuid

import numpy as np

from .coolant import check_range, delta_h, property_at
from .binding import digest
from .convergence import ResidualHistory, STOP_FILE
from .foam_data import field_values, mesh_list, patch_values, patches
from .shared_setup import (ORTHO, RANKS, SAMPLE_INTERVAL, WINDOW, WRITE_INTERVAL, control, decompose,
                           region_properties, set_fluid, set_solid)
from .air_setup import conductivity, set_air
from .operating_input import fluid_region, uses_ports
from .setup import CP_AIR, store
from optimizer.cad_fem import SIGMA
from .shared_mesh import area, audit_mesh, labels, require, tetrahedra, triangle_faces
from .shared_runtime import foam, process
from .shared_restart import SaveWindow, SavedIteration, salvage, validate_fields
from .solid_properties import check_temperature, solid_thermo


def put(path, value):
    temp = path.with_name("." + path.name + ".pending")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def clone(source, target):
    # APFS clones are independent files. Retain a portable copy on other filesystems.
    if sys.platform == "darwin":
        import subprocess
        subprocess.run(["/bin/cp", "-c", "-p", "-R", "-P", str(source), str(target)], check=True)
    elif source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copy2(source, target)


def partition(mesh, mapping):
    constant = mesh / "constant"
    ranks = labels(constant, "cellDecomposition").copy()
    owners = labels(constant / "polyMesh", "owner")
    neighbours = labels(constant / "polyMesh", "neighbour")
    zone = np.full(len(ranks), -1, dtype=np.int32)
    regions = {}
    for i, name in enumerate(mapping.region_tags):
        address = labels(constant / name / "polyMesh", "cellRegionAddressing")
        regions[name] = address
        zone[address] = i
    require((zone >= 0).all() and set(ranks.tolist()) == set(range(RANKS)), "Invalid global Scotch partition.")
    left = owners[:len(neighbours)]
    boundary = zone[left] != zone[neighbours]
    left, right = left[boundary], neighbours[boundary]
    while np.any(ranks[left] != ranks[right]):
        np.minimum.at(ranks, left, ranks[right])
        np.minimum.at(ranks, right, ranks[left])
    for name, address in regions.items():
        data = "\n".join(map(str, ranks[address]))
        store(mesh, f"constant/{name}/polyMesh/cellDecomposition", f"{len(address)}\n(\n{data}\n)", "labelList")
        decompose(mesh, name)
    return np.bincount(ranks).tolist()


def fluid_geometry(mesh, fluid):
    poly = mesh / "constant" / fluid / "polyMesh"
    points = mesh_list(poly / "points")
    faces = triangle_faces(poly)
    owner = labels(poly, "owner")
    cells = tetrahedra(faces, owner, labels(poly, "neighbour"))
    centers = points[cells].mean(axis=1)
    result = {}
    for name, definition in patches(poly / "boundary").items():
        first, count = int(definition["startFace"]), int(definition["nFaces"])
        if not count:
            continue
        ids = slice(first, first + count)
        triangles = points[faces[ids]]
        weights = area(points, faces[ids])
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]) / (2 * weights[:, None])
        distance = np.einsum("ij,ij->i", normals, triangles.mean(axis=1) - centers[owner[ids]])
        require((distance > 0).all(), f"{name}: face normals do not point out of the owner cell.")
        result[name] = dict(area=weights, distance=distance, owners=owner[ids])
    return result


def native_mesh_ready(mesh):
    log = mesh / "log.partition"
    return ((mesh / "mesh-mm.msh").is_file() and (mesh / "constant/cellDecomposition").is_file()
            and log.is_file() and re.search(r"(?m)^End\s*$", log.read_text()) is not None)


def prepare_shared(case, study, cancel, progress):
    meta, regions = read(case / "step.json"), read(study / "regions.json")
    spec = read(study / "operating.json")
    fluid = fluid_region(spec)
    ports = uses_ports(spec)
    mesh = study / "mesh"
    worker = [sys.executable, "-m", "optimizer.cht.shared_mesh_worker"]
    app_root = Path(__file__).resolve().parents[2]
    if not native_mesh_ready(mesh):
        progress("Generating conformal STEP mesh")
        process([*worker, str(case / "source.step"), str(study)], study / "mesh-worker.log",
                cancel, 900, cwd=app_root)
        mesh.mkdir()
        (study / "mesh-mm.msh").replace(mesh / "mesh-mm.msh")
        control(mesh, 0, 0)
        store(mesh, "system/fvSchemes", ORTHO)
        store(mesh, "system/fvSolution", "solvers {}")
        decompose(mesh)
        region_properties(mesh, regions, fluid)
        progress("Converting OpenFOAM mesh and checking addressing")
        foam(mesh, """gmshToFoam mesh-mm.msh > log.gmshToFoam 2>&1 &&
            transformPoints -scale '(0.001 0.001 0.001)' > log.transformPoints 2>&1 &&
            splitMeshRegions -cellZonesOnly -overwrite > log.splitMeshRegions 2>&1 &&
            checkMesh -constant -allRegions -allTopology > log.checkMesh 2>&1 &&
            decomposePar -constant -no-fields -cellDist > log.partition 2>&1 ||
            { for run_log in log.gmshToFoam log.transformPoints log.splitMeshRegions log.checkMesh log.partition;
              do if test -f "$run_log"; then tail -15 "$run_log"; fi; done; exit 1; }""", "mesh.log", cancel, 900)
    progress("Auditing shared tetrahedral cells and wet-wall faces")
    source = mesh / "mesh-mm.msh"
    inventory = study / "gmsh-inventory.npz"
    # Gmsh initializes an OpenMP runtime. Keep it out of GUI request and job threads.
    process([*worker, "--inventory", str(source), str(inventory)], study / "mesh-inventory.log",
            cancel, 300, cwd=app_root)
    if spec.get("circuits") or spec.get("mesh", {}).get("family","tet") != "tet":
        from .block_grid import audit_blocks
        state, checks = audit_blocks(study, meta, regions, spec, fluid, ports)
        put(study/"binding.json", state)
        put(study/"mesh-audit.json", checks)
        return state
    mapping = audit_mesh(source, mesh / "constant", fluid, inventory=inventory)
    require(mapping.region_tags == {key: value["physical"] for key, value in regions.items()},
            "Mesh region identity differs from the confirmed operating file.")
    checks = (mesh / "log.checkMesh").read_text()
    require(not re.search(r"\*\*\*.*(?:negative volume|zero volume|illegal faces|incorrectly oriented)", checks, re.I),
            "OpenFOAM rejected mesh geometry. See log.checkMesh.")
    mapping.save(study / "mother.npz")
    ranks = 1 if mapping.report["cells"] < 100_000 else RANKS
    counts = partition(mesh, mapping) if ranks > 1 else [mapping.report["cells"]]
    wet_meta, wall_arrays = [], {}
    geometries = fluid_geometry(mesh, fluid)
    for item in mapping.wet:
        wet_meta.append({"patch": item.name, "solid": item.solid, "solid_patch": item.solid_patch})
        geo = geometries[item.name]
        require(np.allclose(geo["area"], item.area, atol=1e-15, rtol=1e-10), "Wet-wall areas changed.")
        wall_arrays.update({item.name + "_" + key: value for key, value in {
            **geo, "faces": item.vertices, "solid_order": item.solid_order}.items()})
    port_area = {}
    for port in (("inlet", "outlet") if ports else ()):
        port_area[port] = float(geometries[port]["area"].sum())
        wall_arrays[port + "_area"] = geometries[port]["area"]
    if not ports:
        wall_arrays["farfield_area"] = geometries["farfield"]["area"]
    np.savez_compressed(study / "wet-addressing.npz", **wall_arrays)
    stamp = digest(mesh / "mesh-mm.msh")
    volumes = {name: data["volume_m3"] * 1e9 for name, data in mapping.report["regions"].items()}
    cell_counts = {name: data["cells"] for name, data in mapping.report["regions"].items()}
    state = dict(mesh_kind="shared-tet", source_sha256=meta["sha256"], mesh_sha256=stamp,
                 cooling_mode=spec["mode"], has_ports=ports, ranks=ranks,
                 virtual_fluid=bool(regions[fluid].get("virtual")),
                 mother_sha256=digest(study / "mother.npz"), tags=mapping.region_tags,
                 solids=[name for name in regions if name != fluid], air=fluid,
                 cell_counts=cell_counts, mother_counts={name: count for name, count in cell_counts.items() if name != fluid},
                 solid_volumes_mm3={name: val for name, val in volumes.items() if name != fluid},
                 wet=wet_meta, port_area_m2=port_area, fluid_label=spec["fluid_label"], names=regions)
    put(study / "mesh-audit.json", {**mapping.report, "ranks": counts, "port_area_m2": port_area,
                                   "native_mesh_check_warnings": re.findall(r"(?m)^Failed .*mesh checks\.$", checks)})
    put(study / "binding.json", state)
    for folder in mesh.glob("processor[0-9]*"):
        if folder.is_dir() and re.fullmatch(r"processor\d+", folder.name):
            shutil.rmtree(folder)
    return state


def sample_series(root, group, prefix, peak=False, minimum=False):
    history = {}
    for path in sorted((root / "postProcessing" / group / prefix).glob("*/*.dat")):
        for line in path.read_text().splitlines(keepends=True):
            if not line.endswith("\n") or line.startswith("#") or not line.strip():
                continue
            fields = line.split()
            try:
                if peak and (len(fields) == 3 or (len(fields) == 4 and fields[1] == "T")):
                    history[int(float(fields[0]))] = float(fields[-2 if minimum else -1])
                elif not peak and len(fields) >= 2:
                    history[int(float(fields[0]))] = float(fields[-1])
            except ValueError:
                continue
    return history


def convergence(root, monitors, spec, state, power, settings, history, end, *, start=0):
    # v2512 uses the absolute time index for timeStep writes, even after a restart.
    # A checkpoint at 222 produces its first new monitor row at 230.
    end_sample = end // SAMPLE_INTERVAL * SAMPLE_INTERVAL
    if end - start < WINDOW or end_sample - WINDOW + SAMPLE_INTERVAL <= start:
        return None
    fluid = state["air"]
    ports = state["has_ports"]
    radiation = settings["radiation"]
    sources = {"wet": sample_series(root, fluid, "wetHeat")}
    if spec.get("coolant_models"):
        for bound in ("min","max"):
            samples = sample_series(root,fluid,"peak_"+fluid,True,bound=="min")
            check_range(spec,np.asarray(list(samples.values())))
            sources[bound] = samples
    if ports:
        for i, _ in enumerate(spec.get("circuits", []), 2):
            for key in ("inlet_bulk","outlet_bulk","inlet_mass","outlet_mass","inlet_pressure","outlet_pressure","wetHeat"):
                component = f"c{i}_{key}"
                sources[component] = sample_series(root, f"coolant{i}",component)
        sources.update({f"{port}_{metric}": sample_series(root, fluid, f"{port}_{metric}")
                        for port in ("inlet", "outlet") for metric in ("bulk", "mass", "pressure")})
    else:
        sources["far"] = sample_series(root, fluid, "farHeat")
    if radiation:
        sources["wet_rad"] = sample_series(root, fluid, "wetRadiation")
        sources["far_rad"] = sample_series(root, fluid, "farRadiation")
    for name in state.get("solids", []):
        models = spec.get("solids", {}).get(state["names"][name]["name"], {}).get("thermal_models")
        if models:
            for minimum in (True, False):
                samples = sample_series(root, name, "peak_"+name, True, minimum)
                if not samples or max(samples) < end_sample:
                    return None
                check_temperature(name, models, list(samples.values()))
    chips = {name: sample_series(root, name, "peak_" + name, True) for name in monitors}
    times = list(range(end_sample - WINDOW + SAMPLE_INTERVAL, end_sample + 1, SAMPLE_INTERVAL))
    if any(any(t not in samples for t in times) for samples in (*sources.values(), *chips.values())):
        return None
    res = history.maximum(end, WINDOW)

    def data(key):
        return np.array([sources[key][t] for t in times])

    wet = data("wet") - (data("wet_rad") if radiation else 0.0)
    other, checks, loops = {}, {}, {}
    if ports:
        tin, tout = data("inlet_bulk"), data("outlet_bulk")
        inflow, outflow = -data("inlet_mass"), data("outlet_mass")
        expected = spec["density_kg_m3"] * spec["flow_L_min"] / 60000 if fluid == "coolant" else float(inflow[-1])
        if expected <= 0:
            return None
        mass_error = float(np.max(np.abs(inflow - outflow)) / expected)
        if fluid == "coolant":
            mass_error = max(mass_error, float(np.max(np.abs(inflow - expected)) / expected))
        q = outflow * (delta_h(spec,tout,tin) if fluid=="coolant" else CP_AIR*(tout-tin))
        pressure = data("inlet_pressure") - data("outlet_pressure")
        pressure_drift = float(np.ptp(pressure) / max(abs(pressure[-1]), 1))
        checks.update(steady_pressure=bool((fluid != "coolant" or pressure[-1] > 0) and pressure_drift <= 0.01),
                      mass_balance=bool(mass_error <= 0.002 and np.all(outflow > 0)))
        other.update(pressure_drop_Pa=float(pressure[-1]), pressure_relative_drift=pressure_drift,
                     mass_relative_error=mass_error)
        if spec.get("circuits"):
            loops["coolant"] = float(np.max(abs(wet-q)) / power)
        for i, circuit in enumerate(spec.get("circuits", []),2):
            prefix = f"c{i}_"
            incoming, outgoing = -data(prefix+"inlet_mass"), data(prefix+"outlet_mass")
            required = circuit["density_kg_m3"]*circuit["flow_L_min"]/60000
            imbalance = float(max(np.max(abs(incoming-outgoing)),np.max(abs(incoming-required)))/required)
            dp = data(prefix+"inlet_pressure")-data(prefix+"outlet_pressure")
            drift = float(np.ptp(dp)/max(abs(dp[-1]),1))
            checks["steady_pressure"] &= bool(dp[-1]>0 and drift<=.01)
            checks["mass_balance"] &= bool(imbalance<=.002 and np.all(outgoing>0))
            other["pressure_relative_drift"] = max(other["pressure_relative_drift"],drift)
            other["mass_relative_error"] = max(other["mass_relative_error"],imbalance)
            stream = outgoing*circuit["cp_J_kgK"]*(data(prefix+"outlet_bulk")-data(prefix+"inlet_bulk"))
            surface = data(prefix+"wetHeat")
            loops[f"coolant{i}"] = float(np.max(abs(surface-stream))/power)
            wet += surface
            q += stream
    else:
        q = -data("far") + (data("far_rad") if radiation else 0.0)
    peaks = {name: max(records[t] for t in times) - min(records[t] for t in times) for name, records in chips.items()}
    errors = {"wet_window": float(np.max(abs(wet - power)) / power),
              "outlet_window" if ports else "farfield_window": float(np.max(abs(q - power)) / power)}
    errors.update(loops)
    checks.update(steady_peaks=max(peaks.values()) <= settings["peak_tolerance_K"],
                  energy_balance=max(errors.values()) <= settings["energy_tolerance"],
                  residuals=res is not None and max(res.values()) <= settings["residual_tolerance"])
    if not all(np.isfinite([*peaks.values(), *errors.values(), *other.values()])):
        return None
    return dict(checks=checks, end_sample=times[-1], window=[times[0], times[-1]],
                peak_drift_K=peaks, energy_error=errors, maximum_residuals=res, **other)


def native_solve(target, spec, state, settings, start, stop, cancel, progress, verify=False, *, runner=foam, window=None):
    history = ResidualHistory()
    deadline = settings["runtime_limit_h"] * 3600
    checked = start
    stop_requested = False
    stable_pressure_since = None
    log = target / "solver.log"
    output_cursor = 0
    power = sum(value["power_W"] for value in state["materials"].values())

    def collect():
        nonlocal checked, stop_requested, stable_pressure_since, output_cursor
        with log.open("rb") as stream:
            stream.seek(output_cursor)
            history.consume(stream.read())
            output_cursor = stream.tell()
        at = history.iteration
        if runner is not foam and at > 0 and at != getattr(collect, "last", 0):
            collect.last = at
            progress(f"OpenFOAM iteration {at}")
        if window and at > start and not stop_requested and window.request(target, progress):
            return
        if at // SAMPLE_INTERVAL * SAMPLE_INTERVAL <= checked or at - start < WINDOW:
            return
        report = convergence(target, settings["monitors"], spec, state, power, settings, history, at, start=start)
        if report is None:
            return
        checked = report["end_sample"]
        pressure_ready = True
        if state["has_ports"]:
            if not report["checks"]["steady_pressure"]:
                stable_pressure_since = None
                pressure_ready = False
            else:
                if stable_pressure_since is None:
                    stable_pressure_since = checked
                # Confirm a second pressure window before asking the solver to write and stop.
                pressure_ready = checked - stable_pressure_since >= WINDOW
        if not stop_requested and at < stop and pressure_ready and all(report["checks"].values()):
            (target / STOP_FILE).touch()
            stop_requested = True
            progress(f"Converged through iteration {at}. Reconstructing the solution.")

    app = "./bin/chtMultiRegionLiquidFoam" if verify else "chtMultiRegionSimpleFoam"
    ranks = state.get("ranks", RANKS)
    command = app if ranks == 1 else (
        f"decomposePar -allRegions -time {start} > log.decomposePar 2>&1 || "
        "{ tail -38 log.decomposePar; exit 1; }\n"
        f"mpirun --allow-run-as-root --mca btl_vader_single_copy_mechanism none -np {ranks} {app} -parallel && "
        "reconstructPar -allRegions -latestTime")
    try:
        runner(target, command, "solver.log", cancel, window.seconds if window else deadline, collect)
    except TimeoutError:
        if window and not cancel.is_set():
            salvage(target, state, spec, start, history.iteration, runner, cancel, progress)
        raise
    collect()
    at = history.iteration
    require(start < at <= stop and (target / str(at) / state["air"] / "U").is_file(),
            "The native solver did not reconstruct a usable terminal checkpoint.")
    if window and window.requested and at < stop:
        raise SavedIteration(at)
    terminal = convergence(target, settings["monitors"], spec, state, power, settings, history, at, start=start)
    require(terminal is not None, "Convergence monitors did not record a complete terminal evaluation window.")
    return at, ("threshold_stop" if stop_requested and at < stop else "iteration_limit"), terminal


def wet_audit(study, target, stamp, state, spec):
    if spec.get("circuits"):
        report, loops = {}, {}
        for region, loop in zip([state["air"],*state["extra_fluids"]], [spec,*spec["circuits"]],strict=True):
            local = {**state, "air":region, "wet":[p for p in state["wet"] if p["fluid"]==region]}
            patches, values = wet_audit(study,target,stamp,local, {**loop,"mode":"liquid","circuits":[]})
            report.update(patches)
            loops[region] = {**values,"wet_W":sum(v["native_W"] for v in patches.values())}
        return report, dict(circuits=loops,boundary_heat_W=sum(v["boundary_heat_W"] for v in loops.values()),
                            mass_flow_kg_s={k:v["mass_flow_kg_s"] for k,v in loops.items()})
    snapshot = target / str(stamp)
    region = state["air"]
    folder = snapshot / region
    liquid = spec["mode"] == "liquid"
    cp = spec["cp_J_kgK"] if liquid else CP_AIR
    q = (folder / "wallHeatFlux").read_text()
    qr = (folder / "qr").read_text() if spec["mode"] == "radiation" else None
    tw = (folder / "T").read_text()
    if liquid and spec.get("coolant_models"):
        check_range(spec,field_values(tw,"internalField",state["cell_counts"][region]))
    alpha_file = folder / "alphat"
    alpha = alpha_file.read_text() if alpha_file.is_file() else None
    arrays = dict(faces=[], areas=[], h=[], tref=[])
    report, remote = {}, {}
    with np.load(study / "wet-addressing.npz", allow_pickle=False) as saved:
        if state["has_ports"]:
            phi, p = ((folder / name).read_text() for name in ("phi", "p"))
            mass_flow, enthalpy, temperatures, pressures = {}, {}, {}, {}
            inlet = spec["inlet_K"] if liquid else spec["ambient_K"]
            for name in ("inlet", "outlet"):
                suffix = region.removeprefix("coolant") if liquid else ""
                weights = saved[name + suffix + "_area"]
                n = len(weights)
                flux = patch_values(phi, name, n)
                temperature = patch_values(tw, name, n)
                pressures[name] = float(np.average(patch_values(p, name, n), weights=weights))
                mass_flow[name] = float(flux.sum())
                require(abs(mass_flow[name]) > 0, f"{name}: zero native mass flow.")
                temperatures[name] = float(flux @ temperature / mass_flow[name])
                enthalpy[name] = float(flux @ delta_h(spec,temperature,inlet)) if liquid else float(cp * flux @ (temperature - inlet))
            remote.update(pressure_drop_Pa=pressures["inlet"] - pressures["outlet"], mass_flow_kg_s=mass_flow,
                          outlet_K=temperatures["outlet"], boundary_heat_W=sum(enthalpy.values()))
        else:
            far = saved["farfield_area"]
            conv = float(-far @ patch_values(q, "farfield", len(far)))
            rad = float(far @ patch_values(qr, "farfield", len(far))) if qr else 0.0
            remote.update(farfield_convection_W=conv, farfield_radiation_W=rad, boundary_heat_W=conv+rad)
        for spec_patch in state["wet"]:
            name = spec_patch["patch"]
            weights = saved[name + "_area"]
            n = len(weights)
            convection, t = patch_values(q, name, n), patch_values(tw, name, n)
            radiation = -patch_values(qr, name, n) if qr else np.zeros(n)
            turbulent = patch_values(alpha, name, n) if alpha else 0
            k = property_at(spec,"k",t) if liquid else conductivity(t)
            if liquid:
                cp = property_at(spec,"cp",t)
            h = (k + cp * turbulent) / saved[name + "_distance"]
            if qr:
                emissivity = state["materials"][spec_patch["solid"]]["epsilon"]
                h = h + 4 * emissivity * SIGMA * t**3
            require(np.isfinite(h).all() and (h > 0).all(), f"{name}: invalid wall transfer conductance.")
            vals = convection + radiation
            ref = t - vals / h
            equivalent = h * (t - ref)
            require(np.allclose(weights * equivalent, weights * vals, rtol=1e-10, atol=1e-10),
                    f"{name}: the frozen boundary did not reproduce native wall heat.")
            if state.get("mesh_kind") != "standalone-block":
                arrays["faces"].append(saved[name + "_faces"])
            arrays["areas"].append(weights)
            arrays["h"].append(h)
            arrays["tref"].append(ref)
            report[name] = dict(faces=n, area_m2=float(weights.sum()), native_W=float(weights @ vals),
                                convection_W=float(weights @ convection), radiation_W=float(weights @ radiation),
                                transferred_W=float(weights @ equivalent))
    if state.get("mesh_kind") == "standalone-block":
        return report, remote
    frozen = {key: np.concatenate(items) for key, items in arrays.items()}
    faces_out = frozen.pop("faces")
    np.savez_compressed(target / "frozen-wall.npz", wall_faces=faces_out, **frozen)
    if target.name == "baseline":
        with np.load(study / "mother.npz", allow_pickle=False) as mesh:
            centers = mesh["points_mm"][faces_out].mean(axis=1) * 1e-3
        np.savetxt(target / "wet-wall.csv", np.column_stack((centers, frozen["h"], frozen["tref"])),
                   delimiter=",", fmt="%.12g", header="x,y,z,h,Tref", comments="")
    return report, remote


def baseline(case, study, state, settings, cancel, progress, *, runner=foam, resume_from=0):
    target = study / "baseline"
    if target.exists():
        target.rename(study / ("baseline-attempt-" + uuid.uuid4().hex[:8]))
    target.mkdir()
    mesh = study / "mesh"
    clone(mesh / "constant", target / "constant")
    clone(mesh / "system", target / "system")
    spec = read(study / "operating.json")
    fluid = state["air"]
    liquid = fluid == "coolant"
    wet = (set_fluid(target, spec, state["port_area_m2"]["inlet"]) if liquid
           else set_air(target, spec, state, settings))
    extra_walls = []
    for i, loop in enumerate(spec.get("circuits", []), 2):
        region = f"coolant{i}"
        boundary = target / "constant" / region / "polyMesh/boundary"
        boundary.write_text(re.sub(rf"\b(inlet|outlet){i}\b", r"\1", boundary.read_text()))
        extra_walls.append(set_fluid(target, {**loop, "regime":"laminar"}, state["port_area_m2"][f"inlet{i}"], region))
    relaxed = set(settings.get("relaxed_sources", state["solids"]))
    for name in state["solids"]:
        factor = settings.get("source_h_relaxation", 1.0) if name in relaxed else 1.0
        set_solid(target, name, state["materials"][name], settings["ambient_K"],
                  spec["cp_J_kgK"] if liquid else CP_AIR, fluid=fluid, forced=liquid,
                  radiation=settings["radiation"], source_h_relaxation=factor)
    temperature_regions = list(settings["monitors"])
    varying = any(material.get("thermal_models") for material in spec["solids"].values())
    if varying or extra_walls:
        # The implicit v2512 enthalpy matrix assumes compatible h(T) on both
        # sides. Use temperature coupling where solid heat capacities differ.
        store(target, "system/fvSolution", "coupledEnergyField false; solvers {}")
        for region in [fluid, *state.get("extra_fluids", []), *state["solids"]]:
            path = target / "0" / region / "T"
            path.write_text(path.read_text().replace("useImplicit true;", "useImplicit false;"))
    for name in state["solids"]:
        models = spec["solids"][state["names"][name]["name"]].get("thermal_models")
        if models:
            store(target, f"constant/{name}/thermophysicalProperties", solid_thermo(state["materials"][name], models))
        elif varying:
            path = target / "constant" / name / "thermophysicalProperties"
            path.write_text(re.sub(r"\bCp\s+[^;]+;", f"Cp {state['materials'][name]['cp']};", path.read_text()))
        if models:
            if name not in temperature_regions:
                temperature_regions.append(name)
    if resume_from:
        source = study / "restart"
        validate_fields(source, target, state, spec, resume_from)
        clone(source, target / str(resume_from))
    stop = resume_from + settings["iterations"] // WRITE_INTERVAL * WRITE_INTERVAL
    control(target, resume_from, stop, temperature_regions, wet, fluid=fluid, has_ports=state["has_ports"],
            circuits=extra_walls, near_wall=liquid and spec["regime"] != "laminar" and bool(state.get("requires_review")),
            radiation=settings["radiation"])
    put(target / "input-snapshot.json", {"mesh_sha256": state["mesh_sha256"], "operating": spec,
                                        "conditions": settings, "materials": state["materials"]})
    progress(f"Resuming OpenFOAM v2512 from iteration {resume_from}" if resume_from else "OpenFOAM v2512 running")
    window = None
    if runner is not foam and hasattr(cancel, "deadline"):
        window = SaveWindow(settings["runtime_limit_h"] * 3600, cancel.deadline)
    stamp, reason, monitors = native_solve(target, spec, state, settings, resume_from, stop, cancel, progress,
                                          runner=runner, window=window)
    result = audit_checkpoint(study, target, stamp, stop, reason, monitors, state, settings, spec, progress)
    if resume_from:
        result["resume_from_iteration"] = resume_from
    put(target / "audit.json", result)
    return result


def audit_checkpoint(study, target, stamp, stop, reason, monitors, state, settings, spec, progress):
    progress("Auditing wet-wall heat and checkpoint")
    wall, outlet = wet_audit(study, target, stamp, state, spec)
    chip = {}
    for name in settings["monitors"]:
        text = (target / str(stamp) / name / "T").read_text()
        chip[name] = float(field_values(text, "internalField", state["cell_counts"][name]).max())
    for name in state.get("solids", []):
        models = spec.get("solids", {}).get(state["names"][name]["name"], {}).get("thermal_models")
        if models:
            t = field_values((target/str(stamp)/name/"T").read_text(), "internalField", state["cell_counts"][name])
            check_temperature(name, models, t)
    if spec.get("regime") in ("SST", "kEpsilon") and state.get("requires_review") and target.name == "baseline":
        path = target / str(stamp) / state["air"] / "yPlus"
        require(path.is_file(), "Missing near-wall yPlus field.")
        yplus = path.read_text()
        with np.load(study/"wet-addressing.npz", allow_pickle=False) as data:
            values = np.concatenate([patch_values(yplus, p["patch"], len(data[p["patch"]+"_area"])) for p in state["wet"]])
        require(np.all(np.isfinite(values)) and (values >= 0).all(), "Invalid near-wall yPlus field.")
        outlet["wall_y_plus"] = dict(min=float(values.min()), median=float(np.median(values)), max=float(values.max()))
    hot = max(chip, key=chip.get)
    power = sum(material["power_W"] for material in state["materials"].values())
    wet_W = sum(item["native_W"] for item in wall.values())
    error = {**monitors["energy_error"], "wet_terminal": abs(wet_W - power) / power,
             "boundary_terminal": abs(outlet["boundary_heat_W"] - power) / power}
    for region, circuit in outlet.get("circuits", {}).items():
        error[region+"_terminal"] = abs(circuit["wet_W"]-circuit["boundary_heat_W"])/power
    checks = {**monitors["checks"]}
    checks["energy_balance"] = max(error.values()) <= settings["energy_tolerance"]
    result = dict(**{key: value for key, value in monitors.items() if key not in ("checks", "energy_error", "pressure_drop_Pa")},
                  **outlet, peak_K=chip[hot], peak_region=state["names"][hot]["name"], region=hot,
                  iteration=stamp, iteration_limit=stop, source="OpenFOAM v2512", mesh_sha256=state["mesh_sha256"],
                  input_power_W=power, solid_out_W=wet_W, farfield_out_W=outlet["boundary_heat_W"],
                  convection_W=sum(item["convection_W"] for item in wall.values()),
                  radiation_W=sum(item["radiation_W"] for item in wall.values()),
                  stop_reason=reason, energy_error=error, window_energy_error=max(monitors["energy_error"].values()),
                  checks=checks, accepted=all(checks.values()), wet_wall=wall)
    return result



def snapshot_conductivity(study, design, mode, state, settings, staged, checkpoint_volume):
    """Read the result on the exact saved Thego grid and reorder by identities."""
    from optimizer.cad_mesh import CadMesh
    from .shared_mesh import volume

    source = study / "mother.npz"
    shared = CadMesh.open(source)
    result = CadMesh.open(design / "cad_mesh.npz")
    require(np.array_equal(result.entity, shared.entity) and
            np.array_equal(result.points_mm, shared.points_mm) and
            np.array_equal(result.tetrahedra, shared.tetrahedra), "The optimiser used a different solid grid.")
    require(digest(source) == state["mother_sha256"], "The common solid mesh changed after binding.")
    rows = np.loadtxt(design / f"vd_final_{mode}.csv", delimiter=",", skiprows=1, usecols=(0, 1, 2, 3, 4, 6))
    xyz = shared.points_mm * 1e-3
    centers = xyz[shared.tetrahedra].mean(axis=1)
    require(rows.shape == (len(centers), 6) and np.isfinite(rows).all() and
            np.allclose(rows[:, :3], centers, rtol=1e-8, atol=1e-11),
            "Material rows do not identify the saved FEM elements.")
    require(((rows[:, 4] >= 0) & (rows[:, 4] <= 1) & (rows[:, 5] > 0)).all(),
            "Final FEM cells require a diamond fraction in [0, 1] and positive conductivity.")
    original_volume = native_volume = 0.0
    provenance = {}
    with np.load(source, allow_pickle=False) as mapping:
        for name in settings["design"]:
            address = mapping[f"native_{name}"]
            n = state["cell_counts"][name]
            require(len(address) == n == len(np.unique(address)) and (shared.entity[address] == state["tags"][name]).all(),
                    f"{name}: invalid shared native cell addressing.")
            tet = volume(xyz, shared.tetrahedra[address])
            native = checkpoint_volume(name)
            values = rows[address, 4]
            original_volume += float(tet @ values)
            native_volume += float(native @ values)
            material = rows[address, 5]
            staged(name, material)
            provenance[name] = {"cells": n, "k_min_W_mK": float(material.min()), "k_max_W_mK": float(material.max())}
    require(np.isclose(original_volume, native_volume, atol=1e-15, rtol=1e-9),
            "The material volume changed on the identical native grid.")
    return {"mother_diamond_mm3": original_volume * 1e9, "strict_diamond_mm3": native_volume * 1e9,
            "conductivity_writeback": provenance}


def native_volumes(target, name):
    from .shared_mesh import volume

    poly = target / "constant" / name / "polyMesh"
    points = mesh_list(poly / "points")
    cells = tetrahedra(triangle_faces(poly), labels(poly, "owner"), labels(poly, "neighbour"))
    return volume(points, cells)


def compile_solver(study, cancel, progress, *, runner=foam):
    directory = study / "native"
    executable = directory / "chtMultiRegionLiquidFoam"
    if executable.is_file():
        return executable
    directory.mkdir(exist_ok=True)
    sources = ["build.sh", "read_design_alpha.H"]
    if runner is not foam and sys.platform == "linux":
        sources.append("face_map.py")
    for name in sources:
        shutil.copy2(Path(__file__).with_name("native") / name, directory / name)
    progress("Building the v2512 solver with early design-field registration")
    if runner is foam:
        foam(directory, "bash /build/build.sh", "build.log", cancel, 600, mount="/build")
    else:
        runner(directory, "bash ./build.sh", "build.log", cancel, 600)
    require(executable.is_file(), "Native build did not produce the shared-grid solver.")
    return executable


def verify(case, study, stage, state, settings, completed, cancel, progress, *, runner=foam):
    from .shared_setup import mapped_fields

    mode = stage.removeprefix("verify-")
    base = completed["baseline"]
    previous = completed[mode]
    start = base["iteration"]
    source = study / "baseline"
    target = study / stage
    if target.exists():
        target.rename(study / (stage + "-attempt-" + uuid.uuid4().hex[:8]))
    target.mkdir()
    for name in ("constant", "system", str(start)):
        clone(source / name, target / name)
    spec = read(study / "operating.json")
    design = (case / previous["summary"]).resolve().parent
    require(design.is_relative_to(case.resolve()), "The design output is outside the case.")
    progress("Writing Thego conductivity to the shared OpenFOAM cells")
    mapped = snapshot_conductivity(
        study, design, mode, state, settings,
        lambda name, values: mapped_fields(target, start, name, values, spec.get("cp_J_kgK", CP_AIR)),
        lambda name: native_volumes(source, name),
    )
    require(np.isclose(mapped["strict_diamond_mm3"], previous["V_dia_mm3"], rtol=1e-8, atol=1e-8),
            "The mapped diamond volume differs from the final Design result.")
    executable = compile_solver(study, cancel, progress, runner=runner)
    (target / "bin").mkdir()
    clone(executable, target / "bin" / executable.name)
    put(target / "input-snapshot.json", {"mesh_sha256": state["mesh_sha256"], "baseline_iteration": start,
                                        "source_design": previous["summary"], "writeback": mapped,
                                        "solver_sha256": digest(executable)})
    stop = (start + settings["iterations"]) // WRITE_INTERVAL * WRITE_INTERVAL
    control(target, start, stop, settings["monitors"], [patch["patch"] for patch in state["wet"]],
            fluid=state["air"], has_ports=state["has_ports"], radiation=settings["radiation"])
    if runner is not foam and sys.platform == "linux":
        from .linux_partition import prepare
        execution = prepare(target, state, cancel, progress)
        state = dict(state, ranks=execution["ranks"])
        snapshot = target / "input-snapshot.json"
        put(snapshot, dict(read(snapshot), execution=execution))
    progress(f"OpenFOAM v2512 running · {state['ranks']} MPI ranks")
    stamp, reason, monitors = native_solve(target, spec, state, settings, start, stop, cancel, progress,
                                          verify=True, runner=runner)
    return finish_verification(study, target, stamp, stop, reason, monitors, state, settings, spec,
                               progress, mapped, mode, previous, base)


def finish_verification(study, target, stamp, stop, reason, monitors, state, settings, spec,
                        progress, mapped, mode, previous, base):
    """Run identical physical and design checks on live or reconstructed verification fields."""
    start = base["iteration"]
    result = audit_checkpoint(study, target, stamp, stop, reason, monitors, state, settings, spec, progress)
    for name in settings["design"]:
        text = (target / str(stamp) / name / "betavSolid").read_text()
        initial = (target / str(start) / name / "betavSolid").read_text()
        n = state["cell_counts"][name]
        require(np.allclose(field_values(text, "internalField", n), field_values(initial, "internalField", n),
                            rtol=1e-10, atol=0), f"{name}: native conductivity differs from the writeback.")
        needle = ("Registered designAlpha for " + name).encode()
        with (target / "solver.log").open("rb") as log:
            require(any(needle in line for line in log), f"{name}: writeback field was not registered.")
    limit = previous["K_j"] if mode == "problem1" else previous["V_budget_mm3"]
    check = result["peak_K"] <= limit if mode == "problem1" else mapped["strict_diamond_mm3"] <= limit * (1 + 1e-6)
    result.update(**mapped, cooling_from_baseline_K=base["peak_K"] - result["peak_K"],
                  constraint_satisfied=check if result["accepted"] else None)
    if "V_design_parts_mm3" in previous:
        result["V_design_parts_mm3"] = previous["V_design_parts_mm3"]
    result["temperature_limit_K" if mode == "problem1" else "budget_mm3"] = limit
    put(target / "audit.json", result)
    return result


def archive_fields(case, study, stage, result, cancel, progress):
    from os import environ

    target = study / stage
    candidates = [environ.get("THEGO_PVPYTHON"), shutil.which("pvpython"),
                  *map(str, sorted(Path("/Applications").glob("ParaView-*.app/Contents/bin/pvpython"), reverse=True))]
    program = next((value for value in candidates if value and Path(value).is_file()), None)
    path = target / "audit.json"
    archive = target / "visualization-v1"
    if program is None:
        raise ValueError("Install or configure pvpython to archive the OpenFOAM checkpoint.")
    progress("Exporting this checkpoint’s fields, streamlines and ports")
    tool = Path(__file__).resolve().parents[2] / "postprocess/cht_vtk.py"
    process([program, "--no-mpi", "--disable-registry", str(tool), "checkpoint", str(path)],
            target / "visualization.log", cancel, 600)
    manifest = read(archive / "manifest.json")
    bound = read(study / "binding.json")
    expected = {"inlet", "outlet"} if bound["has_ports"] else set()
    require(set(port["kind"] for port in manifest["ports"]) == expected and
            manifest["step"] == result["iteration"] and (not expected or manifest["flow"]["curves"] > 0),
            "The reconstructed fields do not match the flow boundary setup.")
    result["checkpoint"] = str(path.relative_to(case))
    result["visualization"] = {"streamlines": manifest["flow"]["curves"], "ports": manifest["ports"]}
    put(path, result)
    return result
