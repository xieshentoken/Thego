#!/bin/bash
source /usr/lib/openfoam/openfoam2512/etc/bashrc || exit $?
set -euo pipefail
source_root=$(mktemp -d)
cp -R "$FOAM_APP/solvers/heatTransfer/chtMultiRegionFoam" "$source_root/cht"
cd "$source_root/cht/chtMultiRegionSimpleFoam"
cp /build/read_design_alpha.H .
sed -i '/#include "createFields.H"/a\    #include "read_design_alpha.H"' chtMultiRegionSimpleFoam.C
grep -F '#include "read_design_alpha.H"' chtMultiRegionSimpleFoam.C
sed -i 's@^EXE = .*@EXE = /build/chtMultiRegionLiquidFoam@' Make/files
wmake
test -x /build/chtMultiRegionLiquidFoam
