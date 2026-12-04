"""Build a calibration USB profile without embedding captured sensor samples."""
import gzip
import json
import sys
from pathlib import Path

from s410.replay import load_ops

ops = load_ops(sys.argv[1])
blocks, block, regs = [], [], {}
shading = False
for r in ops:
    r = {k: v for k, v in r.items() if k not in ('head', 'off', 'got', 'total', 'carry')}
    if r['op'] == 'ctrl_out':
        b = bytes.fromhex(r['data'])
        if r['val'] == 0x82:
            shading = r['idx'] == 1 and b[:4].hex() == '00400110'
        if r['val'] == 0x83 and not (len(b) == 6 and b[::2] == b'Q]^'):
            regs.update(zip(b[::2], b[1::2]))
    elif r['op'] == 'bulk_out' and shading:
        r['data'] = ''  # must be supplied by the native calibration pass
    block.append(r)
    if r['op'] == 'bulk_in':
        exposure = [int.from_bytes(bytes(regs.get(base + k, 0) for k in range(3)), 'big')
                    for base in (138, 141, 144)]
        blocks.append({'ops': block, 'exposure': exposure})
        block = []
blocks.append({'ops': block})
assert len(blocks) == 284
Path(sys.argv[2]).write_bytes(gzip.compress(json.dumps(blocks, separators=(',', ':')).encode(), mtime=0))
