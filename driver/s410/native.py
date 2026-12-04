"""Native (Wine-free) scanning for the Plustek MobileOffice S410 Plus.

Each supported mode has a *profile*: the USB program recorded from Plustek's driver for that
mode (see profiles/README).  At scan time the program is replayed with these parts rebuilt:

  * line count   regs 0x25-0x27: colour = 3*lines+3, gray = lines+1
  * shading      AHB 0x10014000 upload, built from SCnnn.shd (shading.py)
  * AFE          offsets (AFE regs 2-4) and gains (5-7) from the .shd header
  * exposure     regs 0x8a-0x92 (R,G,B 24-bit) from ExposureTime.ini
  * image read   dynamic: before every chunk read reg 0x101; bit 0x08 set = trailing edge
                 has passed the paper sensor -> read `tail` more lines, then stop.
"""
from __future__ import annotations

import json
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import usb.core

from . import shading
from .replay import Replayer, load_ops

PROFILE_DIR = Path(__file__).resolve().parent / "profiles"


@dataclass
class Profile:
    name: str
    color: bool
    dpi: int
    width: int          # pixels per line
    chunk_lines: int    # lines per AHB read in the recording
    tail: int           # lines read after the trailing edge passes the sensor
    cap_extra: int      # extra lines the device delivers beyond the programmed count
    trace: Path
    cal: dict           # calibration values in force when the profile was recorded

    @property
    def line_bytes(self):
        return self.width * (3 if self.color else 1)

    def lincnt(self, lines):
        return 3 * lines + 3 if self.color else lines + 1


def load_profiles() -> dict[str, Profile]:
    meta = json.loads((PROFILE_DIR / "profiles.json").read_text())
    return {k: Profile(name=k, trace=PROFILE_DIR / v.pop("trace"), **v) for k, v in meta.items()}


def current_calibration(dpi: int) -> dict:
    shd, exp = shading.read_calibration(dpi)
    gains, offsets = shading.afe_values(shd)
    return {"gains": gains, "offsets": offsets, "exposure": exp, "shading": shd}


class ScanAborted(RuntimeError):
    pass


class NativeScanner:
    def __init__(self, log=print):
        self.log = log
        self.profiles = load_profiles()

    # ------------------------------------------------------------ program patching
    def build(self, prof: Profile, lines: int) -> tuple[list, int, int, dict]:
        """Returns (ops, image_start_index, image_end_index, patch_counts)."""
        ops = load_ops(str(prof.trace))
        rec, cur = prof.cal, current_calibration(prof.dpi)
        shd = cur["shading"]
        counts = {"lincnt": 0, "shading": 0, "afe": 0, "exposure": 0}
        lc = prof.lincnt(lines)
        rec_exp = {tuple(rec["exposure"])}
        out = []
        i = 0
        while i < len(ops):
            r = dict(ops[i])
            if r["op"] == "ctrl_out" and r["val"] == 0x83:
                b = bytearray.fromhex(r["data"])
                pairs = {b[j]: j for j in range(0, len(b) - 1, 2)}
                if {0x25, 0x26, 0x27} <= pairs.keys() and any(b[pairs[k] + 1] for k in (0x25, 0x26, 0x27)):
                    for k, v in zip((0x25, 0x26, 0x27), lc.to_bytes(3, "big")):
                        b[pairs[k] + 1] = v
                    counts["lincnt"] += 1
                # exposure (24-bit big-endian per channel at 0x8a / 0x8d / 0x90)
                for ch, base in enumerate((0x8a, 0x8d, 0x90)):
                    if {base, base + 1, base + 2} <= pairs.keys():
                        v = int.from_bytes(bytes(b[pairs[base + k] + 1] for k in range(3)), "big")
                        if v and v == rec["exposure"][ch]:
                            for k, x in enumerate(cur["exposure"][ch].to_bytes(3, "big")):
                                b[pairs[base + k] + 1] = x
                            counts["exposure"] += 1
                # AFE: 51 <reg> 5d <hi> 5e <lo>
                if len(b) == 6 and b[0] == 0x51 and b[2] == 0x5D and b[4] == 0x5E and 2 <= b[1] <= 7:
                    reg = b[1]
                    rv = rec["offsets"][reg - 2] if reg <= 4 else rec["gains"][reg - 5]
                    cv = cur["offsets"][reg - 2] if reg <= 4 else cur["gains"][reg - 5]
                    if (b[3] << 8 | b[5]) == rv:
                        b[3], b[5] = cv >> 8, cv & 0xFF
                        counts["afe"] += 1
                r["data"] = b.hex()
                out.append(r); i += 1
                continue
            if r["op"] == "ctrl_out" and r["val"] == 0x82 and r["idx"] == 1 and r["data"][:8] == "00400110":
                payload = shading.upload_payload(shd)
                # the header may be followed by a write-ack read before the bulk data
                j = i + 1
                while j < len(ops) and (ops[j]["op"] == "bulk_out" or
                                        (ops[j]["op"] == "ctrl_in" and ops[j]["idx"] == 0x20)):
                    j += 1
                rec_total = sum(ops[k]["len"] for k in range(i + 1, j) if ops[k]["op"] == "bulk_out")
                padded = payload + b"\0" * (-len(payload) % 512)
                if len(padded) != rec_total:
                    raise ValueError(f"shading size {len(padded)} != recorded {rec_total}")
                hdr = bytes.fromhex(r["data"])[:4] + struct.pack("<I", len(payload))
                r["data"] = hdr.hex()
                out.append(r)
                # same split as the recording
                pos = 0
                for k in range(i + 1, j):
                    if ops[k]["op"] != "bulk_out":
                        out.append(ops[k]); continue
                    n = ops[k]["len"]
                    out.append({**ops[k], "data": padded[pos:pos + n].hex()}); pos += n
                counts["shading"] += 1
                i = j
                continue
            out.append(r); i += 1
        # image phase: first image AHB header .. last bulk_in
        img = [k for k, r in enumerate(out) if r["op"] == "ctrl_out" and r["val"] == 0x82 and r["idx"] == 0
               and r["data"][:8] == "00000010"]
        last_bulk = max(k for k, r in enumerate(out) if r["op"] == "bulk_in")
        start = img[0]
        # include the status read that precedes the first chunk in the dynamic loop instead
        while start > 0 and out[start - 1]["op"] == "ctrl_in" and out[start - 1]["val"] == 0x18E \
                and out[start - 1]["idx"] == 0x122:
            start -= 1
        return out, start, last_bulk + 1, counts

    # ------------------------------------------------------------ scanning
    def scan(self, key: str, lines: int, sink, dev=None) -> dict:
        prof = self.profiles[key]
        ops, s, e, counts = self.build(prof, lines)
        rp = Replayer(log=self.log, dev=dev)
        try:
            st = rp.run(ops[:s], sink)                  # set-up, motor, shading, feed
            if st["poll_timeouts"]:
                raise ScanAborted("scanner did not reach the expected state while preparing")
            got = self._read_image(rp, prof, lines, sink)
            rp.run(ops[e:], sink)                       # stop, eject, park
        finally:
            rp.close()
            try:
                log = Path.home() / ".cache/s410/native_last.json"
                log.write_text(json.dumps({"profile": key, "lines": lines, "chunks": getattr(self, "chunk_log", [])}))
            except OSError:
                pass
        return {"lines": got, "line_bytes": prof.line_bytes, "width": prof.width, "patches": counts}

    def _read_image(self, rp: Replayer, prof: Profile, lines: int, sink) -> int:
        d = rp.dev
        cap = lines + prof.cap_extra
        total, tail_left = 0, None
        self.chunk_log = []
        t0 = time.monotonic()
        while True:
            stv = bytes(d.ctrl_transfer(0xC0, 0x04, 0x18E, 0x122, 2, 5000))[0]
            self.chunk_log.append((round(time.monotonic() - t0, 4), stv, total))
            if tail_left is None and stv & 0x08:
                tail_left = prof.tail
            n = min(prof.chunk_lines, cap - total)
            if tail_left is not None:
                n = min(n, tail_left)
            if n <= 0:
                break
            nbytes = n * prof.line_bytes
            rp.carry.clear()
            d.ctrl_transfer(0x40, 0x04, 0x82, 0, struct.pack("<II", 0x10000000, nbytes), 5000)
            try:
                data = rp.bulk_in(nbytes, timeout=10000)
            except usb.core.USBTimeoutError:
                self.log("image read timed out: treating as end of data")
                break
            sink.write(data)
            got = len(data) // prof.line_bytes
            total += got
            if tail_left is not None:
                tail_left -= got
            if got < n:
                break
        return total
