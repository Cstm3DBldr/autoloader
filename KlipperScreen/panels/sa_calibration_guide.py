# Autoloader calibration guide panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Every page comes from the printer's guide_pages status field; this panel
# renders what it is given and follows guide_step, so every UI shows the
# same page.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
import logging
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sa_button_style as _sbs
import sa_subscription as _sasub
from ks_includes.screen_panel import ScreenPanel

logger = logging.getLogger('klipperscreen.sa_calibration_guide')

_GREY      = "#616161"
_GREEN     = "#388E3C"
_AMBER     = "#F9A825"


class Panel(ScreenPanel):
    """Step-by-step calibration guide, one page per step."""

    # Sizes derive from the framework font size, never fixed pixels.

    def _touch(self):
        return int(max(44.0, self._gtk.font_size * 2.4))

    def _gap(self):
        return int(max(4.0, self._gtk.font_size * 0.34))

    def _pad_bottom(self):
        """Space under the footer, proportional so it suits a small screen."""
        return int(self._gap() * 2.5)

    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader Calibration")
        _sbs.apply(min_height=self._touch())

        self._num_paths   = 6
        self._last_sa     = {}
        # The command a press has sent and the printer has not yet answered.
        # Kept here, not on the button: every status update rebuilds the page.
        self._pending       = None
        self._pending_timer = None
        self._step        = 0
        # The page count is the printer's answer (len(guide_pages)), never a
        # constant here.
        self._n_steps     = 0

        # One view: per-path steps arrive with a button per path.
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_transition_duration(150)
        # A homogeneous Stack sizes to its largest page, which stretches
        # base_panel's action bar and clips its bottom icon.
        self._stack.set_vhomogeneous(False)
        self._stack.set_hhomogeneous(False)

        self._stack.add_named(self._build_pages_view(), "pages")

        self.content.pack_start(self._stack, True, True, 0)

    # Pages view

    def _build_pages_view(self):
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # One ScrolledWindow per step.
        self._page_stack = Gtk.Stack()
        self._page_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._page_stack.set_transition_duration(200)
        # Size to the visible step, not the tallest one.
        self._page_stack.set_vhomogeneous(False)
        self._page_stack.set_hhomogeneous(False)

        # Built on demand: the count comes from the printer, which has not
        # answered yet.
        self._step_boxes = []

        wrapper.pack_start(self._page_stack, True, True, 0)

        # Nav bar: [Back]  progress dots  [Next]
        nav = Gtk.Box(spacing=6, margin_start=6, margin_end=6,
                      margin_top=4, margin_bottom=4)

        self._prev_btn = _sbs.make("◀  Back", "sa-btn")
        # Font-derived width: fixed-width buttons leave too little room for
        # the label between them on a narrow screen, and a nav bar wider than
        # the screen clips the page above it.
        self._prev_btn.set_size_request(int(self._gtk.font_size * 6.2), -1)
        self._prev_btn.connect("clicked", self._go_prev)

        self._step_lbl = Gtk.Label()
        self._step_lbl.set_hexpand(True)
        self._step_lbl.set_halign(Gtk.Align.CENTER)
        # Ellipsize so long markup cannot grow the label past its allocation.
        self._step_lbl.set_ellipsize(3)
        self._step_lbl.set_max_width_chars(28)

        self._next_btn = _sbs.make("Next  ▶", "sa-btn")
        self._next_btn.set_size_request(int(self._gtk.font_size * 6.2), -1)
        self._next_btn.connect("clicked", self._go_next)

        nav.pack_start(self._prev_btn, False, False, 0)
        nav.pack_start(self._step_lbl, True,  True,  0)
        nav.pack_start(self._next_btn, False, False, 0)
        wrapper.pack_start(nav, False, False, 0)

        return wrapper

    def _ensure_pages(self, n):
        """Have at least *n* page boxes. Never shrinks: removing one could
        drop the page being looked at."""
        while len(self._step_boxes) < n:
            i = len(self._step_boxes)
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
            scroll.set_overlay_scrolling(False)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                          margin_top=12, margin_start=12, margin_end=12,
                          margin_bottom=20)
            scroll.add(box)
            scroll.show_all()
            self._step_boxes.append(box)
            self._page_stack.add_named(scroll, "step%d" % i)

    def _update_nav(self):
        # The step name is in the page header, not here, to keep the nav
        # strip narrow.
        self._step_lbl.set_markup(
            _sbs.progress_dots(self._step, max(1, self._n_steps)))
        self._prev_btn.set_sensitive(self._step > 0)
        last = self._step >= self._n_steps - 1
        self._next_btn.set_label("Done" if last else "Next  ▶")
        _sbs.restyle(self._next_btn, "sa-btn-nav" if last else "sa-btn")

    def _go_prev(self, widget):
        if self._step > 0:
            self._gcode("SA_GUIDE STEP=%d" % self._step)

    def _go_next(self, widget):
        if self._step < self._n_steps - 1:
            self._gcode("SA_GUIDE STEP=%d" % (self._step + 2))
        else:
            # Done: leave the panel. deactivate() closes the guide on every
            # screen, as the back arrow does.
            self._screen._menu_go_back()

    def _sync_from_printer(self, sa):
        """Follow guide_step, so every screen shows the same page.

        Paging sends SA_GUIDE and waits for this; moving locally first would
        split the screens whenever the command did not land.
        """
        step = sa.get("guide_step")
        if not isinstance(step, int) or step < 1:
            # Logged: otherwise this looks like the panel ignoring the printer.
            logger.info(
                "guide: guide_step=%r; have guide_pages=%s, %d keys. Moonraker "
                "sends changed fields only, so a field that never moves is "
                "never delivered -- activate() seeds with a one-shot query.",
                step, bool(sa.get("guide_pages")), len(sa))
            return False
        pages = sa.get("guide_pages")
        if isinstance(pages, list) and pages:
            self._n_steps = len(pages)
            self._ensure_pages(self._n_steps)
        if self._n_steps <= 0:
            return False
        idx = min(self._n_steps - 1, step - 1)
        if idx != self._step:
            self._step = idx
            self._show_step()
        return False

    def _show_step(self):
        self._page_stack.set_visible_child_name("step%d" % self._step)
        self._update_nav()
        self._populate_step(self._step, self._last_sa)

    # Step content

    def _populate_step(self, idx, sa):
        """Render one page of guide_pages; the content is decided by the printer."""
        pages = sa.get("guide_pages") or self._last_sa.get("guide_pages") or []
        if idx >= len(pages) or idx >= len(self._step_boxes):
            return
        page = pages[idx]
        box  = self._step_boxes[idx]
        for child in box.get_children():
            box.remove(child)

        box.pack_start(self._section("%d — %s" % (page.get("n", idx + 1),
                                                  page.get("title", ""))),
                       False, False, 0)

        if page.get("status"):
            tone = {"ok": _GREEN, "warn": _AMBER}.get(page.get("tone"), _GREY)
            box.pack_start(self._status(page["status"], tone), False, False, 0)

        if page.get("hint"):
            box.pack_start(self._hint(page["hint"]), False, False, 0)

        buttons = page.get("buttons") or []
        if buttons:
            row = Gtk.Grid(column_spacing=8)
            row.set_column_homogeneous(True)
            for i, b in enumerate(buttons):
                btn = self._action_btn(b.get("label", "").upper(),
                                       b.get("gcode", ""))
                row.attach(btn, i, 0, 1, 1)
            box.pack_start(row, False, False, 0)

        # A per-path step arrives with one ready-addressed button per path.
        grid = page.get("grid")
        if grid:
            g = Gtk.Grid(column_spacing=6, row_spacing=6)
            g.set_column_homogeneous(True)
            for cell in grid:
                t  = int(cell.get("tool", 0))
                fg = _GREEN if cell.get("done") else _GREY
                lbl = Gtk.Label(halign=Gtk.Align.CENTER)
                lbl.set_markup(
                    '<span foreground="%s" font_size="small">T%d\n%s</span>'
                    % (fg, t, cell.get("value") or "\u2715"))
                lbl.set_size_request(-1, int(self._gtk.font_size * 1.9))
                g.attach(lbl, t % 3, t // 3 * 2, 1, 1)
                btn = self._action_btn("T%d" % t, cell.get("gcode", ""))
                g.attach(btn, t % 3, t // 3 * 2 + 1, 1, 1)
            box.pack_start(g, False, False, 0)

        if page.get("expect"):
            box.pack_start(
                self._expect("\n".join("\u2022 " + x for x in page["expect"])),
                False, False, 0)
        if page.get("warn"):
            box.pack_start(
                self._warn("\n".join("\u2022 " + x for x in page["warn"])),
                False, False, 0)

        box.show_all()

    # Helpers

    def _section(self, title):
        lbl = Gtk.Label(halign=Gtk.Align.START)
        lbl.set_markup('<b><span font_size="large">%s</span></b>' % title)
        return lbl

    def _hint(self, text):
        lbl = Gtk.Label(label=text, halign=Gtk.Align.START, xalign=0.0, wrap=True)
        lbl.get_style_context().add_class("color4")
        return lbl

    def _expect(self, text):
        """Green "Expected" block."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hdr = Gtk.Label(halign=Gtk.Align.START)
        hdr.set_markup('<b><span foreground="%s">\u2713 Expected</span></b>' % _GREEN)
        lbl = Gtk.Label(label=text, halign=Gtk.Align.START, xalign=0.0, wrap=True)
        lbl.set_markup('<span foreground="%s">%s</span>' % (_GREEN, text))
        box.pack_start(hdr, False, False, 0)
        box.pack_start(lbl, False, False, 0)
        return box

    def _warn(self, text):
        """Amber "If wrong" block."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hdr = Gtk.Label(halign=Gtk.Align.START)
        hdr.set_markup('<b><span foreground="%s">\u26a0 If wrong</span></b>' % _AMBER)
        lbl = Gtk.Label(halign=Gtk.Align.START, xalign=0.0, wrap=True)
        lbl.set_markup('<span foreground="%s">%s</span>' % (_AMBER, text))
        box.pack_start(hdr, False, False, 0)
        box.pack_start(lbl, False, False, 0)
        return box

    def _status(self, text, fg=_GREY):
        lbl = Gtk.Label(halign=Gtk.Align.START)
        lbl.set_markup('<span foreground="%s">%s</span>' % (fg, text))
        return lbl

    # A press shows before anything moves. The pressed button reads
    # STARTING... in the accent style and the page's other actions go
    # inactive, until the printer answers the command: Moonraker replies once
    # it returns, which for a calibration is once its first phase has run and
    # its dialog is up. _PENDING_MAX bounds a reply that never comes.
    _PENDING_MAX   = 20      # seconds
    _PENDING_DELAY = 250     # ms between drawing the press and sending it

    def _action_btn(self, label, gcode):
        """A page action, drawn pressed while its command is pending."""
        if self._pending is not None and gcode == self._pending:
            btn = _sbs.make("STARTING…", "sa-btn-nav")
        else:
            btn = _sbs.make(label, "sa-btn")
            btn.set_sensitive(self._pending is None)
        btn.connect("clicked", self._send, gcode)
        return btn

    def _send(self, widget, gcode):
        # One at a time: a second press while the first is pending would
        # queue a second command behind it.
        if not gcode or self._pending is not None:
            return
        self._pending = gcode
        self._refresh_current_step()
        self._pending_timer = GLib.timeout_add_seconds(
            self._PENDING_MAX, self._pending_expired, gcode)
        GLib.timeout_add(self._PENDING_DELAY, self._fire, gcode)

    def _fire(self, gcode):
        try:
            sent = _sasub.klippy_api(self._screen).gcode_script(
                gcode, self._answered, gcode)
        except Exception:
            logger.exception("guide: could not send %s", gcode)
            sent = False
        if sent is False:
            self._end_pending(gcode)
        return False

    def _pending_expired(self, gcode):
        # This source is ending by returning False; do not remove it again.
        self._pending_timer = None
        return self._end_pending(gcode)

    def _answered(self, response, method, params, gcode):
        self._end_pending(gcode)
        return False

    def _end_pending(self, gcode):
        if self._pending != gcode:
            return False
        self._pending = None
        if self._pending_timer is not None:
            try:
                GLib.source_remove(self._pending_timer)
            except Exception:
                pass
            self._pending_timer = None
        self._refresh_current_step()
        return False

    def _gcode(self, gcode):
        """Send a command outside a signal handler.

        _send takes the widget first; calling it with only a command sends
        nothing.
        """
        _sasub.klippy_api(self._screen).gcode_script(gcode)

    # Lifecycle

    def activate(self):
        self._active = True
        sa = dict(self._printer.data.get("autoloader", {}))

        # Seed with a one-shot query: Moonraker delivers CHANGED fields only,
        # so a field that has not moved since KlipperScreen subscribed (often
        # guide_step) has never been sent.
        _sasub.query_objects(self._screen, {"autoloader": None},
                             lambda status: self._seeded(sa, status))

    def _seeded(self, sa, status):
        # Without apiclient the answer arrives later. If the panel was left
        # meanwhile, deactivate() has closed the guide; announcing it now
        # would reopen it.
        if not getattr(self, "_active", False):
            return
        sa.update(status.get("autoloader", {}) or {})
        self._last_sa   = dict(sa)
        self._num_paths = sa.get("num_paths", 6)
        self._stack.set_visible_child_name("pages")
        self._sync_from_printer(sa)
        self._show_step()
        # Render again once realized: attach_panel calls activate() before
        # show_all(), so a page populated in the first pass of a new panel
        # can stay built but not shown.
        GLib.idle_add(self._show_step)
        # Announce it, so opening the guide here opens it in Mainsail too.
        self._gcode("SA_GUIDE OPEN=1")

    def deactivate(self):
        self._active = False
        # Leaving closes the guide everywhere; one left open on an unwatched
        # screen would keep reopening on the other.
        self._gcode("SA_GUIDE OPEN=0")

    def process_update(self, action, data):
        if action != "notify_status_update":
            return
        sa = data.get("autoloader")
        if sa is not None:
            self._last_sa.update(sa)
            n = sa.get("num_paths")
            if n is not None:
                self._num_paths = n
            GLib.idle_add(self._sync_from_printer, dict(self._last_sa))
            GLib.idle_add(self._refresh_current_step)

    def _refresh_current_step(self):
        if self._stack.get_visible_child_name() == "pages":
            self._populate_step(self._step, self._last_sa)
        return False
