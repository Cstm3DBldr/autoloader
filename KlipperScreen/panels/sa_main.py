# Autoloader status panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib
import logging
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from xml.sax.saxutils import escape as _esc
import sa_button_style as _sbs
import sa_flow_view as _fv
import sa_path_state as _ps
import sa_subscription as _sasub
from ks_includes.screen_panel import ScreenPanel

logger = logging.getLogger('klipperscreen.sa_main')

COLOR_SWATCH = '\u2b24'
EMPTY_SWATCH = '\u25ef'

# No glyph before the word: the color already encodes the state, and the
# width is better spent on MATERIAL and COLOR, which run out of room first.
_STATE_MARKUP = {
    'loaded':  ('<b>LOADED</b>', '#388E3C'),
    'empty':   ('EMPTY',         '#616161'),
    'partial': ('PARTIAL',       '#E65100'),
    'unknown': ('UNKNOWN',       '#F9A825'),
    # The roll ended but the tube is still full and the print continues.
    # Amber: a spool is wanted, but nothing has failed yet.
    'low':     ('<b>LOW</b>',    '#E8A33D'),
}

# Above this the hotend reads as hot. It matches the heater_fan threshold,
# which sa_led_animator uses for the amber nozzle warning, so the screen and
# the LEDs agree on which heads are hot.
_TEMP_HOT_C   = 50.0
_TEMP_HOT_COL = '#FFB74D'
_TEMP_COLD_COL = '#7E9AB1'

# Matches sa_led_animator.breathing_period, so the row highlight and the
# logo LEDs pulse together during a tool change.
_PULSE_PERIOD_MS = 4000

# Widest encoder reading the column must hold, e.g. '1590.8mm'. A fixed
# width rather than a minimum, so the column cannot grow and push its
# neighbors along.
_ENC_CHARS = 8

# Headroom between the table's natural height and the viewport, so a
# slightly wider font or a longer label cannot push the last row out of
# sight. See _row_h.
_FIT_SLACK = 8

_ROW_CSS = b"""
.sa-row-active {
    background-color: rgba(28,77,120,1);
    transition: background-color 2000ms ease-in-out;
}
.sa-row-active.sa-row-dim { background-color: rgba(18,49,78,1); }
.sa-row-stripe { box-shadow: inset 3px 0 0 #4FC3F7; }
.sa-row-stripe.sa-row-dim { box-shadow: inset 3px 0 0 #2B6D96; }
.sa-row-error  { box-shadow: inset 3px 0 0 #E8A33D; }

/* The gutter lives INSIDE the cell so a highlighted row paints as one
   continuous band. Grid column-spacing sits outside every cell's
   background and would split the highlight into separate boxes. */
.sa-cell { padding: 0 7px; }
"""
_row_css_installed = False


def _install_row_css():
    """Install the active-row CSS once. The pulse is a class-toggled CSS
    transition, not a GTK animation: reliable across GTK3 builds, and one
    timer tick per toggle instead of a redraw every frame."""
    global _row_css_installed
    if _row_css_installed:
        return
    try:
        prov = Gtk.CssProvider()
        prov.load_from_data(_ROW_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), prov,
            Gtk.STYLE_PROVIDER_PRIORITY_USER + 50)
        _row_css_installed = True
    except Exception:
        logging.exception("sa_main: failed to install row CSS")
_DOT_ON     = '#388E3C'
_DOT_OFF    = '#616161'
_ENC_ACTIVE = '#42A5F5'

# Status tile colors: healthy (running or idle), waiting on a person, and
# broken. Idle is green: it is a healthy state, not the absence of one.
_OK   = '#4CAF50'
_WAIT = '#E8A33D'
_ERR  = '#E53935'
_ENC_IDLE   = '#616161'


def _rgba_from_hex(hex_c):
    rgba = Gdk.RGBA()
    if hex_c and Gdk.RGBA.parse(rgba, hex_c):
        return rgba
    if hex_c and Gdk.RGBA.parse(rgba, '#' + hex_c):
        return rgba
    Gdk.RGBA.parse(rgba, 'rgba(97,97,97,1)')
    return rgba


class Panel(ScreenPanel):
    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader Status")
        _install_row_css()
        self.labels = {}
        # path -> list of that row's cell widgets, so the active row can be
        # tinted without restructuring the Grid.
        self._row_cells   = {}
        self._active_tool = -1
        self._tc_status   = ''
        self._pulse_id    = None
        self._pulse_dim   = False
        self._num_paths = 0
        self._entry_prev = []
        self._last_sa = {}
        self._enc_distances = {}
        self._last_cal_state = ''
        self._view = 'status'           # or 'flow': the FLOW tab

        _sbs.apply(min_height=self._touch())

        # The same four readings, order and words as the Mainsail panel's
        # header. Packed above the scroller so they stay put while the table
        # scrolls.
        self.content.pack_start(self._build_status_row(), False, False, 0)

        scroll = self._gtk.ScrolledWindow()
        self._scroll = scroll
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # Overlay: the scrollbar draws over the content and fades when idle
        # instead of reserving a trough. AUTOMATIC still shows it when the
        # table outgrows the viewport.
        try:
            scroll.set_overlay_scrolling(True)
        except Exception:
            pass                    # GTK < 3.16

        # Centered horizontally, top-aligned vertically. A vertically centered
        # child that outgrows a scrolled viewport is placed above the scroll
        # origin, so its top rows become unreachable.
        center_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        self._grid = Gtk.Grid(row_spacing=0, column_spacing=0, margin_top=2,
                              margin_bottom=8, margin_start=8, margin_end=8,
                              row_homogeneous=True)
        self._grid.set_halign(Gtk.Align.CENTER)
        self._build_header()
        center_box.pack_start(self._grid, False, False, 0)
        scroll.add(center_box)
        self.content.pack_start(scroll, True, True, 0)

        bar = Gtk.Grid(row_spacing=4, column_spacing=4, margin=4,
                       row_homogeneous=True, column_homogeneous=True)
        home_btn = _sbs.make("HOME")
        home_btn.connect("clicked", self._send, "SA_HOME")
        home_btn.set_hexpand(True)
        bar.attach(home_btn, 0, 0, 1, 1)

        refresh_btn = _sbs.make("REFRESH")
        refresh_btn.connect("clicked", self._refresh)
        refresh_btn.set_hexpand(True)
        bar.attach(refresh_btn, 1, 0, 1, 1)

        # FLOW swaps the same rows to the flow watch's columns: the table is
        # already as wide as the screen allows. The label names where the
        # button goes, not where you are.
        self._view_btn = _sbs.make("FLOW")
        self._view_btn.connect("clicked", self._toggle_view)
        self._view_btn.set_hexpand(True)
        bar.attach(self._view_btn, 2, 0, 1, 1)

        bar.set_margin_bottom(self._pad_bottom())
        # Outside the scroller, so the buttons cannot scroll away.
        self.content.pack_end(bar, False, False, 0)

    def _cols(self):
        """Column headings for this display width and tab."""
        if self._view == 'flow':
            if self._narrow():
                return ["#", "LEVEL", "LAST", "STILL", "WORST"]
            return ["#", "STATE", "LEVEL", "PAUSES AT", "LAST", "STILL",
                    "WORST"]
        if self._narrow():
            return ["#", "STATE", "TEMP", "EN EX TH", "MATERIAL"]
        return ["#", "STATE", "TEMP", "EN", "EX", "TH",
                "ENCODER", "MATERIAL", "COLOR"]

    # No ACTIVE TOOL tile: the row highlight already shows it. The third
    # tile is the live drive speed instead.
    _STATUS_ITEMS = (("selector", "SELECTOR"),
                     ("drive",    "DRIVE GEAR"),
                     ("speed",    "DRIVE SPEED"),
                     ("process",  "ACTIVE PROCESS"))

    def _build_status_row(self):
        """Four labeled readings across the top, two lines each: a third line
        costs a whole data row of height."""
        row = Gtk.Grid(column_spacing=self._gap(), row_spacing=0,
                       margin_start=8, margin_end=8, margin_top=0,
                       margin_bottom=0, column_homogeneous=True)
        self._status_val = {}
        for col, (key, heading) in enumerate(self._STATUS_ITEMS):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            cap = Gtk.Label(halign=Gtk.Align.CENTER)
            cap.set_markup('<span font="9" foreground="#9E9E9E">%s</span>'
                           % heading)
            val = Gtk.Label(halign=Gtk.Align.CENTER)
            val.set_ellipsize(3)
            val.set_max_width_chars(18)
            box.pack_start(cap, False, False, 0)
            box.pack_start(val, False, False, 0)
            self._status_val[key] = val
            row.attach(box, col, 0, 1, 1)
        self._status_row = row
        return row


    def _set_status_cell(self, key, value, colour=None):
        """One value, one color. The caller decides what the color means."""
        val = self._status_val.get(key)
        if val is None:
            return
        val.set_markup('<span font="13" weight="bold" foreground="%s">%s</span>'
                       % (colour or "#FFFFFF", _esc(value)))


    def _apply_status_row(self, sa):
        """Fill the four tiles. Every empty case is decided here."""
        path = sa.get("current_path", -1)
        if isinstance(path, int) and path >= 0:
            self._set_status_cell("selector", "T%d" % path)
        else:
            self._set_status_cell("selector", "Unhomed", _WAIT)

        engaged = bool(sa.get("servo_engaged"))
        self._set_status_cell("drive", "Engaged" if engaged else "Neutral",
                              _OK if engaged else None)

        # A reading, not a setting: SAMotion writes `drive_speed` on every
        # drive command and zeroes it when the motor lets go.
        live = sa.get("drive_speed")
        if isinstance(live, (int, float)) and live > 0:
            self._set_status_cell("speed", "%.0f mm/s" % live, _OK)
        else:
            self._set_status_cell("speed", "Stopped")

        text, colour = self._process_state(sa)
        self._set_status_cell("process", text, colour)

    def _process_state(self, sa):
        """Current activity and its color: green running or idle, orange waiting
        on the operator (PROMPT_STATES in autoloader.py), red Klipper not ready.
        Any other cal_state is a running calibration (see cal_owns_machine())."""
        try:
            st = (self._printer.state or "").lower()
        except Exception:
            st = ""
        if st in ("error", "shutdown"):
            return "Error", _ERR

        cal = (sa.get("cal_state") or "").strip()
        if cal:
            waiting = cal in ("load_purge", "unload_done")
            return cal, (_WAIT if waiting else _OK)

        try:
            busy = (self._printer.data.get("idle_timeout") or {}).get("state")
        except Exception:
            busy = None
        if busy == "Printing":
            return "Running", _OK
        return "Idle", _OK


    def _build_header(self):
        for child in self._grid.get_children():
            if self._grid.child_get_property(child, 'top-attach') == 0:
                self._grid.remove(child)
        for col, h in enumerate(self._cols()):
            lbl = Gtk.Label()
            # Full-size text with no margins: the height is saved in padding,
            # not type. sa-cell supplies the gutter, since the grid's
            # column-spacing is 0 and adjacent headings would touch.
            lbl.set_text(h)
            ctx = lbl.get_style_context()
            ctx.add_class("color4")
            ctx.add_class("sa-cell")
            lbl.set_halign(Gtk.Align.FILL)
            lbl.set_xalign(0.5)
            lbl.set_margin_top(0)
            lbl.set_margin_bottom(0)
            self._grid.attach(lbl, col, 0, 1, 1)

    # -- Sizing derived from the framework, never hard-coded ------------------

    def _touch(self):
        """Minimum comfortable finger target, in px."""
        return int(max(44.0, self._gtk.font_size * 2.4))

    def _gap(self):
        return int(max(4.0, self._gtk.font_size * 0.34))

    def _pad_bottom(self):
        return int(self._gap() * 2.5)

    def _row_h(self):
        """Row height for the data area: the viewport minus the status row and
        the table's own header, or the last row hides behind the button bar.
        Clamped to [30 px, font_size * 3.4]; past the floor the table scrolls."""
        g   = self._gap()
        bar = int(max(44.0, self._gtk.font_size * 2.4) * 1.4)
        vp  = self._gtk.content_height - (bar + self._pad_bottom() + g * 4)
        # The status row sits above the table, outside the scroller, so its
        # height is not the table's to spend.
        vp -= self._status_row_h()
        # The header costs its text height plus spacing; the extra 6 px is
        # slack, since every figure here estimates GTK's allocation. Measured at
        # font 17.78 without _FIT_SLACK, six rows filled 322 px of a 325 px
        # viewport: too tight to survive a longer label.
        data = max(60.0, vp - (self._gtk.font_size * 1.05 + 6) - _FIT_SLACK)
        n = max(self._num_paths, 1)
        # 30 px floor so six heads fit a 480 px panel without scrolling.
        return int(min(max(data / n, 30.0), self._gtk.font_size * 3.4))

    def _status_row_h(self):
        """Height of the status row above the table. Measured on a 480 px panel:
        37 px at font 17.78, i.e. font * 2.08. Overestimating it pushes the last
        row past the viewport."""
        return int(self._gtk.font_size * 2.08)

    def _narrow(self):
        """True below 800 px, where the sensor columns merge into one cell of
        three dots and COLOR folds into MATERIAL as a swatch."""
        return self._screen.width < 800

    def _build_rows(self, num_paths):
        # Remove every row child, not just the labels in self.labels: the
        # MATERIAL and COLOR cells are Boxes holding those labels, and the FLOW
        # tab rebuilds the rows on every switch.
        for key in [k for k in self.labels if k.startswith('row_')]:
            self.labels.pop(key)
        for child in self._grid.get_children():
            if self._grid.child_get_property(child, 'top-attach') > 0:
                self._grid.remove(child)

        self._num_paths = num_paths
        # Rebuilding rows invalidates every cached cell widget; a stale entry
        # here would have _paint_active_row styling a destroyed widget.
        self._row_cells = {}
        self._build_header()
        rh = self._row_h()
        if self._view == 'flow':
            self._build_flow_rows(num_paths, rh)
            self._grid.show_all()
            return
        for i in range(num_paths):
            row = i + 1

            narrow = self._narrow()
            cells = []

            num_lbl = Gtk.Label(halign=Gtk.Align.CENTER)
            num_lbl.set_markup('<b>T%d</b>' % i)
            num_lbl.set_size_request(-1, rh)
            self._grid.attach(num_lbl, 0, row, 1, 1)
            self.labels['row_%d_num' % i] = num_lbl
            cells.append(num_lbl)

            state_lbl = Gtk.Label(label="UNKNOWN", halign=Gtk.Align.CENTER)
            self._grid.attach(state_lbl, 1, row, 1, 1)
            self.labels['row_%d_state' % i] = state_lbl
            cells.append(state_lbl)

            # Hotend temperature for this path's extruder.
            temp_lbl = Gtk.Label(label="\u2014", halign=Gtk.Align.CENTER)
            self._grid.attach(temp_lbl, 2, row, 1, 1)
            self.labels['row_%d_temp' % i] = temp_lbl
            cells.append(temp_lbl)

            if narrow:
                # One cell carrying the same three dots.
                sens = Gtk.Label(halign=Gtk.Align.CENTER)
                self._grid.attach(sens, 3, row, 1, 1)
                self.labels['row_%d_sensors' % i] = sens
                cells.append(sens)
            else:
                for col, key in [(3, 'entry'), (4, 'extruder'), (5, 'toolhead')]:
                    dot = Gtk.Label(label="\u25cb", halign=Gtk.Align.CENTER)
                    self._grid.attach(dot, col, row, 1, 1)
                    self.labels['row_%d_%s' % (i, key)] = dot
                    cells.append(dot)

                # width_chars with max_width_chars is a fixed width; a size
                # request alone is only a floor, and the column would grow and
                # shove MATERIAL and COLOR sideways as the reading grows.
                enc_lbl = Gtk.Label(label="—", halign=Gtk.Align.CENTER)
                enc_lbl.set_width_chars(_ENC_CHARS)
                enc_lbl.set_max_width_chars(_ENC_CHARS)
                enc_lbl.set_ellipsize(3)
                self._grid.attach(enc_lbl, 6, row, 1, 1)
                self.labels['row_%d_encoder' % i] = enc_lbl
                cells.append(enc_lbl)

            self._row_cells[i] = cells

            # Narrow: MATERIAL carries the swatch and COLOR is folded in.
            mat_col = 4 if narrow else 7
            mat_box = Gtk.Box(spacing=self._gap(), halign=Gtk.Align.CENTER,
                              valign=Gtk.Align.CENTER)
            # The swatch shows in MATERIAL only on the narrow layout; wide,
            # the COLOR column carries its own.
            mat_swatch = Gtk.Label(label=EMPTY_SWATCH)
            mat_swatch.set_no_show_all(not narrow)
            mat_swatch.set_visible(narrow)
            mat_lbl = Gtk.Label(label="---", halign=Gtk.Align.CENTER,
                                max_width_chars=10, ellipsize=3)
            mat_box.pack_start(mat_swatch, False, False, 0)
            mat_box.pack_start(mat_lbl,    False, False, 0)
            self._grid.attach(mat_box, mat_col, row, 1, 1)
            self.labels['row_%d_material' % i]    = mat_lbl
            self.labels['row_%d_mat_swatch' % i]  = mat_swatch
            cells.append(mat_box)

            if not narrow:
                color_box = Gtk.Box(spacing=6, halign=Gtk.Align.START,
                                    valign=Gtk.Align.CENTER)
                swatch = Gtk.Label(label=EMPTY_SWATCH)
                color_name = Gtk.Label(label="---", halign=Gtk.Align.START,
                                       xalign=0.0, max_width_chars=20,
                                       ellipsize=3)
                color_box.pack_start(swatch,     False, False, 0)
                color_box.pack_start(color_name, False, False, 0)
                self._grid.attach(color_box, 8, row, 1, 1)
                cells.append(color_box)
                self.labels['row_%d_swatch' % i] = swatch
                self.labels['row_%d_color'  % i] = color_name

            self._finish_row(cells)

        self._grid.show_all()

    def _build_flow_rows(self, num_paths, rh):
        """The FLOW tab's rows; STATE and PAUSES AT only where the width
        allows. Same height and cell treatment as the status rows."""
        narrow = self._narrow()
        keys = (['flevel', 'flast', 'fstill', 'fworst'] if narrow else
                ['state', 'flevel', 'fstall', 'flast', 'fstill', 'fworst'])
        for i in range(num_paths):
            row = i + 1
            num_lbl = Gtk.Label(halign=Gtk.Align.CENTER)
            num_lbl.set_markup('<b>T%d</b>' % i)
            num_lbl.set_size_request(-1, rh)
            self._grid.attach(num_lbl, 0, row, 1, 1)
            self.labels['row_%d_num' % i] = num_lbl
            cells = [num_lbl]
            for col, key in enumerate(keys, start=1):
                lbl = Gtk.Label(label="—", halign=Gtk.Align.CENTER)
                self._grid.attach(lbl, col, row, 1, 1)
                self.labels['row_%d_%s' % (i, key)] = lbl
                cells.append(lbl)
            self._row_cells[i] = cells
            self._finish_row(cells)

    def _apply_flow(self, sa):
        """Fill the FLOW tab's cells; a no-op on the status tab."""
        for i in range(self._num_paths):
            lv, lim, r, g, w = _fv.readings(sa, i)
            for key, (txt, fg) in (('flevel', _fv.level(lv)),
                                   ('fstall', _fv.stall(lim)),
                                   ('flast',  _fv.ratio(r, lim)),
                                   ('fstill', _fv.gap(g, lim)),
                                   ('fworst', _fv.gap(w, lim))):
                lbl = self.labels.get('row_%d_%s' % (i, key))
                if lbl is not None:
                    lbl.set_markup('<span font_size="large" foreground="%s">'
                                   '%s</span>' % (fg, txt))

    def _toggle_view(self, widget=None):
        self._view = 'flow' if self._view == 'status' else 'status'
        self._view_btn.set_label('STATUS' if self._view == 'flow' else 'FLOW')
        self._build_rows(self._num_paths)
        self._paint_active_row()
        self._apply_sa(self._last_sa or {})
        self._apply_encoders()

    def _finish_row(self, cells):
        """Make every cell fill its column so a highlighted row is one band.
        A Gtk.Grid has no row widget, so the cells paint the highlight, and
        `sa-cell` puts the gutter inside each background."""
        for w in cells:
            w.set_hexpand(True)
            w.set_halign(Gtk.Align.FILL)
            w.set_valign(Gtk.Align.FILL)
            w.get_style_context().add_class('sa-cell')
            # A filling Label still needs xalign, or its text left-aligns.
            if isinstance(w, Gtk.Label):
                w.set_xalign(0.5)
                w.set_yalign(0.5)

    def _send(self, widget, gcode):
        _sasub.klippy_api(self._screen).gcode_script(gcode)

    def _query_encoders(self, num_paths):
        """Ask for every encoder's distance; the table repaints on the answer."""
        _sasub.query_objects(
            self._screen,
            {"sa_encoder %d" % i: None for i in range(num_paths)},
            lambda status: self._encoders_queried(status, num_paths))

    def _encoders_queried(self, status, num_paths):
        for i in range(num_paths):
            enc = status.get("sa_encoder %d" % i, {})
            if enc:
                try:
                    self._enc_distances[i] = float(enc.get('distance', 0.0))
                except (TypeError, ValueError):
                    pass
        self._apply_encoders()

    # -- Temperature ----------------------------------------------------------

    def _extruder_temp(self, i):
        """Hotend temperature for path *i*, or None if it cannot be read.
        Path 0 is `extruder`, path N is `extruderN`, as the load sequence uses."""
        key = 'extruder' if i == 0 else 'extruder%d' % i
        try:
            d = self._printer.data.get(key) or {}
            t = d.get('temperature')
            return float(t) if t is not None else None
        except Exception:
            return None

    # -- Active tool ----------------------------------------------------------

    def _apply_toolchanger(self, tc):
        """Mark the mounted tool from `toolchanger`, pulsing while it changes.
        toolchanger flips tool_number between dropoff and pickup and never
        exposes the target, so the pulse hops from outgoing to incoming head."""
        if not isinstance(tc, dict):
            return
        status = tc.get('status', self._tc_status) or ''
        tool   = tc.get('tool_number', self._active_tool)
        try:
            tool = int(tool)
        except (TypeError, ValueError):
            tool = -1

        if status == 'uninitialized':
            tool = -1

        changed = (tool != self._active_tool) or (status != self._tc_status)
        self._tc_status   = status
        self._active_tool = tool
        if changed:
            self._paint_active_row()
            self._set_pulsing(status in ('changing', 'initializing'))

    def _paint_active_row(self):
        """Apply the highlight classes to exactly one row's cells."""
        for i, cells in self._row_cells.items():
            active = (i == self._active_tool and self._active_tool >= 0)
            for n, w in enumerate(cells):
                ctx = w.get_style_context()
                for cls in ('sa-row-active', 'sa-row-stripe',
                            'sa-row-error', 'sa-row-dim'):
                    ctx.remove_class(cls)
                if not active:
                    continue
                ctx.add_class('sa-row-active')
                if n == 0:
                    ctx.add_class('sa-row-error' if self._tc_status == 'error'
                                  else 'sa-row-stripe')
                if self._pulse_dim:
                    ctx.add_class('sa-row-dim')

    def _set_pulsing(self, on):
        """Start or stop the tool-change pulse: a class toggle every half
        period, with the CSS transition doing the fade in step with the LEDs."""
        if on and self._pulse_id is None:
            self._pulse_id = GLib.timeout_add(
                _PULSE_PERIOD_MS // 2, self._pulse_tick)
        elif not on and self._pulse_id is not None:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = None
            self._pulse_dim = False
            self._paint_active_row()

    def _pulse_tick(self):
        self._pulse_dim = not self._pulse_dim
        self._paint_active_row()
        return True

    def deactivate(self):
        # Leaving the panel must stop the timer; it holds a reference to the
        # panel and would otherwise keep ticking against dead widgets.
        self._set_pulsing(False)

    def _refresh(self, widget=None):
        _sasub.query_objects(self._screen, {"autoloader": None},
                             self._refreshed)

    def _refreshed(self, status):
        sa = status.get("autoloader") or {}
        if sa:
            self._apply_sa(sa)
        if self._num_paths:
            self._query_encoders(self._num_paths)

    def activate(self):
        num = self._num_paths or 6
        # Combined subscription so base_panel's toolhead-temp display
        # keeps updating during autoloader-triggered tool changes.
        objs = _sasub.build_subscription(
            self._screen, num_paths=num, include_encoders=True)
        _sasub.klippy_api(self._screen).object_subscription({"objects": objs})
        _sasub.install_global_popup_watcher(self._screen)

        # Seed the marker straight away rather than waiting for the first
        # toolchanger update, which may not arrive until something moves.
        try:
            self._apply_toolchanger(self._printer.data.get("toolchanger") or {})
        except Exception:
            logging.exception("sa_main: could not seed toolchanger state")

        _sasub.query_objects(self._screen, {"autoloader": None},
                             self._activated)

    def _activated(self, status):
        sa = status.get("autoloader") or {}
        if sa:
            self._last_sa = dict(sa)
            self._entry_prev = list(sa.get("entry_filament", []))
            self._apply_sa(self._last_sa)
            self._query_encoders(sa.get("num_paths", 6))
        else:
            self._refresh()

    def process_update(self, action, data):
        if action != "notify_status_update":
            return

        if isinstance(data, dict):
            if "toolchanger" in data:
                self._apply_toolchanger(data["toolchanger"])
            # A temperature tick carries no autoloader key, so the table would
            # not otherwise repaint; refresh just the temperature cells.
            if any(k == "extruder" or k.startswith("extruder")
                   for k in data.keys()):
                self._apply_temps()

        updated_enc = False
        for key, val in data.items():
            if key.startswith("sa_encoder "):
                try:
                    idx = int(key.split()[-1])
                    self._enc_distances[idx] = float(val.get('distance', 0.0))
                    updated_enc = True
                except (ValueError, AttributeError):
                    pass

        sa = data.get("autoloader")
        if sa is None and not updated_enc:
            return

        if sa is not None:
            self._last_sa.update(sa)
            # Entry edges are tracked for stats only. The popup belongs to
            # sa_subscription.install_global_popup_watcher, which runs on every
            # panel and honors a dismiss; a second watcher here would race it.
            self._entry_prev = list(self._last_sa.get("entry_filament", []))
            self._last_cal_state = self._last_sa.get("cal_state", "")

        GLib.idle_add(self._redraw)

    def _redraw(self):
        try:
            self._apply_status_row(self._last_sa or {})
        except Exception:
            logging.exception("sa_main: could not draw the status row")

        self._apply_sa(self._last_sa)
        self._apply_encoders()
        return False

    def _apply_temps(self):
        """Repaint only the temperature cells, which update far more often
        than autoloader state."""
        for i in range(self._num_paths):
            lbl = self.labels.get('row_%d_temp' % i)
            if lbl is None:
                continue
            t = self._extruder_temp(i)
            if t is None:
                lbl.set_markup('<span font_size="large" foreground="%s">'
                               '\u2014</span>' % _TEMP_COLD_COL)
            else:
                col = _TEMP_HOT_COL if t >= _TEMP_HOT_C else _TEMP_COLD_COL
                weight = ' weight="bold"' if t >= _TEMP_HOT_C else ''
                lbl.set_markup(
                    '<span font_size="large" foreground="%s"%s>%.0f\u00b0</span>'
                    % (col, weight, t))

    def _apply_encoders(self):
        for i in range(self._num_paths):
            lbl = self.labels.get('row_%d_encoder' % i)
            if lbl is None:
                continue
            dist = self._enc_distances.get(i, None)
            if dist is None:
                lbl.set_markup(
                    '<span foreground="%s" font_size="small">\u2014</span>' % _ENC_IDLE)
            elif abs(dist) > 0.1:
                lbl.set_markup(
                    '<span foreground="%s" font_size="small"><b>%.1fmm</b></span>'
                    % (_ENC_ACTIVE, dist))
            else:
                lbl.set_markup(
                    '<span foreground="%s" font_size="small">0.0</span>' % _ENC_IDLE)

    def _apply_sa(self, sa):
        num = sa.get("num_paths", 0)
        if num != self._num_paths:
            self._build_rows(num)
            objs = _sasub.build_subscription(
                self._screen, num_paths=num, include_encoders=True)
            _sasub.klippy_api(self._screen).object_subscription({"objects": objs})

        states    = sa.get("path_states",      [])
        entry     = sa.get("entry_filament",    [])
        toolhead  = sa.get("toolhead_filament", [])
        extruder  = sa.get("extruder_filament", [])
        materials = sa.get("path_materials",    [])
        colors    = sa.get("path_color_names",  [])
        hexes     = sa.get("path_color_hexes",  [])

        grey_rgba = Gdk.RGBA()
        Gdk.RGBA.parse(grey_rgba, 'rgba(97,97,97,1)')

        for i in range(self._num_paths):
            state = _ps.effective_state(i, states, entry, toolhead, extruder)

            state_lbl = self.labels.get('row_%d_state' % i)
            if state_lbl:
                markup, color_hex = _STATE_MARKUP.get(state, ('? UNKNOWN', '#616161'))
                state_lbl.set_markup(
                    '<span font_size="large" foreground="%s">%s</span>'
                    % (color_hex, markup))

            # Amber above the heater_fan threshold, dim below: the same signal
            # sa_led_animator uses for the nozzle warning.
            temp_lbl = self.labels.get('row_%d_temp' % i)
            if temp_lbl:
                t = self._extruder_temp(i)
                if t is None:
                    temp_lbl.set_markup(
                        '<span font_size="large" foreground="%s">\u2014</span>'
                        % _TEMP_COLD_COL)
                else:
                    col = _TEMP_HOT_COL if t >= _TEMP_HOT_C else _TEMP_COLD_COL
                    weight = ' weight="bold"' if t >= _TEMP_HOT_C else ''
                    temp_lbl.set_markup(
                        '<span font_size="large" foreground="%s"%s>%.0f\u00b0</span>'
                        % (col, weight, t))

            def _dot(val):
                return ('<span foreground="%s">%s</span>'
                        % (_DOT_ON if val else _DOT_OFF,
                           "\u25cf" if val else "\u25cb"))

            sens_lbl = self.labels.get('row_%d_sensors' % i)
            if sens_lbl:
                # Narrow layout: one cell, same three dots, same order.
                sens_lbl.set_markup(
                    '<span font_size="large">%s %s %s</span>'
                    % (_dot(entry[i] if i < len(entry) else False),
                       _dot(extruder[i] if i < len(extruder) else False),
                       _dot(toolhead[i] if i < len(toolhead) else False)))

            for sensor_key, arr in [('entry', entry), ('extruder', extruder), ('toolhead', toolhead)]:
                dot = self.labels.get('row_%d_%s' % (i, sensor_key))
                if dot:
                    val = arr[i] if i < len(arr) else False
                    dot.set_markup('<span font_size="large">%s</span>' % _dot(val))

            mat_lbl = self.labels.get('row_%d_material' % i)
            if mat_lbl:
                mat = materials[i] if i < len(materials) and materials[i] else "---"
                # Explicit white foreground; without one GTK picks the color
                # per state and per theme.
                mat_lbl.set_markup(
                    '<span font_size="large" foreground="#FFFFFF">%s</span>'
                    % mat)

            # On the narrow layout this swatch is the only color shown.
            mat_sw = self.labels.get('row_%d_mat_swatch' % i)
            if mat_sw:
                hx = hexes[i] if i < len(hexes) else ''
                if hx:
                    mat_sw.override_color(Gtk.StateType.NORMAL,
                                          _rgba_from_hex(hx))
                    mat_sw.set_markup(
                        '<span font_size="large">%s</span>' % COLOR_SWATCH)
                else:
                    mat_sw.override_color(Gtk.StateType.NORMAL, grey_rgba)
                    mat_sw.set_markup(
                        '<span font_size="large">%s</span>' % EMPTY_SWATCH)

            swatch    = self.labels.get('row_%d_swatch' % i)
            color_lbl = self.labels.get('row_%d_color'  % i)
            hex_c  = hexes[i]  if i < len(hexes)  else ''
            name_c = colors[i] if i < len(colors) and colors[i] else "---"

            if swatch:
                if hex_c:
                    rgba = _rgba_from_hex(hex_c)
                    swatch.override_color(Gtk.StateType.NORMAL, rgba)
                    swatch.set_markup(
                        '<span font_size="large">%s</span>' % COLOR_SWATCH)
                else:
                    swatch.override_color(Gtk.StateType.NORMAL, grey_rgba)
                    swatch.set_markup(
                        '<span font_size="large">%s</span>' % EMPTY_SWATCH)
            if color_lbl:
                color_lbl.set_markup(
                    '<span font_size="large" foreground="#FFFFFF">%s</span>'
                    % name_c)

        self._apply_flow(sa)
        return False
