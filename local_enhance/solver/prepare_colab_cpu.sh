#!/bin/bash
# Run explicitly in an Ubuntu 24.04 x86_64 Colab CPU runtime, after the normal Thego prerequisites.
set -euo pipefail
test "$(uname -m)" = x86_64 && test "$(uname -s)" = Linux || exit 2
source /etc/os-release
test "$ID:$VERSION_ID" = ubuntu:24.04 || exit 2
test "$EUID" = 0 || exit 2
case ${1:-} in
    ""|--openfoam) ;;
    *) echo "Usage: bash prepare_colab_cpu.sh [--openfoam]" >&2; exit 2 ;;
esac
export DEBIAN_FRONTEND=noninteractive
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
if [[ ${1:-} == --openfoam ]]; then
    if ! dpkg-query -W -f='${Status}' openfoam2512-dev 2>/dev/null | grep -q 'install ok installed'; then
        curl -fsSL https://dl.openfoam.com/pubkey.gpg -o openfoam.asc
        gpg --dearmor -o foam.gpg openfoam.asc
        fingerprint=$(gpg --show-keys --with-colons foam.gpg | awk -F: '$1=="fpr" {print $10}')
        test "$fingerprint" = DC93C096174122E256DA24063386DD74948D208F
        install -m 644 foam.gpg /usr/share/keyrings/thego-foam.gpg
        echo 'deb [arch=amd64 signed-by=/usr/share/keyrings/thego-foam.gpg] https://dl.openfoam.com/repos/deb noble main' > /etc/apt/sources.list.d/thego-foam.list
    fi
fi
apt-get update -qq
if [[ ${1:-} == --openfoam ]]; then
    apt-get install -y -qq openfoam2512-dev openfoam2512 libopenmpi-dev
    bash -c 'source /usr/lib/openfoam/openfoam2512/etc/bashrc && test "$WM_PROJECT_VERSION" = v2512 && command -v wmake && command -v chtMultiRegionSimpleFoam'
fi
apt-get install -y -qq calculix-ccx libarpack2-dev libspooles-dev libsuitesparse-dev gfortran build-essential libglu1-mesa
python -m pip install 'mkl==2025.3.1'
python -m pip install --no-deps 'mkl-include==2026.2.2'
python -m pip install --no-deps 'pypardiso==0.4.7' 'scikit-sparse==0.4.16'
python -c 'import sksparse.cholmod, pypardiso'
exe=/usr/local/bin/ccx-pardiso
if [[ -x $exe && -f $exe.sha256 ]] && [[ $(sha256sum "$exe" | cut -d' ' -f1) == "$(cat "$exe.sha256")" ]]; then
    echo 'Reusing checked ccx-pardiso'
    exit 0
fi
curl -fLsS https://www.dhondt.de/ccx_2.21.src.tar.bz2 -o ccx.tar.bz2
echo '52a20ef7216c6e2de75eae460539915640e3140ec4a2f631a9301e01eda605ad  ccx.tar.bz2' | sha256sum -c -
tar xjf ccx.tar.bz2
cd CalculiX/ccx_2.21/src
sed -i -e 's@-I ../../../SPOOLES.2.2@-I/usr/include/spooles -DPARDISO -fopenmp@' \
    -e 's/^FFLAGS =.*/FFLAGS = -O2 -fopenmp -fallow-argument-mismatch/' \
    -e 's/ccx_2.21.a  $(LIBS)/ccx_2.21.a/' Makefile
make -j"$(nproc)" LIBS="-lspooles -larpack -L/usr/local/lib -l:libmkl_rt.so.2 -lpthread -lm -ldl"
cat > probe.inp <<'DECK'
*NODE
1,0,0,0
2,1,0,0
3,0,1,0
4,0,0,1
*ELEMENT,TYPE=C3D4,ELSET=SOLID
1,1,2,3,4
*NSET,NSET=TIP
2
*MATERIAL,NAME=MAT
*ELASTIC
100000.,0.25
*SOLID SECTION,ELSET=SOLID,MATERIAL=MAT
*BOUNDARY
1,1,3
2,2,3
3,3,3
*STEP
*STATIC
*CLOAD
2,1,1.
*NODE PRINT,NSET=TIP
U
*END STEP
DECK
MKL_THREADING_LAYER=GNU MKL_NUM_THREADS=2 OMP_NUM_THREADS=2 ./ccx_2.21 -i probe > probe.log
grep -iq 'using the symmetric pardiso solver' probe.log
grep -q 'Job finished' probe.log
awk '$1 == 2 && $2 > 0.00005999 && $2 < 0.00006001 {pass=1} END {exit !pass}' probe.dat
install -m 755 ccx_2.21 /usr/local/bin/ccx-pardiso
sha256sum /usr/local/bin/ccx-pardiso | cut -d' ' -f1 > /usr/local/bin/ccx-pardiso.sha256
echo 'Thego Linux CPU solvers ready. OpenFOAM verification still requires OpenCFD v2512 with wmake.'
