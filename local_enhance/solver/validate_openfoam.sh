#!/usr/bin/env bash
# Compile gradThermalOptFoam and validate it against the Python reference solver.
#
# Needs a sourced OpenFOAM environment (OpenFOAM.com v2006+ or OpenFOAM.org v9+), e.g.
#   source /usr/lib/openfoam/openfoam2406/etc/bashrc        # Linux package
# or run it inside an OpenFOAM development container (see README, "OpenFOAM validation").
#
# What it checks (tests/test_adjoint_fd.py, skipped when OpenFOAM is absent):
#   test_openfoam_adjoint_fd             finite-difference check of the C++ adjoint gradient
#   test_openfoam_matches_python_backend same mesh: T_KS / T_max to 1e-6 K, gradients to 1e-5
#   transient adjoint, Python parity and final-step/empty KS-window checks
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/.." && pwd)"
PYTHON="${PYTHON:-$root/.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON="$(command -v python3)"

if ! command -v wmake >/dev/null 2>&1; then
  echo "wmake not found: source your OpenFOAM environment first." >&2
  exit 1
fi
echo "OpenFOAM ${WM_PROJECT_VERSION:-unknown} (${WM_PROJECT:-?}), python: $PYTHON"

echo "== wmake"
(cd "$here/gradThermalOptFoam" && wmake) 2>&1 | tee "$here/wmake.log"
if ! command -v gradThermalOptFoam >/dev/null 2>&1; then
  echo "gradThermalOptFoam is not on PATH after wmake (expected in \$FOAM_USER_APPBIN)." >&2
  echo "Compiler output: $here/wmake.log" >&2
  exit 1
fi

echo "== OpenFOAM tests"
cd "$root"
"$PYTHON" -m pytest -v -p no:cacheprovider tests/test_adjoint_fd.py -k openfoam -rs
