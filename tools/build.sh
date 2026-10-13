#!/bin/bash
# Build EBOOT.PBP and stage the game folder in dist/SnatcherPSP/ (EBOOT.PBP + README.txt + data/).
#
#   bash tools/build.sh
#
# Needs the PSP toolchain (https://pspdev.github.io, psp-cmake on the PATH or in $PSPDEV/bin) and the data made by
#   python tools/make_data.py "Snatcher (USA).cue"
# On Windows run it inside WSL (Ubuntu).
set -e
cd "$(dirname "$0")/.."

export PSPDEV="${PSPDEV:-$HOME/pspdev}"
export PATH="$PATH:$PSPDEV/bin"
command -v psp-cmake >/dev/null || { echo "psp-cmake not found: install the PSP toolchain (pspdev) and set PSPDEV"; exit 1; }

for f in src/spvm_table.h src/gun_gen.c src/fx_gen.c; do
    [ -f "$f" ] || { echo "$f is missing: run  python tools/make_data.py \"Snatcher (USA).cue\"  first (it is generated from your own disc)"; exit 1; }
done

mkdir -p build dist/SnatcherPSP
cd build
psp-cmake .. >/dev/null          # always re-configure: picks up pbp/ICON0.png, PIC1.png ... added since the last build
make -j"$(nproc)"
cp EBOOT.PBP ../dist/SnatcherPSP/EBOOT.PBP
[ -f ../pbp/README.txt ] && cp ../pbp/README.txt ../dist/SnatcherPSP/README.txt

if [ -d ../extracted/psp ]; then
    mkdir -p ../dist/SnatcherPSP/data
    cp -ru ../extracted/psp/. ../dist/SnatcherPSP/data/
else
    echo "warning: extracted/psp/ not found, the game folder has no data yet (python tools/make_data.py ...)"
fi
echo "dist/SnatcherPSP: $(du -sh ../dist/SnatcherPSP | cut -f1)"
ls -la EBOOT.PBP ../dist/SnatcherPSP
