#!/bin/zsh -f
set -eu
umask 077
cd -- "${0:A:h}/local_enhance"
if [[ -n "${THEGO_DATA_ROOT:-}" || -n "${PYTHONPATH:-}" ]]; then
  print -u2 '请先清除 THEGO_DATA_ROOT 和 PYTHONPATH 环境变量，以免使用已有项目或其他安装。'
  exit 1
fi
if [[ -e .command-state/server.pid ]]; then
  print -u2 '请先用此目录的 abort.command 停止服务。'
  exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
  for py in "${THEGO_PYTHON:-}" /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 python3.12 python3; do
    if [[ -n "$py" ]] && "$py" -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))' 2>/dev/null; then
      "$py" -m venv .venv
      break
    fi
  done
fi
if [[ ! -x .venv/bin/python ]]; then
  print -u2 '请先安装 Python 3.12，或将 THEGO_PYTHON 设置为 Python 3.12 可执行文件的完整路径。'
  exit 1
fi
.venv/bin/python -m pip --disable-pip-version-check install -r requirements.txt
.venv/bin/python -m pip --disable-pip-version-check check
# Compile the optional bridge locally so the release never ships a host binary.
if /usr/bin/xcode-select -p >/dev/null 2>&1 && [[ -f optimizer/apple_cholesky.c ]]; then
  if ! /usr/bin/clang -O3 -Wall -Wextra -Werror -dynamiclib -framework Accelerate \
      optimizer/apple_cholesky.c -o optimizer/apple_cholesky.dylib; then
    print -u2 '可选的 Accelerate 模块编译失败，保留兼容求解路径。'
  fi
fi
.venv/bin/python -B - <<'PY'
from pathlib import Path
import os, shutil, tempfile
import fastapi, gmsh, numpy, scipy, python_multipart, uvicorn
from gui.projects import ProjectStore
from gui.storage_root import APP, PIN, initialize, activate, check, data_root
volume = APP.parent / "Thego Data"
if os.path.lexists(APP / PIN):
    data_root()
    print("已安装，保留现有数据目录及配置。")
elif os.path.lexists(volume):
    raise SystemExit("Thego Data 已存在且未关联。未覆盖数据，请在全新目录解压或按 README 恢复关联。")
else:
    with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".first-install-") as tmp:
        dst = Path(tmp) / "new"
        initialize(dst)
        store = ProjectStore(dst)
        pid = store.create("Thego 示例")["id"]
        for name in ("demo_heatsink_3d", "demo_pulsed_3d"):
            src = APP / "cases" / name
            stage = Path(tmp) / name
            shutil.copytree(src, stage)
            store.publish(stage, name, pid)
        if check(dst) != {"projects":1, "cases":2, "runs":2}:
            raise SystemExit("示例校验失败，请重新解压原始分发包。")
        if os.path.lexists(volume):
            raise SystemExit("目标已存在，安装终止。")
        dst.rename(volume)
        activate(APP, volume)
        print("已创建独立数据目录，包含两个示例和两条示例结果。")
PY
print '安装完成。双击同一文件夹中的 launch.command 启动 Thego。'
