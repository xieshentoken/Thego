import hashlib
from threading import Event
from zipfile import ZipFile

import numpy as np
import pytest
import scipy.sparse as sp

from gui.mechanics_cloud import download, worker_archive
from optimizer import linux_fem
from optimizer.cht.linux_partition import balanced_ids, choose_ranks, match_faces
from optimizer.colab_packet import split
from optimizer.linux_runtime import JobMeter, capacity
from optimizer.mechanics.cloud_worker import linear_static, select


def test_cgroup_limits(tmp_path, monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: 12)
    monkeypatch.setattr("os.sched_getaffinity", lambda _: {1, 2, 3, 4}, raising=False)
    (tmp_path / "cpu.max").write_text("250000 100000")
    (tmp_path / "memory.max").write_text("1000000")
    (tmp_path / "memory.current").write_text("850000")
    info = capacity(tmp_path)
    assert info == {"cpus": 2, "ram_bytes": 1000000, "available_bytes": 150000}
    (tmp_path / "cpu.max").write_text("max 100000")
    assert capacity(tmp_path)["cpus"] == 4
    assert JobMeter().sample()["peak_rss_bytes"] > 0


def test_steady_residual_guard_and_reuse(monkeypatch):
    a = sp.diags([2.0, 3.0], format="csc")
    monkeypatch.setenv("THEGO_LINUX_FEM", "cholmod")
    seen = []

    def provider(matrix):
        seen.append(matrix)
        return lambda rhs: rhs / [2.0, 3.0]

    monkeypatch.setattr(linux_fem, "_cholmod", provider)
    f = linux_fem.steady_factor(a)
    np.testing.assert_allclose(f.solve(np.array([2.0, 6.0])), [1, 2])
    np.testing.assert_allclose(f.solve(np.array([4.0, 3.0]), trans="T"), [2, 1])
    assert len(seen) == 1 and f.method == "cholmod"
    f.solve_spd = lambda rhs: np.zeros_like(rhs)
    np.testing.assert_allclose(f.solve(np.ones(2)), [0.5, 1 / 3])
    assert f.method == "superlu"
    assert isinstance(linux_fem.steady_factor(a + sp.diags([1.0], 1)), sp.linalg.SuperLU)

    def fail(matrix):
        raise ImportError("optional solver missing")

    monkeypatch.setattr(linux_fem, "_cholmod", fail)
    assert isinstance(linux_fem.steady_factor(a), sp.linalg.SuperLU)


def test_balanced_interface_and_policy():
    xyz = np.arange(300, dtype=float).reshape(100, 3)
    ids, loads = balanced_ids(xyz, np.array([24, 25]), np.array([25, 26]), 4)
    assert ids[24] == ids[25] == ids[26] and sum(loads) == 100
    np.testing.assert_array_equal(match_faces(xyz, xyz[::-1]), np.arange(99, -1, -1))
    with pytest.raises(ValueError, match="Unmatched"):
        match_faces(xyz, xyz + 0.1)
    state = dict(ranks=4, mesh_kind="shared-tet", cooling_mode="liquid", cell_counts={"body1": 1500000})
    host = dict(available_bytes=50 * 1024**3, cpus=8)
    assert choose_ranks(state, host, "original") == 4
    assert choose_ranks(state, host, "6", qualified=(4, 6, 8)) == 6
    assert choose_ranks(state, host, "auto", qualified=(4, 6, 8)) == 8
    assert choose_ranks(state, host, "auto") == 4
    for count in ("6", "8"):
        with pytest.raises(ValueError, match="not passed"):
            choose_ranks(state, host, count)
    assert choose_ranks(state, dict(host, available_bytes=1024), "auto") == 4
    with pytest.raises(ValueError, match="quota"):
        choose_ranks(state, dict(host, cpus=5), "6", qualified=(4, 6, 8))
    assert choose_ranks(dict(state, ranks=1), host, "auto") == 1


def test_deck_gate_and_integrity(tmp_path, monkeypatch):
    path = tmp_path / "solve.inp"
    path.write_text("*STEP,INC=200\n*STATIC\n*END STEP\n")
    monkeypatch.delenv("THEGO_CCX_ENGINE", raising=False)
    host = dict(cpus=4)
    assert linear_static(path)
    monkeypatch.setattr("shutil.which", lambda name: str(tmp_path / name))
    assert select(path, host, 2)[1] == "default"
    exe = tmp_path / "ccx-pardiso"
    exe.write_text("#!/bin/sh\necho 'This is Version 2.21'\n")
    exe.chmod(0o700)
    (tmp_path / "ccx-pardiso.sha256").write_text(hashlib.sha256(exe.read_bytes()).hexdigest())
    assert select(path, host, 2)[1] == "pardiso"
    exe.write_text("unexpected")
    assert select(path, host, 2)[1] == "default"
    with pytest.raises(ValueError, match="CPU"):
        select(path, host, 8)
    for key in ("*CONTACT PAIR", "*PLASTIC", "*CREEP", "*STEP", "*VISCO", "*STEP,NLGEOM"):
        path.write_text("*STEP\n*STATIC\n" + key + "\n")
        assert not linear_static(path)


def test_ccx_transport_rejects_bad_chunk(tmp_path):
    path = tmp_path / "worker.zip"
    worker_archive(path)
    with ZipFile(path) as z:
        assert "__main__.py" in z.namelist() and "optimizer/linux_runtime.py" in z.namelist()
    packet = split(path, tmp_path, "result")

    class Client:
        def download(self, name, destination):
            destination.write_bytes((tmp_path / name).read_bytes())

    download(tmp_path, Client(), {"transfer": packet}, Event())
    expected = path.read_bytes()
    assert (tmp_path / "result.zip").read_bytes() == expected
    (tmp_path / "result.part-0000").write_bytes(bytes(len(expected)))
    with pytest.raises(ValueError, match="checksum"):
        download(tmp_path, Client(), {"transfer": packet}, Event())
    assert (tmp_path / "result.zip").read_bytes() == expected


def test_fem_auto_qualified_pair(monkeypatch):
    host = dict(cpus=8, available_bytes=32 * 1024**3)
    monkeypatch.setattr(linux_fem.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(linux_fem.metadata, "version", {"pypardiso": "0.4.7", "mkl": "2025.3.1"}.__getitem__)
    assert list(linux_fem.candidates(host)) == ["pardiso", "cholmod"]
    assert list(linux_fem.candidates(dict(host, cpus=2))) == ["cholmod"]
    assert list(linux_fem.candidates(dict(host, available_bytes=1024))) == ["cholmod"]
    monkeypatch.setattr(linux_fem.metadata, "version", lambda name: "unqualified")
    assert list(linux_fem.candidates(host)) == ["cholmod"]


def test_unrecognised_mapping_keeps_vendor_build(tmp_path):
    from optimizer.cht.native.face_map import generate

    target = tmp_path / "ThegoMapping.C"
    source = tmp_path / "mappedPatchBase.C"
    assert not generate(source, target)
    source.write_bytes(b"different v2512 revision")
    assert not generate(source, target)
    assert not target.exists()
