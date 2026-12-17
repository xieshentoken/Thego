"""Contracts for imported OpenFOAM -> mechanical archives."""
import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from gui import mechanics_checkpoint as native
from gui.thermal_sources import Inputs


def test_native_history_is_scoped_to_the_original_checkpoint(tmp_path):
    files = SimpleNamespace(link=True, case=tmp_path, study=tmp_path/"study")
    parent = SimpleNamespace(path="a/audit.json", iteration=322, source="verification")
    record = dict(case=tmp_path.name, study="study", source=dict(load_check=native.NATIVE, iteration=322,
                  source="verification"), request=dict(**vars(parent), search=dict(kind="saved")))
    assert native.native_parent(files, parent, record)
    for key, value in (("path", "b/audit.json"), ("iteration", 222), ("source", "baseline")):
        other = SimpleNamespace(**{**vars(parent), key:value})
        assert not native.native_parent(files, other, record)
    assert not native.native_parent(files, parent, {**record, "study":"other"})
    record["source"]["load_check"] = "exact"
    assert not native.native_parent(files, parent, record)


def test_native_archive_never_accepts_missing_changed_or_aliased_files(tmp_path):
    files = SimpleNamespace(case=tmp_path, hashes={})
    files.track = lambda path: Inputs.track(files, path)
    path = tmp_path/"T"
    path.write_bytes(b"350")
    expected = {"T": hashlib.sha256(b"350").hexdigest()}
    assert native.checked(files, path, expected, tmp_path) == path
    with pytest.raises(ValueError, match="Missing native"):
        native.checked(files, path, {}, tmp_path)
    path.write_bytes(b"351")
    files.hashes.clear()
    with pytest.raises(ValueError, match="changed"):
        native.checked(files, path, expected, tmp_path)
    link = tmp_path/"link"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="unsafe"):
        native.checked(files, link, {"link":expected["T"]}, tmp_path)


def test_uniform_plate_keeps_ribs_and_chips_unfilled(tmp_path, monkeypatch):
    model = dict(uniform_k=750., uniform_v=.45, Z_mm=1.5)
    parts = {"1":{"role":"heatsink"}, "6":{"role":"chip"}}
    cfg = SimpleNamespace(raw={"cad":{"parts":parts}}, transient=False)
    monkeypatch.setattr(native, "load_config", lambda *args, **kw: cfg)
    docs = {"materials-snapshot.json":{"plate":{"k":[391.2]*3}, "die":{"k":[130.]*3}},
            "uniform-base.json":{"model":model}}
    files = SimpleNamespace(case=tmp_path, study=tmp_path, track=lambda p:p, read=lambda p:docs[p.name])
    grid = SimpleNamespace(entity=np.array([1,1,6]), points_mm=np.zeros((12,3)),
                           tetrahedra=np.arange(12).reshape(3,4))
    grid.points_mm[4:8,2] = (1.5,1.5,1.5,2.)
    binding = dict(solids=["plate","die"], tags={"plate":1,"die":6})
    snapshot = dict(uniform=dict(model))
    audit = dict(strict_diamond_mm3=.45, uniform=dict(model))

    def check():
        return native.distribution(files,grid,binding,tmp_path,audit,snapshot,"baseline",np.full(3,1e-9),
                                   dict(design_z_max_mm=1.5,plate_volume_mm3=1.))

    _, _, base, chip, fraction, k = check()
    np.testing.assert_array_equal(fraction, [.45,0,0])
    np.testing.assert_array_equal(k, [750,391.2,130])
    np.testing.assert_array_equal(base, [True,True,False])
    np.testing.assert_array_equal(chip, [2])
    snapshot["uniform"]["uniform_v"] = 0.
    with pytest.raises(ValueError, match="model changed"):
        check()


def test_unverified_uniform_plate_cannot_default_to_copper(tmp_path):
    files = SimpleNamespace(case=tmp_path, study=tmp_path, link=True, mode="baseline",
                            read=lambda path:{"uniform":{"uniform_v":.45}})
    with pytest.raises(ValueError, match="verified plate transfer"):
        native.resolve(files, SimpleNamespace(iteration=322, source="baseline"))


def test_replayed_child_is_history_only_not_another_native_source(tmp_path):
    files = SimpleNamespace(link=True, case=tmp_path, study=tmp_path/"study")
    parent = SimpleNamespace(path="a/audit.json", iteration=322, source="baseline")
    record = dict(case=tmp_path.name, study="study", source=dict(load_check=native.REPLAY, iteration=322,
                  source="baseline"), request=dict(**vars(parent), search=dict(kind="saved")))
    assert native.native_parent(files, parent, record, include_replays=True)
    assert not native.native_parent(files, parent, record)
