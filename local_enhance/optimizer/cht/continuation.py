"""Prepare a steady conservative CFD segment from an immutable field manifest."""

from pathlib import Path
import hashlib
import re
import shutil
import subprocess
import tarfile

from .binding import MESH_FILES
from .foam_data import field_values, patches
from .solver import IMAGE

SOURCE_HASH = "c26313dd94098cc585c52c7428caf84f8185d58f3dfcefdfdc9e918facb87e76"
FLOW = ("U", "p", "p_rgh", "rho", "phi")
RAY_PROFILE = "fvDOM-symmetric-Gauss-Seidel-v1"
RAY_EQUATION = (
    "Ii { solver smoothSolver; smoother symGaussSeidel; nSweeps 2; "
    "tolerance 1e-8; relTol 0; maxIter 1000; }"
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def supports_continuation(binding):
    return binding.get("mesh_kind") != "shared-tet" and not binding.get("flow_ports")


def verify_restart_mesh(study, work, binding):
    for region in binding["tags"]:
        relative = Path("constant") / region / "polyMesh"
        for name in MESH_FILES - {"boundary"}:
            if digest(work / relative / name) != digest(
                study / "mesh" / relative / name
            ):
                raise ValueError(f"Different mesh at {region}/{name}")
        original = patches(study / "mesh" / relative / "boundary")
        returned = patches(work / relative / "boundary")
        if original.keys() != returned.keys() or any(
            any(
                v.get(k) != returned[n].get(k)
                for k in ("startFace", "nFaces", "sampleRegion", "samplePatch")
            )
            for n, v in original.items()
        ):
            raise ValueError(f"Different interface topology at {region}")


def field_boundary(data, mesh, width, name):
    section = data.partition("boundaryField")[2].strip()
    if (
        not section.startswith("{")
        or section.count("{") != section.count("}")
        or not re.search(r"}\s*(?://[^\n]*\s*)*$", section)
    ):
        raise ValueError(f"Incomplete boundary field at {name}")
    blocks = re.findall(r"(?m)^\s*([\w.-]+)\s*\{([^{}]*)\}", section)
    if len(blocks) != len(mesh) or set(dict(blocks)) != set(mesh):
        raise ValueError(f"Checkpoint patches differ at {name}")
    for patch, body in blocks:
        if not re.search(r"\btype\s+[\w:]+\s*;", body):
            raise ValueError(f"Missing boundary condition at {name}/{patch}")
        for entry in ("value", "refValue", "refGradient", "valueFraction"):
            if re.search(rf"\b{entry}\s+(?:uniform|nonuniform)\b", body):
                field_values(
                    body,
                    entry,
                    int(mesh[patch]["nFaces"]),
                    1 if entry == "valueFraction" else width,
                )


def direction_fields(checkpoint, air):
    radiation = (checkpoint / "constant" / air / "radiationProperties").read_text()
    if not re.search(r"radiationModel\s+fvDOM\s*;", radiation):
        raise ValueError("Unsupported radiation model for restart.")

    # The strict-grid generator uses one grey band on a three-dimensional mesh.
    def angular(key):
        match = re.search(rf"\b{key}\s+(\d+)\s*;", radiation)
        if not match or not 0 < int(match[1]) <= 64:
            raise ValueError(f"Invalid fvDOM {key}")
        return int(match[1])

    return {f"ILambda_{i}_0" for i in range(4 * angular("nPhi") * angular("nTheta"))}


def manifest(checkpoint, binding, snapshot, step, *, restore_radiation=True):
    air = binding["air"]
    fields = [f"{region}/T" for region in binding["tags"]] + [
        f"{air}/{name}" for name in FLOW
    ]
    fluid = checkpoint / str(step) / air
    boundaries = {
        region: patches(checkpoint / "constant" / region / "polyMesh/boundary")
        for region in binding["tags"]
    }
    if snapshot["conditions"]["radiation"] and restore_radiation:
        rays = direction_fields(checkpoint, air)
        found = {p.name for p in fluid.glob("ILambda_*")}
        if found != rays:
            raise ValueError(
                f"Incompatible fvDOM rays. Missing {sorted(rays - found)}, extra {sorted(found - rays)}"
            )
        fields.extend(f"{air}/{name}" for name in [*sorted(rays), "qr", "G", "qin"])
    result = {}
    for name in fields:
        path = checkpoint / str(step) / name
        region, field = name.split("/")
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing checkpoint field {name}")
        data = path.read_text()
        if re.search(r"(?m)^\s*#", data) or re.search(
            r"\b(?:codeStream|codedFixedValue|codedMixed)\b", data
        ):
            raise ValueError(
                f"Unsupported executable or external field directive at {name}"
            )
        expected_class = (
            "volVectorField"
            if field == "U"
            else "surfaceScalarField"
            if field == "phi"
            else "volScalarField"
        )
        if not re.search(rf"\bclass\s+{expected_class}\s*;", data):
            raise ValueError(f"Unexpected OpenFOAM field class at {name}")
        count = binding["hex_counts"][region]
        if field == "phi":
            # The first boundary face follows the internal face list.
            boundary = boundaries[air]
            count = min(int(p["startFace"]) for p in boundary.values())
        field_values(data, "internalField", count, 3 if field == "U" else 1)
        if (
            not re.search(rf"\bobject\s+{re.escape(field)}\s*;", data)
            or "boundaryField" not in data
        ):
            raise ValueError(f"Invalid checkpoint field header: {name}")
        field_boundary(data, boundaries[region], 3 if field == "U" else 1, name)
        result[name] = digest(path)
    return result


def execution_resources(target, ranks, warm, foam):
    """Check conservative minimums before compiling or starting the segment."""
    if foam:
        import os

        cores = (
            len(os.sched_getaffinity(0))
            if hasattr(os, "sched_getaffinity")
            else os.cpu_count()
        )
    else:
        query = subprocess.run(
            ["docker", "info", "--format", "{{.NCPU}}"],
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
        )
        cores = int(query.stdout.strip())
    if cores is not None and ranks > cores:
        raise ValueError(
            f"Requested {ranks} MPI ranks but the execution host has {cores} CPUs"
        )
    native_bytes = sum(p.stat().st_size for p in warm.rglob("*") if p.is_file())
    required = (4 if ranks > 1 else 2) * native_bytes
    available = shutil.disk_usage(target).free
    if available < required:
        raise ValueError(
            f"Insufficient space for checkpoint fields: need at least {required} bytes, have {available}"
        )
    return {
        "available_cpus": cores,
        "free_bytes_at_start": available,
        "minimum_field_bytes": required,
    }


def set_initial(target, warm, lineage, state, settings):
    """Preserve the solved patch temperatures while installing target radiation coupling."""
    air = state["air"]
    for name, hashed in lineage["fields"].items():
        source = warm / name
        if digest(source) != hashed:
            raise ValueError(f"Warm-start field changed: {name}")
        region, field = name.split("/")
        destination = target / "0" / name
        if field != "T":
            shutil.copyfile(source, destination)
            continue
        text = source.read_text()
        mesh = patches(target / "constant" / region / "polyMesh/boundary")

        def boundary(match):
            patch, body = match[1], match[2]
            if patch not in mesh or "sampleRegion" not in mesh[patch]:
                return match[0]
            if "turbulentTemperatureRadCoupledMixed" not in body:
                raise ValueError(f"Unexpected temperature interface {region}/{patch}")
            neighbour = mesh[patch]["sampleRegion"]
            own = "qr" if settings["radiation"] and region == air else "none"
            other = "qr" if settings["radiation"] and neighbour == air else "none"
            body = re.sub(r"\b(?:useImplicit|qr|qrNbr)\s+[^;{}]+;", "", body)
            return f"{patch}\n    {{\n        useImplicit true; qr {own}; qrNbr {other};\n{body}}}"

        text = re.sub(r"(?m)^\s*([\w.-]+)\s*\{([^{}]*)\}", boundary, text)
        destination.write_text(text)
    for region in state["tags"]:
        path = target / "system" / region / "fvSolution"
        text, n = re.subn(r"\bh\s+0\.(75|94)\s*;", "", path.read_text())
        if n != 1:
            raise ValueError(f"Expected one energy relaxation entry for {region}")
        if region == air and settings["radiation"]:
            text = re.sub(r'"ILambda\.\*"\s+0\.8\s*;', "", text)
            text = text.replace(
                "tolerance 1e-7; relTol 0.02; maxIter 100;",
                "tolerance 1e-8; relTol 0; maxIter 180;",
            )
            profile = lineage.get("radiation_transport_profile")
            if profile == RAY_PROFILE:
                template = "Ii { solver PBiCGStab; preconditioner DILU; tolerance 1e-8; relTol 0; maxIter 180; }"
                if text.count(template) != 1:
                    raise ValueError("Cannot identify the fvDOM linear solver settings")
                text = text.replace(template, RAY_EQUATION)
            elif profile:
                raise ValueError(f"Unrecognized fvDOM transport profile: {profile}")
        path.write_text(text)
    matrix = (
        "h { solver PBiCGStab; preconditioner { preconditioner GAMG; agglomerator algebraicPair; "
        "smoother DILUGaussSeidel; nVcycles 1; nPreSweeps 1; nPostSweeps 2; nCellsInCoarsestLevel 40; "
        "cacheAgglomeration true; } tolerance 1e-10; relTol 1e-5; maxIter 160; }"
    )
    for path in (target / "system/fvSolution", target / "system" / air / "fvSolution"):
        text, n = re.subn(r"\bh\s*\{[^{}]+\}", matrix, path.read_text(), count=1)
        if n != 1:
            raise ValueError(f"Missing energy matrix in {path.name}")
        path.write_text(text)
    if lineage["method"] == "continue" and settings["radiation"]:
        for name in ("radiationProperties", "boundaryRadiationProperties"):
            if (
                name in lineage.get("radiation_dictionaries", {})
                and digest(warm / name) != lineage["radiation_dictionaries"][name]
            ):
                raise ValueError(f"Frozen radiation dictionary changed: {name}")
            shutil.copyfile(warm / name, target / "constant" / air / name)
    if settings["radiation"] and lineage["method"] != "continue":
        props = target / "constant" / air / "radiationProperties"
        props.write_text(
            re.sub(r"solverFreq\s+\d+;", "solverFreq 1;", props.read_text())
        )
    ctl = target / "system/controlDict"
    ctl.write_text(
        ctl.read_text().replace(
            f"writeInterval {settings['iterations']};",
            f"writeInterval {lineage['save_every']};",
            1,
        )
        + "\nthegoExtraFlowCorrectors 3;\n"
    )


def executable(target, archive, foam):
    if digest(archive) != SOURCE_HASH:
        raise ValueError("Conservative solver source checksum mismatch")
    out = target / "bin" / "chtMultiRegionConservativeFoam"
    out.parent.mkdir()
    with tarfile.open(archive) as packed:
        packed.extractall(out.parent, filter="data")
    src = out.parent / "source" / "chtMultiRegionSimpleFoam"
    main = src / "chtMultiRegionSimpleFoam.C"
    code = main.read_text()
    if code.count("runTime.write();") != 1:
        raise ValueError("Cannot locate the conservative solver's checkpoint writer")
    main.write_text(
        code.replace(
            "runTime.write();",
            """if (runTime.value() + 0.5*runTime.deltaTValue() >= runTime.endTime().value())
        {
            runTime.writeNow();
        }
        else
        {
            runTime.write();
        }""",
        )
    )
    # Relative output also works when the host path has spaces.
    (src / "Make/files").write_text(
        "chtMultiRegionSimpleFoam.C\n\nEXE = ../../chtMultiRegionConservativeFoam\n"
    )
    build = 'foam=$1; shift; source "$foam" || exit 1; test "$WM_PROJECT_VERSION" = v2512 && wmake -j 2'
    if foam:
        cmd = ["/bin/bash", "-c", build, "thego", str(foam)]
    else:
        cmd = [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--mount",
            f"type=bind,source={out.parent.resolve()},target=/build",
            "-w",
            "/build/source/chtMultiRegionSimpleFoam",
            "--entrypoint",
            "/bin/bash",
            IMAGE,
            "-c",
            build,
            "thego",
            "/usr/lib/openfoam/openfoam2512/etc/bashrc",
        ]
    with (target / "build.log").open("wb") as log:
        rc = subprocess.run(
            cmd, cwd=src, stdout=log, stderr=subprocess.STDOUT, timeout=900
        )
    if rc.returncode or not out.is_file():
        raise ValueError(
            "Conservative solver build failed. "
            + (target / "build.log").read_text(errors="replace")[-1200:]
        )
    return out
