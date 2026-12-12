#!/usr/bin/env python3
# Tests for a pull out of the extruder whose filament stops, run without a
# printer
#
# On the Voron on 2026-12-12, T1's filament stopped 3mm short of clearing the
# extruder sensor and the drive turned on for 68mm before the unload gave up.
# A second unload, its gear seated again, freed it on the first pull.
#
#     python3 tests/test_pull_stall.py
import os
import re
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import sa_sequences  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


def pull(stuck_at=None, frees_after=1):
    """The tip starts 48.9mm past the extruder sensor. With *stuck_at* it
    stops moving there until *frees_after* re-seats. Returns (result,
    commanded mm, re-seats, messages)."""
    st = types.SimpleNamespace(tip=48.9, enc=0.0, cmd=0.0, seats=0, said=[])

    def run_script(g):
        m = re.search(r"MOVE=(-?[\d.]+) SPEED", g)
        if m and "SET_POSITION=0 MOVE" in g:
            mm = -float(m.group(1))          # drive sign +1: negative = back
            st.cmd += mm
            new = st.tip - mm
            if stuck_at is not None and st.seats < frees_after:
                new = max(new, stuck_at)        # held there
            st.enc -= st.tip - new
            st.tip = new

    def drive_move(mm, speed=None):
        st.tip += mm
        st.enc -= mm      # direction is set backward: counts as back

    def engage(force_seat=False):
        if force_seat:
            st.seats += 1
    owner = types.SimpleNamespace(
        motion=types.SimpleNamespace(
            servo_engage=engage, servo_disengage=lambda: None,
            drive_move=drive_move, note_drive_speed=lambda *a: None,
            _drv_sign=lambda: 1, _cancel_timeout=lambda n: None,
            _arm_timeout=lambda n: None),
        _drv_name=lambda: "drive", feed_step_size=10.0, feed_speed=50.0,
        sensor_delay=0,
        reactor=types.SimpleNamespace(monotonic=lambda: 0.,
                                      pause=lambda t: None),
        gcode=types.SimpleNamespace(run_script_from_command=run_script),
        _extruder_sensor_active=lambda p: st.tip > 0,
        _encoder=lambda p: types.SimpleNamespace(
            set_direction=lambda forward: None,
            reset_distance=lambda: setattr(st, 'enc', 0.0),
            get_distance=lambda: st.enc))
    seq = object.__new__(sa_sequences.SASequences)
    seq.owner = owner
    seq._allow_cold_extrude = lambda p: None
    seq._restore_extrude_floor = lambda c: None
    gcmd = types.SimpleNamespace(respond_info=st.said.append)
    got = seq._retract_past_extruder_sensor(gcmd, 1, 0.0)
    return got, st.cmd, st.seats, st.said


# Free: clears after 50mm, no re-seat, the encoder's count returned.
got, cmd, seats, said = pull()
check("free: clears", got, -50.0)
check("free: no re-seat", seats, 0)

# T1's case: stuck 3mm short, freed by one re-seat. It stops grinding within
# one window and clears.
got, cmd, seats, said = pull(stuck_at=3.0, frees_after=1)
check("stuck once: clears", got is not None, True)
check("stuck once: one re-seat", seats, 1)
check("stuck once: says so", any("stopped moving" in m for m in said), True)
check("stuck once: stops grinding within two windows",
      cmd <= 50.0 + 2 * sa_sequences.SASequences.PULL_STALL_WINDOW + 10.0,
      True)
# The tip moved 45.9 back, 5 forward, then 10 back: 50.9 net, so -50.9.
check("stuck once: net encoder", round(got, 1), -50.9)

# Held for good: two re-seats, then it gives up, well inside the cap.
got, cmd, seats, said = pull(stuck_at=3.0, frees_after=99)
check("held: gives up", got, None)
check("held: two re-seats", seats, 2)
check("held: inside the cap", cmd <= 120.0, True)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("pull stall: all passed")
