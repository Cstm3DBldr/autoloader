#!/usr/bin/env python3
# Tests for an unload of a path that is already parked, run without a printer
#
# A parked tip sits about 15mm past the drive gear, so a retract takes it off
# the gear and nothing can feed it back. An unload of a parked path once
# pulled it 30mm, called it unloaded, and the load after it found no grip.
#
#     python3 tests/test_unload_parked.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import sa_sequences  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


class Ran(Exception):
    """The full unload started: homing is the first thing it does."""


def unload(state, park_ok=True, extruder=False, toolhead=False):
    """(what ran, dialog titles) for an unload of path 1 from *state*."""
    seq = object.__new__(sa_sequences.SASequences)
    ran, dialogs = [], []
    seq.owner = types.SimpleNamespace(
        path_states=["partial", state], motion=None,
        _entry_sensor_active=lambda p: True,
        _extruder_sensor_active=lambda p: extruder,
        _toolhead_sensor_active=lambda p: toolhead,
        show_dialog=lambda title, *a, **kw: dialogs.append(title))
    seq._worklight = lambda p: None
    seq._unseen_sensors = lambda g, p, ex, th: (ex, th)

    def park(gcmd, path):
        ran.append("park")
        return park_ok
    seq._park_filament_inner = park

    def homed():
        raise Ran
    seq._is_homed = homed
    gcmd = types.SimpleNamespace(respond_info=lambda msg: None)
    try:
        seq._do_unload_inner(gcmd, 1)
    except Ran:
        ran.append("unload")
    return ran, dialogs


check("parked: parks, pulls nothing", unload("partial"),
      (["park"], ["T1 is already unloaded"]))
check("parked, tip off the gear", unload("partial", park_ok=False),
      (["park"], ["T1: filament not gripped"]))
check("unknown still unloads", unload("unknown")[0], ["unload"])
check("loaded still unloads",
      unload("loaded", extruder=True, toolhead=True)[0], ["unload"])
# The sensors outrank the stored state: filament past the gate is not parked.
check("parked but at the extruder", unload("partial", extruder=True)[0],
      ["unload"])
check("parked but in the toolhead", unload("partial", toolhead=True)[0],
      ["unload"])

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("unload of a parked path: all passed")
