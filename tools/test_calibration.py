"""Offline check of native calibration against a recorded vendor calibration.

Usage: PYTHONPATH=driver python tools/test_calibration.py CAPTURE_DIR

CAPTURE_DIR holds a capture made with the Wine rig (not distributed, it contains image data):
  calfull.jsonl, calfull.bulk.bin   USB trace + bulk payloads of one vendor calibration
  cal_after/SC300.shd, SC600.shd    the shading files the vendor driver wrote in that run
"""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from s410 import calibration, native, shading
from s410.calibration import MODES, Samples, shading_file

if len(sys.argv) != 2 or not (Path(sys.argv[1]) / 'calfull.bulk.bin').is_file():
    print(__doc__)
    raise SystemExit('SKIP: no calibration capture given')
root = Path(sys.argv[1])
rows = [r for line in (root / 'calfull.jsonl').read_text().splitlines()
        if (r := json.loads(line)).get('op') == 'bulk_in']
blob = (root / 'calfull.bulk.bin').read_bytes()
for dpi, mode in MODES.items():
    sample = Samples()
    for i in range(mode.dark, mode.end):
        r = rows[i]
        sample.add(i, blob[r['off']:r['off'] + r['got']], mode)
    table = shading_file(mode, sample.dark, sample.white, 180)
    expected = np.frombuffer((root / f'cal_after/SC{dpi}.shd').read_bytes()[24:], '<u2').reshape(-1, 2)
    actual = np.frombuffer(table[24:], '<u2').reshape(-1, 2)
    valid = expected[:, 1] != 65535
    assert np.mean(np.abs(actual[valid, 0].astype(float) - expected[valid, 0])) < 10
    relative = np.abs(actual[valid, 1] / expected[valid, 1] - 1)
    assert np.quantile(relative, .99) < .02
    try:
        shading_file(mode, sample.dark, [np.zeros_like(x) for x in sample.white], 180)
    except ValueError:
        pass
    else:
        raise AssertionError('missing/black reference accepted')
    print(f'{dpi} dpi: dark mean error < 10 ADU; gain p99 error {np.quantile(relative, .99):.2%}; rejects black sheet')


class CaptureTransport:
    """Recorded replies at the hardware boundary; no physical device used."""

    def __init__(self, **kwargs):
        self.index = 0

    def run(self, ops, sink, *, strict):
        assert strict
        for op in ops:
            if op['op'] == 'bulk_out':
                assert len(bytes.fromhex(op['data'])) == op['len']
        if self.index < len(rows):
            r = rows[self.index]
            assert ops[-1]['req_len'] == r['got']
            sink.write(blob[r['off']:r['off'] + r['got']])
        else:
            assert self.index == len(rows)
            assert not any(op['op'] == 'bulk_in' for op in ops)
        self.index += 1


with TemporaryDirectory() as temp, patch.object(calibration, 'Replayer', CaptureTransport):
    results = calibration.measure(None, print)
    assert set(results) == {'300', '600'}
    path = Path(temp) / 'calibration.json'
    calibration.save(results, path)
    with patch.object(shading, 'NATIVE_CAL', path):
        scanner = native.NativeScanner()
        for name, profile in scanner.profiles.items():
            assert native.current_calibration(profile.dpi)['exposure'] == list(results[str(profile.dpi)]['exposure'])
            ops, start, end, counts = scanner.build(profile, profile.dpi * 11)
            assert 0 < start < end < len(ops)
            assert counts['shading'] and counts['afe'] and counts['exposure']
            print(f'{name}: scan program rebuilt from persisted native calibration')
