"""Only the generated CalculiX deck goes to an explicitly named Colab CPU runtime."""

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from zipfile import ZIP_DEFLATED, ZipFile

from optimizer.cht.binding import digest
from optimizer.cht.shared_mesh import require
from optimizer.cht.solver import Cancelled
from optimizer.colab_packet import join, part_name, split, validate_parts
from optimizer.mechanics.cloud_worker import OUTPUT

from .colab_transport import ColabTransport, ConnectionLost


def worker_archive(path):
    source = Path(__file__).resolve().parents[1] / "optimizer"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("optimizer/__init__.py", "")
        archive.write(source / "mechanics/cloud_worker.py", "__main__.py")
        for module in ("linux_runtime.py", "colab_packet.py"):
            archive.write(source / module, "optimizer/" + module)


def download(folder, transport, result, cancel):
    if "transfer" not in result:  # Reconnect to workers submitted by an earlier release.
        transport.download("result.zip", folder / "result.zip")
        return
    bundle = result["transfer"]
    with TemporaryDirectory(dir=folder) as temporary:
        tmp = Path(temporary)
        for i, _ in enumerate(validate_parts(bundle)):
            if cancel.is_set():
                raise Cancelled("Download cancelled")
            name = part_name("result", i)
            transport.download(name, tmp / name)
        join(tmp, "result", bundle, tmp / "result.zip")
        (tmp / "result.zip").replace(folder / "result.zip")


def unpack(folder, saved, result):
    require(
        result["owner"] == saved and result["sha"] == digest(folder / "result.zip"),
        "Colab identity or ZIP changed.",
    )
    with ZipFile(folder / "result.zip") as z:
        require(
            sorted(z.namelist()) == sorted(OUTPUT) and sum(i.file_size for i in z.infolist()) <= 4 * 1024**3,
            "Unexpected cloud package.",
        )
        for name in OUTPUT:
            require(not (folder / name).is_symlink(), "Unsafe cloud output path.")
            with z.open(name) as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == result["files"][name],
                    "Cloud output hash mismatch.",
                )
        for name in OUTPUT:
            z.extract(name, folder)


def execute(folder, session, identity, cancel, progress):
    require(re.fullmatch("[a-zA-Z0-9_-]{1,64}", session), "Select a named Colab session.")
    # Bind the VM directory to a local child ID. No other remote directories are touched.
    transport = ColabTransport({"session": session, "foam_bashrc": "", "limit_h": 0.5}, identity["id"])
    identity = dict(identity, deck=digest(folder / "solve.inp"))
    state_path = folder / "cloud.json"
    remote = "/" + transport.remote

    def command(code):
        reply = transport.call(
            "exec",
            "--timeout",
            "40",
            timeout=55,
            code=f"from pathlib import Path\nimport json, subprocess, sys\nroot=Path({remote!r})\n" + code,
        )
        payload = next((line[5:] for line in reply.splitlines() if line.startswith("CCXR ")), None)
        if payload is None:
            raise ConnectionLost("No response from the selected Colab session.")
        return json.loads(payload)

    progress("Identifying Colab worker")
    boot = transport.probe(identity)["boot"]
    saved = {"identity": identity, "boot": boot}
    if state_path.exists():
        require(
            json.loads(state_path.read_text()) == saved,
            "Different Colab VM or study. Reconnect to the original job.",
        )
    else:
        state_path.write_text(json.dumps(saved))
    probe = command("""
import shutil,os
exe=shutil.which("ccx")
print("CCXR "+json.dumps(dict(started=(root/"started").exists(),cpus=os.cpu_count(),
 version=subprocess.run([exe,"-v"],capture_output=True,text=True).stdout.strip() if exe else "")))
""")
    require("Version" in probe["version"], "Install calculix-ccx in the selected Colab runtime.")
    require(identity["cores"] <= probe["cpus"], "Choose fewer Colab CPU threads.")
    if not probe["started"] and cancel.is_set():
        raise Cancelled("Cancelled before upload")
    if not probe["started"]:
        progress("Uploading the checked structural input")
        with ZipFile(folder / "input.zip", "w", ZIP_DEFLATED) as z:
            z.write(folder / "solve.inp", "solve.inp")
        with TemporaryDirectory(dir=folder) as temporary:
            tmp = Path(temporary)
            worker_archive(tmp / "worker.zip")
            program = digest(tmp / "worker.zip")
            transport.upload(tmp / "worker.zip", "worker.zip")
            packet = split(folder / "input.zip", tmp, "input")
            for i, _ in enumerate(validate_parts(packet)):
                if cancel.is_set():
                    raise Cancelled("Upload cancelled")
                name = part_name("input", i)
                transport.upload(tmp / name, name)
        command(f"""
import zipfile,hashlib
if hashlib.sha256((root/"worker.zip").read_bytes()).hexdigest()!={program!r}:
 raise ValueError("Unexpected worker")
packet={packet!r}
with (root/"input.zip").open("wb") as payload:
 for i,part in enumerate(packet["parts"]):
  block=(root/("input.part-%04d"%i)).read_bytes()
  if len(block)!=part["bytes"] or hashlib.sha256(block).hexdigest()!=part["sha256"]:
   raise ValueError("Unexpected deck chunk")
  payload.write(block)
with zipfile.ZipFile(root/"input.zip") as z:
 data=z.read("solve.inp")
if hashlib.sha256(data).hexdigest()!={identity["deck"]!r}: raise ValueError("Unexpected deck")
with (root/"started").open("x") as f:
 (root/"solve.inp").write_bytes(data)
 p=subprocess.Popen([sys.executable,"worker.zip"],cwd=root,stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
 f.write(str(p.pid))
print("CCXR true")
""")
    progress("Colab · " + probe["version"])
    for poll in range(1000):
        if cancel.wait(2):
            command('(root/"cancel").touch()\nprint("CCXR true")')
            raise Cancelled("Cloud cancellation requested.")
        try:
            result = command('p=root/"progress.json"\nprint("CCXR "+(p.read_text() if p.exists() else "{}"))')
        except ConnectionLost:
            if poll > 0:
                raise
            progress("No reply. Reading the same worker's status again.")
            continue
        if result.get("state") == "failed":
            raise ValueError("Cloud CalculiX failed: " + result["error"])
        if result.get("state") == "done":
            progress("Checking returned solver files")
            if not (folder / "result.zip").is_file() or digest(folder / "result.zip") != result["sha"]:
                download(folder, transport, result, cancel)
            unpack(folder, saved, result)
            (folder / "receipt.json").write_text(json.dumps(result))
            perf = result.get("performance", {})
            return {
                "version": perf.get("version") or probe["version"],
                "threads": identity["cores"],
                "execution": "colab",
                "performance": perf,
            }
    raise ConnectionLost("Cloud time limit. Reconnect to inspect this same job.")
