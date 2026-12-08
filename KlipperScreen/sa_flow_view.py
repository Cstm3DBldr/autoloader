# Flow watch readings formatted for the KlipperScreen panels
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Settings -> Flow watch and the status page's FLOW tab both format through
# here so they agree on colors. Every number comes from the printer's status
# object; nothing here computes a limit.

GREY = "#9E9E9E"
LEVEL_FG = {"high": "#90CAF9", "normal": "#81C784",
            "low": "#FFB74D", "off": "#E57373"}
_OK, _WARN, _BAD, _PLAIN = "#81C784", "#FFB74D", "#E57373", "#E0E0E0"
DASH = "—"


def at(seq, i):
    return seq[i] if isinstance(seq, (list, tuple)) and i < len(seq) else None


def readings(sa, i):
    """(level, limits, ratio, gap, worst) for path *i* from the status."""
    lims = sa.get("flow_limits")
    # None in the list means Off; no entry at all means not known yet, which
    # must not read as OFF.
    known = isinstance(lims, (list, tuple)) and i < len(lims)
    return ((at(sa.get("flow_sensitivity"), i) or "normal"),
            lims[i] if known else (0., 0., 0.),
            at(sa.get("flow_ratio"), i),
            at(sa.get("flow_gap"), i),
            at(sa.get("flow_gap_worst"), i))


def level(lv):
    """(text, color) for a level."""
    return (lv or "normal").upper(), LEVEL_FG.get(lv, "#FFFFFF")


def stall(lim):
    """(text, color): the distance the encoder may sit still."""
    if not lim:
        return "OFF", LEVEL_FG["off"]
    return ("%.0fmm" % lim[0], _PLAIN) if lim[0] else (DASH, GREY)


def ratio(r, lim):
    """(text, color): green, amber under the warn line, red under pause."""
    if r is None:
        return DASH, GREY
    fg = _OK
    if lim and lim[1] and r < lim[1]:
        fg = _WARN
    if lim and lim[2] and r < lim[2]:
        fg = _BAD
    return "%.0f%%" % (r * 100), fg


def gap(v, lim):
    """(text, color): amber once a gap passes half the stall distance."""
    if v is None:
        return DASH, GREY
    st = lim[0] if lim else 0
    return "%.1fmm" % v, (_WARN if st and v > st / 2. else _PLAIN)
