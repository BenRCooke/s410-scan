"""One native scan for the SANE backend's private subprocess protocol."""
from __future__ import annotations

import errno
import sys

import usb.core

from .engine import PID, VID, Scanner, ScanError

MODES = {'Color': 'color', 'Gray': 'gray', 'Lineart': 'bw'}
PAGES = {'Auto': 14.0, 'A4': 11.69, 'Letter': 11.0, 'Legal': 14.0}


def encode(img, mode):
    if mode == 'bw':
        # Pillow packs white=1; SANE's one-bit grayscale/PNM has black=1.
        from PIL import Image, ImageOps
        return ImageOps.invert(img.convert('L')).convert('1', dither=Image.Dither.NONE).tobytes()
    return img.tobytes()


def main(argv):
    if argv == ['present']:
        return 0 if usb.core.find(idVendor=VID, idProduct=PID) is not None else 1
    out = sys.stdout.buffer

    def error(status, message):
        print(message, file=sys.stderr)
        out.write(f'ERROR {status}\n'.encode('ascii'))
        return 1

    if len(argv) != 4 or argv[0] != 'scan':
        return error('io', 'Expected scan <mode> <dpi> <page-size>')
    _, m, resolution, page = argv
    if m not in MODES or resolution not in ('150', '200', '300', '600') or page not in PAGES:
        return error('io', 'Unsupported scan setting')
    mode, dpi = MODES[m], int(resolution)
    from . import imaging

    scanner = Scanner(log=lambda *args: print(*args, file=sys.stderr))
    raw = None
    try:
        if not scanner.open():
            return error('io', 'S410 Plus not connected')
        status = scanner.status()
        if not status['connected']:
            return error('io', 'S410 Plus not responding')
        if not status['paper']:
            return error('no-docs', 'Insert a sheet into the S410 Plus')
        raw = scanner.scan_native(color=mode == 'color', dpi=dpi, height_in=PAGES[page])
        img = imaging.process(raw, mode=mode, dpi=dpi, crop=(page == 'Auto'), deskew_on=False)
        data = encode(img, mode)
    except usb.core.USBError as exc:
        return error({errno.EBUSY: 'busy', errno.EACCES: 'access', errno.EPERM: 'access'}.get(exc.errno, 'io'), exc)
    except (OSError, ValueError, RuntimeError) as exc:
        if isinstance(exc, ScanError) and str(exc) == 'No sheet in the feed slot.':
            return error('no-docs', exc)
        return error('io', exc)
    finally:
        scanner.close()
        if raw is not None:
            raw.path.unlink(missing_ok=True)
    out.write(f'OK {img.width} {img.height}\n'.encode('ascii'))
    out.write(data)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main(sys.argv[1:]))
    except BrokenPipeError:
        raise SystemExit(1) from None
