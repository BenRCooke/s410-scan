"""S410 Plus native calibration using the measured FE5020 USB sequence."""
from __future__ import annotations

import base64
import gzip
import io
import json
import os
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .replay import Replayer
from .shading import NATIVE_CAL, upload_payload

TRACE = Path(__file__).parent / 'profiles' / 'calibration.json.gz'


@dataclass(frozen=True)
class Mode:
    dpi: int
    start: int
    probe_end: int
    dark: int
    white: int
    end: int
    samples: int
    cap: int
    target: tuple
    offsets: tuple  # AFE offset setpoints characterized for this unit
    output: tuple


MODES = {
    300: Mode(300, 0, 29, 34, 84, 144, 7770, 1408, (21166, 21444, 20913),
              (22, 24, 26), (64483, 65231, 69187)),
    600: Mode(600, 144, 168, 173, 223, 283, 15420, 2624, (20323, 20013, 20292),
              (24, 24, 26), (63192, 65187, 69145)),
}


def arrays(data):
    return np.frombuffer(data, dtype='<u2')


@dataclass
class Samples:
    dark: list = field(default_factory=list)
    white: list = field(default_factory=list)
    probes: list = field(default_factory=list)
    gain_probes: list = field(default_factory=list)

    def add(self, index, data, mode):
        a = arrays(data)
        if index < mode.probe_end:
            # Exposure slots 0,1,2 drive on-wire channels 1,0,2.
            mean = a[:len(a) // 3 * 3].reshape(-1, 3).mean(axis=0)[[1, 0, 2]]
            self.probes.append(mean)
        elif mode.dark - 2 <= index < mode.dark:
            self.gain_probes.append(float(a.mean()))
        elif mode.dark <= index < mode.end:
            if len(a) != mode.samples:
                raise ValueError(f'Incomplete {mode.dpi} dpi reference line')
            (self.dark if index < mode.white else self.white).append(a)

    def exposure(self, last, mode):
        if len(self.probes) <= 1:
            return (mode.cap if not self.probes else mode.cap // 2,) * 3
        # The first two frames measure the response slope at known safe exposures.
        slope = (self.probes[0] - self.probes[1]) / (mode.cap / 2)
        if np.any(slope < 4) or np.any(slope > 80):
            return tuple(last)  # finish the capture before rejecting a bad reference
        correction = (np.array(mode.target) - self.probes[-1]) / slope
        return tuple(int(x) for x in np.clip(np.rint(np.array(last) + correction),
                                             mode.cap // 2, mode.cap + 8))

    def gain(self):
        lo, hi = self.gain_probes
        # The lamp-off captures at AFE gain 128 and 255 bracket the black pedestal.
        candidate = 128 + (4217 - lo) * 127 / (hi - lo) if hi > lo else 174
        return int(np.clip(round(candidate), 165, 185))


def shading_file(mode, dark, white, gain):
    if len(dark) != mode.white - mode.dark:
        raise ValueError('Incomplete dark reference')
    black = np.mean(dark, axis=0)
    # First upload is a dark-only table; the white reference then arrives already
    # dark-corrected by the ASIC. Its unity shading coefficient is 8192.
    if white is None:
        coeff = np.full(mode.samples, 8192)
    else:
        if len(white) != mode.end - mode.white:
            raise ValueError('Incomplete white reference')
        light = np.mean(white, axis=0).reshape(-1, 3)
        central = light[40:-40, :]
        means = central.mean(axis=0)
        if (not 2000 < black.mean() < 7000 or np.any(means < 26000)
                or np.any(means > 49000) or np.any(np.quantile(central, .01, axis=0) < 15000)
                or np.any(np.quantile(central, .999, axis=0) > 59000)):
            raise ValueError('Invalid calibration reference. Clean and reinsert the white calibration sheet.')
        coeff = np.rint(8192 * np.array(mode.output) / np.maximum(light, 1)).clip(0, 65535)
        # Ignore the optical black portions outside the usable width (recorded masks).
        left, right = (12, 17) if mode.dpi == 300 else (23, 0)
        coeff[:left] = 65535
        if right:
            coeff[-right:] = 65535
        coeff = coeff.ravel()
    values = np.stack((np.rint(black), coeff), axis=1).astype('<u2').tobytes()
    return struct.pack('<6HHHII', *([gain] * 3), *mode.offsets, mode.dpi, 0, 1, mode.samples) + values


def patched(ops, recorded, chosen, mode, gain):
    """Patch complete exposure values and the two measured AFE gain stages."""
    for r in ops:
        if r['op'] != 'ctrl_out' or r['val'] != 0x83:
            yield r
            continue
        b = bytearray.fromhex(r['data'])
        if len(b) == 6 and b[::2] == b'Q]^':
            if 5 <= b[1] <= 7 and b[3] == 0 and b[5] in (174, 180):
                b[5] = gain + (b[5] - 174)
        else:
            p = {b[j]: j + 1 for j in range(0, len(b) - 1, 2)}
            triples = [(base, [p.get(base + k) for k in range(3)]) for base in (138, 141, 144)]
            initial = all(None not in js and int.from_bytes(bytes(b[j] for j in js), 'big') == mode.cap
                          for _, js in triples)
            for ch, (_, js) in enumerate(triples):
                if not initial and None not in js and int.from_bytes(bytes(b[j] for j in js), 'big') == recorded[ch]:
                    for j, x in zip(js, chosen[ch].to_bytes(3, 'big')):
                        b[j] = x
        yield {**r, 'data': b.hex()}


def replace_upload(ops, table):
    payload = upload_payload(table)
    padded = payload + bytes(-len(payload) % 512)
    pos = None
    for r in ops:
        if r['op'] == 'ctrl_out' and r['val'] == 0x82:
            if pos is not None and pos != len(padded):
                raise ValueError('Calibration upload layout mismatch')
            pos = None
            if r['idx'] == 1 and r['data'].startswith('00400110'):
                if int.from_bytes(bytes.fromhex(r['data'][8:]), 'little') != len(payload):
                    raise ValueError('Calibration upload header mismatch')
                pos = 0
        if pos is not None and r['op'] == 'bulk_out':
            end = pos + r['len']
            if end > len(padded):
                raise ValueError('Calibration upload length mismatch')
            r = {**r, 'data': padded[pos:end].hex()}
            pos = end
        yield r
    if pos is not None and pos != len(padded):
        raise ValueError('Incomplete calibration upload')


def measure(dev, log):
    with gzip.open(TRACE, 'rt') as trace:
        blocks = json.load(trace)
    if len(blocks) != 284:
        raise ValueError('Invalid calibration profile')
    rp = Replayer(log=log, dev=dev)
    results = {}
    table = None
    errors = []
    mode = None
    for i, block in enumerate(blocks):
        # First block of 600 dpi (and final park) also uploads the previous result.
        if table is not None:
            ops = list(replace_upload(block['ops'], table))
        else:
            ops = block['ops']
        if i in (0, 144):
            mode = MODES[300 if i == 0 else 600]
            samples, gain, exposure, table = Samples(), 174, (mode.cap,) * 3, None
            log(f'Calibrating {mode.dpi} dpi…')
        if i < mode.probe_end:
            exposure = samples.exposure(exposure, mode)
        if i == mode.dark:
            gain = samples.gain()
        if i == mode.white:
            ops = list(replace_upload(ops, shading_file(mode, samples.dark, None, gain)))
        if i < 283:
            ops = list(patched(ops, block['exposure'], exposure, mode, gain))
        sink = io.BytesIO()
        try:
            rp.run(ops, sink, strict=True)
        except RuntimeError as e:
            raise ValueError(f'Calibration stopped at step {i}: {e}') from e
        if i < 283:
            samples.add(i, sink.getvalue(), mode)
        if i + 1 == mode.end:
            # Always complete the park sequence on a bad sheet. Nothing is saved.
            try:
                if np.any(np.abs(samples.probes[-1] / mode.target - 1) > .12):
                    raise ValueError('Could not set exposure with this calibration sheet')
                table = shading_file(mode, samples.dark, samples.white, gain + 6)
                results[str(mode.dpi)] = {'exposure': exposure,
                                          'shading': base64.b64encode(table).decode('ascii')}
            except ValueError as e:
                errors.append(str(e))
                table = shading_file(mode, samples.dark, None, gain)
    if errors:
        raise ValueError('; '.join(errors))
    return results


def save(results, path=None):
    """Publish both resolutions together; interruption cannot replace half a calibration."""
    path = NATIVE_CAL if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump({'version': 1, 'modes': results}, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
