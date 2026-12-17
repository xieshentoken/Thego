"""Storage identity, project portability, retention safeguards and archive editing policy."""
import json
import io
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from gui import server, storage_root, project_archive, retention, storage_catalog
from gui.projects import ProjectStore
from optimizer.colab_packet import split
from .conftest import COARSE


def setup_volume(path):
    storage_root.initialize(path)
    store = ProjectStore(path)
    record = store.create("Cold plate")
    case = path / "cases" / "example"
    case.mkdir()
    (case / "config.json").write_text(json.dumps(COARSE))
    (case / "source.step").write_bytes(b"example")
    store.assign("example",record["id"])
    return record["id"]


def test_volume_activation_and_mismatch(tmp_path,monkeypatch):
    monkeypatch.delenv("THEGO_DATA_ROOT",raising=False)
    source, dest = tmp_path/"user", tmp_path/"new"
    pid = setup_volume(source)
    report = storage_root.migrate(source,dest)
    assert report["cases"] == 1
    app = tmp_path / "app"
    app.mkdir()
    storage_root.activate(app,dest)
    assert storage_root.data_root(app)==dest
    assert ProjectStore(dest).owner("example")==pid
    assert (source/"cases/example/source.step").read_bytes() == b"example"
    (dest/storage_root.MARKER).write_text('{"id":"different","schema":1}')
    with pytest.raises(RuntimeError,match="identity"):
        storage_root.data_root(app)
    with pytest.raises(FileExistsError):
        storage_root.migrate(source,dest)


def test_restore_download_and_protection(tmp_path,monkeypatch):
    root=tmp_path/"source"
    pid=setup_volume(root)
    monkeypatch.setattr(server,"ROOT",root)
    folder=root/"cases"/"example"
    storage_catalog.preserve_upload(folder,"alloys.csv",io.BytesIO(b"a,b\n"))
    client=TestClient(server.app, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"})
    path=f"/api/storage/{pid}"
    info=client.get(path).json()
    name=next(a["path"] for a in info["artifacts"] if a["path"].endswith("original"))
    assert client.get(path+"/download",params={"path":name}).content==b"a,b\n"
    assert client.get(path+"/download",params={"path":"../../.plugin-state/settings.json"}).status_code==409
    assert client.post(path+"/archive",headers={"origin":"https://unrelated.example"}).status_code==403
    assert client.post(path+"/archive").status_code==200
    assert client.patch("/api/cases/example",json={"name":"other"}).status_code==409
    assert client.delete("/api/cases/example").status_code==409
    assert client.get("/api/cases/example").status_code==200
    data=client.get(path+"/archive").content
    assert client.post(path+"/restore").status_code==200
    assert client.patch("/api/cases/example",json={"name":"other"}).status_code==200
    second=tmp_path/"other"
    storage_root.initialize(second)
    monkeypatch.setattr(server,"ROOT",second)
    assert client.post("/api/storage/import",files={"file":("demo.zip",data)}).status_code==200
    assert (second/"cases/example/source.step").read_bytes()==b"example"
    assert ProjectStore(second).owner("example")==pid
    assert client.post("/api/storage/import",files={"file":("demo.zip",data)}).status_code==422
    assert client.put("/api/storage/settings",json={"automatic":True,"keep_workspace":True}).status_code==200
    assert retention.settings(second)["keep_workspace"]


@pytest.mark.parametrize("bad",["../escape","cases/../../write","/outside","cases/a\\escape"])
def test_reject_archive_traversal(tmp_path,bad):
    data=io.BytesIO()
    with ZipFile(data,"w") as z:
        z.writestr("manifest.json",json.dumps(dict(schema=1,project="a"*32,links={},files={},directories=[bad])))
    with pytest.raises(ValueError):
        project_archive.import_archive(tmp_path,data)
    assert not list(tmp_path.iterdir())


def test_only_fully_received_input_is_retired(tmp_path):
    root=tmp_path/"test"
    setup_volume(root)
    folder=root/".colab-state"/"task"
    folder.mkdir(parents=True)
    input_file=folder/"archive"
    input_file.write_bytes(b"input bytes")
    manifest=split(input_file,folder,"input")
    path=root/"cases/example/results/saved"
    path.mkdir(parents=True)
    summary=path/"summary_problem1.json"
    summary.write_text("{}")
    part=next(folder.glob("input.part-*"))
    job=dict(state="done",results={"problem1":{"path":str(summary.relative_to(root))}},
             request={"input":manifest})
    assert retention.retire_upload(root,folder,job)==0 and part.exists()
    (path/"colab-return.json").write_text(json.dumps(dict(job="task",input=manifest["sha256"])))
    for state in ["partial","running","cancelled","error","interrupted"]:
        assert retention.retire_upload(root,folder,dict(job,state=state))==0 and part.exists()
    assert retention.retire_upload(root,folder,job)==len(b"input bytes")
    assert not part.exists() and summary.exists()


def test_data_location_copies_only_on_offline_apply(tmp_path,monkeypatch):
    from gui import storage_location
    monkeypatch.delenv("THEGO_DATA_ROOT", raising=False)
    app = tmp_path / "app"
    app.mkdir()
    src = tmp_path / "original"
    dest = tmp_path / "new data"
    pid = setup_volume(src)
    storage_root.activate(app,src)
    with pytest.raises(ValueError):
        storage_location.schedule(src,str(src / "nested"),app)
    storage_location.schedule(src,str(dest),app)
    assert not dest.exists()
    storage_location.schedule(src,"",app)
    assert not (app/storage_location.REQUEST).exists()
    storage_location.schedule(src,str(dest),app)
    storage_location.apply(app)
    assert storage_root.data_root(app)==dest
    assert ProjectStore(dest).owner("example")==pid
    assert ProjectStore(src).owner("example")==pid
