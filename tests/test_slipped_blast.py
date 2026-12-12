#!/usr/bin/env python3
# Tests for a fast feed whose drive gear slips, run without a printer
#
# On the Voron a 1630mm blast moved the filament 1287mm and stopped short of
# the extruder sensor. The load called it a Bowden calibration fault; one slow
# push would have finished it.
#
#     python3 tests/test_slipped_blast.py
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


def blast(slip, moves=True, sensor_dead=False, from_unknown=False, drops=0):
    """(result, speeds of every feed, last message) of a 1480mm Bowden.

    *slip* is how much of the first feed the gear slips; with *moves* False
    the filament then never moves again. The connection drops out 400mm into
    each of the first *drops* feeds."""
    st = types.SimpleNamespace(at=0.0, speeds=[], said=[])

    def drive_to_sensor(path, dist, speed):
        first = not st.speeds
        st.speeds.append(speed)
        if len(st.speeds) <= drops:
            st.at += 400.0
            raise RuntimeError("Communication timeout during homing")
        go = dist - slip if first else (dist if moves else 0.0)
        room = 1480.0 - st.at
        if go >= room and not sensor_dead:
            st.at = 1480.0
            return True, room
        st.at += go
        return False, dist

    owner = types.SimpleNamespace(
        motion=types.SimpleNamespace(
            drive_to_sensor=drive_to_sensor,
            servo_disengage=lambda: None),
        blast_speed=lambda: 160.0, feed_speed=50.0, feed_step_size=10.0,
        _bowden_lengths=[1480.0, 1480.0], sensor_delay=0,
        _extruder_sensor_names=["a", "b"],
        _extruder_sensor_active=lambda p: st.at >= 1480.0 and not sensor_dead,
        _encoder=lambda p: types.SimpleNamespace(
            get_distance=lambda: st.at),
        printer=types.SimpleNamespace(is_shutdown=lambda: False))
    seq = object.__new__(sa_sequences.SASequences)
    seq.owner = owner
    gcmd = types.SimpleNamespace(respond_info=st.said.append)
    ok = seq._blast_and_approach(gcmd, 1, from_unknown=from_unknown)
    return ok, st.speeds, st.said[-1]


ok, speeds, _ = blast(slip=0)
check("no slip", (ok, speeds), (True, [160.0]))

ok, speeds, _ = blast(slip=343)
check("slipped, then goes in", (ok, speeds[0], set(speeds[1:])),
      (True, 160.0, {50.0}))

ok, speeds, _ = blast(slip=343, from_unknown=True)
check("slipped from an unknown start", (ok, set(speeds[1:])), (True, {50.0}))

ok, speeds, said = blast(slip=343, moves=False)
check("slipped and stuck: one slow step", (ok, len(speeds)), (False, 2))
check("slipped and stuck: says the roll", "roll turns freely" in said, True)

# A sensor that never reads leaves the encoder in step with the drive: that is
# not a slip, and pushing on would only grind the filament.
ok, speeds, said = blast(slip=0, sensor_dead=True)
check("dead sensor: no second feed", (ok, speeds), (False, [160.0]))
check("dead sensor: the old advice", "SA_CALIBRATE_BOWDEN" in said, True)

# Bounded: a slip with a dead sensor stops at what the encoder says is left.
ok, speeds, _ = blast(slip=343, sensor_dead=True)
check("slip and a dead sensor: bounded", (ok, len(speeds) <= 10), (False, True))

# A dropped connection stops the feed part way. Nothing is wrong with the
# filament, so it is tried again rather than sent back to the gate.
for unknown in (False, True):
    check("dropped once, unknown=%s" % unknown,
          blast(slip=0, drops=1, from_unknown=unknown)[:2],
          (True, [160.0, 160.0]))
ok, speeds, said = blast(slip=0, drops=2, from_unknown=True)
check("dropped twice from an unknown start", (ok, len(speeds)), (False, 2))
check("dropped twice: never blind", "will not blast blind" in said, True)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("slipped blast: all passed")
