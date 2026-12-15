"""Read the ASCII OpenFOAM mesh and the fields used for CHT transfer."""
from __future__ import annotations

from itertools import islice
from pathlib import Path
import re

import numpy as np


def patches(path: Path) -> dict[str, dict[str, str]]:
    content = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(), flags=re.S)
    return {name: dict(re.findall(r"(\w+)\s+([^;]+);", body))
            for name, body in re.findall(r"\b(\w+)\s*\{([^{}]+)\}", content.split("}", 1)[1])}


def regions(content: str) -> tuple[str, list[str]]:
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", content, flags=re.S)
    air = re.search(r"\bfluid\s*\(([^()]*)\)", text)
    solid = re.search(r"\bsolid\s*\(([^()]*)\)", text)
    if not air or not solid or len(air[1].split()) != 1:
        raise ValueError("The mesh must declare a single air region and its solid regions.")
    fluid, = air[1].split()
    solids = solid[1].split()
    names = [fluid, *solids]
    if not solids or len(set(names)) != len(names) or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", n) for n in names):
        raise ValueError("Invalid OpenFOAM region identifiers.")
    return fluid, solids


def mesh_list(path: Path, dtype=float) -> np.ndarray:
    data = path.read_bytes()
    match = re.search(rb"(?m)^\s*(\d+)\s*\(\s*\n", data)
    if not match or b"binary;" in data[:match.start()]:
        raise ValueError(f"Expected an ASCII OpenFOAM list in {path.name}.")
    payload = data[match.end():data.rfind(b")")].translate(bytes.maketrans(b"()", b"  "))
    array = np.fromstring(payload, sep=" ", dtype=dtype)
    n = int(match[1])
    if array.size % n:
        raise ValueError(f"Invalid list length in {path.name}.")
    return array.reshape(n, -1)


def boundary_quads(path: Path, first: int, count: int) -> np.ndarray:
    """Read the contiguous mesh boundary without retaining internal face data."""
    with path.open("rb") as source:
        for line in source:
            if line.strip().isdigit():
                size = int(line)
                if next(source).strip() != b"(" or first + count != size:
                    raise ValueError("The boundary is not a contiguous OpenFOAM face block.")
                break
        else:
            raise ValueError("The mesh faces have no ASCII list header.")
        raw = b"".join(islice(source, first, first + count))
    values = np.fromstring(raw.translate(bytes.maketrans(b"()", b"  ")), dtype=np.int64, sep=" ")
    if values.size != 5 * count or (values[::5] != 4).any():
        raise ValueError("Expected four vertices on every strict-mesh boundary face.")
    return values.reshape(-1, 5)[:, 1:]


def field_values(text: str, entry: str, count: int, width: int = 1) -> np.ndarray:
    key = re.escape(entry)
    uniform = re.search(rf"\b{key}\s+uniform\s+([^;]+);", text)
    if uniform:
        values = np.fromstring(uniform[1].translate(str.maketrans("()", "  ")), sep=" ")
        if values.size != width:
            raise ValueError(f"Invalid uniform field {entry}.")
        result = np.broadcast_to(values, (count, width))
    else:
        nonuniform = re.search(rf"\b{key}\s+nonuniform\s+(?:List<\w+>\s+)?(\d+)\s*\((.*?)\)\s*;", text, re.S)
        if not nonuniform or int(nonuniform[1]) != count:
            raise ValueError(f"Missing or incompatible field {entry}.")
        result = np.fromstring(nonuniform[2].translate(str.maketrans("()", "  ")), sep=" ").reshape(count, width)
    if not np.isfinite(result).all():
        raise ValueError(f"Non-finite values in {entry}.")
    return result[:, 0] if width == 1 else result


def patch_values(text: str, patch: str, count: int, width: int = 1) -> np.ndarray:
    block = re.search(rf"(?m)^\s*{re.escape(patch)}\s*\{{([^{{}}]*)\}}", text)
    if not block:
        raise ValueError(f"Missing OpenFOAM patch field {patch}.")
    return field_values(block[1], "value", count, width)
