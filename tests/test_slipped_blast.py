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


def blast(slip=0.0, stuck_at=None, moves=True, sensor_dead=False,
          from_unknown=False, drops=0):
    """(result, speeds of every feed, last message, mm driven) of a 1480mm
    Bowden.

    *slip* is the share of every fast feed the gear slips. *stuck_at* is
    where the filament stops for good, a roll that has stopped turning. With
    *moves* False the filament stops moving the first time a fast feed slips.
    The connection drops out 100mm into each of the first *drops* feeds."""
    st = types.SimpleNamespace(at=0.0, speeds=[], said=[], driven=0.0,
                               stuck=stuck_at)

    def drive_to_sensor(path, dist, speed):
        st.speeds.append(speed)
        if len(st.speeds) <= drops:
            st.at += 100.0
            st.driven += 100.0
            raise RuntimeError("Communication timeout during homing")
        go = dist * (1.0 - slip) if speed > 100.0 else dist
        if slip and not moves and st.stuck is None:
            st.stuck = st.at + go
        if st.stuck is not None:
            go = max(0.0, min(go, st.stuck - st.at))
        room = 1480.0 - st.at
        if go >= room and not sensor_dead:
            fed = dist * room / go
            st.at = 1480.0
            st.driven += fed
            return True, fed
        st.at += go
        st.driven += dist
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
    return ok, st.speeds, st.said[-1], st.driven


PIECE = sa_sequences.SASequences.LOAD_BLAST_PIECE

ok, speeds, _, _ = blast()
check("no slip", (ok, set(speeds)), (True, {160.0}))
check("no slip: in pieces", len(speeds), -(-1480 // int(PIECE)))

ok, speeds, _, _ = blast(slip=0.25)
check("slipped, then goes in", (ok, speeds[0], set(speeds) - {160.0}),
      (True, 160.0, {50.0}))

ok, speeds, _, _ = blast(slip=0.25, from_unknown=True)
check("slipped from an unknown start", (ok, 50.0 in speeds), (True, True))

ok, speeds, said, _ = blast(slip=0.25, moves=False)
check("slipped and stuck: one slow step", (ok, speeds.count(50.0)), (False, 1))
check("slipped and stuck: says the roll", "roll turns freely" in said, True)

# A roll that stops turning part way, as one did on the Voron on 2026-12-11:
# the blast stops at the next piece instead of running the drive over the
# same spot for the rest of the Bowden.
ok, speeds, said, driven = blast(stuck_at=501.0)
check("roll stops: fails", ok, False)
check("roll stops: one piece past it", driven <= 501.0 + 2 * PIECE + 50.0,
      True)
check("roll stops: says the roll", "roll turns freely" in said, True)

# A sensor that never reads leaves the encoder in step with the drive: that is
# not a slip, and pushing on would only grind the filament.
ok, speeds, said, _ = blast(sensor_dead=True)
check("dead sensor: no slow feed", (ok, set(speeds)), (False, {160.0}))
check("dead sensor: the old advice", "SA_CALIBRATE_BOWDEN" in said, True)

# Bounded: a slip with a dead sensor stops at what the encoder says is left.
ok, speeds, _, _ = blast(slip=0.25, sensor_dead=True)
check("slip and a dead sensor: bounded", (ok, len(speeds) <= 30), (False, True))

# A dropped connection stops the feed part way. Nothing is wrong with the
# filament, so it is tried again rather than sent back to the gate.
for unknown in (False, True):
    ok, speeds, _, _ = blast(drops=1, from_unknown=unknown)
    check("dropped once, unknown=%s" % unknown, (ok, set(speeds)),
          (True, {160.0}))
ok, speeds, said, _ = blast(drops=2, from_unknown=True)
check("dropped twice from an unknown start", (ok, len(speeds)), (False, 2))
check("dropped twice: never blind", "will not blast blind" in said, True)

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("slipped blast: all passed")
