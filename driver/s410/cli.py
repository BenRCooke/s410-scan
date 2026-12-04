"""s410-scan: command-line scanning for the Plustek MobileOffice S410 Plus.

Examples
  s410-scan                         scan one sheet with the current template (default PDF)
  s410-scan -u file -m gray -r 600  scan to a grayscale 600 dpi JPEG
  s410-scan -u pdf --pages 0        keep scanning sheets as you insert them; Ctrl+C to finish
  s410-scan --calibrate             run calibration (insert the calibration sheet first)
  s410-scan --status                show connection / paper state
"""
from __future__ import annotations

import argparse
import sys
import time

from . import actions
from .engine import ScanError, Scanner
from .job import Job


def wait_for_paper(sc: Scanner, timeout: float | None) -> bool:
    end = None if timeout is None else time.time() + timeout
    while end is None or time.time() < end:
        st = sc.status()
        if not st["connected"]:
            raise ScanError("Scanner not connected.")
        if st["paper"]:
            time.sleep(0.8)  # let the user finish inserting
            return True
        time.sleep(0.2)
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="s410-scan", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-u", "--utility", choices=list(actions.UTILITIES), help="template to use (default: current)")
    ap.add_argument("-m", "--mode", choices=["color", "gray", "bw"])
    ap.add_argument("-r", "--dpi", type=int, choices=[150, 200, 300, 600])
    ap.add_argument("-f", "--format", choices=["pdf", "jpg", "png", "tif"])
    ap.add_argument("-o", "--folder")
    ap.add_argument("--page", choices=list(actions.PAGE_SIZES))
    ap.add_argument("--no-crop", action="store_true")
    ap.add_argument("--no-deskew", action="store_true")
    ap.add_argument("--pages", type=int, default=1, help="sheets to scan into one document (0 = until Ctrl+C)")
    ap.add_argument("--wait", type=float, default=60, help="seconds to wait for a sheet (default 60)")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)

    sc = Scanner()
    if a.status:
        print(sc.status())
        return 0
    try:
        if a.calibrate:
            if not wait_for_paper(sc, a.wait):
                print("No calibration sheet detected.", file=sys.stderr); return 1
            print("Calibrating ..."); sc.calibrate(); print("Calibration done.")
            return 0
        cfg = actions.load_config()
        key = a.utility or cfg["current"]
        t = dict(cfg["templates"][key])
        for k, v in (("mode", a.mode), ("dpi", a.dpi), ("format", a.format), ("folder", a.folder), ("page", a.page)):
            if v is not None:
                t[k] = v
        if a.no_crop: t["crop"] = False
        if a.no_deskew: t["deskew"] = False
        job = Job(sc, key, t)
        n = 0
        try:
            while a.pages == 0 or n < a.pages:
                print(f"Insert sheet {n + 1} ..." if n else "Insert a sheet ...", flush=True)
                if not wait_for_paper(sc, a.wait):
                    break
                img = job.scan_sheet()
                n += 1
                print(f"  page {n}: {'blank, skipped' if img is None else f'{img.width}x{img.height}'}", flush=True)
        except KeyboardInterrupt:
            print()
        outs = job.finish()
        for o in outs:
            print(o)
        if outs:
            actions.notify(f"Scanned {len(job.pages)} page(s)", str(outs[0]))
        return 0 if outs else 1
    except ScanError as e:
        print(f"error: {e}", file=sys.stderr)
        actions.notify("Scan failed", str(e), "dialog-error")
        return 2
    finally:
        sc.close()


if __name__ == "__main__":
    sys.exit(main())
