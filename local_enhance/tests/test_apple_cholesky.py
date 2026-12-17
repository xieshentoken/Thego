import sys
from pathlib import Path
from time import perf_counter

import numpy as np
import pytest
import scipy.sparse as sp
from scipy.sparse.linalg import splu

from optimizer.apple_cholesky import Cholesky

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or
    not Path("optimizer/apple_cholesky.dylib").exists(), reason="Requires compiled Accelerate wrapper")


def compare(matrix, loads):
    solutions = []
    for method in (splu, Cholesky):
        start = perf_counter()
        factor = method(matrix)
        pair = [factor.solve(load, trans=op) for load, op in zip(loads, ("N", "T"), strict=True)]
        print(method.__name__, matrix.shape, round(perf_counter()-start, 3), "s",
              [float(np.max(abs(matrix @ value-load))) for value,load in zip(pair, loads, strict=True)])
        solutions.append(pair)
        del factor
    for reference, actual in zip(*solutions, strict=True):
        print("max abs difference", float(np.max(abs(actual-reference))))
        np.testing.assert_allclose(actual, reference, rtol=1e-8, atol=1e-8)


def test_auto_selection_and_missing_library(monkeypatch):
    from optimizer import apple_cholesky, cad_fem
    matrix = sp.eye(3, format="csc")
    monkeypatch.delenv("THEGO_STEADY_CHOLESKY", raising=False)
    assert isinstance(cad_fem._steady_factor(matrix), Cholesky)
    with pytest.raises(ValueError, match="symmetric"):
        cad_fem._steady_factor(matrix + sp.diags([1., 1.], -1))
    monkeypatch.setenv("THEGO_STEADY_CHOLESKY", "0")
    assert isinstance(cad_fem._steady_factor(matrix), sp.linalg.SuperLU)

    def missing():
        raise OSError("library missing")

    monkeypatch.setattr(apple_cholesky, "library", missing)
    monkeypatch.delenv("THEGO_STEADY_CHOLESKY")
    assert isinstance(cad_fem._steady_factor(matrix), sp.linalg.SuperLU)
    monkeypatch.setenv("THEGO_STEADY_CHOLESKY", "1")
    with pytest.raises(OSError, match="library missing"):
        cad_fem._steady_factor(matrix)


def test_steady_heat_and_adjoint():
    n = 4096
    matrix = sp.diags([-1., 2.01, -1.], [-1,0,1], shape=(n,n), format="csc")
    compare(matrix, [np.ones(n), np.sin(np.arange(n))])
    with pytest.raises(ValueError, match="symmetric"):
        Cholesky(sp.tril(matrix, format="csc"))
    with pytest.raises(ValueError, match="vector"):
        Cholesky(matrix).solve(np.ones(n-1))


def mesh_benchmark(mesh):
    # Same element assembly and solid interfaces, with Dirichlet cuts at the subset boundary.
    with np.load(mesh, allow_pickle=False) as grid:
        xyz = grid["points_mm"] * 1e-3
        cells = grid["tetrahedra"]
        tags = grid["entity"]
    hot = xyz[cells[tags == 8]].mean(axis=(0,1))
    distance = np.linalg.norm(xyz-hot,axis=1)
    chosen = np.argsort(distance)[:55000]
    subset = np.zeros(len(xyz), bool)
    subset[chosen] = True
    mask = subset[cells].any(axis=1)
    cells = cells[mask]
    p = xyz[cells]
    delta = p[:,1:] - p[:,:1]
    volume = np.abs(np.linalg.det(delta))/6
    grad = np.linalg.inv(delta).transpose(0,2,1)
    grad = np.concatenate([-grad.sum(axis=1,keepdims=True),grad],axis=1)
    values = (grad @ grad.transpose(0,2,1)) * (volume * np.where(tags[mask]==1,391.2,148.))[:,None,None]
    mat = sp.coo_matrix((values.ravel(), (np.repeat(cells,4,axis=1).ravel(), np.tile(cells,(1,4)).ravel())),
                        shape=(len(xyz),len(xyz))).tocsc()
    selected = np.flatnonzero(subset)
    chip = np.isin(selected, cells[tags[mask]==8]).astype(float)
    chip /= chip.sum()
    block = mat[selected,:][:,selected].tocsc()
    compare(block, [400*chip, np.eye(1, len(chip), chip.argmax()).ravel()])
