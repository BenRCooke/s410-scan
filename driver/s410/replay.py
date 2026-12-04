"""Native (Wine-free) scan by replaying a USB trace recorded from Plustek's driver.

Writes are sent verbatim. A run of identical status reads (a poll loop in the vendor driver)
is replayed as: poll until the device returns the value the recording ended with.
Bulk reads that follow an AHB read header for 0x10000000 are image data.

usage: python -m s410.replay <trace.jsonl> <out.raw> [--dry-run]
"""
from __future__ import annotations

import itertools
import json
import sys
import time

import usb.core
import usb.util

VID, PID = 0x07B3, 0x182B


def load_ops(path):
    rows = [json.loads(l) for l in open(path)]
    io = [r for r in rows if r.get("op") in ("ctrl_in", "ctrl_out", "bulk_in", "bulk_out")]
    if any(r.get("err") for r in io):
        raise SystemExit("trace contains USB errors; refusing to replay it")

    def key(r):
        return ("in", r["val"], r["idx"], r["len"]) if r["op"] == "ctrl_in" else (id(r),)

    ops = []
    for _, grp in itertools.groupby(io, key=key):
        g = list(grp)
        r = g[0]
        if r["op"] == "ctrl_in" and len(g) > 1:
            ops.append({"op": "poll", "rt": r["rt"], "req": r["req"], "val": r["val"], "idx": r["idx"],
                        "len": r["len"], "want": g[-1]["data"], "t": r["t"], "dur": g[-1]["t"] - r["t"], "n": len(g)})
        else:
            ops.extend(g)
    return ops


class Replayer:
    def __init__(self, log=print, dev=None):
        self.log = log
        self.carry = bytearray()
        self.owned = dev is None
        if dev is not None:
            self.dev = dev
            return
        dev = usb.core.find(idVendor=VID, idProduct=PID)
        if dev is None:
            raise SystemExit("scanner not found")
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except (usb.core.USBError, NotImplementedError):
            pass
        dev.set_configuration()
        usb.util.claim_interface(dev, 0)
        self.dev = dev
        self.carry = bytearray()

    def bulk_in(self, n, timeout=20000):
        while len(self.carry) < n:
            want = (n - len(self.carry) + 511) // 512 * 512
            chunk = bytes(self.dev.read(0x81, want, timeout))
            self.carry += chunk
            if len(chunk) < want:
                break
        out = bytes(self.carry[:n]); del self.carry[:n]
        return out

    def run(self, ops, image_sink, *, strict=False):
        d = self.dev
        prev_rec_t, prev_wall = None, None
        image_read = False
        stats = {"writes": 0, "reads": 0, "polls": 0, "poll_timeouts": 0, "image_bytes": 0}
        for i, r in enumerate(ops):
            # keep at least the recorded gap between operations
            if prev_rec_t is not None:
                gap = r["t"] - prev_rec_t - (time.monotonic() - prev_wall)
                if gap > 0:
                    time.sleep(min(gap, 2.0))
            op = r["op"]
            if op == "ctrl_out":
                data = bytes.fromhex(r["data"])
                if r["val"] == 0x82:
                    self.carry.clear()
                    image_read = r["idx"] == 0 and data[:4] == b"\x00\x00\x00\x10"
                d.ctrl_transfer(r["rt"], r["req"], r["val"], r["idx"], data, 5000)
                stats["writes"] += 1
            elif op == "bulk_out":
                d.write(0x02, bytes.fromhex(r["data"]), 20000)
                stats["writes"] += 1
            elif op == "ctrl_in":
                d.ctrl_transfer(r["rt"], r["req"], r["val"], r["idx"], r["len"], 5000)
                stats["reads"] += 1
            elif op == "poll":
                want = bytes.fromhex(r["want"])
                limit = time.monotonic() + max(5.0, 4 * r["dur"])
                n = 0
                while True:
                    got = bytes(d.ctrl_transfer(r["rt"], r["req"], r["val"], r["idx"], r["len"], 5000)); n += 1
                    # Calibration replays the recorded dwell rather than waiting for
                    # a transient full motor/paper status byte to recur exactly.
                    live_status = strict and (r['val'], r['idx']) == (0x18e, 0x122)
                    if live_status and len(got) == 2 and got[1] == 0x55:
                        if n == 1 and r['dur'] > 0:
                            time.sleep(min(r['dur'], 2.0))
                        got = want
                    if got == want or time.monotonic() > limit:
                        break
                    time.sleep(0.005)
                stats["polls"] += 1
                if got != want:
                    if strict:
                        raise RuntimeError(f"USB poll {r['val']:#x}/{r['idx']:#x}: expected {want.hex()}, got {got.hex()}")
                    stats["poll_timeouts"] += 1
                    self.log(f"  poll {i}: reg wValue={r['val']:#x} idx={r['idx']:#x} wanted {r['want']} got {got.hex()} after {n} reads")
            elif op == "bulk_in":
                data = self.bulk_in(r["req_len"])
                if len(data) != r["req_len"]:
                    if strict:
                        raise RuntimeError(f"Short USB read: {len(data)}/{r['req_len']}")
                    self.log(f"  bulk {i}: short read {len(data)}/{r['req_len']}")
                # Calibration blocks may continue an image transfer started in
                # the preceding block. Their bulk reads are all reference data.
                if image_read or strict:
                    image_sink.write(data); stats["image_bytes"] += len(data)
            prev_rec_t, prev_wall = r["t"], time.monotonic()
        return stats

    def close(self):
        if not self.owned:
            return
        usb.util.release_interface(self.dev, 0)
        usb.util.dispose_resources(self.dev)


def main(argv=None):
    a = argv or sys.argv[1:]
    ops = load_ops(a[0])
    kinds = {}
    for o in ops:
        kinds[o["op"]] = kinds.get(o["op"], 0) + 1
    print("ops:", kinds)
    if "--dry-run" in a:
        return 0
    rp = Replayer()
    t0 = time.time()
    try:
        with open(a[1], "wb") as sink:
            st = rp.run(ops, sink)
    finally:
        rp.close()
    print("done in %.1fs" % (time.time() - t0), st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
