#!/usr/bin/env python3
# Tests for how much a load purges, run without a printer
#
# A color change was judged against the stashed profile, which moves only when
# a profile is wiped. So after one real change every reload of the same roll
# purged the whole column again: three loads in a row on the Voron.
#
#     python3 tests/test_color_change_purge.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import autoloader  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


def machine(now, **saved):
    a = object.__new__(autoloader.Autoloader)
    a.path_color_hexes = ["", now]
    a.path_purge_lengths = [30., 30.]
    a.th_gear_to_nozzle = lambda path: 75.
    a.printer = types.SimpleNamespace(
        lookup_object=lambda name: types.SimpleNamespace(allVariables=saved))
    a._persist_variables = saved.update
    return a


PEANUT = {"color_hex": "#C29572"}

m = machine("#AD7441", sa_lastprofile_1=PEANUT)
check("new color after a wipe", m.purge_for_load(1)[0], 75.)
m.note_nozzle_color(1)
check("the same roll again", m.purge_for_load(1)[0], 30.)
check("and again", m.purge_for_load(1)[0], 30.)
m.path_color_hexes[1] = "#C29572"
check("back to the old color", m.purge_for_load(1)[0], 75.)

# Changed by the LOAD panel, with nothing wiped: no stash to compare with.
m = machine("#AD7441")
check("first load on a new machine", m.purge_for_load(1)[0], 30.)
m.note_nozzle_color(1)
m.path_color_hexes[1] = "#FFFFFF"
check("new color, nothing wiped", m.purge_for_load(1)[0], 75.)

m = machine("#ad7441", sa_nozzle_color_1="#ad7441", sa_lastprofile_1=PEANUT)
check("case does not matter", m.purge_for_load(1)[0], 30.)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("color-change purge: all passed")
