"""Scanner engine for the Plustek MobileOffice S410 Plus.

Native scanning and calibration by default, with a vendor Wine fallback. A single
engine owns the USB device and serializes paper polling, calibration and scans.
"""
from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import usb.control
import usb.core
import usb.util

from . import base_regs

# Checkout root (driver/s410/engine.py -> ../..). Override with S410_ROOT.
ROOT = Path(os.environ.get("S410_ROOT", Path(__file__).resolve().parents[2]))
WINE_DIR = ROOT / "wine"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "s410"
VID, PID = 0x07B3, 0x182B
PORT = 41410

# scanapi return codes seen in the vendor code (SCANAPI_RET_*)
ERRORS = {
    -88: "Scanner is not calibrated (no shading file). Run calibration with the calibration sheet.",
    -98: "Paper jam.",
    -81: "Paper feeding error: is a sheet inserted?",
    -82: "Feeder cover open.",
    -94: "Driver call out of sequence.",
    -86: "Scanner is busy/locked.",
    -90: "Scanner not ready.",
    -89: "General scanner error.",
}


class ScanError(RuntimeError):
    pass


class NativeUnavailable(RuntimeError):
    pass


@dataclass
class RawScan:
    path: Path
    width: int
    bpl: int
    lines: int
    color: bool
    dpi: int
    order: str = "bgr"   # Plustek's DLL hands out Windows BGR; the device itself streams RGB
    native_calibrated: bool = False


class Scanner:
    def __init__(self, log=print):
        self.log = log
        self.lock = threading.RLock()
        self.dev = None
        self._base_written = False
        CACHE.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- device
    def open(self) -> bool:
        with self.lock:
            if self.dev is not None:
                return True
            dev = usb.core.find(idVendor=VID, idProduct=PID)
            if dev is None:
                return False
            try:
                if dev.is_kernel_driver_active(0):
                    dev.detach_kernel_driver(0)
            except (usb.core.USBError, NotImplementedError):
                pass
            # Avoid resetting an already configured scanner during another client's scan.
            if not usb.control.get_configuration(dev):
                dev.set_configuration()
            usb.util.claim_interface(dev, 0)
            self.dev = dev
            self._base_written = False
            return True

    def close(self):
        with self.lock:
            if self.dev is not None:
                try:
                    usb.util.release_interface(self.dev, 0)
                    usb.util.dispose_resources(self.dev)
                except usb.core.USBError:
                    pass
            self.dev = None

    def _ctrl_in(self, value, index, length):
        req = 0x04 if length > 1 else 0x0C
        return bytes(self.dev.ctrl_transfer(0xC0, req, value, index, length, 1000))

    def _read_reg(self, reg):
        d = self._ctrl_in(0x8E | (reg & 0x100), ((reg & 0xFF) << 8) | 0x22, 2)
        return d[0]

    def _ensure_awake(self):
        """Paper sensor/GPIO only report once the base register table is loaded."""
        if self._base_written:
            return
        if self._read_reg(0x01) != 0xA0:
            pairs = base_regs.pairs()
            for i in range(0, len(pairs), 32):
                buf = bytes(b for p in pairs[i:i + 32] for b in p)
                self.dev.ctrl_transfer(0x40, 0x04, 0x83, 0, buf, 1000)
        self._base_written = True

    def status(self) -> dict:
        """{'connected': bool, 'paper': bool, 'inserted': bool (latched event)}"""
        with self.lock:
            try:
                if not self.open():
                    return {"connected": False, "paper": False, "inserted": False}
                self._ensure_awake()
                # Paper sensor = GPIO bit 0x08, ACTIVE LOW (verified against the vendor driver:
                # reg 0x101 / reg 0x31 bit3 is clear in every run where it accepted the sheet).
                gpio = self._ctrl_in(0x8A, 0, 1)[0]
                return {"connected": True, "paper": not (gpio & 0x08), "inserted": False}
            except usb.core.USBError:
                self.close()
                return {"connected": False, "paper": False, "inserted": False}

    # ---------------------------------------------------------------- bridge
    def _serve(self, srv: socket.socket, trace_path: Path, stop: threading.Event):
        dev = self.dev
        conn, _ = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        carry = bytearray()
        t0 = time.time()
        with open(trace_path, "w", buffering=1) as tr:
            def rec(**kw):
                kw["t"] = round(time.time() - t0, 4)
                tr.write(json.dumps(kw) + "\n")

            def recvall(n):
                b = bytearray()
                while len(b) < n:
                    k = conn.recv(n - len(b))
                    if not k:
                        raise ConnectionError
                    b += k
                return bytes(b)

            try:
                while not stop.is_set():
                    op, a, b, c, d, e, plen = struct.unpack("<7I", recvall(28))
                    payload = recvall(plen) if plen else b""
                    st, out = 0, b""
                    try:
                        if op == 1:
                            if c == 0x82:
                                carry.clear()
                            st = dev.ctrl_transfer(a, b, c, d, payload, 5000)
                            rec(op="ctrl_out", rt=a, req=b, val=c, idx=d, data=payload.hex())
                        elif op == 2:
                            out = bytes(dev.ctrl_transfer(a, b, c, d, e, 5000)); st = len(out)
                            rec(op="ctrl_in", rt=a, req=b, val=c, idx=d, len=e, data=out.hex())
                        elif op == 3:
                            while len(carry) < e:
                                want = (e - len(carry) + 511) // 512 * 512
                                chunk = bytes(dev.read(0x81, want, a))
                                carry += chunk
                                if len(chunk) < want:
                                    break
                            out = bytes(carry[:e]); del carry[:e]; st = len(out)
                            rec(op="bulk_in", req_len=e, got=st)
                        elif op == 4:
                            st = dev.write(0x02, payload, a)
                            rec(op="bulk_out", len=len(payload), data=payload.hex())
                        elif op == 5:
                            try:
                                out = bytes(dev.read(0x83, max(e, 64), a))[:e]; st = len(out)
                                rec(op="intr_in", data=out.hex())
                            except usb.core.USBError:
                                st = 0
                        elif op == 6:
                            rec(op="log", msg=payload.decode("latin-1"))
                        elif op == 8:
                            out = struct.pack("<4H", dev.idVendor, dev.idProduct, dev.bcdDevice, 0); st = 8
                    except usb.core.USBError as ex:
                        st = -1
                        rec(op=op, err=str(ex), val=c, idx=d)
                    conn.sendall(struct.pack("<iI", st, len(out)) + out)
            except (ConnectionError, OSError):
                pass
            finally:
                conn.close()

    def _run_harness(self, args: list[str], tag: str, timeout: int) -> str:
        with self.lock:
            if not self.open():
                raise ScanError("Scanner not connected.")
            srv = socket.socket()
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", PORT))
            srv.listen(1)
            stop = threading.Event()
            trace = CACHE / f"{tag}.jsonl"
            th = threading.Thread(target=self._serve, args=(srv, trace, stop), daemon=True)
            th.start()
            env = dict(os.environ, WINEPREFIX=str(WINE_DIR / "prefix"), WINEDEBUG="-all")
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            env.setdefault("WAYLAND_DISPLAY", "wayland-1")
            env.setdefault("DISPLAY", ":0")
            dll = "Z:" + str(WINE_DIR / "dll").replace("/", "\\")
            try:
                p = subprocess.run(["wine", str(WINE_DIR / "harness.exe"), dll, *args], env=env, cwd=WINE_DIR,
                                   capture_output=True, text=True, timeout=timeout)
                out = p.stdout + p.stderr
            except subprocess.TimeoutExpired as ex:
                out = (ex.stdout or b"").decode(errors="replace") if isinstance(ex.stdout, bytes) else (ex.stdout or "")
                subprocess.run(["wineserver", "-k"], env=env)
                raise ScanError(f"Driver timed out after {timeout}s; unplug/replug the scanner if it stops responding.")
            finally:
                stop.set()
                srv.close()
                th.join(5)
                self._base_written = True  # driver leaves the chip initialised
            (CACHE / f"{tag}.harness.log").write_text(out)
            return out

    # ---------------------------------------------------------------- operations
    def calibrate(self) -> None:
        if os.environ.get("S410_BACKEND", "native") == "wine":
            self._calibrate_wine()
            return
        from . import calibration
        with self.lock:
            if not self.status()["paper"]:
                raise ScanError("No calibration sheet in the feed slot.")
            try:
                calibration.save(calibration.measure(self.dev, self.log))
            except (OSError, ValueError, RuntimeError) as e:
                self.close()
                raise ScanError(f"Native calibration failed: {e}. Previous settings were kept. "
                                "If the scanner no longer responds, unplug and replug it.") from e
            finally:
                self._base_written = False

    def _calibrate_wine(self) -> None:
        out = self._run_harness(["calibrate", "4"], "calibrate", 240)
        m = re.search(r"apiDoCalibration\(4\) -> (-?\d+)", out)
        if not m or int(m.group(1)) != 0:
            code = int(m.group(1)) if m else None
            raise ScanError(f"Calibration failed ({code}): {ERRORS.get(code, 'see ~/.cache/s410/calibrate.harness.log')}")

    def scan(self, color: bool = True, dpi: int = 300, width_in: float = 8.5, height_in: float = 14.0) -> RawScan:
        backend = os.environ.get("S410_BACKEND", "native")
        if backend == "native":
            try:
                return self.scan_native(color, dpi, height_in)
            except NativeUnavailable as e:
                if not (WINE_DIR / "harness.exe").exists():
                    raise ScanError("Scanner is not calibrated yet. Insert the white calibration "
                                    "sheet and run: s410-scan --calibrate") from e
                self.log(f"native backend unavailable ({e}); using Wine")
        return self.scan_wine(color, dpi, width_in, height_in)

    def scan_native(self, color: bool, dpi: int, height_in: float) -> RawScan:
        from . import native, shading
        hw_dpi = 600 if dpi > 300 else 300
        key = f"{'color' if color else 'gray'}{hw_dpi}"
        if not color and hw_dpi == 600:
            key = "color600"            # gray 600 is derived from colour 600
        try:
            ns = native.NativeScanner(log=self.log)
            if key not in ns.profiles:
                raise NativeUnavailable(f"no profile {key}")
            native_calibrated = shading.NATIVE_CAL.is_file()
            native.current_calibration(hw_dpi)
        except (OSError, KeyError, ValueError) as e:
            raise NativeUnavailable(str(e))
        prof = ns.profiles[key]
        lines = int(round(min(height_in, 14.0) * hw_dpi))
        fd, tmp = tempfile.mkstemp(prefix="s410-", suffix=".raw", dir=CACHE)
        os.close(fd)
        with self.lock:
            if not self.open():
                raise ScanError("Scanner not connected.")
            if not self.status()["paper"]:
                os.unlink(tmp)
                raise ScanError("No sheet in the feed slot.")
            try:
                with open(tmp, "wb") as sink:
                    res = ns.scan(key, lines, sink, dev=self.dev)
            except usb.core.USBError as e:
                os.unlink(tmp)
                self.close()
                raise ScanError(f"USB error during scan ({e}). If the scanner stops responding, unplug and replug it.")
            except native.ScanAborted as e:
                os.unlink(tmp)
                raise ScanError(str(e))
            finally:
                self._base_written = True
        if res["lines"] == 0:
            os.unlink(tmp)
            raise ScanError("No image data received: is a sheet inserted?")
        return RawScan(Path(tmp), prof.width, prof.line_bytes, res["lines"], prof.color, hw_dpi, "rgb",
                       native_calibrated=native_calibrated)

    def scan_wine(self, color: bool = True, dpi: int = 300, width_in: float = 8.5, height_in: float = 14.0) -> RawScan:
        hw_dpi = 600 if dpi > 300 else 300
        fd, tmp = tempfile.mkstemp(prefix="s410-", suffix=".raw", dir=CACHE)
        os.close(fd)
        win = "Z:" + tmp.replace("/", "\\")
        out = self._run_harness(["scan", "color" if color else "gray", str(hw_dpi), win,
                                 str(width_in * 300), str(height_in * 300)], "scan", 180)
        m = re.search(r"apiStartScan -> (-?\d+)", out)
        if m and int(m.group(1)) != 0:
            code = int(m.group(1))
            os.unlink(tmp)
            raise ScanError(ERRORS.get(code, f"Scan failed (driver code {code})."))
        m = re.search(r"SCAN DONE width=(\d+) bpl=(\d+) lines=(\d+)", out)
        if not m:
            os.unlink(tmp)
            raise ScanError("Scan did not complete; see ~/.cache/s410/scan.harness.log")
        w, bpl, lines = map(int, m.groups())
        if lines == 0:
            os.unlink(tmp)
            raise ScanError("No image data received: is a sheet inserted?")
        return RawScan(Path(tmp), w, bpl, lines, color, hw_dpi)
