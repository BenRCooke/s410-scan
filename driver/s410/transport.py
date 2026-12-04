"""USB transport for the Plustek MobileOffice S410 Plus (07b3:182b, GL128-family ASIC).

Mirrors the vendor driver's usbscan.sys usage (scanapi_x64.dll):
  READ_REGISTERS  -> control IN  0xC0, bRequest 0x04 (len>1) / 0x0C (len==1)
  WRITE_REGISTERS -> control OUT 0x40, bRequest 0x04 (len>1) / 0x0C (len==1)
Register read:  wValue 0x8e|(reg&0x100), wIndex (reg<<8)|0x22, 2 bytes [val, 0x55]
Register write: wValue 0x83|(reg&0x100), wIndex 0, payload [reg&0xff, val]*n (<=32 pairs)
"""
from __future__ import annotations

import usb.core
import usb.util

VID, PID = 0x07B3, 0x182B
EP_BULK_IN, EP_BULK_OUT, EP_INTR_IN = 0x81, 0x02, 0x83
LINK_OK = 0x55
TIMEOUT_MS = 2000


class ScannerIOError(IOError):
    pass


class Transport:
    def __init__(self, dev: usb.core.Device | None = None, log=None):
        self.dev = dev or usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise ScannerIOError("Plustek S410 Plus (07b3:182b) not found")
        self.log = log
        if self.dev.is_kernel_driver_active(0):
            self.dev.detach_kernel_driver(0)
        self.dev.set_configuration()
        usb.util.claim_interface(self.dev, 0)
        self.shadow: dict[int, int] = {}

    # -- raw vendor requests -------------------------------------------------
    def ctrl_in(self, value: int, index: int, length: int) -> bytes:
        req = 0x04 if length > 1 else 0x0C
        data = bytes(self.dev.ctrl_transfer(0xC0, req, value, index & 0xFFFF, length, TIMEOUT_MS))
        if self.log:
            self.log(f"IN  v={value:04x} i={index:04x} -> {data.hex()}")
        return data

    def ctrl_out(self, value: int, index: int, data: bytes) -> None:
        req = 0x04 if len(data) > 1 else 0x0C
        if self.log:
            self.log(f"OUT v={value:04x} i={index:04x} <- {bytes(data).hex()}")
        n = self.dev.ctrl_transfer(0x40, req, value, index & 0xFFFF, bytes(data), TIMEOUT_MS)
        if n != len(data):
            raise ScannerIOError(f"short control write {n}/{len(data)}")

    # -- registers -------------------------------------------------------------
    def read_reg(self, reg: int) -> int:
        d = self.ctrl_in(0x8E | (reg & 0x100), ((reg & 0xFF) << 8) | 0x22, 2)
        if len(d) != 2 or d[1] != LINK_OK:
            raise ScannerIOError(f"bad register read 0x{reg:03x}: {d.hex()}")
        return d[0]

    def read_reg16(self, reg: int) -> int:
        """16-bit register read (3 bytes: lo, hi, 0x55)."""
        d = self.ctrl_in(0x8E | (reg & 0x100), ((reg & 0xFF) << 8) | 0x22, 3)
        if d[2] != LINK_OK:
            raise ScannerIOError(f"bad reg16 read 0x{reg:03x}: {d.hex()}")
        return (d[1] << 8) | d[0]

    def write_regs(self, pairs) -> None:
        """Write [(reg, val), ...] in vendor order, batching 32 pairs per transfer."""
        lo, hi = bytearray(), bytearray()
        for reg, val in pairs:
            buf = hi if reg & 0x100 else lo
            buf += bytes((reg & 0xFF, val & 0xFF))
            self.shadow[reg] = val & 0xFF
            if len(lo) == 0x40:
                self.ctrl_out(0x83, 0, lo); lo = bytearray()
            if len(hi) == 0x40:
                self.ctrl_out(0x183, 0, hi); hi = bytearray()
        if lo:
            self.ctrl_out(0x83, 0, lo)
        if hi:
            self.ctrl_out(0x183, 0, hi)

    def write_reg(self, reg: int, val: int) -> None:
        self.write_regs([(reg, val)])

    def write_reg16(self, reg: int, val: int) -> None:
        self.write_regs([(reg, (val >> 8) & 0xFF), (reg + 1, val & 0xFF)])

    def write_reg24(self, reg: int, val: int) -> None:
        self.write_regs([(reg, (val >> 16) & 0xFF), (reg + 1, (val >> 8) & 0xFF), (reg + 2, val & 0xFF)])

    # -- bulk / interrupt ------------------------------------------------------
    def bulk_in(self, n: int, timeout: int = 10000) -> bytes:
        return bytes(self.dev.read(EP_BULK_IN, n, timeout))

    def bulk_out(self, data: bytes, timeout: int = 10000) -> None:
        self.dev.write(EP_BULK_OUT, data, timeout)

    def intr_in(self, timeout: int = 100) -> int | None:
        try:
            return bytes(self.dev.read(EP_INTR_IN, 1, timeout))[0]
        except usb.core.USBTimeoutError:
            return None

    def close(self) -> None:
        usb.util.release_interface(self.dev, 0)
        usb.util.dispose_resources(self.dev)
