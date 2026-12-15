"""Read bounded, appended Thego VTU CellData. Never run a reader on imported files."""

import base64
import xml.etree.ElementTree as ET
import zlib

import numpy as np

from .analyzer_mesh import Volume, split_faces
from .shared_mesh import require

TYPES = {"Float32": "<f4", "Float64": "<f8", "Int64": "<i8", "Int32": "<i4", "UInt8": "u1"}
TET = np.array([[0, 2, 1], [1, 2, 3], [0, 3, 2], [0, 1, 3]])
HEX = np.array([[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]])


def _decode(buf, offset, size):
    """VTK encodes the compressor header and the concatenated blocks separately."""
    require(0 <= offset < len(buf) and size <= 256 << 20, "VTU array too large or missing.")
    data = memoryview(buf)[offset:]
    header = base64.b64decode(data[:16], validate=True)
    blocks, chunk, last = map(int, np.frombuffer(header, dtype="<u4", count=3))
    require(
        0 < blocks <= 65536
        and 0 < chunk <= 1 << 20
        and 0 <= last <= chunk
        and (blocks - 1) * chunk + (last or chunk) == size,
        "Wrong VTU buffer length.",
    )
    hdr = ((blocks + 3) * 4 + 2) // 3 * 4
    lengths = np.frombuffer(base64.b64decode(data[:hdr], validate=True), dtype="<u4", count=blocks + 3)[3:]
    total = int(lengths.sum())
    require(0 < total <= 256 << 20, "Invalid compressed VTU block sizes.")
    raw = memoryview(base64.b64decode(data[hdr : hdr + (total + 2) // 3 * 4], validate=True))
    require(len(raw) == total, "Short VTU array.")
    out = bytearray(size)
    src = dst = 0
    for i, length in enumerate(lengths.tolist()):
        expected = chunk if i < blocks - 1 else (last or chunk)
        decoder = zlib.decompressobj()
        try:
            part = decoder.decompress(raw[src : src + length], expected + 1)
        except zlib.error as exc:
            raise ValueError("Damaged VTU compression.") from exc
        require(
            decoder.eof and not decoder.unused_data and len(part) == expected, "Invalid compressed VTU block."
        )
        out[dst : dst + expected] = part
        src += length
        dst += expected
    return out


def _boundary(cells):
    """Return exterior faces. Avoid a Python dictionary per cell in million-cell CFD archives."""
    pattern = TET if cells.shape[1] == 4 else HEX
    n = int(cells.max()) + 1
    if n ** pattern.shape[1] < 2**63:
        keys = np.zeros((len(cells), len(pattern)), dtype=np.int64)
        for triangle, indices in enumerate(pattern):
            nodes = np.sort(cells[:, indices], axis=1)
            for col in nodes.T:
                keys[:, triangle] *= n
                keys[:, triangle] += col
    else:
        # Four vertex IDs of a large hex face may not fit in one 64-bit key.
        # Keep the complete row so overflow cannot make unrelated faces collide.
        keys = np.empty((len(cells), len(pattern), pattern.shape[1]), dtype=np.int32)
        for idx, face in enumerate(pattern):
            keys[:, idx] = np.sort(cells[:, face], axis=1)
        keys = keys.view(np.dtype((np.void, pattern.shape[1] * 4)))
    order = keys.ravel().argsort()
    sorted_keys = keys.ravel()[order]
    diff = sorted_keys[1:] != sorted_keys[:-1]
    require(not (~diff[1:] & ~diff[:-1]).any(), "Non-manifold VTU grid.")
    unique = order[np.r_[True, diff] & np.r_[diff, True]]
    owners, local = np.divmod(unique, len(pattern))
    return cells[owners[:, None], pattern[local]], owners


def geometry(points, cells):
    faces, owners = _boundary(cells)
    tri, owner_idx = split_faces(points, faces)
    centres = np.empty((len(cells), 3))
    weights = np.empty(len(cells))
    for start in range(0, len(cells), 65536):
        sl = slice(start, start + 65536)
        pts = points[cells[sl]]
        centres[sl] = pts.mean(axis=1)
        if pts.shape[1] == 4:
            weights[sl] = np.abs(np.linalg.det(pts[:, 1:] - pts[:, 0, None])) / 6
        else:
            # Pyramid integration of hexahedral volumes using face-centre fans.
            volume = np.zeros(len(pts))
            moment = np.zeros((len(pts), 3))
            for pattern in HEX:
                v = pts[:, pattern] - centres[sl, None, :]
                w = np.roll(v, -1, axis=1)
                c = v.mean(axis=1)
                dv = np.einsum("ijk,ik->ij", np.cross(v, w), c) / 6
                volume += dv.sum(axis=1)
                moment += np.einsum("ij,ijk->ik", dv, v + w + c[:, None]) / 4
            require((volume > 0).all(), "Degenerate VTU hexes.")
            weights[sl] = volume
            centres[sl] += moment / volume[:, None]
    require((weights > 0).all() and np.isfinite(weights).all(), "Degenerate VTU cells.")
    return Volume(points, cells, centres, weights, tri, owners[owner_idx])


def read_vtu(path, region, name, *, values_only=False):
    require(path.stat().st_size < 512 << 20, "VTU archive exceeds the reader size limit.")
    data = path.read_bytes()
    prefix, sep, tail = data.partition(b'<AppendedData encoding="base64">')
    require(sep and len(prefix) < 128 << 10 and b"<!" not in prefix, "Unsupported VTU format.")
    try:
        root = ET.fromstring(prefix + b"</VTKFile>")
    except ET.ParseError as exc:
        raise ValueError("Invalid VTU header.") from exc
    require(
        root.tag == "VTKFile"
        and root.get("type") == "UnstructuredGrid"
        and root.get("byte_order") == "LittleEndian"
        and root.get("header_type") == "UInt32"
        and root.get("compressor") == "vtkZLibDataCompressor",
        "Unsupported VTU encoding.",
    )
    pos = tail.find(b"_", 0, 64)
    require(pos >= 0 and tail.rstrip().endswith(b"</VTKFile>"), "Incomplete VTU archive.")
    payload = memoryview(tail)[pos + 1 :]
    (piece,) = root.findall("./UnstructuredGrid/Piece")
    n, m = int(piece.attrib["NumberOfPoints"]), int(piece.attrib["NumberOfCells"])
    require(m == region["cells"] and 0 < m <= 4_000_000 and 0 < n <= 6_000_000, "Wrong VTU region size.")

    def array(group, key, count, width=1):
        (tag,) = piece.findall(f"./{group}/DataArray[@Name='{key}']")
        dtype = np.dtype(TYPES[tag.attrib["type"]])
        require(
            tag.get("format") == "appended"
            and int(tag.get("NumberOfComponents", "1")) == width
            and ((group == "Cells" and dtype.kind in "ui") or (group != "Cells" and dtype.kind == "f")),
            "Wrong VTU array type, format or components.",
        )
        buf = _decode(payload, int(tag.attrib["offset"]), count * width * dtype.itemsize)
        val = np.frombuffer(buf, dtype=dtype)
        return val.reshape(count, width) if width > 1 else val

    tags = piece.findall("./CellData/DataArray[@Name='U']")
    source = "speed" if name == "U" and not tags else name
    field = array("CellData", source, m, 3 if source == "U" else 1)
    precision = field.dtype.itemsize * 8
    values = field.astype(float)
    scalar = np.linalg.norm(values, axis=1) if source == "U" else values
    actual = [scalar.min(), scalar.max()]
    limits = region["ranges"]["speed" if name == "U" else name]
    require(
        np.isfinite(actual).all() and np.allclose(actual, limits, rtol=5e-7, atol=1e-7),
        "VTU values differ from this step's manifest.",
    )
    if values_only:
        return values, precision
    types = array("Cells", "types", m)
    require((types == types[0]).all() and types[0] in (10, 12), "Expected all tetrahedra or all hexahedra.")
    nodes = 4 if types[0] == 10 else 8
    require(
        np.array_equal(array("Cells", "offsets", m), np.arange(1, m + 1) * nodes), "Invalid VTU cell offsets."
    )
    cells = array("Cells", "connectivity", m * nodes).reshape(m, nodes)
    require((cells >= 0).all() and (cells < n).all(), "Broken VTU vertex addresses.")
    points = array("Points", "Points", n, 3).astype(float) * 1000
    require(np.isfinite(points).all(), "Invalid VTU coordinates.")
    for key, bounds in (("lo", points.min(axis=0)), ("hi", points.max(axis=0))):
        require(
            np.allclose(bounds, region["bounds"][key], rtol=1e-7, atol=1e-6),
            "VTU extents differ from manifest.",
        )
    return geometry(points, cells.astype(np.int32)), values, precision
