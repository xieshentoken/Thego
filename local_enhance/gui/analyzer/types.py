"""Unrounded values at physical locations, independent of the display triangulation."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass, fields

import numpy as np


@dataclass
class Field:
    xyz: np.ndarray
    values: np.ndarray
    unit: str
    location: str
    _: KW_ONLY
    weights: np.ndarray | None = None
    vectors: np.ndarray | None = None
    vector_unit: str = ""  # Override when arrows and colours represent different quantities.
    vector_magnitude: bool = False  # Interpolate components before computing the nodal section scalar.
    ids: np.ndarray | None = None
    points: np.ndarray | None = None
    triangles: np.ndarray | None = None
    samples: np.ndarray | None = None
    cells: np.ndarray | None = None
    displacement: np.ndarray | None = None
    extras: dict | None = None
    topology: str = ""
    basis: str = ""
    note: str = ""

    @property
    def size(self):
        arrays = [getattr(self, d.name) for d in fields(self)] + list((self.extras or {}).values())
        return sum(v.nbytes for v in arrays if isinstance(v, np.ndarray))

    def validate(self):
        def numeric(a, shape, key):
            b = np.asarray(a, dtype=np.float64)
            if b.shape != shape or not np.isfinite(b).all():
                raise ValueError(f"Invalid {key} shape or non-finite field")
            return b

        def indices(a, width, limit, key):
            b = np.asarray(a)
            if (
                b.ndim != 2
                or b.shape[1] != width
                or b.dtype.kind not in "iu"
                or (b.size and (b.min() < 0 or b.max() >= limit))
            ):
                raise ValueError(f"Bad {key} connectivity")
            return b

        n = len(self.xyz)
        if not n or not self.unit or self.location not in ("node", "cell", "face"):
            raise ValueError("Missing field values, units or location.")
        self.xyz = numeric(self.xyz, (n, 3), "sample coordinates")
        self.values = numeric(self.values, (n,), "values")
        self.points = (
            self.xyz if self.points is None else numeric(self.points, (len(self.points), 3), "vertices")
        )
        m = len(self.points)
        self.ids = np.arange(n) if self.ids is None else np.asarray(self.ids)
        if self.ids.shape != (n,) or self.ids.dtype.kind not in "iu":
            raise ValueError("Invalid sample IDs")
        if self.weights is not None:
            self.weights = numeric(self.weights, (n,), "weights")
            if (self.weights <= 0).any():
                raise ValueError("Area and volume weights must be positive.")
        if self.vectors is not None:
            self.vectors = numeric(self.vectors, (n, 3), "vectors")
        elif self.vector_magnitude:
            raise ValueError("Missing vector components for the magnitude field.")
        if self.displacement is not None:
            self.displacement = numeric(self.displacement, (m, 3), "displacements")
        if self.cells is not None:
            self.cells = indices(self.cells, np.shape(self.cells)[1], m, "volume")
        if self.triangles is None:
            self.triangles = np.empty((0, 3), int)
        self.triangles = indices(self.triangles, 3, m, "triangle")
        self.samples = indices(self.triangles if self.samples is None else self.samples, 3, n, "sampling")
        if len(self.samples) != len(self.triangles):
            raise ValueError("Missing triangle sampling indices")
        self.extras = {key: numeric(arr, (n,), key) for key, arr in (self.extras or {}).items()}
        return self
