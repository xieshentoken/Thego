"""Optional Linux SPD factors for the frozen steady linear CHT operator only."""

import logging
import os
import platform
from importlib import metadata
from time import monotonic
from weakref import finalize

import numpy as np
from scipy.sparse import triu
from scipy.sparse.linalg import splu

from .linux_runtime import capacity

log = logging.getLogger("optimizer")


def _cholmod(matrix):
    from sksparse.cholmod import CholmodError, cholesky

    try:
        factor = cholesky(matrix, ordering_method="metis", mode="supernodal")
    except CholmodError as exc:
        raise RuntimeError(str(exc)) from exc

    def solve(rhs):
        try:
            return factor.solve_A(rhs)
        except CholmodError as exc:
            raise RuntimeError(str(exc)) from exc

    return solve


class _Pardiso:
    def __init__(self, matrix):
        from pypardiso import PyPardisoSolver
        from pypardiso.pardiso_wrapper import PyPardisoError

        self.upper = triu(matrix, format="csr")
        self.upper.sort_indices()
        self.engine = PyPardisoSolver(mtype=2)
        self.failure = PyPardisoError
        finalize(self, self.engine.free_memory, everything=True)
        try:
            self.engine.factorize(self.upper)
        except PyPardisoError as exc:
            raise RuntimeError(str(exc)) from exc

    def __call__(self, rhs):
        try:
            return self.engine.solve(self.upper, rhs)
        except self.failure as exc:
            raise RuntimeError(str(exc)) from exc


class CheckedFactor:
    """Reuse one factor for both loads. Verify each solution against the unmodified operator."""

    def __init__(self, matrix, method):
        self.matrix = matrix
        self.method = method
        self.reference = None
        self.solve_spd = (_cholmod if method == "cholmod" else _Pardiso)(matrix)

    def solve(self, rhs, trans="N"):
        if trans not in ("N", "T") or rhs.shape != (self.matrix.shape[0],) or not np.isfinite(rhs).all():
            raise ValueError("Expected a finite thermal load vector or adjoint.")
        if self.reference is None:
            try:
                value = self.solve_spd(np.ascontiguousarray(rhs, dtype=np.float64))
                operator = self.matrix if trans == "N" else self.matrix.T
                residual = np.linalg.norm(operator @ value - rhs, np.inf)
                if (
                    value.shape == rhs.shape
                    and np.isfinite(value).all()
                    and residual <= 1e-9 * max(np.linalg.norm(rhs, np.inf), 1e-12)
                ):
                    return value
                log.warning("%s rejected: residual %g", self.method, residual)
            except (RuntimeError, ValueError, ArithmeticError) as exc:
                log.warning("%s solve failed: %s", self.method, exc)
            self.solve_spd = None
            self.reference = splu(self.matrix)
            self.method = "superlu"
        return self.reference.solve(rhs, trans=trans)


def candidates(host):
    # Prefer the fastest measured combination only on the tested machine class.
    if platform.machine() == "x86_64" and host["cpus"] >= 8 and host["available_bytes"] >= 8 * 1024**3:
        try:
            if metadata.version("pypardiso") == "0.4.7" and metadata.version("mkl") == "2025.3.1":
                yield "pardiso"
        except metadata.PackageNotFoundError:
            pass
    yield "cholmod"


def steady_factor(matrix):
    requested = os.getenv("THEGO_LINUX_FEM", "auto").lower()
    if requested not in {"auto", "superlu", "cholmod", "pardiso"}:
        raise ValueError("Unknown Linux steady CHT solver.")
    if requested == "superlu" or (requested == "auto" and matrix.shape[0] < 20000):
        return splu(matrix)
    if (
        matrix.shape[0] != matrix.shape[1]
        or matrix.dtype != np.float64
        or matrix.nnz >= 2**31 - 1
        or not np.isfinite(matrix.data).all()
    ):
        raise ValueError("Invalid or unsupported thermal matrix.")
    if (
        matrix.nnz == 0
        or np.any(matrix.diagonal() <= 0)
        or abs(matrix - matrix.T).max() > 1e-13 * abs(matrix.data).max()
    ):
        log.warning("Non-SPD candidate, retaining SuperLU")
        return splu(matrix)
    methods = candidates(capacity()) if requested == "auto" else (requested,)
    for method in methods:
        try:
            start = monotonic()
            factor = CheckedFactor(matrix, method)
            log.info(
                "Linux steady FEM %s rows=%d factor_s=%.3f cpus=%d",
                method,
                matrix.shape[0],
                monotonic() - start,
                capacity()["cpus"],
            )
            return factor
        except (ImportError, OSError, ValueError, RuntimeError, ArithmeticError) as exc:
            log.warning("%s unavailable: %s", method, exc)
    return splu(matrix)
