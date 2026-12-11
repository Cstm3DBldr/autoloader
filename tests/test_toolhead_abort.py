#!/usr/bin/env python3
# Tests for a toolhead measurement that stops part way, run without a printer
#
# It said so in the console only, so on the touchscreen a run that stopped
# looked like one that had not started, with the filament left in the extruder.
#
#     python3 tests/test_toolhead_abort.py
import os
import re
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import sa_calibration  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


def run(steps, extruder_at=2, toolhead_at=None):
    """Run the cold half on T0. *steps* is how many 2mm feeds move before the
    filament jams. Returns (state, calls, dialog)."""
    st = types.SimpleNamespace(feeds=0, enc=0.0, calls=[], dialog=None,
                               gcode=[])
    owner = types.SimpleNamespace(
        _cal_state=None, _cal_data={}, STATE_UNKNOWN="unknown",
        num_paths=1, path_states=["partial"], feed_speed=50., sensor_delay=0,
        _extruder_sensor_names=["e"], _toolhead_sensor_names=["t"],
        _bowden_lengths=[1500.], _suppress_unload_prompt=False,
        _entry_sensor_active=lambda p: True,
        _toolhead_sensor_active=lambda p: False,
        reactor=types.SimpleNamespace(monotonic=lambda: 0.,
                                      pause=lambda t: None),
        _drv_name=lambda: "drv",
        gcode=types.SimpleNamespace(run_script_from_command=lambda g: gcode(g)))
    # At the extruder once fed there, and off it while backing to its edge.
    owner._extruder_sensor_active = lambda p: st.enc > 0

    def gcode(g):
        st.gcode.append(g)
        m = re.search(r"STEPPER=drv .*MOVE=([-\d.]+)", g)
        if m:
            drive(float(m.group(1)))

    def drive(mm, speed=None):
        if mm < 0:
            st.enc = 0.0
        elif st.feeds < steps:
            st.feeds += 1
            st.enc += mm
    owner.motion = types.SimpleNamespace(
        drive_move=drive, servo_engage=lambda: None,
        _cancel_timeout=lambda n: None, _arm_timeout=lambda n: None,
        note_drive_speed=lambda *a: None, _drv_sign=lambda: 1.,
        servo_disengage=lambda: st.calls.append("release"))
    owner._encoder = lambda p: types.SimpleNamespace(
        get_distance=lambda: st.enc, set_direction=lambda forward: None,
        reset_distance=lambda: None)

    def unload(gcmd, path):
        st.calls.append("unload quietly" if owner._suppress_unload_prompt
                        else "unload")

    def blast(gcmd, path):
        st.enc = 1.0
        return True
    owner.sequences = types.SimpleNamespace(
        _is_homed=lambda: True, _switch_tool=lambda g, p: None,
        _allow_cold_extrude=lambda p: None,
        _restore_extrude_floor=lambda c: st.calls.append("floor"),
        _engage_check=lambda g, p: steps >= 0,
        _blast_and_approach=blast, do_unload=unload)

    def dialog(title, lines, ks_line, buttons=()):
        st.dialog = ks_line
    owner.show_dialog = dialog

    def clear():
        owner._cal_state, owner._cal_data = None, {}
    owner.clear_cal_state = clear
    cal = object.__new__(sa_calibration.SACalibration)
    cal.owner = owner
    cal._select_path = lambda g, p: None
    cal._assert_on_path = lambda g, p: None
    gcmd = types.SimpleNamespace(
        get_int=lambda *a, **k: 0, respond_info=lambda m: None,
        error=RuntimeError)
    cal.calibrate_toolhead(gcmd)
    run.gcode = st.gcode
    return owner._cal_state, st.calls, st.dialog


state, calls, dialog = run(steps=10)
check("jam: state cleared", state, None)
# The floor goes back before the unload, which sets its own.
check("jam: unloaded to the gate", calls, ["floor", "unload quietly"])
check("jam: says what to do", dialog.startswith("T0's filament stopped in "
                                                "the toolhead."), True)
# The gears take a tip pushed while they turn, so nothing may wait between the
# drive's move and the extruder's.
feeds = [i for i, g in enumerate(run.gcode) if "MOVE=" in g]
check("it fed", len(feeds) >= 10, True)
check("drive and extruder start together",
      [i for i in feeds if "SYNC=0" not in run.gcode[i]
       or not run.gcode[i + 1].startswith("G1 E2.000")], [])

state, calls, dialog = run(steps=-1)
check("no grip: state cleared", state, None)
check("no grip: not unloaded", calls, ["floor", "release"])
check("no grip: says what to do", dialog.startswith("The drive gear did not "
                                                    "grip T0"), True)

for name in ("GRIP", "SHORT", "STUCK", "EXT", "TH", "NIP"):
    text = getattr(sa_calibration.SACalibration, "_THG_" + name) % {"t": 0}
    check("%s fits the touchscreen" % name, len(text) <= 150, True)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("toolhead measurement that stops: all passed")
