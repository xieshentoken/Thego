"""Bounded disposable Analyzer data. No pickle, no writes to result folders."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import struct
import tempfile
from math import prod
from pathlib import Path
from threading import RLock

import numpy as np

LOG = logging.getLogger(__name__)
LOCK = RLock()
VERSION = "ccx-geometry-1"
ENTRY = re.compile(r"[0-9a-f]{64}\.tgc")
MAX_ENTRY = 512 << 20


def fingerprint(*parts):
    h = hashlib.sha256(VERSION.encode())
    for part in parts:
        if isinstance(part, np.ndarray):
            h.update(str((part.shape, part.dtype.str)).encode())
            h.update(memoryview(np.ascontiguousarray(part)).cast("B"))
        else:
            h.update(json.dumps(part, sort_keys=True, allow_nan=False).encode())
        h.update(b"\0")
    return h.hexdigest()


class DiskCache:
    def __init__(self, root):
        self.root = root

    def folder(self):
        root = Path(self.root()).resolve(strict=True)
        folder = root / "cache" / "Analyzer.noindex"
        if folder.is_symlink() or folder.parent.is_symlink() or folder.resolve() != folder:
            raise ValueError("Unsafe Analyzer cache directory.")
        return folder

    def limit(self):
        path = self.folder() / "limit.json"
        if path.is_symlink():
            raise ValueError("Unsafe Analyzer cache setting.")
        if not path.exists():
            return 2048
        if path.stat().st_size > 32:
            raise ValueError("Invalid Analyzer cache setting.")
        value = json.loads(path.read_bytes())
        if type(value) is not int or not 0 <= value <= 16384:
            raise ValueError("Invalid Analyzer cache limit.")
        return value

    def _trim(self, budget):
        entries = []
        folder = self.folder()
        if folder.is_dir():
            for p in folder.glob("*.tgc"):
                if ENTRY.fullmatch(p.name) and not p.is_symlink() and p.is_file():
                    st = p.stat()
                    entries.append((st.st_mtime_ns, p, st.st_size))
        total = sum(n for _, _, n in entries)
        for _, p, n in sorted(entries):
            if budget is None or total <= budget:
                break
            p.unlink(missing_ok=True)
            total -= n
        return total

    def settings(self, limit=None, clear=False):
        with LOCK:
            folder = self.folder()
            if limit is not None:
                if type(limit) is not int or not 0 <= limit <= 16384:
                    raise ValueError("Choose 0 to 16384 MiB.")
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                self._atomic(folder / "limit.json", [str(limit).encode()])
            mb = self.limit()
            target = 0 if clear else mb << 20 if limit is not None else None
            return dict(limit=mb, bytes=self._trim(target))

    @staticmethod
    def _atomic(path, blocks):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            try:
                for block in blocks:
                    out.write(block)
                out.close()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    def put(self, key, meta, arrays=()):
        """The checksum binds the logical key, layout, metadata and all array bytes."""
        try:
            with LOCK:
                budget = self.limit() << 20
                if not budget or not ENTRY.fullmatch(key + ".tgc"):
                    return
                raw = [np.ascontiguousarray(a) for a in arrays]
                layout = [(a.dtype.str, a.shape) for a in raw]
                head = json.dumps([key, meta, layout], allow_nan=False, separators=(",", ":")).encode()
                if len(head) > 8 << 20 or len(head) + 36 + sum(a.nbytes for a in raw) > min(budget, MAX_ENTRY):
                    return
                blocks = [struct.pack("<I", len(head)), head, *(memoryview(a).cast("B") for a in raw)]
                h = hashlib.sha256()
                for block in blocks:
                    h.update(block)
                path = self.folder() / (key + ".tgc")
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                # Reserve before writing so a large new layer cannot overshoot the cap.
                self._trim(budget - 36 - len(head) - sum(a.nbytes for a in raw))
                self._atomic(path, [h.digest(), *blocks])
        except (OSError, ValueError, TypeError) as exc:
            LOG.warning("Analyzer cache write skipped: %s", exc)

    def get(self, key):
        try:
            with LOCK:
                path = self.folder() / (key + ".tgc")
                if not ENTRY.fullmatch(path.name) or path.name != key + ".tgc" or not self.limit() or path.is_symlink() or not path.is_file():
                    return None
                if not 36 <= path.stat().st_size <= MAX_ENTRY:
                    raise ValueError("Invalid entry length.")
                buf = memoryview(path.read_bytes())
                if hashlib.sha256(buf[32:]).digest() != buf[:32]:
                    raise ValueError("Invalid checksum.")
                size = struct.unpack_from("<I", buf, 32)[0]
                if size > 8 << 20:
                    raise ValueError("Invalid header.")
                stored, meta, layout = json.loads(bytes(buf[36:36+size]))
                if stored != key or len(layout) > 128:
                    raise ValueError("Wrong cache identity.")
                offset = 36 + size
                arrays = []
                for dtype, shape in layout:
                    if dtype not in ("<f8", "<i8", "<i4", "|u1", "|b1") or not 1 <= len(shape) <= 3:
                        raise ValueError("Unsupported cached array.")
                    if any(type(n) is not int or n < 0 for n in shape):
                        raise ValueError("Invalid cache dimensions.")
                    a = np.frombuffer(buf, dtype=dtype, count=prod(shape), offset=offset).reshape(shape)
                    arrays.append(a.copy())  # Native alignment preserves NumPy reduction order.
                    offset += a.nbytes
                if offset != len(buf):
                    raise ValueError("Truncated cache.")
                os.utime(path, follow_symlinks=False)
                return meta, arrays
        except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
            LOG.warning("Ignoring invalid Analyzer cache %s: %s", key[:10], exc)
            return None
