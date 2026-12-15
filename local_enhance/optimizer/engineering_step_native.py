"""Retain the imported CAD geometry outside the tetrahedral material domain."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from .cad_mesh import SOURCE
from .config import ConfigError

_TIMEOUT_S = 180
_PRODUCT = re.compile(r"(PRODUCT\()'([^']*)'\s*,\s*'\2'")
_REFERENCE_OR_LITERAL = re.compile(r"'(?:[^']|'')*'|#(\d+)")


def native_regions(case: Path, output: Path, regions: dict[int, bool | float]) -> list[dict]:
    """Run Open CASCADE outside the server process and return native body volumes."""
    source = case / SOURCE
    arguments = [sys.executable, "-m", __name__, str(source), str(output), json.dumps(regions)]
    try:
        worker = subprocess.run(arguments, cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, errors="replace", timeout=_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise ConfigError(f"STEP preservation of native CAD exceeded {_TIMEOUT_S} seconds.") from exc
    if worker.returncode:
        detail = worker.stderr.strip().splitlines()
        reason = detail[-1] if detail else f"exit code {worker.returncode}"
        raise ConfigError(f"STEP preservation of native CAD failed: {reason}")
    try:
        return json.loads(worker.stdout.splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise ConfigError("STEP preservation returned no native body information.") from exc


def append_native_records(stream, native: Path, first_record: int, regions: list[dict]) -> None:
    """Append independently rooted AP214 records, rebasing only STEP entity references."""
    document = native.read_text(encoding="ascii")
    _, _, contents = document.partition("\nDATA;\n")
    data, _, _ = contents.rpartition("\nENDSEC;")
    products = iter(["Thego_Native_Assembly", *(region["solid_id"] for region in regions)]
                    if len(regions) > 1 else [regions[0]["solid_id"]])

    def rename(match):
        label = next(products)
        return f"{match[1]}'{label}','{label}'"

    try:
        data = _PRODUCT.sub(rename, data)
    except StopIteration as exc:
        raise ConfigError("The native STEP product count changed during export.") from exc
    if not data or next(products, None) is not None:
        raise ConfigError("The native STEP assembly is missing one or more products.")

    def rebase(match):
        return f"#{first_record + int(match[1])}" if match[1] is not None else match[0]

    stream.write(_REFERENCE_OR_LITERAL.sub(rebase, data))
    stream.write("\n")


def _export(source: Path, output: Path, regions: dict[str, bool | float]) -> list[dict]:
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("native-material-geometry")
        gmsh.model.occ.importShapes(str(source), highestDimOnly=True, format="step")
        gmsh.model.occ.synchronize()
        original = gmsh.model.getEntities(3)
        names = {}
        for dim, tag in original:
            policy = regions[str(tag)]
            if policy is False:
                gmsh.model.occ.remove([(dim, tag)], recursive=True)
                continue
            if policy is True:
                names[tag] = (tag, f"P{tag:03d}_Native", False)
                continue
            x0, y0, z0, x1, y1, _ = gmsh.model.getBoundingBox(dim, tag)
            box = gmsh.model.occ.addBox(x0 - 1.0, y0 - 1.0, z0 - 1.0, x1 - x0 + 2.0, y1 - y0 + 2.0,
                                      policy - z0 + 1.0)
            upper, _ = gmsh.model.occ.cut([(dim, tag)], [(3, box)])
            if not upper or any(d != 3 for d, _ in upper):
                raise ValueError(f"source part {tag} has no native solid above its design plane")
            for index, (_, shape) in enumerate(upper, 1):
                names[shape] = (tag, f"P{tag:03d}_NativeMatrix{index:04d}", True)
        gmsh.model.occ.synchronize()
        bodies = []
        for dim, tag in gmsh.model.getEntities(3):
            source_part, name, matrix = names[tag]
            volume = gmsh.model.occ.getMass(dim, tag)
            if volume <= 0:
                raise ValueError(f"native body {name} has no positive volume")
            bodies.append({"solid_id": name, "source_part_id": source_part, "matrix": matrix, "volume_mm3": volume})
        if bodies:
            gmsh.write(str(output))
        return bodies
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    print(json.dumps(_export(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]))))
