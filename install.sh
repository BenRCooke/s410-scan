#!/usr/bin/env bash
# Installs S410 Scan for the current user (no sudo). Undo: see UNINSTALL.md.
# The USB permission rule (60-plustek-s410.rules) needs sudo once; see README.md.
set -euo pipefail
S=$(cd -- "$(dirname -- "$0")" && pwd)
PY=$S/app-venv/bin/python

# Python environment: system packages for GTK (PyGObject), pip for the rest.
[ -x "$PY" ] || python3 -m venv --system-site-packages "$S/app-venv"
if ! "$PY" -c "import usb, numpy, PIL" 2>/dev/null; then
    "$S/app-venv/bin/pip" install -q pyusb numpy pillow
fi
if ! "$PY" -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" 2>/dev/null; then
    echo "note: the GUI needs PyGObject, GTK 4 and libadwaita (Arch: python-gobject gtk4 libadwaita)." >&2
fi
command -v tesseract >/dev/null || echo "note: OCR needs tesseract (Arch: tesseract tesseract-data-eng)." >&2

mkdir -p ~/.local/bin ~/.local/share/applications
cat > ~/.local/bin/s410-scan <<EOF
#!/bin/sh
PYTHONPATH="$S/driver" exec "$PY" -m s410.cli "\$@"
EOF
cat > ~/.local/bin/s410-scan-gui <<EOF
#!/bin/sh
PYTHONPATH="$S/driver" exec "$PY" -m s410.gui "\$@"
EOF
chmod +x ~/.local/bin/s410-scan ~/.local/bin/s410-scan-gui
cat > ~/.local/share/applications/dev.s410.Scan.desktop <<EOF
[Desktop Entry]
Type=Application
Name=S410 Scan
GenericName=Document Scanner
Comment=Scan with the Plustek MobileOffice S410 Plus
Exec=$HOME/.local/bin/s410-scan-gui
Icon=scanner
Terminal=false
Categories=Graphics;Scanning;Office;
Keywords=scan;scanner;plustek;pdf;ocr;
StartupWMClass=dev.s410.Scan
EOF
update-desktop-database ~/.local/share/applications 2>/dev/null || true
echo "installed: ~/.local/bin/s410-scan ~/.local/bin/s410-scan-gui ~/.local/share/applications/dev.s410.Scan.desktop"
if [ ! -f /etc/udev/rules.d/60-plustek-s410.rules ]; then
    echo "next: sudo install -m 644 '$S/60-plustek-s410.rules' /etc/udev/rules.d/ && sudo udevadm control --reload"
    echo "      then unplug and replug the scanner."
fi
