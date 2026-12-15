"""Bind a Gmsh 2.2 mother grid, its OpenFOAM subdivision and a STEP case."""
from __future__ import annotations

import csv
from functools import lru_cache
import gzip
import hashlib
from itertools import islice
import json
from pathlib import Path, PurePosixPath
import re
import tarfile

import numpy as np

from optimizer.cad_mesh import MAX_TETRAHEDRA, SOURCE, CadMesh, read_metadata
from optimizer.cad_setup import design_z_mask
from .foam_data import patches, regions

MESH_FILES = {"points", "faces", "owner", "neighbour", "boundary"}
MAX_ARCHIVE = 512 * 1024**2
MAX_EXTRACTED = 3 * 1024**3


def materials(path: Path) -> dict:
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    result = {}
    for row in rows:
        region = row["region"]
        if region in result or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", region):
            raise ValueError(f"Invalid or duplicate material region {region!r}.")
        values = {
            "name": row["material"], "power_W": float(row["power_W"] or 0),
            "k": [float(row[f"k{axis}_W_mK"]) for axis in "xyz"],
            "rho": float(row["rho_kg_m3"]), "cp": float(row["cp_J_kgK"]),
            "epsilon": float(row["emissivity_assumption"] or 0),
        }
        numbers = [values["power_W"], *values["k"], values["rho"], values["cp"], values["epsilon"]]
        if (not np.isfinite(numbers).all() or min(numbers[1:6]) <= 0 or numbers[0] < 0
                or not 0 <= numbers[-1] <= 1):
            raise ValueError(f"Invalid material properties for {region}.")
        result[region] = values
    return result


def unpack_mesh(source: Path, dest: Path) -> tuple[str, list[str]]:
    seen = set()
    total = 0
    with tarfile.open(source, mode="r|gz") as archive:
        for member in archive:
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts or member.issym() or member.islnk():
                raise ValueError("Unsafe entry in the OpenFOAM mesh bundle.")
            if not member.isfile() or relative.parts[:2] != ("case", "constant"):
                continue
            wanted = relative.parts == ("case", "constant", "regionProperties")
            wanted |= (len(relative.parts) == 5 and relative.parts[3] == "polyMesh"
                       and relative.name in MESH_FILES)
            if not wanted:
                continue
            total += member.size
            if relative in seen or total > MAX_EXTRACTED:
                raise ValueError("Duplicate or oversized OpenFOAM mesh bundle.")
            seen.add(relative)
            target = dest.joinpath(*relative.parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as payload, target.open("xb") as output:
                while chunk := payload.read(1024**2):
                    if b"#" in chunk:
                        raise ValueError("Strict mesh files must use literal ASCII data without OpenFOAM directives.")
                    output.write(chunk)
    air, solids = regions((dest / "constant/regionProperties").read_text())
    for name in (air, *solids):
        grid = dest / "constant" / name / "polyMesh"
        for item in MESH_FILES:
            if not (grid / item).is_file():
                raise ValueError(f"Missing {name}/polyMesh/{item}.")
    return air, solids


def read_mother(source: Path, tags: dict[str, int], air: str) -> tuple[CadMesh, dict[str, int]]:
    physical = {}
    with gzip.open(source, "rb") as msh:
        if msh.readline().strip() != b"$MeshFormat" or msh.readline().split()[:2] != [b"2.2", b"0"]:
            raise ValueError("Choose a Gmsh 2.2 ASCII mother mesh (.msh.gz).")
        for row in msh:
            if row.strip() == b"$PhysicalNames":
                for line in islice(msh, int(msh.readline())):
                    dim, tag, label = line.decode().strip().split(maxsplit=2)
                    if dim == "3":
                        physical[int(tag)] = label.strip('"')
            elif row.strip() == b"$Nodes":
                n = int(msh.readline())
                if not 4 <= n <= 4_000_000:
                    raise ValueError("Mother mesh node count is outside the supported range.")
                nodes = np.loadtxt(islice(msh, n), ndmin=2)
                if nodes.shape != (n, 4) or not np.isfinite(nodes).all():
                    raise ValueError("Invalid mother mesh points.")
            elif row.strip() == b"$Elements":
                n = int(msh.readline())
                if not 1 <= n <= 4_000_000:
                    raise ValueError("Mother mesh element count is outside the supported range.")
                cells, ids = [], []
                counts = dict.fromkeys(tags, 0)
                for line in islice(msh, n):
                    _, kind, ntags, *values = map(int, line.split())
                    if kind == 2:
                        continue
                    if kind != 4 or not ntags or len(values) != ntags + 4:
                        raise ValueError("The mother volume mesh must consist of named tetrahedra.")
                    name = physical[values[0]]
                    counts[name] += 1
                    if name != air:
                        ids.append(tags[name])
                        cells.append(values[ntags:])
                break
        else:
            raise ValueError("The mother mesh has no elements.")
    if not all(counts.values()) or len(cells) > MAX_TETRAHEDRA:
        raise ValueError(f"Mother mesh requires nonempty regions and at most {MAX_TETRAHEDRA:,} solid cells.")
    order = np.argsort(nodes[:, 0])
    keys = nodes[order, 0]
    letters = np.asarray(cells, dtype=np.int64)
    mapped = np.searchsorted(keys, letters)
    if len(np.unique(keys)) != len(keys) or (mapped >= len(keys)).any() or not np.array_equal(keys[mapped], letters):
        raise ValueError("The mother mesh references invalid node IDs.")
    used, local = np.unique(order[mapped], return_inverse=True)
    return CadMesh(nodes[used, 1:], local.reshape(-1, 4).astype(np.int32), np.asarray(ids)), counts


def _owner_count(path: Path) -> int:
    with path.open("rb") as stream:
        header = stream.read(4096)
    info = re.search(rb"\bnCells\s*:\s*(\d+)", header)
    if not info:
        raise ValueError(f"No cell count in {path.parent.parent.name}/owner header.")
    return int(info[1])


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def solid_volumes_mm3(grid: CadMesh, tags: dict[str, int], solids: list[str],
                      z_limits: tuple[tuple[str, float], ...] = ()) -> dict[str, float]:
    vertices = grid.points_mm[grid.tetrahedra]
    volume = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    if not np.all(np.isfinite(volume) & (volume > 0)):
        raise ValueError("The mother grid contains a degenerate tetrahedron.")
    by_tag = np.bincount(grid.entity, volume)
    volumes = {name: float(by_tag[tags[name]]) for name in solids}
    for name, limit in z_limits:
        cells = np.flatnonzero(grid.entity == tags[name])
        volumes[name] = float(volume[cells[design_z_mask(grid, cells, limit)]].sum())
    return volumes


@lru_cache(maxsize=16)
def stored_solid_volumes_mm3(path: Path, sha256: str, tags: tuple, solids: tuple,
                            z_limits: tuple[tuple[str, float], ...] = ()) -> dict[str, float]:
    return solid_volumes_mm3(CadMesh.open(path), dict(tags), solids, z_limits)


def bind(case: Path, dest: Path, archive: Path, mother: Path, table: Path | None = None) -> dict:
    metadata = read_metadata(case)
    source_hash = digest(case / SOURCE)
    if source_hash != metadata.get("sha256"):
        raise ValueError("The STEP bytes do not match the imported geometry metadata.")
    tags = {item["name"]: int(item["id"]) for item in metadata["solids"]}
    if len(tags) != len(metadata["solids"]):
        raise ValueError("The STEP model must use unique region names.")
    air, solids = unpack_mesh(archive, dest / "mesh")
    if set(tags) != {air, *solids}:
        raise ValueError("STEP names and OpenFOAM regions do not match.")
    catalogue = materials(table) if table is not None else None
    if catalogue is not None and set(catalogue) != set(tags):
        raise ValueError("The materials CSV must cover every bound region.")
    grid, counts = read_mother(mother, tags, air)
    constant = dest / "mesh/constant"
    hex_counts = {name: _owner_count(constant / name / "polyMesh/owner") for name in counts}
    if any(hex_counts[name] != 4 * counts[name] for name in counts):
        raise ValueError("Strict mesh is not a four-child subdivision of the mother grid.")
    air_boundary = patches(constant / air / "polyMesh/boundary")
    remote = [name for name, patch in air_boundary.items() if "sampleRegion" not in patch]
    ports = {"inlet", "outlet"}
    duct = len(remote) == 3 and ports.issubset(remote)
    if duct:
        farfield, = set(remote) - ports
        if any(int(air_boundary[name]["nFaces"]) <= 0 or air_boundary[name]["type"] != "patch" for name in ports):
            raise ValueError("Use nonempty inlet and outlet patches for the air duct.")
    elif len(remote) == 1:
        farfield, = remote
    else:
        raise ValueError("Use one far-field patch, or inlet, outlet and one exterior duct-wall patch.")
    np.savez_compressed(dest / "mother.npz", points_mm=grid.points_mm, tetrahedra=grid.tetrahedra, entity=grid.entity)
    state = {"air": air, "farfield": farfield, "solids": solids, "tags": tags,
             "hex_counts": hex_counts, "mother_counts": counts, "source_sha256": source_hash,
             "solid_volumes_mm3": solid_volumes_mm3(grid, tags, solids),
             "mesh_sha256": digest(archive), "mother_sha256": digest(mother)}
    if duct:
        state["flow_ports"] = ["inlet", "outlet"]
    if table is not None:
        state.update(materials=catalogue, materials_sha256=digest(table))
    (dest / "binding.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state
