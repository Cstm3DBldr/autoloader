# Autoloader macros panel for KlipperScreen
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk
import logging
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sa_button_style as _sbs
import sa_subscription as _sasub
from ks_includes.screen_panel import ScreenPanel


# Install the CSS provider once per session; adding it again stacks rules.
_action_bar_css_installed = False


def _install_action_bar_css():
    """Pin the action bar buttons' padding and margin to fixed pixels.

    The theme's em-based padding measures ~4 px taller on the first realize
    pass than on later ones, which overflows a 480 px screen and clips the
    power icon. Fixed pixel values measure the same on every pass.
    """
    global _action_bar_css_installed
    if _action_bar_css_installed:
        return
    try:
        css = Gtk.CssProvider()
        # Several selectors so at least one matches the action bar buttons.
        css.load_from_data(
            b".action_bar button,"
            b" .action_bar > button,"
            b" box.action_bar button {"
            b"  margin: 0;"
            b"  padding: 2px;"
            b"  min-height: 0;"
            b"  min-width: 0;"
            b"}"
            # Section headers have the same em-based first-pass inflation,
            # about 4 px each, so pin them too.
            b".sa-section-header {"
            b"  margin: 0;"
            b"  padding: 0;"
            b"  min-height: 0;"
            b"}"
        )
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_USER + 100)
        _action_bar_css_installed = True
        logging.info("sa_macros: action_bar CSS provider installed")
    except Exception:
        logging.exception("sa_macros: failed to install action_bar CSS")

logger = logging.getLogger('klipperscreen.sa_macros')


# Sections, by frequency of use:
#   DAILY        -- normal operation
#   DIAGNOSTICS  -- check motors and wiring without starting a calibration
#   CALIBRATION  -- one-time setup
#
# Entries are (label, gcode_template, needs_tool); {t} is replaced by the
# chosen tool index when needs_tool is True.

_DAILY = [
    ("HOME SELECTOR",   "SA_HOME",                          False),
    ("SELECT PATH",     "SA_SELECT TOOL={t}",               True),
    ("ENGAGE",          "SA_ENGAGE",                        False),
    ("DISENGAGE",       "SA_DISENGAGE",                     False),
]

_DIAG = [
    ("STATUS REPORT",   "SA_STATUS",                        False),
    # BUZZ_CHECK asks which way the motor went and flips it in software on a
    # wrong answer, then buzzes again to check the fix. The bare SA_BUZZ_*
    # commands remain for the console.
    ("BUZZ DRIVE",      "SA_BUZZ_CHECK MOTOR=drive",        False),
    ("BUZZ SELECTOR",   "SA_BUZZ_CHECK MOTOR=selector",     False),
]

# CALIBRATION is a single button that opens the guide, which holds every
# step in order with its live value. Do not list steps here: a subset looks
# complete and goes stale when the guide changes.
_CAL_PANEL = ("sa_calibration_guide", "Autoloader Calibration")


class Panel(ScreenPanel):
    """Autoloader macros, grouped by frequency of use."""

    def __init__(self, screen, title):
        super().__init__(screen, title or "Autoloader Macros")
        # A CSS min-height cannot be undercut by set_size_request, so pass a
        # floor derived from the font rather than the module default.
        _sbs.apply(min_height=self._touch())
        _install_action_bar_css()

        self._num_paths   = 6
        self._pending_cmd = None   # gcode template waiting for tool selection

        # Gtk.Notebook with hidden tabs, not Gtk.Stack: Stack's
        # vhomogeneous=False does not reliably take effect on the first
        # allocation after a KlipperScreen restart, which stretches the action
        # bar and clips the power icon. Notebook sizes each page on its own.
        self._stack       = Gtk.Notebook()
        self._stack.set_show_tabs(False)
        self._stack.set_show_border(False)
        self._page_index  = {}
        self._page_index["main"] = self._stack.append_page(
            self._build_main_page(), None)
        self._page_index["tool"] = self._stack.append_page(
            self._build_tool_page(), None)
        self._stack.set_current_page(self._page_index["main"])

        self.content.pack_start(self._stack, True, True, 0)

        # Leave self.content as screen_panel.py made it, with no size
        # request. _gtk.content_height is only an estimate (font_size * 2 for
        # the titlebar); requesting it can make the grid taller than the
        # screen, and the action bar, which spans both grid rows, stretches
        # to match and pushes the power button off the bottom.


    # -- Sizing derived from the framework, never hard-coded ------------------

    def _touch(self):
        """Minimum finger target in px, scaled with the framework font.

        The 40 px floor is under the usual 44 because four button rows and
        three headers do not fit a 480x320 screen at 44.
        """
        return int(max(40.0, self._gtk.font_size * 2.4))

    def _pt(self, mult):
        """Pango point size as a multiple of the framework font size."""
        return max(7, int(round(self._gtk.font_size * mult)))

    def _gap(self):
        """Spacing between rows, proportional to the font."""
        return int(max(4.0, self._gtk.font_size * 0.34))

    def _pad_bottom(self):
        """Space under the last row, proportional so small screens keep slack.

        It adds to the page's minimum height, so recheck the minimum against
        the content height if rows are added.
        """
        return int(self._gap() * 2.5)

    def _set_page(self, name):
        """Notebook equivalent of Stack.set_visible_child_name."""
        idx = self._page_index.get(name)
        if idx is not None:
            self._stack.set_current_page(idx)

    # Section header

    def _section_header(self, title):
        """Dimmed section divider label.

        Use a fixed pt size and no letter_spacing: font-metric markup such as
        font_size="x-small" measures differently on the first realize pass.
        """
        lbl = Gtk.Label(halign=Gtk.Align.START, xalign=0.0)
        lbl.set_markup(
            '<span font="%d" foreground="#9E9E9E">── %s ──</span>'
            % (self._pt(0.62), title))
        lbl.get_style_context().add_class("sa-section-header")
        return lbl

    def _section_row(self, items, btn_h):
        """One row of equal-width buttons.

        Labels wrap to at most two lines ("HOME SELECTOR" stacks rather than
        ellipsizing) and ellipsize only if still too wide.
        """
        from gi.repository import Pango
        row = Gtk.Box(spacing=6)
        row.set_hexpand(True)
        row.set_homogeneous(True)
        for label, gcode, needs_tool in items:
            btn = _sbs.make(label)
            # A floor, not a fixed height: the row expands into spare space
            # and shrinks to this on a small screen instead of overflowing.
            btn.set_size_request(-1, btn_h)
            btn.set_vexpand(True)
            child = btn.get_child()
            if isinstance(child, Gtk.Label):
                child.set_line_wrap(True)
                child.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                child.set_lines(2)
                child.set_justify(Gtk.Justification.CENTER)
                child.set_ellipsize(Pango.EllipsizeMode.END)
                child.set_max_width_chars(12)
            if needs_tool:
                btn.connect("clicked", self._pick_tool, gcode)
            else:
                btn.connect("clicked", self._send, gcode)
            row.pack_start(btn, True, True, 0)
        return row

    # Main page

    def _build_main_page(self):
        gap = self._gap()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap)
        outer.set_margin_top(gap)
        outer.set_margin_start(gap)
        outer.set_margin_end(gap)
        outer.set_margin_bottom(self._pad_bottom())

        # Headers take their natural height; the button rows expand and share
        # the rest. DAILY gets a larger floor so it stays the dominant section
        # at every resolution.
        touch = self._touch()

        outer.pack_start(self._section_header("DAILY"), False, False, 0)
        outer.pack_start(self._section_row(_DAILY, btn_h=int(touch * 1.25)),
                         True, True, 0)

        outer.pack_start(self._section_header("DIAGNOSTICS"), False, False, 0)
        outer.pack_start(self._section_row(_DIAG, btn_h=touch), True, True, 0)

        outer.pack_start(self._section_header("CALIBRATION"), False, False, 0)
        # Packed with fill=False so a lone button cannot balloon to swallow
        # the space the rows above did not use.
        cal_btn = _sbs.make("OPEN CALIBRATION GUIDE", "sa-btn")
        cal_btn.set_size_request(-1, touch)
        cal_btn.set_vexpand(False)
        cal_btn.connect("clicked", self._open_cal_guide)
        cal_row = Gtk.Box(spacing=self._gap())
        cal_row.set_homogeneous(True)
        cal_row.pack_start(cal_btn, True, False, 0)
        outer.pack_start(cal_row, False, False, 0)

        # The page needs at least one expanding child, or its natural height
        # is the sum of fixed children and the action bar wins the first
        # allocation pass. The expanding button rows serve, so no spacer.
        return outer

    # Tool picker page

    def _build_tool_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        lbl = Gtk.Label()
        lbl.set_markup('<b><span font_size="large">Select Path</span></b>')
        lbl.set_margin_top(10)
        lbl.set_margin_bottom(6)
        outer.pack_start(lbl, False, False, 0)

        self._tool_grid = Gtk.Grid(row_homogeneous=True, column_homogeneous=True,
                                   row_spacing=6, column_spacing=6,
                                   margin_start=8, margin_end=8)
        outer.pack_start(self._tool_grid, True, True, 0)

        back_btn = _sbs.make("←  Cancel", "sa-btn-alt")
        back_btn.set_margin_start(8)
        back_btn.set_margin_end(8)
        back_btn.set_margin_top(6)
        back_btn.set_margin_bottom(8)
        back_btn.connect("clicked",
                         lambda w: self._set_page("main"))
        outer.pack_start(back_btn, False, False, 0)

        # _tool_grid expands, so this page needs no spacer either.
        return outer

    def _rebuild_tool_buttons(self, num_paths):
        for child in self._tool_grid.get_children():
            self._tool_grid.remove(child)
        for i in range(num_paths):
            btn = _sbs.make("T%d" % i)
            btn.connect("clicked", self._tool_selected, i)
            self._tool_grid.attach(btn, i % 3, i // 3, 1, 1)
        self._tool_grid.show_all()

    # Handlers

    def _open_cal_guide(self, widget):
        self._screen.show_panel(_CAL_PANEL[0], _CAL_PANEL[1])

    def _send(self, widget, gcode):
        _sasub.klippy_api(self._screen).gcode_script(gcode)

    def _pick_tool(self, widget, gcode_template):
        self._pending_cmd = gcode_template
        self._rebuild_tool_buttons(self._num_paths)
        self._set_page("tool")

    def _tool_selected(self, widget, tool_idx):
        if self._pending_cmd:
            cmd = self._pending_cmd.replace("{t}", str(tool_idx))
            _sasub.klippy_api(self._screen).gcode_script(cmd)
            self._pending_cmd = None
        self._set_page("main")

    # Lifecycle

    def activate(self):
        # Combined subscription keeps the titlebar temperatures updating; the
        # global watcher lets autoloader prompts appear on any panel.
        _sasub.klippy_api(self._screen).object_subscription(
            {"objects": _sasub.build_subscription(self._screen)})
        _sasub.install_global_popup_watcher(self._screen)

        sa = self._printer.data.get("autoloader", {})
        self._num_paths = sa.get("num_paths", 6)
        self._set_page("main")


    def process_update(self, action, data):
        if action != "notify_status_update":
            return
        sa = data.get("autoloader")
        if sa is not None:
            n = sa.get("num_paths")
            if n is not None:
                self._num_paths = n
        return False
