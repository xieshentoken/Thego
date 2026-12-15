"""Exercise the macOS Finder commands against an isolated copy of the GUI."""
import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Finder commands")
def test_app_lifecycle(tmp_path):
    source = Path(__file__).resolve().parents[1]
    workspace = tmp_path / "Thego test workspace"
    app = workspace / "local_enhance"
    app.mkdir(parents=True)
    for script in ("launch", "abort", "restart"):
        shutil.copy2(source.parent / f"{script}.command", workspace)
    for directory in ("gui", "optimizer", "plugin"):
        shutil.copytree(source / directory, app / directory, ignore=shutil.ignore_patterns("__pycache__", "screenshots"))
    case = Path("cases/demo_heatsink_3d/config.json")
    (app / case).parent.mkdir(parents=True)
    shutil.copy2(source / "tests/fixtures" / case, app / case)
    venv = app / ".venv"
    if sys.prefix != sys.base_prefix:
        venv.symlink_to(sys.prefix, target_is_directory=True)
    else:
        (venv / "bin").mkdir(parents=True)
        (venv / "bin/python").symlink_to(sys.executable)

    env = os.environ.copy()
    env["THEGO_NO_BROWSER"] = "1"
    env.pop("THEGO_PORT", None)
    pid_file = app / ".command-state/server.pid"

    def command(name, port=None, *, success=True):
        overrides = {} if port is None else {"THEGO_PORT": str(port)}
        result = subprocess.run([workspace / f"{name}.command"], env={**env, **overrides},
                                cwd=tmp_path, capture_output=True, text=True, timeout=45)
        if success:
            assert result.returncode == 0, result.stderr
        return result

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        port = occupied.getsockname()[1]
        occupied.listen()
        collision = command("launch", port, success=False)
        assert collision.returncode != 0 and "已被使用" in collision.stderr
        assert not pid_file.exists()
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass

    def assert_ready():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/cases", timeout=3) as response:
            assert json.load(response)[0]["case"] == "demo_heatsink_3d"

    try:
        command("launch", port)
        assert_ready()
        first = pid_file.read_text()
        command("launch")
        assert pid_file.read_text() == first

        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            collision = command("restart", occupied.getsockname()[1], success=False)
            assert collision.returncode != 0 and "已被使用" in collision.stderr
            assert pid_file.read_text() == first
            assert_ready()

        command("restart")
        assert pid_file.read_text() != first
        assert_ready()

        command("abort")
        command("abort")
        assert not pid_file.exists()
        with pytest.raises(ConnectionRefusedError):
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                pass
    finally:
        if pid_file.exists():
            command("abort")
