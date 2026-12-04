# S410 Scan: Plustek MobileOffice S410 Plus on Linux

An unofficial Linux driver, desktop app, CLI and SANE backend for the **Plustek MobileOffice
S410 Plus** sheet-fed scanner (USB `07b3:182b`). Plustek only ships Windows/macOS software
for this model, and SANE does not support it.

> **Not affiliated with Plustek.** "Plustek" and "MobileOffice" are trademarks of their
> owner and are used here only to say which hardware this works with. This project contains
> no Plustek code, binaries or files.

## Status

Works for daily scanning on the author's unit (Arch Linux/Omarchy, Hyprland):

| | |
|---|---|
| Colour 300 / 600 dpi, gray 300 dpi | tested on hardware |
| 150 / 200 dpi, black & white, gray 600 dpi | derived from the modes above in software |
| Calibration (white sheet) | native, tested on hardware |
| SANE (`scanimage`) | colour tested on hardware; gray and lineart tested in software |

**Testers wanted.** Everything so far was measured on one scanner. If you own an S410 Plus
(or a close relative with a different USB ID), please open an issue with `lsusb -v -d 07b3:`
output and whether calibration and a colour scan worked.

## Install

Requirements (Arch package names): `python`, `python-gobject`, `gtk4`, `libadwaita`.
Optional: `tesseract tesseract-data-eng` for OCR, `sane` for the SANE backend.

```bash
git clone <this repo> ~/s410-scan && cd ~/s410-scan
./install.sh        # per-user: venv, launchers, desktop entry; no sudo
sudo install -m 644 60-plustek-s410.rules /etc/udev/rules.d/ && sudo udevadm control --reload
# unplug and replug the scanner
s410-scan --status  # {'connected': True, 'paper': False, ...}
```

**Calibrate once before the first scan:** insert the white calibration sheet that came with
the scanner and run `s410-scan --calibrate` (or *Calibrate scanner…* in the app menu). It takes
about 15 seconds and covers 300 and 600 dpi. Results are stored in
`~/.config/s410/calibration.json`; a failed calibration keeps the previous one.

## Use

- **App:** launch *S410 Scan*. Pick a utility (File, PDF, OCR, Copy, E-Mail, Open), adjust its
  settings, insert a sheet. With *Scan automatically* on, scanning starts when a sheet is
  inserted. *Continuous scan* collects several sheets into one document.
- **Command line:**
  ```
  s410-scan                      # one sheet with the current template
  s410-scan -u file -f png       # image file
  s410-scan -u ocr --pages 0     # searchable PDF, keep feeding sheets, Ctrl+C to finish
  s410-scan -m bw -r 200         # black & white, 200 dpi
  s410-scan --calibrate          # with the calibration sheet inserted
  s410-scan --status
  ```
  Scans go to `~/Documents/Scans` by default.
- **SANE:** run `sane/install.sh` (needs the `sane` package, or set `S410_SANE_SDK` to an
  extracted copy). The backend is registered per user through a wrapper:
  ```bash
  s410-sane-run scanimage -L
  s410-sane-run scanimage -d s410:s410 --mode Color --resolution 300 --format=png > scan.png
  s410-sane-run simple-scan
  ```
  Close S410 Scan first: only one program can use the scanner at a time. Insert the sheet
  before starting a scan. Calibrate with `s410-scan --calibrate`.

If the scanner stops responding after an interrupted scan or calibration, unplug and replug it.

## How it works

The scanner uses a Genesys Logic GL128-family controller. Its USB protocol was worked out
by recording the USB traffic of the official Windows driver (see `wine/`), for the purpose of
interoperability. The native driver (`driver/s410/`) talks to the device directly with pyusb:

- `profiles/*.jsonl`: per-mode register/motor programs observed on the wire. At scan time
  the page length, calibration (shading table, AFE gain/offset, exposure) and image reads are
  filled in live; reading stops when the paper-end sensor reports the trailing edge.
- `calibration.py`: measures exposure, AFE gain, and dark/white references from the
  calibration sheet and builds the shading tables.
- `imaging.py`: white balance, deskew, auto-crop, brightness/contrast/gamma, gray and
  black & white, blank-page detection. `actions.py`: PDF/TIFF/JPEG/PNG output, OCR (Tesseract),
  print (`lp`), e-mail (`xdg-email`).
- `sane/backend.c`: a small SANE backend that runs one native scan per page through
  `driver/s410/sane_worker.py`.

Hardware notes: paper sensor is GPIO bit 0x08 (active low, `ctrl_in` wValue 0x8a); the device
streams RGB. Registers are read with `ctrl_in(0xC0, 0x04, 0x8E, 0x22 | reg << 8, 2)` and
replies end with the link byte 0x55.

## Tests

```bash
PYTHONPATH=driver app-venv/bin/python tools/test_white_balance.py
sh sane/test_backend.sh                     # SANE API + scanimage against a fake worker, no USB
PYTHONPATH=driver app-venv/bin/python tools/test_calibration.py CAPTURE_DIR
```

`test_calibration.py` needs a full calibration capture (`calfull.jsonl` + `calfull.bulk.bin`)
recorded with the Wine rig; captures are not in the repo because they contain image data.

## Optional: Wine rig (developers)

`wine/` runs Plustek's own Windows driver under Wine with its USB calls forwarded to pyusb
and logged; this is how new modes are recorded. You must supply the driver yourself: download
the official installer from Plustek, extract it (e.g. with `7z`/`unshield`) and run
`wine/setup.sh <path to Disk1/Data/Bin/ScanAPI/FE5020>`. It also works as a fallback backend
(`S410_BACKEND=wine`).

## Known limits

- Only the recorded profiles are native (300/600 dpi colour, 300 dpi gray); other settings
  are derived in software. Maximum page length 14 in.
- Some calibration setpoints (AFE offsets) were characterized on one unit.
- White balance is a fixed correction measured on white office paper, not an ICC profile.
- No duplex; the hardware has no buttons.

## Credits

Written by Benjamin Cooke ([@BenRCooke](https://github.com/BenRCooke)) together with
Claude (Anthropic), who did much of the reverse engineering, driver and app code.

## License

GPL-2.0-or-later. See `LICENSE`.
