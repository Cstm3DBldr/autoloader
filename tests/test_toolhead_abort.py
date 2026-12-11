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


def run(fed, grip=True):
    """Run the cold half on T0, with the load's feed jamming after *fed* mm.
    Returns (state, calls, dialog)."""
    st = types.SimpleNamespace(enc=0.0, calls=[], dialog=None)
    owner = types.SimpleNamespace(
        _cal_state=None, _cal_data={}, STATE_UNKNOWN="unknown",
        num_paths=1, path_states=["partial"], feed_speed=50., sensor_delay=0,
        _extruder_sensor_names=["e"], _toolhead_sensor_names=["t"],
        _bowden_lengths=[1500.], _suppress_unload_prompt=False,
        _entry_sensor_active=lambda p: True,
        _toolhead_sensor_active=lambda p: False,
        reactor=types.SimpleNamespace(monotonic=lambda: 0.,
                                      pause=lambda t: None),
        gcode=types.SimpleNamespace(run_script_from_command=lambda g: None))
    # At the extruder once fed there, and off it while backing to its edge.
    owner._extruder_sensor_active = lambda p: st.enc > 0

    def back_off(mm, speed=None):
        st.enc = 0.0
    owner.motion = types.SimpleNamespace(
        drive_move=back_off, servo_engage=lambda: None,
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

    def feed(gcmd, path):
        st.calls.append("feed")
        st.enc = fed
        return False
    owner.sequences = types.SimpleNamespace(
        _park=lambda g, printing: st.calls.append("pad"),
        _move_to_purge_position=lambda g, printing: st.calls.append("front"),
        _switch_tool=lambda g, p: None,
        _allow_cold_extrude=lambda p: None,
        _restore_extrude_floor=lambda c: st.calls.append("floor"),
        _engage_check=lambda g, p: grip,
        _blast_and_approach=blast, _sync_feed_to_toolhead_sensor=feed,
        do_unload=unload)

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
    return owner._cal_state, st.calls, st.dialog


state, calls, dialog = run(fed=30.)
check("jam: state cleared", state, None)
# The floor goes back before the unload, which sets its own.
# And it is fed at the front, as a load is: on the pad the tip jams.
check("jam: unloaded to the gate", calls,
      ["pad", "front", "feed", "floor", "unload quietly"])
check("jam: says what to do", dialog.startswith("T0's filament stopped in "
                                                "the toolhead."), True)

# Fed well past where the sensor is: the sensor, not the filament.
check("missed sensor: says so", run(fed=150.)[2].startswith(
    "T0's toolhead sensor never saw"), True)

state, calls, dialog = run(fed=0., grip=False)
check("no grip: state cleared", state, None)
check("no grip: not unloaded", calls, ["pad", "front", "floor", "release"])
check("no grip: says what to do", dialog.startswith("The drive gear did not "
                                                    "grip T0"), True)



def to_toolhead(sensor_at=48., stuck=False):
    """_thg_to_toolhead with the load's feed stopping at 50mm. Returns (mm,
    every G-code sent, why)."""
    st = types.SimpleNamespace(enc=0.0, way=1, sent=[])

    def gcode(g):
        st.sent.append(g)
        m = re.match(r"G1 E-([\d.]+)", g)
        if m:
            st.enc += st.way * float(m.group(1))

    def feed(gcmd, path):
        st.enc = 50.
        return True
    owner = types.SimpleNamespace(
        feed_speed=50., sensor_delay=0, servo_move_delay=0,
        _toolhead_sensor_active=lambda p: stuck or st.enc >= sensor_at,
        reactor=types.SimpleNamespace(monotonic=lambda: 0.,
                                      pause=lambda t: None),
        gcode=types.SimpleNamespace(run_script_from_command=gcode),
        sequences=types.SimpleNamespace(_sync_feed_to_toolhead_sensor=feed))
    owner._encoder = lambda p: types.SimpleNamespace(
        get_distance=lambda: st.enc,
        set_direction=lambda forward: setattr(st, "way", 1 if forward else -1))
    cal = object.__new__(sa_calibration.SACalibration)
    cal.owner, cal._thg_why = owner, None
    mm = cal._thg_to_toolhead(types.SimpleNamespace(
        respond_info=lambda m: None), 0)
    return mm, st.sent, cal._thg_why


mm, sent, why = to_toolhead()
check("measured: back to the sensor's edge", mm, 47.0)
check("measured: only the extruder pulls it back",
      {g.split(".")[0] for g in sent}, {"G1 E-1", "M400"})
check("stuck sensor: gives up", to_toolhead(stuck=True)[::2],
      (None, sa_calibration.SACalibration._THG_TH))

for name in ("GRIP", "SHORT", "STUCK", "EXT", "TH", "NIP"):
    text = getattr(sa_calibration.SACalibration, "_THG_" + name) % {"t": 0}
    check("%s fits the touchscreen" % name, len(text) <= 150, True)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("toolhead measurement that stops: all passed")
