"""The versioned file exchange shared by Thego and its Colab worker."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

VERSION = 1
CHUNK_SIZE = 8 * 1024**2
MAX_PACKET = 2 * 1024**3
MAX_EXPANDED = 6 * 1024**3
MANIFEST = "packet.json"
HEX = re.compile(r"[0-9a-f]{64}")


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_bytes(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def write_status(path: Path, value: dict) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json_bytes(value))
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def relative_file(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != name
            or any(char in name for char in ("\\", ":", "\x00"))):
        raise ValueError("Unsafe path in Colab packet.")
    return path


def pack(destination: Path, identity: dict, files: dict[str, Path | bytes]) -> dict:
    index = {}
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for name, source in sorted(files.items()):
            relative_file(name)
            if name == MANIFEST:
                raise ValueError("The packet manifest is reserved.")
            if isinstance(source, Path):
                if not source.is_file() or source.is_symlink():
                    raise ValueError(f"Missing or linked input file: {name}")
                size, digest = source.stat().st_size, file_hash(source)
                archive.write(source, name)
            else:
                size, digest = len(source), hashlib.sha256(source).hexdigest()
                archive.writestr(name, source)
            index[name] = {"bytes": size, "sha256": digest}
        manifest = {"version": VERSION, "identity": identity, "files": index}
        archive.writestr(MANIFEST, json_bytes(manifest))
    if destination.stat().st_size > MAX_PACKET or sum(entry["bytes"] for entry in index.values()) > MAX_EXPANDED:
        raise ValueError("The Colab packet exceeds its size limit.")
    return manifest


def unpack(source: Path, destination: Path, identity: dict) -> None:
    if source.stat().st_size > MAX_PACKET:
        raise ValueError("The Colab packet exceeds its size limit.")
    with ZipFile(source) as archive:
        members = archive.infolist()
        names = {info.filename for info in members}
        if (len(names) != len(members) or len(members) > 20_000 or MANIFEST not in names
                or archive.getinfo(MANIFEST).file_size > 4 * 1024**2
                or sum(info.file_size for info in members) > MAX_EXPANDED):
            raise ValueError("The Colab packet has duplicate, missing or oversized entries.")
        manifest = json.loads(archive.read(MANIFEST))
        if not isinstance(manifest, dict) or manifest.get("version") != VERSION or manifest.get("identity") != identity:
            raise ValueError("The Colab packet belongs to a different study, job or stage.")
        files = manifest.get("files")
        if not isinstance(files, dict) or set(files) != names - {MANIFEST}:
            raise ValueError("The Colab packet contents do not match its manifest.")
        for name, entry in files.items():
            path = destination.joinpath(*relative_file(name).parts)
            info = archive.getinfo(name)
            if (not isinstance(entry, dict) or info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000
                    or info.file_size != entry.get("bytes")):
                raise ValueError(f"Unexpected packet file type or size: {name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as incoming, path.open("xb") as output:
                digest = hashlib.sha256()
                while chunk := incoming.read(1024**2):
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != entry.get("sha256"):
                raise ValueError(f"Packet file checksum failed: {name}")


def part_name(stem: str, index: int) -> str:
    return f"{stem}.part-{index:04d}"


def split(source: Path, directory: Path, stem: str) -> dict:
    chunks = []
    with source.open("rb") as payload:
        while data := payload.read(CHUNK_SIZE):
            (directory / part_name(stem, len(chunks))).write_bytes(data)
            chunks.append({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return {"parts": chunks, "sha256": file_hash(source)}


def validate_parts(bundle: dict) -> list[dict]:
    if not isinstance(bundle, dict):
        raise ValueError("Invalid Colab transfer manifest.")
    parts = bundle.get("parts")
    if (not isinstance(parts, list) or not 0 < len(parts) <= MAX_PACKET // CHUNK_SIZE
            or not HEX.fullmatch(str(bundle.get("sha256", "")))):
        raise ValueError("Invalid Colab transfer manifest.")
    for part in parts:
        if (not isinstance(part, dict) or type(part.get("bytes")) is not int or not 0 < part["bytes"] <= CHUNK_SIZE
                or not HEX.fullmatch(str(part.get("sha256", "")))):
            raise ValueError("Invalid Colab transfer part.")
    return parts


def join(directory: Path, stem: str, bundle: dict, destination: Path) -> None:
    digest = hashlib.sha256()
    with destination.open("wb") as output:
        for index, part in enumerate(validate_parts(bundle)):
            path = directory / part_name(stem, index)
            if path.stat().st_size != part["bytes"]:
                raise ValueError("Colab transfer part size does not match.")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != part["sha256"]:
                raise ValueError("Colab transfer part checksum failed.")
            digest.update(data)
            output.write(data)
    if digest.hexdigest() != bundle["sha256"]:
        raise ValueError("Colab transfer checksum failed.")
