"""One scan job: scan sheet(s) with a template, process, then hand to the utility."""
from __future__ import annotations

import os

from PIL import Image

from . import actions, imaging
from .engine import Scanner


class Job:
    def __init__(self, scanner: Scanner, key: str, template: dict):
        self.scanner, self.key, self.t = scanner, key, template
        self.pages: list[Image.Image] = []

    def scan_sheet(self) -> Image.Image | None:
        t = self.t
        w, h = actions.PAGE_SIZES.get(t["page"], actions.PAGE_SIZES["auto"])
        raw = self.scanner.scan(color=t["mode"] == "color", dpi=int(t["dpi"]), width_in=w, height_in=h)
        try:
            img = imaging.process(raw, mode=t["mode"], dpi=int(t["dpi"]), crop=t["crop"] or t["page"] == "auto",
                                  deskew_on=t["deskew"], brightness=int(t["brightness"]),
                                  contrast=int(t["contrast"]), gamma=float(t["gamma"]))
        finally:
            os.unlink(raw.path)
        if t.get("skip_blank") and imaging.is_blank(img):
            return None
        self.pages.append(img)
        return img

    def finish(self):
        if not self.pages:
            return []
        return actions.run_utility(self.key, self.pages, self.t)
