"""Optional direct solver for real symmetric steady conduction on macOS."""
import ctypes as ct
from functools import lru_cache
from pathlib import Path
import weakref

import numpy as np
import scipy.sparse as sp


@lru_cache(maxsize=1)
def library():
    lib = ct.CDLL(str(Path(__file__).with_suffix(".dylib")))
    lib.thego_cholesky.argtypes = [ct.c_int, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_int)]
    lib.thego_cholesky.restype = ct.c_void_p
    lib.thego_solve.argtypes = [ct.c_void_p, ct.c_void_p]
    lib.thego_solve.restype = None
    lib.thego_release.argtypes = [ct.c_void_p]
    lib.thego_release.restype = None
    return lib


class Cholesky:
    def __init__(self, matrix):
        n, width = matrix.shape
        if not 0 < n == width <= np.iinfo(np.int32).max or matrix.dtype != np.float64:
            raise ValueError("Expected a nonempty square double matrix.")
        if not np.isfinite(matrix.data).all() or np.any(matrix.diagonal() <= 0):
            raise ValueError("Non-finite matrix or non-positive diagonal.")
        asymmetry = matrix - matrix.T
        if asymmetry.nnz and np.max(abs(asymmetry.data)) > 5e-14 * np.max(abs(matrix.data)):
            raise ValueError("Expected symmetric steady heat conduction.")
        lower = sp.tril(matrix, format="csc")
        lower.sum_duplicates()
        lower.sort_indices()
        lower.check_format(full_check=True)
        self.cols = np.ascontiguousarray(lower.indptr, dtype=np.int64)
        self.rows = np.ascontiguousarray(lower.indices, dtype=np.int32)
        self.values = np.ascontiguousarray(lower.data, dtype=np.float64)
        self.matrix = matrix
        self.lib = library()
        code = ct.c_int()
        self.handle = self.lib.thego_cholesky(n, self.cols.ctypes.data, self.rows.ctypes.data,
                                             self.values.ctypes.data, ct.byref(code))
        if not self.handle:
            raise np.linalg.LinAlgError(f"Accelerate Cholesky failed with status {code.value}.")
        self.release = weakref.finalize(self, self.lib.thego_release, self.handle)

    def solve(self, rhs, trans="N"):
        if trans not in ("N", "T") or rhs.shape != (self.matrix.shape[0],) or not np.isfinite(rhs).all():
            raise ValueError("Expected one finite real load vector.")
        solution = np.array(rhs, dtype=np.float64, order="C", copy=True)
        self.lib.thego_solve(self.handle, solution.ctypes.data)
        operator = self.matrix if trans == "N" else self.matrix.T
        residual = np.max(abs(operator @ solution - rhs))
        if not np.isfinite(residual) or residual > 1e-9 * max(1., np.max(abs(rhs))):
            raise np.linalg.LinAlgError(f"Accelerate solve residual {residual:.3g} exceeds tolerance.")
        return solution
