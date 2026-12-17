"""Use the official Colab CLI with one user-configured, named session."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess


class ConnectionLost(RuntimeError):
    """The operation can be retried on the same named session."""


class RemoteMissing(ConnectionLost):
    """The named runtime is reachable but has not published the requested file."""


class ColabTransport:
    def __init__(self, config: dict, job_id: str | None = None):
        cli = shutil.which("colab")
        fallback = Path.home() / ".local/bin/colab"
        if not cli and fallback.is_file():
            cli = str(fallback)
        if not cli:
            raise ConnectionLost("Install the official Google Colab CLI and sign in first.")
        self.cli = cli
        self.session = config["session"]
        self.python = config.get("python")
        self.foam = config["foam_bashrc"]
        self.limit = config["limit_h"]
        self.remote = f"content/thego-jobs/{job_id}" if job_id else None

    def command(self, action, *args):
        return [self.cli, action, "-s", self.session, *map(str, args)]

    def call(self, action, *args, code: str | None = None, timeout=160) -> str:
        try:
            reply = subprocess.run(self.command(action, *args), input=code or "", capture_output=True,
                                   text=True, errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ConnectionLost(f"Colab {action} timed out. Check the configured session.") from exc
        except OSError as exc:
            raise ConnectionLost(f"Cannot start the Colab CLI: {exc.strerror}.") from exc
        if reply.returncode:
            # CLI diagnostics can contain session URLs or authentication prompts.
            diagnostic = (reply.stdout + reply.stderr).lower()
            if any(hint in diagnostic for hint in ("sign in", "oauth", "unauthorized", "invalid_grant", "keyring")):
                raise ConnectionLost("Colab authentication needs attention. Sign in in the Colab CLI, then reconnect.")
            if action == "download" and "file or directory not found" in diagnostic:
                raise RemoteMissing("The Colab job has not published this file.")
            raise ConnectionLost(f"Colab {action} failed in the configured session (exit {reply.returncode}).")
        return reply.stdout

    def probe(self, identity: dict | None = None) -> dict:
        directory = f"/{self.remote}" if self.remote else None
        code = f'''
import json, os, platform, subprocess, sys
from pathlib import Path
py = {self.python!r} or sys.executable
foam = {self.foam!r}
boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
imports = {{}}
def works(args):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
for module in ('numpy', 'scipy', 'gmsh'):
    imports[module] = works([py, '-c', 'import ' + module])
checks = {{'boot': boot, 'python': py, 'machine': platform.machine(), 'ram_bytes':
          os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE'), 'modules': imports}}
probe_versions = """
import json, platform, importlib.metadata as metadata
versions = dict(Python=platform.python_version())
for name in ("numpy", "scipy", "pydantic", "gmsh", "scikit-sparse", "pypardiso", "mkl"):
    try:
        versions[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        pass
print(json.dumps(versions))
"""
versions = subprocess.check_output([py, '-c', probe_versions], timeout=30)
checks['versions'] = json.loads(versions)
checks['openfoam2512'] = works(['/bin/bash','-c', 'foam=$1; shift; source "$foam" && test "$WM_PROJECT_VERSION" = v2512 && command -v chtMultiRegionSimpleFoam',
                              'thego', foam])
directory = {directory!r}
if directory:
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    owner = folder / 'owner.json'
    value = {{'identity': {identity!r}, 'boot': boot}}
    try:
        with owner.open('x') as stream:
            json.dump(value, stream)
    except FileExistsError:
        if json.loads(owner.read_text()) != value:
            raise RuntimeError('Unexpected Colab job identity')
    checks['job'] = value
print('THEGO_PROBE ' + json.dumps(checks))
'''
        reply = self.call("exec", "--timeout", "90", code=code, timeout=100)
        payload = next((line.removeprefix("THEGO_PROBE ") for line in reply.splitlines()
                        if line.startswith("THEGO_PROBE ")), None)
        if payload is None:
            raise ConnectionLost("The configured Colab session did not return its environment check.")
        result = json.loads(payload)
        if identity is not None and result.get("job") != {"identity": identity, "boot": result.get("boot")}:
            raise ConnectionLost("The Colab job directory does not match the request.")
        return result

    def upload(self, source: Path, name: str):
        self.call("upload", source, f"{self.remote}/{name}")

    def download(self, name: str, destination: Path):
        self.call("download", f"{self.remote}/{name}", destination)

    def launch(self, log_file: Path, expected_boot: str, request_hash: str) -> subprocess.Popen:
        # A single Jupyter execution stays active while the worker runs. The
        # Contents API remains available for status, downloads and cancellation.
        # A launch claim prevents a lost client reply from duplicating a solve.
        code = f'''
import hashlib, json, os, subprocess, sys, time
from pathlib import Path
from zipfile import ZipFile
folder = Path('/{self.remote}')
request_bytes = (folder / 'request.json').read_bytes()
if hashlib.sha256(request_bytes).hexdigest() != {request_hash!r}:
    raise ValueError('Colab request checksum does not match')
request = json.loads(request_bytes)
owner = json.loads((folder / 'owner.json').read_text())
boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
if boot != {expected_boot!r} or owner != {{'identity': request['identity'], 'boot': boot}}:
    raise RuntimeError('The configured runtime or job identity changed')
program = folder / 'worker.zip'
if hashlib.sha256(program.read_bytes()).hexdigest() != request['program']:
    raise ValueError('Thego worker checksum does not match')
try:
    with (folder / 'launch.claim').open('x') as claim:
        json.dump(owner, claim)
except FileExistsError:
    print('THEGO_LAUNCH already submitted', flush=True)
else:
    target = folder / 'runner'
    with ZipFile(program) as bundle:
        bundle.extractall(target)
    print('THEGO_LAUNCH submitted', flush=True)
    with (folder / 'worker.log').open('ab') as log:
        process = subprocess.Popen([{self.python!r} or sys.executable, '-u', '-m', 'optimizer.colab_worker', str(folder)],
                                   cwd=target, stdout=log, stderr=subprocess.STDOUT,
                                   env={{**os.environ, 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'}})
        while process.poll() is None:
            time.sleep(5)
            print('THEGO_LAUNCH active', flush=True)
    if process.returncode:
        status_path = folder / 'status.json'
        status = json.loads(status_path.read_text()) if status_path.is_file() else {{
            'identity': request['identity'], 'input': request['input']['sha256'], 'stages': {{}}, 'ready': {{}}}}
        status.update(state='error', updated=time.time(),
                      message='Thego worker exited with status ' + str(process.returncode))
        temporary = folder / 'launcher-status.json'
        temporary.write_text(json.dumps(status))
        temporary.replace(status_path)
'''
        script = log_file.parent / "launch.py"
        script.write_text(code, encoding="utf-8")
        with log_file.open("ab") as out:
            return subprocess.Popen(self.command("exec", "--timeout", str(int(self.limit * 3600) + 120), "-f", script),
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
