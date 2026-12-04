#!/usr/bin/env bash
# OPTIONAL. Sets up a Wine rig that runs Plustek's own Windows driver, for recording USB
# traces or as a fallback. Not needed for normal use. No Plustek files ship with this
# project: extract the official installer yourself (e.g. with 7z/unshield) and pass the
# directory that contains ScanApi_x64.dll and ScanApi_07B3_182B_x64.ini:
#   wine/setup.sh /path/to/Disk1/Data/Bin/ScanAPI/FE5020
# Needs wine and a MinGW-w64 cross compiler (CC, default x86_64-w64-mingw32-gcc).
set -euo pipefail
W=$(cd -- "$(dirname -- "$0")" && pwd)
PFX=$W/prefix
VEND=${1:?usage: wine/setup.sh <extracted FE5020 driver directory>}
CC=${CC:-x86_64-w64-mingw32-gcc}
[ -f "$VEND/ScanApi_07B3_182B_x64.ini" ] || { echo "No ScanApi_07B3_182B_x64.ini in $VEND" >&2; exit 1; }

mkdir -p "$W/dll" "$W/traces"
# 1. driver files (copy of the vendor FE5020 folder) with the logger switched on
cp -r "$VEND/." "$W/dll/"
sed -i 's/^IsWritelog=0/IsWritelog=1/' "$W/dll/Module.ini"
# 2. build the harness
"$CC" -O1 -Wall -o "$W/harness.exe" "$W/harness.c" -lws2_32
# 3. dedicated 64-bit prefix
export WINEPREFIX=$PFX WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
[ -f "$PFX/system.reg" ] || wineboot -i >/dev/null 2>&1
# 4. vendor settings -> prefix registry (strip the non-registry [system] header block)
python3 -I - "$W/dll/ScanApi_07B3_182B_x64.ini" "$W/s410.reg" <<'EOF'
import sys
src = open(sys.argv[1], encoding="latin-1").read().splitlines()
out, keep = ["Windows Registry Editor Version 5.00", ""], False
for l in src:
    if l.startswith("["):
        keep = l.startswith("[HKEY_")
    if keep:
        out.append(l)
text = "\r\n".join(out) + "\r\n"
# also mirror under Wow6432Node (Module.ini VXDPATH_X64 points there)
text += text.split("\r\n", 2)[2].replace("HKEY_LOCAL_MACHINE\\SOFTWARE\\", "HKEY_LOCAL_MACHINE\\SOFTWARE\\Wow6432Node\\")
open(sys.argv[2], "w", encoding="utf-16").write("\ufeff" + text)
EOF
wine regedit /S "$(winepath -w "$W/s410.reg")" 2>/dev/null
wineserver -w
echo "registry check:"; grep -c "PID_182B" "$PFX/system.reg"
echo setup done
