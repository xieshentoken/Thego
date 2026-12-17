"""Account for shared NumPy buffers once across native meshes and derived fields."""

import os

import numpy as np

from .types import Field


def budget(variable):
    if variable in os.environ:
        return max(0, int(os.environ[variable])) << 20
    try:
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        total = 16 << 30
    return min(1536 << 20, max(384 << 20, total // 24))


def buffers(value):
    if isinstance(value, np.ndarray):
        while isinstance(value.base, np.ndarray):
            value = value.base
        yield id(value), value.nbytes
    elif hasattr(value, "cache_arrays"):
        for array in value.cache_arrays():
            yield from buffers(array)
    elif isinstance(value, tuple):
        for item in value:
            yield from buffers(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from buffers(item)
    elif isinstance(value, Field) or hasattr(value, "addressing"):
        yield from buffers(vars(value))
    elif hasattr(value, "size") and not np.isscalar(value):
        yield id(value), value.size


def remember(cache, limit, key, value):
    if not limit or sum(dict(buffers(value)).values()) > limit:
        return
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > 128 or sum(dict(buffers(cache)).values()) > limit:
        cache.popitem(last=False)
