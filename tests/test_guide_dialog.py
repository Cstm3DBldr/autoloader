#!/usr/bin/env python3
# Tests for the order of a guide page shown as a dialog, run without a printer
#
# Mainsail reads a dialog top to bottom, one paragraph per line: the step,
# what it does, what to expect, what to watch for, then where it stands just
# above its buttons. KlipperScreen keeps only the last line, so that line has
# to stand on its own.
#
#     python3 tests/test_guide_dialog.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import sa_calibration  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


def texts(page, total=13):
    """The prompt_text lines a dialog sends, in order."""
    sent = []
    gcmd = types.SimpleNamespace(respond_raw=sent.append)
    cal = object.__new__(sa_calibration.SACalibration)
    cal.show_guide_dialog(gcmd, page, total)
    return [line[len("// action:prompt_text "):] for line in sent
            if line.startswith("// action:prompt_text ")]


def page(status="Homed at 0.0", grid=None):
    return {'n': 4, 'title': "Home the selector", 'status': status,
            'hint': "Moves the selector to the endstop and zeros it.",
            'buttons': [{'label': "HOME", 'gcode': "SA_HOME"}], 'grid': grid,
            'expect': ["Touches twice."], 'warn': ["Never triggers: check the wiring."]}


t = texts(page())
check("the step first", t[0], "Home the selector")
check("what it does second", t[1], "Moves the selector to the endstop and zeros it.")
check("the explanation once", t.count("Moves the selector to the endstop and zeros it."), 1)
check("the status last, for the touchscreen", t[-1], "Homed at 0.0")
check("the boxes between", any("Touches twice." in x for x in t[2:-1]), True)

grid = [{'tool': 0, 'value': "", 'gcode': "SA_X T=0"}]
check("a per-tool page ends with the instruction", texts(page(status="", grid=grid))[-1],
      "Pick a tool below to run this step on it.")

# Every real page ends on a line that stands alone: a status or a tool grid.
for i, g in enumerate(sa_calibration.SACalibration._GUIDE):
    check("step %d has a status or a grid" % (i + 1),
          g['status'] is not None or g['grid'] is not None, True)

if failures:
    print("FAIL")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("ok  guide dialog order")
