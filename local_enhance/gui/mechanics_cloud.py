"""Only the generated CalculiX deck goes to an explicitly named Colab CPU runtime."""

import hashlib
import json
import re
from zipfile import ZIP_DEFLATED, ZipFile

from optimizer.cht.binding import digest
from optimizer.cht.shared_mesh import require
from optimizer.cht.solver import Cancelled

from .colab_transport import ColabTransport, ConnectionLost

OUTPUT = ("solve.frd", "solve.dat", "solve.sta", "solve.log")

# Executed as a detached child in the selected VM. A create-exclusive receipt
# prevents rerunning a submission after a lost response.
WORKER = """
from pathlib import Path
import hashlib,json,os,subprocess,time,zipfile
def publish(value):
 p=Path("progress.tmp")
 p.write_text(json.dumps(value))
 p.replace("progress.json")
def sha(path):
 return hashlib.sha256(Path(path).read_bytes()).hexdigest()
try:
 manifest=json.loads(Path("owner.json").read_text())
 assert sha("solve.inp")==manifest["identity"]["deck"]
 env=dict(os.environ,OMP_NUM_THREADS=str(manifest["identity"]["cores"]),OPENBLAS_NUM_THREADS="1")
 with open("solve.log","wb") as log:
  proc=subprocess.Popen(["ccx","-i","solve"],stdout=log,stderr=subprocess.STDOUT,env=env)
  start=time.monotonic()
  while proc.poll() is None:
   if Path("cancel").exists() or time.monotonic()-start>1800:
    proc.kill()
    proc.wait()
    raise RuntimeError("Cancelled or timed out")
   time.sleep(.5)
 assert proc.returncode==0 and b"Job finished" in Path("solve.log").read_bytes()
 files=["solve.frd","solve.dat","solve.sta","solve.log"]
 with zipfile.ZipFile("result.tmp","w",zipfile.ZIP_DEFLATED) as z:
  for f in files: z.write(f)
 Path("result.tmp").replace("result.zip")
 publish(dict(state="done",owner=manifest,sha=sha("result.zip"),files={f:sha(f) for f in files}))
except Exception as exc:
 publish(dict(state="failed",error=type(exc).__name__))
"""


def unpack(folder, saved, result):
    require(
        result["owner"] == saved and result["sha"] == digest(folder / "result.zip"),
        "Colab identity or ZIP changed.",
    )
    with ZipFile(folder / "result.zip") as z:
        require(
            sorted(z.namelist()) == sorted(OUTPUT) and sum(i.file_size for i in z.infolist()) <= 512 * 1024**2,
            "Unexpected cloud package.",
        )
        for name in OUTPUT:
            require(not (folder / name).is_symlink(), "Unsafe cloud output path.")
            data = z.read(name)
            require(hashlib.sha256(data).hexdigest() == result["files"][name], "Cloud output hash mismatch.")
            (folder / name).write_bytes(data)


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
        payload = next((l[5:] for l in reply.splitlines() if l.startswith("CCXR ")), None)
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
    if not probe["started"] and not cancel.is_set():
        progress("Uploading the checked structural input")
        with ZipFile(folder / "input.zip", "w", ZIP_DEFLATED) as z:
            z.write(folder / "solve.inp", "solve.inp")
        transport.upload(folder / "input.zip", "input.zip")
        command(f"""
import zipfile,hashlib
with zipfile.ZipFile(root/"input.zip") as z:
 data=z.read("solve.inp")
assert hashlib.sha256(data).hexdigest()=={identity["deck"]!r}
with (root/"started").open("x") as f:
 (root/"solve.inp").write_bytes(data)
 p=subprocess.Popen([sys.executable,"-c",{WORKER!r}],cwd=root,stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
 f.write(str(p.pid))
print("CCXR true")
""")
    progress("Colab · " + probe["version"])
    for poll in range(400):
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
                transport.download("result.zip", folder / "result.zip")
            unpack(folder, saved, result)
            (folder / "receipt.json").write_text(json.dumps(result))
            return {"version": probe["version"], "threads": identity["cores"], "execution": "colab"}
    raise ConnectionLost("Cloud time limit. Reconnect to inspect this same job.")
