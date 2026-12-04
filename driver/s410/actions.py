"""Scan templates ("utilities" in Plustek DocAction) and what happens with the pages."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "s410" / "config.json"
DOCS = Path(os.environ.get("XDG_DOCUMENTS_DIR", Path.home() / "Documents")) / "Scans"

COMMON = {
    "mode": "color",          # color | gray | bw
    "dpi": 300,               # 150 | 200 | 300 | 600
    "page": "auto",           # auto | letter | a4 | legal
    "crop": True,
    "deskew": True,
    "skip_blank": False,
    "brightness": 0,
    "contrast": 0,
    "gamma": 1.0,
    "folder": str(DOCS),
    "prefix": "scan",
    "continuous": False,      # collect several sheets into one document
}

UTILITIES = {
    "file":  {"name": "File",   "icon": "document-save-symbolic",       "format": "jpg", "desc": "Save each page as an image file"},
    "pdf":   {"name": "PDF",    "icon": "x-office-document-symbolic",   "format": "pdf", "desc": "Save as a PDF document", "continuous": True},
    "ocr":   {"name": "OCR",    "icon": "format-text-plain-symbolic",   "format": "pdf", "desc": "Searchable PDF + text file (Tesseract)", "language": "eng", "continuous": True},
    "copy":  {"name": "Copy",   "icon": "printer-symbolic",             "format": "pdf", "desc": "Print the scan (lp)", "printer": "", "copies": 1},
    "email": {"name": "E-Mail", "icon": "mail-send-symbolic",           "format": "pdf", "desc": "Attach to a new e-mail"},
    "open":  {"name": "Open",   "icon": "image-x-generic-symbolic",     "format": "png", "desc": "Open in the default image viewer", "mode": "color"},
}

PAGE_SIZES = {"auto": (8.5, 14.0), "letter": (8.5, 11.0), "a4": (8.27, 11.69), "legal": (8.5, 14.0)}


def default_config() -> dict:
    tpl = {}
    for key, u in UTILITIES.items():
        t = copy.deepcopy(COMMON)
        t.update({k: v for k, v in u.items() if k not in ("name", "icon", "desc")})
        tpl[key] = t
    return {"current": "pdf", "auto_scan": True, "templates": tpl}


def load_config() -> dict:
    cfg = default_config()
    if CONFIG.exists():
        try:
            saved = json.loads(CONFIG.read_text())
            cfg["current"] = saved.get("current", cfg["current"])
            cfg["auto_scan"] = saved.get("auto_scan", cfg["auto_scan"])
            for k, t in saved.get("templates", {}).items():
                if k in cfg["templates"]:
                    cfg["templates"][k].update(t)
        except (ValueError, OSError):
            pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2))


def _stem(t: dict) -> Path:
    folder = Path(os.path.expanduser(t["folder"]))
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{t['prefix']}-{time.strftime('%Y%m%d-%H%M%S')}"


def save_images(pages: list[Image.Image], t: dict, fmt: str | None = None) -> list[Path]:
    fmt = (fmt or t["format"]).lower()
    stem = _stem(t)
    dpi = t["dpi"]
    if fmt == "pdf":
        out = stem.with_suffix(".pdf")
        rgb = [p if p.mode in ("RGB", "L", "1") else p.convert("RGB") for p in pages]
        rgb[0].save(out, save_all=True, append_images=rgb[1:], resolution=dpi)
        return [out]
    if fmt in ("tif", "tiff"):
        out = stem.with_suffix(".tif")
        comp = "group4" if pages[0].mode == "1" else "tiff_lzw"
        pages[0].save(out, save_all=True, append_images=pages[1:], dpi=(dpi, dpi), compression=comp)
        return [out]
    outs = []
    for i, p in enumerate(pages, 1):
        out = Path(f"{stem}{'-%02d' % i if len(pages) > 1 else ''}.{fmt}")
        if fmt in ("jpg", "jpeg"):
            p = p.convert("RGB") if p.mode == "1" else p
            p.save(out, quality=90, dpi=(dpi, dpi))
        else:
            p.save(out, dpi=(dpi, dpi))
        outs.append(out)
    return outs


def ocr_pdf(pages: list[Image.Image], t: dict) -> list[Path]:
    if not shutil.which("tesseract"):
        raise RuntimeError("tesseract is not installed")
    stem = _stem(t)
    with tempfile.TemporaryDirectory() as td:
        lst = []
        for i, p in enumerate(pages):
            f = Path(td) / f"p{i:03d}.png"
            (p.convert("L") if p.mode == "1" else p).save(f, dpi=(t["dpi"], t["dpi"]))
            lst.append(str(f))
        (Path(td) / "list.txt").write_text("\n".join(lst) + "\n")
        subprocess.run(["tesseract", str(Path(td) / "list.txt"), str(stem), "-l", t.get("language", "eng"),
                        "--dpi", str(t["dpi"]), "pdf", "txt"], check=True, capture_output=True)
    return [stem.with_suffix(".pdf"), stem.with_suffix(".txt")]


def notify(summary: str, body: str = "", icon: str = "scanner") -> None:
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "S410 Scan", "-i", icon, summary, body])


def run_utility(key: str, pages: list[Image.Image], t: dict) -> list[Path]:
    if key == "ocr":
        outs = ocr_pdf(pages, t)
    else:
        outs = save_images(pages, t)
    if key == "copy":
        cmd = ["lp", "-n", str(t.get("copies", 1))] + (["-d", t["printer"]] if t.get("printer") else [])
        subprocess.run(cmd + [str(o) for o in outs], check=True)
    elif key == "email":
        if shutil.which("xdg-email"):
            args = ["xdg-email", "--subject", outs[0].name]
            for o in outs:
                args += ["--attach", str(o)]
            subprocess.Popen(args)
    elif key == "open":
        subprocess.Popen(["xdg-open", str(outs[0])])
    return outs
