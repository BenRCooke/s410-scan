"""S410 Scan: GTK4/libadwaita front end (Linux counterpart of Plustek DocAction)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import actions, shading  # noqa: E402
from .engine import ScanError, Scanner  # noqa: E402
from .job import Job  # noqa: E402

APP_ID = "dev.s410.Scan"
MODES = [("color", "Color"), ("gray", "Grayscale"), ("bw", "Black & White")]
DPIS = [150, 200, 300, 600]
FORMATS = {"file": ["jpg", "png", "tif", "pdf"], "open": ["png", "jpg"], "default": ["pdf", "jpg", "png", "tif"]}
PAGES = [("auto", "Automatic size"), ("letter", "Letter"), ("a4", "A4"), ("legal", "Legal")]


def texture_from_pil(img, max_side=220):
    t = img.convert("RGB")
    t.thumbnail((max_side, max_side))
    data = GLib.Bytes.new(t.tobytes())
    return Gdk.MemoryTexture.new(t.width, t.height, Gdk.MemoryFormat.R8G8B8, data, t.width * 3)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="S410 Scan", default_width=980, default_height=720)
        self.cfg = actions.load_config()
        self.scanner = Scanner(log=lambda *a: None)
        self.job: Job | None = None
        self.busy = False
        self.last_paper = None
        self.calibrating = False   # calibration dialog open or running: no auto-scan
        self.stop = threading.Event()

        self.toasts = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="S410 Scan", subtitle="Looking for scanner…")
        hb.set_title_widget(self.title)
        menu = Gio.Menu()
        menu.append("Calibrate scanner…", "win.calibrate")
        menu.append("Open scans folder", "win.folder")
        menu.append("About", "win.about")
        mb = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        hb.pack_end(mb)
        tv.add_top_bar(hb)
        for name, cb in (("calibrate", self.on_calibrate), ("folder", self.on_folder), ("about", self.on_about)):
            a = Gio.SimpleAction.new(name, None); a.connect("activate", cb); self.add_action(a)

        split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=260, shrink_start_child=False)
        # --- utilities list
        self.ulist = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["navigation-sidebar"])
        for key, u in actions.UTILITIES.items():
            row = Adw.ActionRow(title=u["name"], subtitle=u["desc"], subtitle_lines=2)
            row.add_prefix(Gtk.Image(icon_name=u["icon"], pixel_size=24))
            row.key = key
            self.ulist.append(row)
        self.ulist.connect("row-selected", self.on_utility)
        side = Gtk.ScrolledWindow(child=self.ulist, hscrollbar_policy=Gtk.PolicyType.NEVER)
        split.set_start_child(side)

        # --- right side
        self.page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(title="Scanner")
        self.status_row = Adw.ActionRow(title="Status", subtitle="—")
        self.status_icon = Gtk.Image(icon_name="scanner-symbolic")
        self.status_row.add_prefix(self.status_icon)
        self.scan_btn = Gtk.Button(label="Scan", css_classes=["suggested-action", "pill"], valign=Gtk.Align.CENTER)
        self.scan_btn.connect("clicked", lambda *_: self.start_scan())
        self.status_row.add_suffix(self.scan_btn)
        g.add(self.status_row)
        self.cal_row = Adw.ActionRow(title="Calibration")
        self.cal_row.add_prefix(Gtk.Image(icon_name="emblem-system-symbolic"))
        self.cal_btn = Gtk.Button(label="Calibrate…", valign=Gtk.Align.CENTER)
        self.cal_btn.connect("clicked", self.on_calibrate)
        self.cal_row.add_suffix(self.cal_btn)
        g.add(self.cal_row)
        self.show_calibration()
        self.auto_row = Adw.SwitchRow(title="Scan automatically when a sheet is inserted", active=self.cfg["auto_scan"])
        self.auto_row.connect("notify::active", self.on_auto)
        g.add(self.auto_row)
        self.page.add(g)

        # current document (continuous scanning)
        self.doc_group = Adw.PreferencesGroup(title="Current document", visible=False)
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=6, row_spacing=8, column_spacing=8)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self.flow)
        bb = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        b1 = Gtk.Button(label="Discard"); b1.connect("clicked", self.on_discard)
        self.finish_btn = Gtk.Button(label="Finish", css_classes=["suggested-action"]); self.finish_btn.connect("clicked", self.on_finish)
        bb.append(b1); bb.append(self.finish_btn); box.append(bb)
        self.doc_group.add(box)
        self.page.add(self.doc_group)

        self.settings_group = None
        split.set_end_child(self.page)
        tv.set_content(split)
        self.toasts.set_child(tv)
        self.set_content(self.toasts)

        cur = list(actions.UTILITIES).index(self.cfg["current"])
        self.ulist.select_row(self.ulist.get_row_at_index(cur))
        threading.Thread(target=self.poll, daemon=True).start()
        self.connect("close-request", self.on_close)

    # ------------------------------------------------------------------ settings UI
    def tpl(self):
        return self.cfg["templates"][self.cfg["current"]]

    def save(self):
        actions.save_config(self.cfg)

    def on_utility(self, _lb, row):
        if row is None:
            return
        if self.job and self.job.pages:
            self.toast("Finish or discard the current document first")
            cur = list(actions.UTILITIES).index(self.cfg["current"])
            GLib.idle_add(self.ulist.select_row, self.ulist.get_row_at_index(cur))
            return
        self.cfg["current"] = row.key
        self.save()
        self.build_settings()

    def build_settings(self):
        if self.settings_group:
            self.page.remove(self.settings_group)
        key = self.cfg["current"]; t = self.tpl(); u = actions.UTILITIES[key]
        g = Adw.PreferencesGroup(title=f"{u['name']} settings")

        def combo(title, items, cur, setter):
            r = Adw.ComboRow(title=title, model=Gtk.StringList.new([s for _, s in items]))
            vals = [v for v, _ in items]
            r.set_selected(vals.index(cur) if cur in vals else 0)
            r.connect("notify::selected", lambda w, _p: (setter(vals[w.get_selected()]), self.save()))
            g.add(r)

        def switch(title, k, subtitle=None):
            r = Adw.SwitchRow(title=title, active=bool(t.get(k)))
            if subtitle:
                r.set_subtitle(subtitle)
            r.connect("notify::active", lambda w, _p: (t.__setitem__(k, w.get_active()), self.save()))
            g.add(r)

        def spin(title, k, lo, hi, step, digits=0):
            r = Adw.SpinRow.new_with_range(lo, hi, step)
            r.set_title(title); r.set_digits(digits); r.set_value(float(t.get(k, 0)))
            r.connect("notify::value", lambda w, _p: (t.__setitem__(k, round(w.get_value(), digits) if digits else int(w.get_value())), self.save()))
            g.add(r)

        combo("Color mode", MODES, t["mode"], lambda v: t.__setitem__("mode", v))
        combo("Resolution", [(d, f"{d} dpi") for d in DPIS], int(t["dpi"]), lambda v: t.__setitem__("dpi", v))
        if key != "ocr":
            fm = FORMATS.get(key, FORMATS["default"])
            combo("File format", [(f, f.upper()) for f in fm], t["format"], lambda v: t.__setitem__("format", v))
        combo("Page size", PAGES, t["page"], lambda v: t.__setitem__("page", v))
        switch("Continuous scan", "continuous", "Collect several sheets into one document, then press Finish")
        switch("Auto crop", "crop", "Remove the black area around the page")
        switch("Auto deskew", "deskew", "Straighten pages fed in at an angle")
        switch("Skip blank pages", "skip_blank")
        spin("Brightness", "brightness", -100, 100, 5)
        spin("Contrast", "contrast", -100, 100, 5)
        spin("Gamma", "gamma", 0.5, 3.0, 0.1, 1)
        if key == "ocr":
            e = Adw.EntryRow(title="OCR language (Tesseract code, e.g. eng, deu, eng+fra)", text=t.get("language", "eng"))
            e.connect("changed", lambda w: (t.__setitem__("language", w.get_text().strip() or "eng"), self.save()))
            g.add(e)
        if key == "copy":
            e = Adw.EntryRow(title="Printer (empty = default)", text=t.get("printer", ""))
            e.connect("changed", lambda w: (t.__setitem__("printer", w.get_text().strip()), self.save()))
            g.add(e)
            spin("Copies", "copies", 1, 99, 1)
        e = Adw.EntryRow(title="File name prefix", text=t["prefix"])
        e.connect("changed", lambda w: (t.__setitem__("prefix", w.get_text().strip() or "scan"), self.save()))
        g.add(e)
        fr = Adw.ActionRow(title="Saving folder", subtitle=t["folder"])
        fb = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"])
        fb.connect("clicked", lambda *_: self.pick_folder(fr))
        fr.add_suffix(fb)
        g.add(fr)
        self.settings_group = g
        self.page.add(g)

    def pick_folder(self, row):
        d = Gtk.FileDialog(title="Saving folder", initial_folder=Gio.File.new_for_path(os.path.expanduser(self.tpl()["folder"])))

        def done(dlg, res):
            try:
                f = dlg.select_folder_finish(res)
            except GLib.Error:
                return
            self.tpl()["folder"] = f.get_path(); row.set_subtitle(f.get_path()); self.save()
        d.select_folder(self, None, done)

    # ------------------------------------------------------------------ status / auto scan
    def poll(self):
        while not self.stop.is_set():
            if not self.busy:
                st = self.scanner.status()
                GLib.idle_add(self.show_status, st)
                if self.last_paper is None:      # first reading: never auto-scan a sheet already there
                    self.last_paper = st["paper"]
                    time.sleep(0.3)
                    continue
                if (st["connected"] and st["paper"] and not self.last_paper and self.cfg["auto_scan"]
                        and not self.calibrating):
                    time.sleep(0.8)  # let the sheet settle
                    GLib.idle_add(self.start_scan)
                self.last_paper = st["paper"]
            time.sleep(0.3)

    def show_status(self, st):
        if self.busy:
            return
        if not st["connected"]:
            self.title.set_subtitle("Scanner not connected"); self.status_row.set_subtitle("Plug in the MobileOffice S410 Plus")
            self.status_icon.set_from_icon_name("dialog-warning-symbolic"); self.scan_btn.set_sensitive(False)
        else:
            self.title.set_subtitle("MobileOffice S410 Plus")
            self.status_row.set_subtitle("Sheet inserted, ready" if st["paper"] else "Insert a sheet into the feed slot")
            self.status_icon.set_from_icon_name("emblem-ok-symbolic" if st["paper"] else "scanner-symbolic")
            self.scan_btn.set_sensitive(True)

    def on_auto(self, row, _p):
        self.cfg["auto_scan"] = row.get_active(); self.save()

    # ------------------------------------------------------------------ scanning
    def set_busy(self, msg):
        self.busy = bool(msg)
        self.scan_btn.set_sensitive(not msg)
        self.cal_btn.set_sensitive(not msg)
        if msg:
            self.status_row.set_subtitle(msg); self.status_icon.set_from_icon_name("content-loading-symbolic")

    def start_scan(self):
        if self.busy:
            return
        key = self.cfg["current"]
        if self.job is None:
            self.job = Job(self.scanner, key, dict(self.tpl()))
        self.set_busy(f"Scanning page {len(self.job.pages) + 1}…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            img = self.job.scan_sheet()
            GLib.idle_add(self._after_sheet, img, None)
        except (ScanError, OSError) as e:
            GLib.idle_add(self._after_sheet, None, str(e))

    def _after_sheet(self, img, err):
        self.set_busy(None)
        self.last_paper = True  # don't immediately re-trigger on the same sheet
        if err:
            self.toast(err); actions.notify("Scan failed", err, "dialog-error")
            if self.job and not self.job.pages:
                self.job = None
            return
        if img is None:
            self.toast("Blank page skipped")
        else:
            pic = Gtk.Picture.new_for_paintable(texture_from_pil(img))
            pic.set_size_request(150, 200)
            self.flow.append(pic)
        if self.job.t.get("continuous"):
            self.doc_group.set_visible(True)
            self.doc_group.set_title(f"Current document: {len(self.job.pages)} page(s). Insert the next sheet or press Finish")
        else:
            self.on_finish()

    def on_finish(self, *_):
        job, self.job = self.job, None
        self.doc_group.set_visible(False)
        while (c := self.flow.get_first_child()) is not None:
            self.flow.remove(c)
        if not job or not job.pages:
            return
        self.set_busy("Saving…")

        def work():
            try:
                outs = job.finish(); err = None
            except Exception as e:  # noqa: BLE001 - shown to the user
                outs, err = [], str(e)
            GLib.idle_add(self._finished, job, outs, err)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, job, outs, err):
        self.set_busy(None)
        if err:
            self.toast(f"Failed: {err}"); return
        msg = f"{len(job.pages)} page(s) → {outs[0].name}"
        t = Adw.Toast(title=msg, button_label="Open folder", timeout=6)
        t.connect("button-clicked", lambda *_: subprocess.Popen(["xdg-open", str(outs[0].parent)]))
        self.toasts.add_toast(t)
        actions.notify("Scan saved", str(outs[0]))

    def on_discard(self, *_):
        self.job = None
        self.doc_group.set_visible(False)
        while (c := self.flow.get_first_child()) is not None:
            self.flow.remove(c)

    # ------------------------------------------------------------------ calibration
    def show_calibration(self):
        if shading.NATIVE_CAL.is_file():
            when = time.strftime("%b %d, %Y %H:%M", time.localtime(shading.NATIVE_CAL.stat().st_mtime))
            self.cal_row.set_subtitle(f"Last calibrated {when}")
        elif (shading.CAL_DIR / "SC300.shd").is_file():
            self.cal_row.set_subtitle("Using the Plustek driver's calibration. Recalibrate if colors look off")
        else:
            self.cal_row.set_subtitle("Not calibrated yet. Needed once before the first scan")

    def _calibration_done(self, err):
        self.calibrating = False
        self.last_paper = True  # the sheet was just fed: don't auto-scan it
        self.set_busy(None)
        self.show_calibration()
        self.toast(err or "Calibration complete")
        if err:
            actions.notify("Calibration failed", err, "dialog-error")
        return False  # GLib: run once

    def on_calibrate(self, *_):
        if self.busy:
            return
        self.calibrating = True
        dlg = Adw.AlertDialog(heading="Calibrate scanner",
                              body="Insert the white calibration sheet that came with the scanner into the feed "
                                   "slot, then press Calibrate. The sheet is pulled through once (about 15 s).")
        dlg.add_response("cancel", "Cancel"); dlg.add_response("go", "Calibrate")
        dlg.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r != "go":
                self.calibrating = False
                self.last_paper = None  # re-read the slot without auto-scanning a sheet left in it
                return
            self.set_busy("Calibrating…")

            def work():
                try:
                    self.scanner.calibrate(); err = None
                except ScanError as e:
                    err = str(e)
                GLib.idle_add(self._calibration_done, err)
            threading.Thread(target=work, daemon=True).start()
        dlg.connect("response", resp)
        dlg.present(self)

    def on_folder(self, *_):
        p = os.path.expanduser(self.tpl()["folder"]); os.makedirs(p, exist_ok=True)
        subprocess.Popen(["xdg-open", p])

    def on_about(self, *_):
        Adw.AboutDialog(application_name="S410 Scan", application_icon="scanner",
                        comments="Scanning for the Plustek MobileOffice S410 Plus on Linux", version="0.1").present(self)

    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=msg, timeout=5))

    def on_close(self, *_):
        self.stop.set()
        self.scanner.close()
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        w = self.get_active_window() or Window(self)
        w.present()


def main():
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
