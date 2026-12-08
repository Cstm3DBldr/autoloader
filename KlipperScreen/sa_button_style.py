# Shared button CSS for the Autoloader KlipperScreen panels
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sa_ui_prefs as _prefs

# Selection and armed accent: one constant, because they are the same signal.
SELECT_COLOR = '#8BC34A'

_provider = None
# Last min-height applied, so reapply() for an accent change keeps the floor.
_last_min_h = None


# Every sa-* style rides on one of KlipperScreen's own button classes and
# inherits that theme's surface, radius, padding and pressed state; themes
# differ too much (z-bolt sets only a border color, colorized also changes the
# background and radius) for a hand-rolled surface to fit them all. Only the
# bottom border color is overridden, for the accent picker.
_KS_BASE = {
    'sa-btn':      'color1',
    'sa-btn-alt':  'color3',
    'sa-btn-warn': 'color2',
    'sa-btn-nav':  'color4',
}


def _build_css(accent, hover, active, min_h=62):
    """Accent color and touch height only; the theme supplies the rest.

    Selectors are `button.sa-btn.color1` so they outrank the theme's
    element+class `button.color1` rule.
    """
    return ("""
button.sa-btn.color1      {{ border-bottom-color: {accent}; }}
button.sa-btn-warn.color2 {{ border-bottom-color: #E8A33D; }}

.sa-btn, .sa-btn-alt, .sa-btn-warn {{ min-height: {min_h}px; }}
.sa-btn-nav {{ min-height: {nav_h}px; }}

/* Selection. `button.path-selected` rather than a bare `.path-selected`:
   the theme's own `button.colorN` is element+class, and a class-only
   selector loses to it. 4px so it reads at arm's length on a small panel. */
button.path-selected {{ border: 4px solid {sel}; }}

/* A disabled action has to LOOK disabled whatever the theme does with
   backgrounds and borders. Opacity is the one property no theme argues
   over, so it is the only one used here. Without it, a button turned off
   with set_sensitive(False) can still look live. */
button.sa-btn:disabled, button.sa-btn-alt:disabled,
button.sa-btn-warn:disabled, button.sa-btn-nav:disabled {{ opacity: 0.32; }}

/* The ARMED action -- whichever of LOAD / UNLOAD this path can actually do
   right now. Paired with the rule above it reads as one toggle rather than
   two buttons that happen to be adjacent. */
button.sa-btn-armed {{
    border-bottom-width: 6px;
    border-bottom-color: {sel};
}}
""".format(accent=accent, sel=SELECT_COLOR,
            min_h=int(min_h), nav_h=int(min_h * 0.68))).encode()


def apply(min_height=None):
    """Install the shared button CSS.

    `min_height` (px) is a hard floor set_size_request cannot go under, so it
    bounds the height of every page built from these buttons. Derive it from
    the font size (the panels use `max(40, _gtk.font_size * 2.4)`).
    """
    global _provider, _last_min_h
    if min_height is None:
        min_height = _last_min_h if _last_min_h is not None else 62
    _last_min_h = min_height
    p = _prefs.load()
    css = Gtk.CssProvider()
    css.load_from_data(_build_css(
        p.get("accent_color",  "#1565C0"),
        p.get("hover_color",   "#1976D2"),
        p.get("active_color",  "#0D47A1"),
        min_h=min_height,
    ))
    screen = Gdk.Screen.get_default()
    if _provider is not None:
        Gtk.StyleContext.remove_provider_for_screen(screen, _provider)
    Gtk.StyleContext.add_provider_for_screen(
        screen, css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
    _provider = css


def reapply(accent, hover=None, active=None):
    """Change accent color, derive hover/active if not given, persist and reapply."""
    if hover is None:
        hover = _lighten(accent, 0.1)
    if active is None:
        active = _darken(accent, 0.15)
    _prefs.save({
        "accent_color": accent,
        "hover_color":  hover,
        "active_color": active,
    })
    apply()


def make(label, style="sa-btn"):
    """A KlipperScreen-themed button; our class adds only the accent underline."""
    btn = Gtk.Button(label=label)
    ctx = btn.get_style_context()
    base = _KS_BASE.get(style)
    if base:
        ctx.add_class(base)
    ctx.add_class(style)
    return btn


def restyle(btn, style):
    """Change the style of a button make() built, swapping both of its classes.

    Swapping only the `sa-*` class changes nothing visible and leaves the old
    KlipperScreen base behind, so classes accumulate and rule order wins.
    """
    ctx = btn.get_style_context()
    for cls in list(_KS_BASE) + list(set(_KS_BASE.values())):
        ctx.remove_class(cls)
    base = _KS_BASE.get(style)
    if base:
        ctx.add_class(base)
    ctx.add_class(style)


def _lighten(hex_c, amt):
    r, g, b = _parse(hex_c)
    r = min(255, int(r + 255 * amt))
    g = min(255, int(g + 255 * amt))
    b = min(255, int(b + 255 * amt))
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


def _darken(hex_c, amt):
    r, g, b = _parse(hex_c)
    r = max(0, int(r - 255 * amt))
    g = max(0, int(g - 255 * amt))
    b = max(0, int(b - 255 * amt))
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


def _parse(hex_c):
    h = hex_c.lstrip('#')
    if len(h) == 3:
        h = ''.join(c*2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


# Progress dots for multi-step pages: done green, current blue (bold),
# upcoming gray.

_DONE   = "#388E3C"
_NOW    = "#1565C0"
_UPCOME = "#424242"
_LINE   = "#424242"


def progress_dots(step_idx, total, name=None):
    """Pango markup for a dot strip; step_idx is 0-based and name is unused."""
    # Medium dots and no step name: anything wider pushes the nav bar's
    # natural width past the content area on an 800x480 screen and clips
    # its neighbors.
    parts = []
    for i in range(total):
        if i < step_idx:
            parts.append(
                '<span foreground="%s" font_size="medium">●</span>' % _DONE)
        elif i == step_idx:
            parts.append(
                '<span foreground="%s" font_size="medium" weight="bold">●</span>'
                % _NOW)
        else:
            parts.append(
                '<span foreground="%s" font_size="medium">○</span>' % _UPCOME)
    sep = '<span foreground="%s">━</span>' % _LINE
    dots = sep.join(parts)
    suffix = "Step %d of %d" % (step_idx + 1, total)
    return '%s   <span font_size="small">%s</span>' % (dots, suffix)

