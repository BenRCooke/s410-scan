"""Check the native white balance against representative RGB paper pixels."""
from pathlib import Path
from tempfile import TemporaryDirectory

from s410.engine import RawScan
from s410.imaging import load_raw

with TemporaryDirectory() as folder:
    path = Path(folder) / 'sample.raw'
    # Measured from the earlier scan by undoing its legacy per-channel gains.
    paper = (221, 225, 241)
    path.write_bytes(bytes(paper + (18, 41, 94)))
    scan = RawScan(path, 2, 6, 1, True, 300, 'rgb')
    scan.native_calibrated = True
    image = load_raw(scan)
    white = image.getpixel((0, 0))
    assert max(white) - min(white) <= 3, white
    blue = image.getpixel((1, 0))
    assert blue[2] > blue[1] > blue[0], blue
    scan.native_calibrated = False
    assert load_raw(scan).getpixel((0, 0)) == (244, 234, 241)
    print('Native white balance:', white, '; explicit legacy fallback still works')
