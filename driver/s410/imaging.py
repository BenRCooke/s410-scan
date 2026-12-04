"""Host-side image processing (the equivalent of Plustek's DocTWAIN/ScanAdvanced steps)."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps

from .engine import RawScan

# Neutral paper response depends on which calibration produced the scan.
# Vendor profile: approximately (219, 233, 243); native profile: (221, 225, 241).
VENDOR_WB = (1.107, 1.041, 1.0)
NATIVE_WB = (241 / 221, 241 / 225, 1.0)
_AUTO_WB = object()


def load_raw(raw: RawScan, wb=_AUTO_WB) -> Image.Image:
    if wb is _AUTO_WB:
        wb = NATIVE_WB if raw.color and raw.native_calibrated else VENDOR_WB
    data = np.frombuffer(raw.path.read_bytes(), dtype=np.uint8)
    lines = min(raw.lines, len(data) // raw.bpl)
    rows = data[: lines * raw.bpl].reshape(lines, raw.bpl)
    if raw.color:
        px = rows[:, : raw.width * 3].reshape(lines, raw.width, 3)
        if raw.order == "bgr":
            px = px[:, :, ::-1]
        if wb:
            px = np.clip(px.astype(np.float32) * np.array(wb, np.float32), 0, 255).astype(np.uint8)
        return Image.fromarray(np.ascontiguousarray(px), "RGB")
    px = rows[:, : raw.width]
    if wb:
        px = np.clip(px.astype(np.float32) * float(np.mean(wb)), 0, 255).astype(np.uint8)
    return Image.fromarray(np.ascontiguousarray(px), "L")


def _paper_mask(img: Image.Image, thresh: int = 90) -> np.ndarray:
    g = np.asarray(img.convert("L"), dtype=np.uint8)
    return g > thresh


def deskew(img: Image.Image, max_deg: float = 5.0) -> Image.Image:
    """Estimate the paper's tilt from its left/right edges against the black backing."""
    m = _paper_mask(img)
    h, w = m.shape
    ys = np.linspace(h * 0.1, h * 0.9, 60).astype(int)
    pts_l, pts_r = [], []
    for y in ys:
        row = np.flatnonzero(m[y])
        if row.size > w * 0.3:
            pts_l.append((y, row[0])); pts_r.append((y, row[-1]))
    angles = []
    for pts in (pts_l, pts_r):
        if len(pts) >= 10:
            y, x = np.array(pts, dtype=float).T
            slope = np.polyfit(y, x, 1)[0]
            angles.append(np.degrees(np.arctan(slope)))
    if not angles:
        return img
    ang = float(np.median(angles))
    if abs(ang) < 0.15 or abs(ang) > max_deg:
        return img
    fill = 0 if img.mode == "L" else (0, 0, 0)
    # PIL rotates counter-clockwise for positive angles; an edge leaning right going down
    # (positive slope) needs a clockwise turn. Verified: 2.17 deg -> -0.07 deg residual.
    return img.rotate(-ang, resample=Image.BICUBIC, expand=False, fillcolor=fill)


def autocrop(img: Image.Image, margin: int | None = None) -> Image.Image:
    """Crop the black backing that is visible beyond the paper edges.

    A column/row counts as paper only when >=97% of it is light, so a slightly crooked
    edge is trimmed instead of leaving a grey wedge; plus a small safety margin (~0.5 mm)."""
    if margin is None:
        margin = max(2, round(img.width / 1700 * 4))
    # black backing reads ~5-20; dark printed bands (headers) stay well above 45
    m = _paper_mask(img, thresh=45)
    # pass 1: rough page box (majority light)
    cols = np.flatnonzero(m.mean(axis=0) > 0.5)
    rows = np.flatnonzero(m.mean(axis=1) > 0.5)
    if cols.size < 10 or rows.size < 10:
        return img
    l, r, t, b = int(cols[0]), int(cols[-1]), int(rows[0]), int(rows[-1])
    # pass 2: walk each edge inward (max 2% of the page) until the edge line inside the box
    # is >=97% paper, which removes the grey wedge of a slightly crooked sheet
    lim_x, lim_y = int((r - l) * 0.02), int((b - t) * 0.02)
    for _ in range(lim_x):
        if m[t:b + 1, l].mean() >= 0.97:
            break
        l += 1
    for _ in range(lim_x):
        if m[t:b + 1, r].mean() >= 0.97:
            break
        r -= 1
    for _ in range(lim_y):
        if m[t, l:r + 1].mean() >= 0.97:
            break
        t += 1
    for _ in range(lim_y):
        if m[b, l:r + 1].mean() >= 0.97:
            break
        b -= 1
    return img.crop((l + margin, t + margin, r - margin + 1, b - margin + 1))


def adjust(img: Image.Image, brightness: int = 0, contrast: int = 0, gamma: float = 1.0) -> Image.Image:
    """brightness/contrast in -100..100 (DocAction scale), gamma 0.5..3."""
    if not brightness and not contrast and abs(gamma - 1.0) < 1e-3:
        return img
    x = np.arange(256, dtype=np.float32) / 255.0
    if abs(gamma - 1.0) >= 1e-3:
        x = x ** (1.0 / gamma)
    c = (100 + contrast) / 100.0
    x = (x - 0.5) * c + 0.5 + brightness / 200.0
    lut = np.clip(x * 255 + 0.5, 0, 255).astype(np.uint8).tolist()
    return img.point(lut * (3 if img.mode == "RGB" else 1))


def to_mode(img: Image.Image, mode: str, threshold: int | None = None) -> Image.Image:
    if mode == "color":
        return img
    g = img.convert("L")
    if mode == "gray":
        return g
    # black & white: Otsu threshold unless one is given
    if threshold is None:
        hist = np.bincount(np.asarray(g).ravel(), minlength=256).astype(float)
        p = hist / hist.sum(); w = np.cumsum(p); mu = np.cumsum(p * np.arange(256))
        between = (mu[-1] * w - mu) ** 2 / (w * (1 - w) + 1e-12)
        threshold = int(np.argmax(between))
    return g.point(lambda v: 255 if v > threshold else 0).convert("1")


def is_blank(img: Image.Image, ink_fraction: float = 0.002) -> bool:
    g = np.asarray(img.convert("L"))
    return float((g < 128).mean()) < ink_fraction


def process(raw: RawScan, *, mode="color", dpi=300, crop=True, deskew_on=True,
            brightness=0, contrast=0, gamma=1.0, threshold=None) -> Image.Image:
    img = load_raw(raw)
    if deskew_on:
        img = deskew(img)
    if crop:
        img = autocrop(img)
    img = adjust(img, brightness, contrast, gamma)
    if dpi != raw.dpi:
        img = img.resize((round(img.width * dpi / raw.dpi), round(img.height * dpi / raw.dpi)), Image.LANCZOS)
    img = to_mode(img, mode, threshold)
    img.info["dpi"] = (dpi, dpi)
    return img
