# Autoloader post-load and post-unload action panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
import logging
import sys, os

_panels_dir = os.path.dirname(os.path.abspath(__file__))
_ks_root    = os.path.dirname(_panels_dir)
for _p in (_ks_root, _panels_dir):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import sa_button_style as _sbs
import sa_path_state as _ps
import sa_subscription as _sasub
from ks_includes.screen_panel import ScreenPanel

logger = logging.getLogger('klipperscreen.sa_post_load')

_GREEN  = '#388E3C'
_ORANGE = '#E65100'
_GREY   = '#37474F'
_RED    = '#B71C1C'


class Panel(ScreenPanel):
    """Shown when cal_state becomes 'load_purge' or 'unload_done'; each
    button sends SA_RESPOND VALUE=<action>.
    """

    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader Action")
        _sbs.apply(min_height=self._touch())

        self._active    = False
        self._cal_state = ''
        self._cal_path  = -1
        self._num_paths = 6
        self._sel_path  = None     # nothing acts until a head is picked
        self._path_btns = {}
        self._last_sa   = {}

        self._build_ui()

    # -- Sizing derived from the framework -------------------------------------

    def _touch(self):
        return int(max(44.0, self._gtk.font_size * 2.4))

    def _gap(self):
        return int(max(4.0, self._gtk.font_size * 0.34))

    def _pad_bottom(self):
        return int(self._gap() * 2.5)

    # -- UI construction -------------------------------------------------------

    def _build_ui(self):
        """Title, then the head grid, then six verb buttons acting on the
        selected head. No confirm step: the head is the noun, each button a verb.
        """
        gap = self._gap()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap)
        outer.set_margin_top(gap)
        outer.set_margin_start(gap)
        outer.set_margin_end(gap)
        outer.set_margin_bottom(self._pad_bottom())

        self._hdr = Gtk.Label(halign=Gtk.Align.CENTER)
        self._hdr.set_markup(
            '<span font_size="large" foreground="%s"><b>Autoloader Action</b></span>'
            % _GREEN)
        outer.pack_start(self._hdr, False, False, 0)

        self._sub = Gtk.Label(halign=Gtk.Align.CENTER)
        outer.pack_start(self._sub, False, False, 0)

        outer.pack_start(Gtk.Separator(), False, False, 0)

        # The heads, directly under the title. No scroller: six heads in two
        # rows of three fit a 480 px panel because each tile puts its icon
        # beside the T-number rather than above it.
        self._path_grid = Gtk.Grid(row_spacing=gap, column_spacing=gap,
                                   row_homogeneous=True,
                                   column_homogeneous=True)
        outer.pack_start(self._path_grid, True, True, 0)

        # Six buttons in two rows at the bottom. PURGE and LOAD SAME are
        # mutually exclusive by cal_state and share the first slot.
        row1 = Gtk.Box(spacing=gap)
        self._more_btn = self._make_action_btn(
            "↺  PURGE 60mm", _GREEN, self._do_more)
        self._load_same_btn = self._make_action_btn(
            "▶  LOAD SAME", _GREEN, self._do_load_same)
        self._park_btn = self._make_action_btn("Ⓟ  PARK", None, self._do_park)
        self._clean_btn = self._make_action_btn(
            "✦  CLEAN NOZZLE", None, self._do_clean)
        self._more_btn.set_no_show_all(True)
        self._load_same_btn.set_no_show_all(True)
        for b in (self._more_btn, self._load_same_btn, self._park_btn,
                  self._clean_btn):
            b.set_size_request(-1, int(self._touch() * 1.35))
            row1.pack_start(b, True, True, 0)
        outer.pack_start(row1, False, False, 0)

        row2 = Gtk.Box(spacing=gap)
        self._load_btn   = _sbs.make("▶  LOAD",   "sa-btn")
        self._unload_btn = _sbs.make("◀  UNLOAD", "sa-btn")
        self._exit_btn   = self._make_action_btn("✕  EXIT", _RED,
                                                 self._do_exit)
        self._load_btn.connect("clicked",   self._do_verb, 'load')
        self._unload_btn.connect("clicked", self._do_verb, 'unload')
        for b in (self._load_btn, self._unload_btn, self._exit_btn):
            b.set_size_request(-1, int(self._touch() * 1.35))
            row2.pack_start(b, True, True, 0)
        outer.pack_start(row2, False, False, 0)

        self.content.pack_start(outer, True, True, 0)

    def _make_action_btn(self, label, color, callback):
        if color == _GREEN:
            btn = _sbs.make(label, "sa-btn")
        elif color == _RED:
            btn = _sbs.make(label, "sa-btn-warn")
        else:
            btn = _sbs.make(label, "sa-btn-alt")
        btn.connect("clicked", callback)
        return btn

    # -- Mode and selection ----------------------------------------------------

    def _select_path(self, widget, path):
        self._sel_path = path
        for i, btn in self._path_btns.items():
            ctx = btn.get_style_context()
            if i == path:
                ctx.add_class('path-selected')
            else:
                ctx.remove_class('path-selected')
        self._update_actions()

    def _path_state(self, path):
        if path is None:
            return _ps.UNKNOWN
        sa = self._last_sa or {}
        return _ps.effective_state(
            path, sa.get("path_states"), sa.get("entry_filament"),
            sa.get("toolhead_filament"), sa.get("extruder_filament"))

    def _update_actions(self):
        """Gate LOAD and UNLOAD on the selected head's state.

        With no confirm step these two are the commitment, so the impossible
        one must not be pressable; exactly one carries `sa-btn-armed`.
        """
        state      = self._path_state(self._sel_path)
        has_path   = self._sel_path is not None
        can_load   = bool(has_path and _ps.can_load(state))
        can_unload = bool(has_path and _ps.can_unload(state))

        self._load_btn.set_sensitive(can_load)
        self._unload_btn.set_sensitive(can_unload)
        for btn, armed in ((self._load_btn, can_load),
                           (self._unload_btn, can_unload)):
            ctx = btn.get_style_context()
            if armed and not (can_load and can_unload):
                ctx.add_class('sa-btn-armed')
            else:
                ctx.remove_class('sa-btn-armed')

    def _do_verb(self, widget, verb):
        if self._sel_path is None:
            return
        self._do_path_action(None, verb, self._sel_path)

    def _do_clean(self, widget=None):
        # A direct macro, not a calibration response like the others.
        self._gcode("SA_CLEAN_NOZZLE")

    def _build_path_grids(self, num):
        """Rebuild the head grid, three wide; tiles show each head's material
        and color, which is what a filament swap is decided against.
        """
        for child in self._path_grid.get_children():
            self._path_grid.remove(child)
        self._path_btns = {}

        sa        = self._last_sa or {}
        materials = sa.get("path_materials",   [])
        colors    = sa.get("path_color_names", [])

        for i in range(num):
            btn = Gtk.Button()
            btn.get_style_context().add_class("sa-btn-alt")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            box.set_valign(Gtk.Align.CENTER)

            # Icon and number share one line; stacked, the grid would not fit.
            head = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
            try:
                ic = int(self._gtk.font_size * 1.6)
                head.pack_start(self._gtk.Image("toolhead", ic, ic),
                                False, False, 0)
            except Exception:
                pass
            t = Gtk.Label()
            t.set_markup('<b><span font_size="large">T%d</span></b>' % i)
            head.pack_start(t, False, False, 0)
            box.pack_start(head, False, False, 0)

            mat  = materials[i] if i < len(materials) and materials[i] else ''
            name = colors[i]    if i < len(colors)    and colors[i]    else ''
            detail = ' \u00b7 '.join([x for x in (mat, name) if x]) or 'empty'
            d = Gtk.Label(ellipsize=3, max_width_chars=16)
            d.set_markup('<span font_size="small" foreground="#BDBDBD">%s</span>'
                         % GLib.markup_escape_text(detail))
            box.pack_start(d, False, False, 0)

            btn.add(box)
            btn.set_vexpand(True)
            btn.connect("clicked", self._select_path, i)
            self._path_grid.attach(btn, i % 3, i // 3, 1, 1)
            self._path_btns[i] = btn

        self._path_grid.show_all()
        self._update_actions()

    # State update

    def _apply_state(self, cal_state, cal_path, num_paths):
        self._cal_state = cal_state
        self._cal_path  = cal_path
        self._num_paths = num_paths or 6

        # The head this panel is about arrives selected.
        if cal_path is not None and 0 <= cal_path < self._num_paths:
            self._sel_path = cal_path

        self._build_path_grids(self._num_paths)
        if self._sel_path is not None and self._sel_path in self._path_btns:
            self._path_btns[self._sel_path].get_style_context().add_class(
                'path-selected')
        self._update_actions()

        if cal_state == 'load_purge':
            self._hdr.set_markup(
                '<span font_size="large" foreground="%s"><b>\u2713 LOAD COMPLETE \u00b7 T%d</b></span>'
                % (_GREEN, cal_path))
            self._sub.set_markup(
                '<span foreground="#BDBDBD">Filament purging at nozzle</span>')
            self._more_btn.set_visible(True)
            self._load_same_btn.set_visible(False)
        elif cal_state == 'unload_done':
            self._hdr.set_markup(
                '<span font_size="large" foreground="%s"><b>\u2713 UNLOAD COMPLETE \u00b7 T%d</b></span>'
                % (_ORANGE, cal_path))
            self._sub.set_markup(
                '<span foreground="#BDBDBD">What next?</span>')
            self._more_btn.set_visible(False)
            self._load_same_btn.set_visible(True)
        else:
            self._hdr.set_markup(
                '<span font_size="large"><b>Autoloader Action</b></span>')
            self._sub.set_text('')
            self._more_btn.set_visible(True)
            self._load_same_btn.set_visible(False)

    # Button handlers

    def _gcode(self, cmd):
        _sasub.klippy_api(self._screen).gcode_script(cmd)

    def _respond(self, value):
        self._gcode("SA_RESPOND VALUE=%s" % value)

    def _close(self):
        # Mark the dismiss as intentional so a status update that still
        # carries this cal_state (SA_RESPOND is async) does not reopen the
        # popup. The flag clears once cal_state changes.
        try:
            _sasub.mark_user_dismissed(self._cal_state)
        except Exception:
            pass

        # Pop the whole popup chain rather than show_panel('sa_main'), which
        # would leave the popups in the back stack for the next back tap.
        s = self._screen
        try:
            s._menu_go_back()  # pop self (sa_post_load)
            popup_panels = ('sa_load_unload', 'sa_post_load')
            while s._cur_panels and s._cur_panels[-1] in popup_panels:
                s._menu_go_back()
        except Exception as e:
            logger.warning("sa_post_load: _close fallback to sa_main: %s", e)
            s.show_panel('sa_main', 'Autoloader Status')

    def _close_if_open(self):
        # Two updates can both carry the cleared state before either close
        # has run; a second close would back out of the panel behind this one.
        if self._active:
            self._close()
        return False

    def _do_more(self, widget=None):
        self._respond("more")
        # Stay on the panel; another purge may be wanted.

    def _do_park(self, widget=None):
        self._respond("park")
        self._close()

    def _do_exit(self, widget=None):
        self._respond("exit")
        self._close()

    def _do_load_same(self, widget=None):
        self._respond("load")
        self._close()

    def _do_path_action(self, widget, action, path):
        self._respond("%s:%d" % (action, path))
        self._close()

    # Lifecycle

    def activate(self):
        self._active = True
        _sasub.klippy_api(self._screen).object_subscription(
            {"objects": _sasub.build_subscription(self._screen)})
        _sasub.install_global_popup_watcher(self._screen)
        _sasub.query_objects(self._screen, {"autoloader": None}, self._queried)

    def _queried(self, status):
        if not self._active:
            return   # closed before the answer came back
        sa = status.get("autoloader", {}) or {}
        # Held so the head tiles can show what is already on each path.
        self._last_sa = dict(sa) if sa else {}
        self._apply_state(
            sa.get("cal_state", ""),
            sa.get("cal_path",  -1),
            sa.get("num_paths",  6))

    def deactivate(self):
        self._active = False

    def process_update(self, action, data):
        if action != "notify_status_update":
            return
        sa = data.get("autoloader")
        if sa is None:
            return

        # LOAD and UNLOAD follow the head's state as it changes, not the
        # snapshot taken when the panel opened.
        if any(k in sa for k in _ps.STATUS_KEYS):
            self._last_sa.update(sa)
            GLib.idle_add(self._update_actions)

        cal = sa.get("cal_state")
        if cal is not None:
            path = sa.get("cal_path", self._cal_path)
            num  = sa.get("num_paths", self._num_paths)
            GLib.idle_add(self._apply_state, cal, path, num)

            # Close if the backend cleared the state while visible.
            if cal == '' and self._active:
                GLib.idle_add(self._close_if_open)
