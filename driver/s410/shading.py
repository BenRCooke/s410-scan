"""Build the shading upload from Plustek's calibration file (SCnnn.shd).

File layout (verified against recorded uploads):
  0..11   AFE gain R,G,B and offset R,G,B as little-endian u16
  12..23  dpi u16, ..., entry count
  24..    shading table
Upload stream = 24 zero bytes + table, cut into 504-byte pieces each followed by 8 zero
bytes (512-byte USB blocks).  The total upload length is taken from the recording.
"""
from __future__ import annotations

import base64
import configparser
import json
import os
import struct
from pathlib import Path

# Calibration written by the optional Wine fallback (vendor driver).
CAL_DIR = Path(os.environ.get("S410_ROOT", Path(__file__).resolve().parents[2])) / "wine/prefix/drive_c/ProgramData/Plustek/FE5020"


def read_shd(dpi: int) -> bytes:
    return (CAL_DIR / f"SC{dpi}.shd").read_bytes()


NATIVE_CAL = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "s410/calibration.json"


def read_calibration(dpi: int) -> tuple[bytes, list[int]]:
    try:
        text = NATIVE_CAL.read_text()
    except FileNotFoundError:
        shd = read_shd(dpi)
        ini = configparser.ConfigParser()
        ini.read(CAL_DIR / "ExposureTime.ini")
        exp = [int(ini["SYSTEM"][f"EXPOSURE_{c}{dpi}"]) for c in "RGB"]
        return shd, exp
    data = json.loads(text)
    if data["version"] != 1:
        raise ValueError("Unknown native calibration version")
    mode = data["modes"][str(dpi)]
    shd = base64.b64decode(mode["shading"], validate=True)
    exp = mode["exposure"]
    count = {300: 7770, 600: 15420}[dpi]
    if (len(shd) != 24 + count * 4 or struct.unpack_from("<HHII", shd, 12) != (dpi, 0, 1, count)
            or len(exp) != 3 or any(type(x) is not int or not 0 < x <= 2632 for x in exp)):
        raise ValueError("Invalid native calibration; recalibrate with the white sheet")
    gains, offsets = afe_values(shd)
    if any(not 0 <= x <= 255 for x in gains + offsets):
        raise ValueError("Invalid native calibration AFE settings")
    return shd, exp


def afe_values(shd: bytes) -> tuple[list[int], list[int]]:
    v = struct.unpack_from("<6H", shd, 0)
    return list(v[:3]), list(v[3:6])


def upload_payload(shd: bytes) -> bytes:
    """Bytes announced in the AHB header; the bulk transfer pads this to a 512 multiple."""
    stream = b"\0" * 24 + shd[24:]
    out = bytearray()
    for i in range(0, len(stream), 504):
        piece = stream[i:i + 504]
        out += piece + (b"\0" * 8 if len(piece) == 504 else b"")
    return bytes(out)
