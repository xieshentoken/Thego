#!/bin/bash
if [[ -z ${WM_PROJECT_VERSION:-} ]]; then
    source /usr/lib/openfoam/openfoam2512/etc/bashrc || exit $?
fi
set -euo pipefail
test "$WM_PROJECT_VERSION" = v2512
build=$(cd "$(dirname "$0")" && pwd)
source_root=$(mktemp -d)
cp -R "$FOAM_APP/solvers/heatTransfer/chtMultiRegionFoam" "$source_root/cht"
cd "$source_root/cht/chtMultiRegionSimpleFoam"
cp "$build/read_design_alpha.H" .
sed -i '/#include "createFields.H"/a\    #include "read_design_alpha.H"' chtMultiRegionSimpleFoam.C
grep -F '#include "read_design_alpha.H"' chtMultiRegionSimpleFoam.C
sed -i "s@^EXE = .*@EXE = $build/chtMultiRegionLiquidFoam@" Make/files
if [[ -f "$build/face_map.py" && ${THEGO_EXACT_MAP:-1} == 1 ]]; then
    python3 "$build/face_map.py" "$FOAM_SRC/meshTools/lnInclude/mappedPatchBase.C"
    if [[ -s ThegoMapping.C ]]; then
        sed -i '1i ThegoMapping.C' Make/files
    fi
fi
wmake
test -x "$build/chtMultiRegionLiquidFoam"
