# Autoloader settings panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib
import logging
import os
import subprocess
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sa_button_style as _sbs
import sa_flow_view    as _fv
import sa_subscription as _sasub
import sa_ui_prefs     as _prefs
from ks_includes.screen_panel import ScreenPanel

logger = logging.getLogger('klipperscreen.sa_settings')


def _autoloader_version():
    """Best-effort `git describe` of the installed repo, or "unknown".

    Computed once at import: it only changes with new code, which needs a
    KlipperScreen restart anyway.
    """
    repo = os.path.expanduser("~/autoloader")
    try:
        out = subprocess.check_output(
            ["git", "-C", repo, "describe",
             "--tags", "--always", "--dirty"],
            stderr=subprocess.DEVNULL, timeout=2.0)
        return out.decode().strip() or "unknown"
    except Exception:
        try:
            out = subprocess.check_output(
                ["git", "-C", repo, "rev-parse", "--short", "HEAD"],
                stderr=subprocess.DEVNULL, timeout=2.0)
            return out.decode().strip() or "unknown"
        except Exception:
            return "unknown"


_VERSION = _autoloader_version()

_COLORS = [
    ("Blue",        "#1565C0", "#1976D2", "#0D47A1"),
    ("Teal",        "#00695C", "#00897B", "#004D40"),
    ("Green",       "#2E7D32", "#388E3C", "#1B5E20"),
    ("Purple",      "#6A1B9A", "#7B1FA2", "#4A148C"),
    ("Indigo",      "#283593", "#303F9F", "#1A237E"),
    ("Deep Orange", "#BF360C", "#D84315", "#870000"),
    ("Red",         "#B71C1C", "#C62828", "#7F0000"),
    ("Pink",        "#880E4F", "#AD1457", "#560027"),
    ("Brown",       "#4E342E", "#5D4037", "#3E2723"),
    ("Gray",        "#37474F", "#455A64", "#263238"),
    ("Amber",       "#E65100", "#F57C00", "#BF360C"),
    ("Cyan",        "#006064", "#00838F", "#004D40"),
]


class Panel(ScreenPanel):
    # -- Sizing derived from the framework, never hard-coded ------------------

    def _touch(self):
        return int(max(44.0, self._gtk.font_size * 2.4))

    def _gap(self):
        return int(max(4.0, self._gtk.font_size * 0.34))

    def _pad_bottom(self):
        """Space under the footer, proportional so small screens keep slack."""
        return int(self._gap() * 2.5)

    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader Settings")
        _sbs.apply(min_height=self._touch())

        self._last_sa = {}

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_transition_duration(150)
        # Gtk.Stack sizes to its largest page by default, which stretches the
        # action bar and clips the power icon.
        self._stack.set_vhomogeneous(False)
        self._stack.set_hhomogeneous(False)

        self._stack.add_named(self._build_main_page(), "main")
        self._stack.add_named(self._build_detail_page(), "detail")
        self._stack.add_named(self._build_flow_page(), "flow")

        self.content.pack_start(self._stack, True, True, 0)

    # Main settings page

    def _build_main_page(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)

        # Accent color: a carousel, so the palette is not limited by screen
        # width. The center slot is the selection, and the strip snaps to the
        # nearest chip on release.
        outer.pack_start(self._section("BUTTON ACCENT COLOR"), False, False, 0)
        _hint = Gtk.Label(halign=Gtk.Align.CENTER)
        _hint.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            'Reopen a panel to see the change</span>')
        outer.pack_start(_hint, False, False, 0)

        self._accent_btns     = {}
        self._accent_name_lbl = Gtk.Label(halign=Gtk.Align.CENTER)
        self._selected_hex    = _prefs.get("accent_color", "#1565C0")
        self._snap_id         = None

        chip = int(max(48.0, self._gtk.font_size * 3.1))
        self._chip_px   = chip
        self._chip_gap  = self._gap()
        self._chip_step = chip + self._chip_gap

        caro = Gtk.ScrolledWindow()
        caro.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        caro.set_size_request(-1, int(chip * 1.45))
        caro.set_kinetic_scrolling(True)
        self._caro = caro

        strip = Gtk.Box(spacing=self._chip_gap)
        self._strip = strip

        # Three copies of the palette end to end. Scrolling stays in the middle
        # copy by jumping exactly one copy width, which is invisible because
        # the pixels match, so the strip is endless.
        self._reps  = 3
        self._chips = []
        for rep in range(self._reps):
            for idx, (name, hex_c, hover, active) in enumerate(_COLORS):
                btn = Gtk.Button()
                cls = "sa-accent-%d" % idx
                if rep == 0:
                    css = Gtk.CssProvider()
                    css.load_from_data((
                        # margin: 0 is required: base.css gives buttons
                        # `margin: .2em`, which the snap arithmetic (chip +
                        # spacing) does not count, and the error accumulates
                        # along the strip.
                    ".{c} {{ background: {bg}; border-radius: {r}px; "
                        "min-width: {w}px; min-height: {w}px; padding: 0; "
                        "margin: 0; border: 0; }}"
                        ".{c}:hover {{ background: {hv}; }}"
                        ".{c}:active {{ background: {ac}; }}"
                    ).format(c=cls, bg=hex_c, hv=hover, ac=active,
                             r=chip // 2, w=chip).encode())
                    Gtk.StyleContext.add_provider_for_screen(
                        Gdk.Screen.get_default(), css,
                        Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
                btn.get_style_context().add_class(cls)
                btn.set_size_request(chip, chip)
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect("clicked", self._on_chip, hex_c, hover, active, idx)
                strip.pack_start(btn, False, False, 0)
                self._chips.append((btn, idx, hex_c, hover, active))
                if rep == 1:
                    # The middle copy is the one positions are measured from.
                    self._accent_btns[hex_c] = btn

        caro.add(strip)

        marker = Gtk.DrawingArea()
        marker.set_size_request(chip + 10, chip + 10)
        marker.set_halign(Gtk.Align.CENTER)
        marker.set_valign(Gtk.Align.CENTER)
        marker.connect("draw", self._draw_marker)

        stack = Gtk.Overlay()
        stack.add(caro)
        stack.add_overlay(marker)
        stack.set_overlay_pass_through(marker, True)
        outer.pack_start(stack, False, False, 0)

        caro.get_hadjustment().connect("value-changed", self._on_caro_scroll)
        caro.connect("size-allocate", self._on_caro_size)

        self._accent_name_lbl.set_markup(
            '<span font_size="small" foreground="#9E9E9E">%s</span>'
            % self._color_name_for(self._selected_hex))
        outer.pack_start(self._accent_name_lbl, False, False, 0)

        # Configured values
        detail_btn = _sbs.make("Autoloader Configured Values \u2192", "sa-btn")
        detail_btn.connect("clicked", lambda w: self._stack.set_visible_child_name("detail"))
        detail_btn.set_margin_top(8)
        outer.pack_start(detail_btn, False, False, 0)

        cv_hint = Gtk.Label(halign=Gtk.Align.START)
        cv_hint.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            '  Read the speeds, distances, bowden lengths, and encoder '
            'mm/pulse currently in use.</span>')
        outer.pack_start(cv_hint, False, False, 0)

        # Load speed (SA_HIGH_SPEED)
        # Slow mode helps troubleshoot a load. The label shows the state, so it
        # is set from the printer in _queried, never assumed.
        outer.pack_start(self._section("LOAD SPEED"), False, False, 0)
        self._speed_btn = _sbs.make("Load speed …", "sa-btn")
        self._speed_btn.connect("clicked", self._toggle_speed)
        outer.pack_start(self._speed_btn, False, False, 0)
        sp_hint = Gtk.Label(halign=Gtk.Align.START)
        sp_hint.set_line_wrap(True)
        sp_hint.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            '  Slow runs every blast at feed_speed, to watch a load or chase '
            "a fault. Full runs at the encoder's measured top speed.</span>")
        outer.pack_start(sp_hint, False, False, 0)

        # Flow watch (SA_FLOW_SENSITIVITY)
        # Per-tool sensitivity and readings on one page, reachable mid-print
        # from the print menu, to tune out false positives on a filament.
        outer.pack_start(self._section("FLOW WATCH"), False, False, 0)
        flow_btn = _sbs.make("Sensitivity and readings per tool →", "sa-btn")
        flow_btn.connect("clicked", self._show_flow)
        outer.pack_start(flow_btn, False, False, 0)
        fw_hint = Gtk.Label(halign=Gtk.Align.START)
        fw_hint.set_line_wrap(True)
        fw_hint.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            "  Pauses a print when a tool stops feeding. Set how sensitive "
            "each tool is, and read what its encoder saw.</span>")
        outer.pack_start(fw_hint, False, False, 0)

        # Material profiles
        outer.pack_start(self._section("MATERIAL PROFILES"), False, False, 0)

        reset_btn = _sbs.make("Reset All Material Profiles", "sa-btn-warn")
        reset_btn.connect("clicked", self._reset_materials)
        outer.pack_start(reset_btn, False, False, 0)

        # About / version
        about_hdr = self._section("ABOUT")
        about_hdr.set_margin_top(12)
        outer.pack_start(about_hdr, False, False, 0)

        ver_row = Gtk.Box(spacing=6)
        ver_lbl = Gtk.Label(halign=Gtk.Align.START)
        ver_lbl.set_markup(
            '<span foreground="#E0E0E0">Autoloader </span>'
            '<span foreground="#90CAF9">%s</span>'
            % GLib.markup_escape_text(_VERSION))
        ver_row.pack_start(ver_lbl, False, False, 0)
        outer.pack_start(ver_row, False, False, 0)

        repo_lbl = Gtk.Label(halign=Gtk.Align.START)
        repo_lbl.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            '  github.com/Cstm3DBldr/autoloader</span>')
        outer.pack_start(repo_lbl, False, False, 0)

        scroll.add(outer)
        return scroll

    # Detail page

    def _build_detail_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)

        self._detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                   spacing=6, margin=10)
        scroll.add(self._detail_box)
        outer.pack_start(scroll, True, True, 0)

        back_btn = _sbs.make("\u2190  Back", "sa-btn-alt")
        back_btn.set_margin_start(10)
        back_btn.set_margin_end(10)
        back_btn.set_margin_bottom(self._pad_bottom())
        back_btn.connect("clicked", lambda w: self._stack.set_visible_child_name("main"))
        outer.pack_start(back_btn, False, False, 0)

        return outer

    def _populate_detail(self, sa):
        box = self._detail_box
        for child in box.get_children():
            box.remove(child)

        num               = sa.get("num_paths", 0)
        bowden_lens       = sa.get("bowden_lengths", [])
        sel_pos           = sa.get("selector_positions", [])
        enc_mpp           = sa.get("encoder_mpp", [])
        feed_speed        = sa.get("feed_speed",              "\u2014")
        selector_speed    = sa.get("selector_speed",          "\u2014")
        purge_length      = sa.get("purge_length",            "\u2014")
        nozzle_dist       = sa.get("nozzle_distance",         "\u2014")
        nozzle_to_sensor  = sa.get("nozzle_to_sensor_dist",   "\u2014")
        drv_rot_dist      = sa.get("drive_rotation_distance", "\u2014")
        enc_max           = sa.get("encoder_max_speed",       0)

        def row(label, value, fg="#FFFFFF"):
            r = Gtk.Box(spacing=8)
            ll = Gtk.Label(label=label, halign=Gtk.Align.START, xalign=0.0)
            ll.set_hexpand(True)
            vl = Gtk.Label(halign=Gtk.Align.END)
            vl.set_markup('<span foreground="%s">%s</span>' % (fg, str(value)))
            r.pack_start(ll, True,  True,  0)
            r.pack_start(vl, False, False, 0)
            return r

        # Speeds
        box.pack_start(self._section("SPEEDS"), False, False, 0)
        box.pack_start(row("Feed Speed",        "%s mm/s" % feed_speed),     False, False, 0)
        box.pack_start(row("Selector Speed",    "%s mm/s" % selector_speed), False, False, 0)
        if enc_max and enc_max > 0:
            blast = enc_max * 0.75
            box.pack_start(row("Encoder Max Speed",
                               "%.1f mm/s" % enc_max), False, False, 0)
            box.pack_start(row("Blast Speed (75%)",
                               "%.1f mm/s" % blast),   False, False, 0)
        else:
            box.pack_start(row("Encoder Max Speed", "\u2014 (run CAL ENCODER SPEED)"),
                           False, False, 0)

        # Distances
        box.pack_start(Gtk.Separator(), False, False, 4)
        box.pack_start(self._section("DISTANCES"), False, False, 0)
        box.pack_start(row("Purge Length",
                           "%s mm" % purge_length),       False, False, 0)
        box.pack_start(row("Toolhead Sensor \u2192 Nozzle",
                           "%s mm" % nozzle_to_sensor),   False, False, 0)
        box.pack_start(row("Extruder Gears \u2192 Nozzle",
                           "%s mm" % nozzle_dist),        False, False, 0)
        box.pack_start(row("Drive Rotation Dist",
                           str(drv_rot_dist)),            False, False, 0)

        # Per-path bowden
        box.pack_start(Gtk.Separator(), False, False, 4)
        box.pack_start(self._section("PER-PATH BOWDEN LENGTH"), False, False, 0)
        for i in range(num):
            val = ("%.1f mm" % bowden_lens[i]) if i < len(bowden_lens) else "\u2014"
            box.pack_start(row("T%d" % i, val, "#90CAF9"), False, False, 0)

        # Selector positions
        if sel_pos:
            box.pack_start(Gtk.Separator(), False, False, 4)
            box.pack_start(self._section("SELECTOR POSITIONS"), False, False, 0)
            for i in range(num):
                val = ("%.2f mm" % sel_pos[i]) if i < len(sel_pos) else "\u2014"
                box.pack_start(row("T%d" % i, val, "#FFCC80"), False, False, 0)

        # Encoder mm/pulse
        if enc_mpp:
            box.pack_start(Gtk.Separator(), False, False, 4)
            box.pack_start(self._section("ENCODER mm/pulse"), False, False, 0)
            for i in range(num):
                val = ("%.4f" % enc_mpp[i]) if i < len(enc_mpp) else "\u2014"
                box.pack_start(row("T%d" % i, val, "#CE93D8"), False, False, 0)

        box.show_all()

    # Flow watch page

    _LEVELS = ("high", "normal", "low", "off")

    def _build_flow_page(self):
        """Pick ALL or one tool, then a level; it applies at once, mid-print too.

        Levels, limits (`flow_limits`) and readings all come from the printer;
        nothing here computes a limit, so the screen cannot disagree with it.
        """
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                      spacing=6, margin=10)

        self._flow_target = None          # None = every tool
        self._flow_target_btns = {}
        trow = Gtk.Box(spacing=self._gap(), homogeneous=True)
        self._flow_target_row = trow
        box.pack_start(trow, False, False, 0)

        self._flow_level_btns = {}
        lrow = Gtk.Box(spacing=self._gap(), homogeneous=True)
        for lv in self._LEVELS:
            b = _sbs.make(lv.upper(), "sa-btn-warn" if lv == "off" else "sa-btn")
            b.connect("clicked", self._set_flow_level, lv)
            lrow.pack_start(b, True, True, 0)
            self._flow_level_btns[lv] = b
        box.pack_start(lrow, False, False, 0)

        self._flow_meaning = Gtk.Label(halign=Gtk.Align.START, xalign=0.0)
        self._flow_meaning.set_line_wrap(True)
        box.pack_start(self._flow_meaning, False, False, 0)

        self._flow_grid = Gtk.Grid(column_spacing=10, row_spacing=2,
                                   column_homogeneous=False)
        box.pack_start(self._flow_grid, False, False, 4)

        key = Gtk.Label(halign=Gtk.Align.START, xalign=0.0)
        key.set_line_wrap(True)
        key.set_markup(
            '<span font_size="small" foreground="#9E9E9E">'
            "LAST: how much of the extruder's feed the encoder saw in the "
            "last measuring window. STILL: the longest it went without "
            "moving there. WORST: the longest this print. A healthy tool "
            "reads close to 100% and stays well under PAUSES AT. Readings "
            "reset when a print starts.</span>")
        box.pack_start(key, False, False, 0)

        scroll.add(box)
        outer.pack_start(scroll, True, True, 0)

        back_btn = _sbs.make("←  Back", "sa-btn-alt")
        back_btn.set_margin_start(10)
        back_btn.set_margin_end(10)
        back_btn.set_margin_bottom(self._pad_bottom())
        back_btn.connect("clicked",
                         lambda w: self._stack.set_visible_child_name("main"))
        outer.pack_start(back_btn, False, False, 0)
        return outer

    def _show_flow(self, widget):
        self._stack.set_visible_child_name("flow")
        self._populate_flow(self._last_sa)
        self._requery()

    def _flow_num(self, sa):
        levels = sa.get("flow_sensitivity") or []
        return len(levels) or int(sa.get("num_paths") or 0)

    def _build_flow_targets(self, n):
        """ALL plus one button per tool, rebuilt only if the count changes."""
        if len(self._flow_target_btns) == n + 1:
            return
        for child in self._flow_target_row.get_children():
            self._flow_target_row.remove(child)
        self._flow_target_btns = {}
        for t in [None] + list(range(n)):
            b = _sbs.make("ALL" if t is None else "T%d" % t, "sa-btn-alt")
            b.connect("clicked", self._pick_flow_target, t)
            self._flow_target_row.pack_start(b, True, True, 0)
            self._flow_target_btns[t] = b
        self._flow_target_row.show_all()

    def _pick_flow_target(self, widget, target):
        self._flow_target = target
        self._populate_flow(self._last_sa)

    def _set_flow_level(self, widget, level):
        if self._flow_target is None:
            gcode = "SA_FLOW_SENSITIVITY LEVEL=%s" % level
        else:
            gcode = "SA_FLOW_SENSITIVITY TOOL=%d LEVEL=%s" % (
                self._flow_target, level)
        _sasub.klippy_api(self._screen).gcode_script(gcode)
        GLib.timeout_add(700, self._requery)

    @staticmethod
    def _limits_text(lim):
        """What a level means, from the printer's own `flow_limits`."""
        if not lim:
            return "Off: measured and shown here, never warns or pauses."
        stall, warn, pause = lim
        parts = []
        if stall:
            parts.append("pauses after %.0fmm with the encoder still" % stall)
        if pause:
            parts.append("or below %.0f%% after a short window" % (pause * 100))
        if warn:
            parts.append("warns below %.0f%%" % (warn * 100))
        return (", ".join(parts) or "never pauses").capitalize() + "."

    def _populate_flow(self, sa):
        if getattr(self, "_flow_grid", None) is None:
            return
        n = self._flow_num(sa)
        if n <= 0:
            return
        self._build_flow_targets(n)
        levels = list(sa.get("flow_sensitivity") or ["normal"] * n)
        limits = list(sa.get("flow_limits") or [None] * n)
        at = _fv.at

        # ALL shows a level only when every tool agrees on one.
        t = self._flow_target
        for key, b in self._flow_target_btns.items():
            ctx = b.get_style_context()
            (ctx.add_class if key == t else ctx.remove_class)("path-selected")
        cur = at(levels, t) if t is not None else (
            levels[0] if levels and len(set(levels)) == 1 else None)
        for lv, b in self._flow_level_btns.items():
            ctx = b.get_style_context()
            (ctx.add_class if lv == cur else ctx.remove_class)("path-selected")
        who = "Every tool" if t is None else "T%d" % t
        if cur is None:
            meaning = "%s: the tools are set differently. A level sets them all." % who
        else:
            meaning = "%s, %s: %s" % (
                who, cur.capitalize(),
                self._limits_text(at(limits, 0 if t is None else t)))
        self._flow_meaning.set_markup(
            '<span font_size="small">%s</span>' % GLib.markup_escape_text(meaning))

        grid = self._flow_grid
        for child in grid.get_children():
            grid.remove(child)
        heads = ("TOOL", "LEVEL", "PAUSES AT", "LAST", "STILL", "WORST")
        for c, h in enumerate(heads):
            lbl = Gtk.Label(halign=Gtk.Align.CENTER)
            lbl.set_markup('<span font_size="small" foreground="#9E9E9E">%s</span>' % h)
            lbl.set_hexpand(True)
            grid.attach(lbl, c, 0, 1, 1)
        for i in range(n):
            lv, lim, r, g, w = _fv.readings(sa, i)
            cells = [("<b>T%d</b>" % i, "#FFFFFF"), _fv.level(lv),
                     _fv.stall(lim), _fv.ratio(r, lim), _fv.gap(g, lim),
                     _fv.gap(w, lim)]
            for c, (txt, fg) in enumerate(cells):
                lbl = Gtk.Label(halign=Gtk.Align.CENTER)
                lbl.set_markup('<span foreground="%s">%s</span>' % (fg, txt))
                grid.attach(lbl, c, i + 1, 1, 1)
        grid.show_all()

    # Helpers

    def _section(self, title):
        lbl = Gtk.Label(halign=Gtk.Align.START)
        lbl.set_markup('<b><span font_size="large">%s</span></b>' % title)
        return lbl

    def _color_name_for(self, hex_c):
        for name, h, _hv, _ac in _COLORS:
            if h.lower() == hex_c.lower():
                return name
        return hex_c

    def _draw_marker(self, area, cr):
        """Outline the center slot. Nothing else marks the selection."""
        w = area.get_allocated_width()
        h = area.get_allocated_height()
        r = 10.0
        cr.set_source_rgba(1, 1, 1, 0.95)
        cr.set_line_width(2.5)
        cr.new_sub_path()
        cr.arc(w - r - 1, r + 1, r, -1.5708, 0)
        cr.arc(w - r - 1, h - r - 1, r, 0, 1.5708)
        cr.arc(r + 1, h - r - 1, r, 1.5708, 3.1416)
        cr.arc(r + 1, r + 1, r, 3.1416, 4.7124)
        cr.close_path()
        cr.stroke()
        return False

    def _on_caro_size(self, widget, alloc):
        """Center the stored color once the strip has a real allocation.

        Earlier, the adjustment's upper bound is not settled and set_value
        clamps short, leaving the marker off the selected chip.
        """
        if not getattr(self, '_caro_centred', False) and alloc.width > 1:
            self._caro_centred = True
            self._centre_tries = 0
            self._centring = True
            GLib.timeout_add(60, self._centre_initial_tick)

    def _chip_centre_at(self, n):
        """Center x of the nth chip, computed rather than measured.

        translate_coordinates returns nothing usable for these buttons. The
        arithmetic holds because the strip is equal-width chips, evenly spaced.
        """
        return n * self._chip_step + self._chip_px / 2.0

    def _copy_width(self):
        return len(_COLORS) * self._chip_step

    def _clamp_adj(self, value):
        adj = self._caro.get_hadjustment()
        top = max(adj.get_lower(), adj.get_upper() - adj.get_page_size())
        return max(adj.get_lower(), min(value, top))

    def _scroll_to_n(self, n):
        self._caro.get_hadjustment().set_value(
            self._clamp_adj(self._chip_centre_at(n)
                            - self._caro.get_allocated_width() / 2.0))

    def _rewrap(self):
        """Keep the scroll in the middle copy by jumping one copy width."""
        adj = self._caro.get_hadjustment()
        cw = self._copy_width()
        if cw <= 0:
            return
        v = adj.get_value()
        if v < cw * 0.5:
            adj.set_value(v + cw)
        elif v > cw * 1.5:
            adj.set_value(v - cw)

    def _on_caro_scroll(self, adj):
        """Snap once scrolling stops; debounced so it cannot fight a drag."""
        if getattr(self, '_centring', False):
            # The initial centering drives the adjustment; a snap now would
            # fight it while the allocation settles.
            return
        self._rewrap()
        if self._snap_id is not None:
            GLib.source_remove(self._snap_id)
        self._snap_id = GLib.timeout_add(160, self._do_snap)

    def _do_snap(self):
        """Settle on the chip nearest the marker, and select it."""
        self._snap_id = None
        if not self._chips:
            return False
        adj   = self._caro.get_hadjustment()
        focus = adj.get_value() + self._caro.get_allocated_width() / 2.0

        n = int(round((focus - self._chip_px / 2.0) / self._chip_step))
        n = max(0, min(n, len(self._chips) - 1))

        target = self._clamp_adj(self._chip_centre_at(n)
                                 - self._caro.get_allocated_width() / 2.0)
        if abs(adj.get_value() - target) > 0.5:
            adj.set_value(target)

        _btn, _idx, hex_c, hover, active = self._chips[n]
        if hex_c != self._selected_hex:
            self._set_color(None, hex_c, hover, active)
        return False

    def _selected_index(self):
        """Index of the selected color's chip in the middle copy."""
        for n, (btn, idx, h, hv, ac) in enumerate(self._chips):
            if h == self._selected_hex and n >= len(_COLORS):
                return n
        return None

    def _centre_initial_tick(self):
        """Center the stored color, retrying until the value set is the value
        that sticks: on first open the adjustment's upper bound is still
        settling and an early set_value clamps short.
        """
        self._centre_tries += 1
        n  = self._selected_index()
        vp = self._caro.get_allocated_width()
        if n is None or vp <= 1:
            keep = self._centre_tries < 25
            if not keep:
                self._centring = False
            return keep

        want = self._chip_centre_at(n) - vp / 2.0
        adj  = self._caro.get_hadjustment()
        adj.set_value(self._clamp_adj(want))

        landed = abs(adj.get_value() - want) < 1.0
        if landed or self._centre_tries >= 25:
            if not landed:
                logging.warning(
                    "sa_settings: carousel could not center %s (want %.1f, "
                    "got %.1f, upper %.1f)", self._selected_hex, want,
                    adj.get_value(), adj.get_upper())
            self._centring = False
            return False
        return True

    def _centre_on(self, hex_c, animate=True):
        """Bring a color to the center slot, using its middle-copy chip."""
        for n, (btn, idx, h, hv, ac) in enumerate(self._chips):
            if h == hex_c and n >= len(_COLORS):
                self._scroll_to_n(n)
                return False
        return False

    def _on_chip(self, widget, hex_c, hover, active, idx):
        """Select the tapped color and slide it to the center.

        Centers the tapped chip, not its middle-copy twin, so a tap near an
        edge does not jump the strip a whole palette sideways.
        """
        self._set_color(widget, hex_c, hover, active)
        for n, (btn, _i, _h, _hv, _ac) in enumerate(self._chips):
            if btn is widget:
                self._scroll_to_n(n)
                break
        self._rewrap()

    def _set_color(self, widget, hex_c, hover, active):
        # The center marker is the selection; chips carry no ring.
        self._selected_hex = hex_c
        _prefs.save({"accent_color": hex_c})
        _sbs.reapply(hex_c, hover, active)
        if getattr(self, "_accent_name_lbl", None) is not None:
            self._accent_name_lbl.set_markup(
                '<span font_size="small" foreground="#9E9E9E">%s</span>'
                % self._color_name_for(hex_c))
        # No popup: this runs on every carousel settle, and a popup over the
        # strip would swallow the next touch.

    def _reset_materials(self, widget):
        sa = self._last_sa
        n  = sa.get("num_paths", 6)
        for i in range(n):
            _sasub.klippy_api(self._screen).gcode_script(
                'SA_SET_MATERIAL TOOL=%d MATERIAL="" BRAND="" LINE="" '
                'COLOR_NAME="" COLOR_HEX="" '
                'LOAD_TEMP=200 PURGE_SPEED=5 PURGE_LENGTH=30' % i)
        self._screen.show_popup_message("All material profiles cleared", level=1)

    def activate(self):
        self._stack.set_visible_child_name("main")
        # Subscribe so the flow readings follow a print live, and seed with a
        # query, because a subscription only delivers fields that change.
        try:
            objs = _sasub.build_subscription(self._screen)
            _sasub.klippy_api(self._screen).object_subscription({"objects": objs})
            _sasub.install_global_popup_watcher(self._screen)
        except Exception:
            logging.exception("sa_settings: could not subscribe")
        _sasub.query_objects(self._screen, {"autoloader": None}, self._queried)

    def _queried(self, status):
        sa = status.get("autoloader", {}) or {}
        self._last_sa = dict(sa)
        self._populate_detail(sa)
        self._show_speed(sa)
        self._populate_flow(sa)

    def _show_speed(self, sa):
        btn = getattr(self, "_speed_btn", None)
        if btn is None or "high_speed_moves" not in sa:
            return
        spd = float(sa.get("blast_speed") or 0.0)
        if sa.get("high_speed_moves"):
            btn.set_label("Full speed — %.0fmm/s  (tap for slow)" % spd)
            _sbs.restyle(btn, "sa-btn")
        else:
            btn.set_label("Slow — %.0fmm/s  (tap for full speed)" % spd)
            _sbs.restyle(btn, "sa-btn-warn")

    def _toggle_speed(self, widget):
        on = 0 if self._last_sa.get("high_speed_moves") else 1
        _sasub.klippy_api(self._screen).gcode_script(
            "SA_HIGH_SPEED ENABLE=%d" % on)
        GLib.timeout_add(700, self._requery)

    def _requery(self):
        _sasub.query_objects(self._screen, {"autoloader": None}, self._queried)
        return False

    def process_update(self, action, data):
        if action != "notify_status_update" or not isinstance(data, dict):
            return
        sa = data.get("autoloader")
        if not sa:
            return
        self._last_sa.update(sa)
        if any(k.startswith("flow_") for k in sa) and \
                self._stack.get_visible_child_name() == "flow":
            GLib.idle_add(self._redraw_flow)

    def _redraw_flow(self):
        self._populate_flow(self._last_sa)
        return False
