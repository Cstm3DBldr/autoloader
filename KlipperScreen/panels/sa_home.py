# Autoloader home panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
import logging
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ks_includes.screen_panel import ScreenPanel

import sa_path_state as _ps
import sa_subscription as _sasub

logger = logging.getLogger('klipperscreen.sa_home')


def _extruder_to_tool_idx(name):
    """Tool index of "extruder" (0) or "extruderN" (N); None otherwise."""
    if not name:
        return None
    if name == "extruder":
        return 0
    if name.startswith("extruder"):
        try:
            return int(name[len("extruder"):])
        except ValueError:
            pass
    return None


# Layout: a hero row (two-thirds of the height) of large tiles with a live
# preview line, over a utility row of equal-width buttons.

_HERO = [
    # (label,           panel,                  panel_title,         color,    icon)
    ("STATUS",         "sa_main",              "Autoloader Status",         "color1", "autoloader"),
    ("LOAD / UNLOAD",  "sa_load_unload",       "Load / Unload",     "color3", "load"),
]

_UTIL = [
    ("MACROS",         "sa_macros",            "Autoloader Macros",         "color2", "move"),
    ("CALIBRATION",    "sa_calibration_guide", "Autoloader Calibration",    "color1", "settings"),
    ("SETTINGS",       "sa_settings",          "Autoloader Settings",       "color3", "settings"),
    ("CONFIG",         "sa_config",            "Autoloader Config",         "color2", "fine_tune"),
]


class Panel(ScreenPanel):

    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader")

        # Filled by _update_previews().
        self._status_preview = None
        self._load_preview   = None
        self._last_sa        = {}

        gap = int(max(4.0, self._gtk.font_size * 0.45))
        # A homogeneous 3-row grid, not a Box: Gtk.Box has no weights, so the
        # 2:1 split comes from row spans (hero rows 0-1, utility row 2).
        outer = Gtk.Grid(row_homogeneous=True, row_spacing=gap)
        outer.set_margin_top(gap)
        outer.set_margin_start(gap)
        outer.set_margin_end(gap)
        # Proportional, so it does not eat the slack on a small screen.
        outer.set_margin_bottom(int(gap * 2.2))

        hero_row = Gtk.Box(spacing=gap)
        hero_row.set_hexpand(True)
        hero_row.set_vexpand(True)

        for slot, (label, panel, ptitle, color, icon) in zip(("status", "load"), _HERO):
            btn, preview = self._build_hero_btn(icon, label, color)
            btn.connect("clicked", self._open_panel, panel, ptitle)
            hero_row.pack_start(btn, True, True, 0)
            if   slot == "status": self._status_preview = preview
            elif slot == "load":   self._load_preview   = preview

        outer.attach(hero_row, 0, 0, 1, 2)

        # Utility row: one grid row, so a third of the page at any resolution
        # (a fixed height would squeeze the hero row on a 480x320 screen).
        util_row = Gtk.Box(spacing=gap)
        util_row.set_hexpand(True)
        util_row.set_vexpand(True)
        util_row.set_size_request(-1, int(max(44.0, self._gtk.font_size * 2.4)))
        for label, panel, ptitle, color, icon in _UTIL:
            btn = self._gtk.Button(icon, label, color)
            btn.connect("clicked", self._open_panel, panel, ptitle)
            util_row.pack_start(btn, True, True, 0)
        outer.attach(util_row, 0, 2, 1, 1)

        self.content.add(outer)

    def _build_hero_btn(self, icon_name, label, color_class):
        """Hero tile (icon, bold label, preview line); returns (button, preview)."""
        btn = Gtk.Button()
        btn.set_hexpand(True)
        btn.set_vexpand(True)
        btn.get_style_context().add_class(color_class)
        # The screensaver reset KlipperScreen attaches to its own buttons.
        btn.connect("clicked", self._screen.screensaver.reset_timeout)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        vbox.set_valign(Gtk.Align.CENTER)
        vbox.set_halign(Gtk.Align.CENTER)

        # Twice KlipperScreen's button image scale.
        scale     = self._gtk.button_image_scale * 2.0
        icon_size = int(self._gtk.img_scale * scale)
        img = self._gtk.Image(icon_name, icon_size, icon_size)
        img.set_halign(Gtk.Align.CENTER)
        vbox.pack_start(img, False, False, 0)

        lbl = Gtk.Label()
        lbl.set_markup(
            '<span font_size="large" weight="bold">%s</span>' % label)
        lbl.set_halign(Gtk.Align.CENTER)
        vbox.pack_start(lbl, False, False, 0)

        preview = Gtk.Label()
        preview.set_markup(
            '<span font_size="small" foreground="#BDBDBD">…</span>')
        preview.set_halign(Gtk.Align.CENTER)
        preview.set_max_width_chars(32)
        preview.set_ellipsize(3)
        vbox.pack_start(preview, False, False, 2)

        btn.add(vbox)
        return btn, preview

    def _open_panel(self, widget, panel_name, panel_title):
        self._screen.show_panel(panel_name, panel_title)

    def activate(self):
        _sasub.klippy_api(self._screen).object_subscription(
            {"objects": _sasub.build_subscription(self._screen)})
        _sasub.install_global_popup_watcher(self._screen)
        # A subscription delivers only changed fields; seed with one query.
        _sasub.query_objects(self._screen, {"autoloader": None}, self._seeded)

    def _seeded(self, status):
        sa = status.get("autoloader")
        if sa is not None:
            self._last_sa = sa or {}
        self._update_previews()

    def process_update(self, action, data):
        if action != "notify_status_update":
            return
        sa = data.get("autoloader")
        if sa is None:
            return
        self._last_sa.update(sa)
        GLib.idle_add(self._update_previews)

    def _update_previews(self):
        self._set_preview_markup(self._status_preview, self._build_status_text())
        self._set_preview_markup(self._load_preview,   self._build_load_text())
        return False

    def _build_status_text(self):
        sa        = self._last_sa
        states    = sa.get("path_states", [])
        materials = sa.get("path_materials", [])
        entry     = sa.get("entry_filament",    [])
        toolhead  = sa.get("toolhead_filament", [])
        extruder  = sa.get("extruder_filament", [])
        total     = len(states)

        # Low counts as loaded: its toolhead still holds filament.
        eff = [_ps.effective_state(i, states, entry, toolhead, extruder)
               for i in range(total)]
        loaded = sum(1 for s in eff if s in _ps.HOLDS_FILAMENT)

        # Name only the mounted tool, not every loaded path.
        th_data = self._printer.data.get("toolhead", {}) or {}
        active_idx = _extruder_to_tool_idx(th_data.get("extruder", ""))

        if active_idx is not None and 0 <= active_idx < total:
            m = materials[active_idx] if active_idx < len(materials) else ""
            if m and eff[active_idx] in _ps.HOLDS_FILAMENT:
                return "%d/%d loaded · T%d %s" % (loaded, total, active_idx, m)
            return "%d/%d loaded · T%d active" % (loaded, total, active_idx)
        if total:
            return "%d / %d paths loaded" % (loaded, total)
        return "Autoloader idle"

    def _build_load_text(self):
        sa      = self._last_sa
        cur     = sa.get("current_path", -1)
        engaged = sa.get("servo_engaged", False)
        if cur is None or cur < 0:
            return "Selector unhomed"
        msg = "Selector at T%d" % cur
        if engaged:
            msg += " · drive engaged"
        return msg

    @staticmethod
    def _set_preview_markup(label, text):
        if label is None:
            return
        from xml.sax.saxutils import escape as _xml_escape
        label.set_markup(
            '<span font_size="small" foreground="#BDBDBD">%s</span>'
            % _xml_escape(text))
