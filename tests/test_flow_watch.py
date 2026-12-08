#!/usr/bin/env python3
# Tests for FlowWatch (klipper/extras/autoloader.py), run without a printer
#
# Simulates a mounted tool's extruder and its encoder on a clock and ticks the
# watch every FlowWatch.PERIOD. The encoder sees only NEW filament (times a grip
# factor, after any slack) in 0.959mm pulses. The planned E runs ahead of the
# motor like Klipper's lookahead, so a watch reading it would judge early.
#
#     python3 tests/test_flow_watch.py
import logging
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import autoloader  # noqa: E402

MM_PER_PULSE = 0.959
LEAD_S = 1.5          # planned E runs this far ahead of the motor
DT = 0.05


class Log(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class Sim:
    """One mounted tool, a clock, and everything FlowWatch asks its owner."""

    def __init__(self, stall=8., window=20., warn=0.8, pause=0.5):
        self.t = 0.
        self.state = "printing"
        self.tool = 0
        self.e = {0: 0., 1: 0.}           # each extruder motor's position
        self.e_max = {0: 0., 1: 0.}       # most filament ever pulled
        self.at_enc = {0: 0., 1: 0.}      # filament moved at each encoder
        self.slack = {0: 0., 1: 0.}       # mm still to take up before it moves
        self.grip = {0: 1., 1: 1.}
        self.entry = {0: True, 1: True}
        self.retract_seen = False         # do retractions reach the encoder?
        self.history = []                 # (t, e) of the mounted motor
        self.said = []
        self.dialogs = []
        self.paused_at = None
        self.flow_watch_stall = stall
        self.flow_watch_window = window
        self.flow_watch_warn = warn
        self.flow_watch_pause = pause
        self.levels = ["normal", "normal"]
        self.num_paths = 2
        self._extruder_names = ["extruder", "extruder1"]
        self.reactor = self
        self.printer = self
        self.gcode = self
        self.notes = []
        self.sequences = Notes(self)
        self.fw = autoloader.FlowWatch(self)
        self.next_tick = 0.

    # -- reactor / printer / gcode --------------------------------------------
    def monotonic(self):
        return self.t

    def register_timer(self, cb, when):
        return None

    def register_callback(self, cb):
        cb(self.t)

    def lookup_object(self, name, default=None):
        return {"toolhead": Toolhead(self), "mcu": Mcu(),
                "pause_resume": PauseResume(self)}[name]

    def respond_info(self, msg):
        self.said.append(msg)

    def run_script(self, script):
        pass

    def show_dialog(self, title, lines, ks_line, buttons=()):
        self.dialogs.append((title, lines, ks_line, buttons))

    # -- owner ----------------------------------------------------------------
    def _is_printing(self):
        return self.state == "printing"

    def _print_state(self):
        return self.state

    def flow_levels(self):
        return list(self.levels)

    def _encoder_distance(self, path):
        return math.floor(self.at_enc[path] / MM_PER_PULSE) * MM_PER_PULSE

    def _entry_sensor_active(self, path):
        return self.entry[path]

    # -- the machine ----------------------------------------------------------
    def past_e(self, when):
        """The mounted motor's position at an earlier time."""
        best = self.e[self.tool]
        for t, e in reversed(self.history):
            if t <= when:
                return e
            best = e
        return best

    def move(self, de):
        """The mounted extruder moves de mm now."""
        p = self.tool
        self.e[p] += de
        if de > 0.:
            new = max(0., self.e[p] - self.e_max[p])
            self.e_max[p] = max(self.e_max[p], self.e[p])
            take = min(self.slack[p], new)
            self.slack[p] -= take
            self.at_enc[p] += (new - take) * self.grip[p]
            if self.retract_seen:
                self.at_enc[p] += de - new
        elif self.retract_seen:
            self.at_enc[p] += -de

    def run(self, seconds, rate=2.3, retract_every=0., until_paused=True):
        """Extrude at *rate* mm/s for *seconds*, ticking the watch."""
        end = self.t + seconds
        next_retract = self.t + retract_every if retract_every else None
        while self.t < end - 1e-9:
            if self.state == "printing":
                if next_retract and self.t >= next_retract:
                    self.move(-1.)
                    self.move(1.)
                    next_retract += retract_every
                self.move(rate * DT)
            self.t += DT
            self.history.append((self.t, self.e[self.tool]))
            if self.t >= self.next_tick:
                self.fw.tick(self.t)
                # Without a PERIOD the watch ticks at 1 Hz.
                self.next_tick += getattr(autoloader.FlowWatch, "PERIOD", 1.0)
            if until_paused and self.paused_at is not None:
                return

    def change_tool(self, tool):
        self.tool = tool
        self.history.append((self.t, self.e[tool]))


class Notes:
    """sa_sequences as far as the flow watch sees it."""
    def __init__(self, sim):
        self.sim = sim

    def note_pause_targets(self):
        self.sim.notes.append(self.sim.t)


class Toolhead:
    def __init__(self, sim):
        self.sim = sim

    def get_extruder(self):
        return Extruder(self.sim)

    def get_position(self):
        # The plan: where the motor will be LEAD_S from now.
        return [0., 0., 0., self.sim.e[self.sim.tool] + 2.3 * LEAD_S]


class Extruder:
    def __init__(self, sim):
        self.sim = sim

    def get_name(self):
        return self.sim._extruder_names[self.sim.tool]

    def find_past_position(self, print_time):
        return self.sim.past_e(print_time)


class Mcu:
    def estimated_print_time(self, eventtime):
        return eventtime


class PauseResume:
    def __init__(self, sim):
        self.sim = sim

    def send_pause_command(self):
        self.sim.state = "paused"
        self.sim.paused_at = self.sim.e[self.sim.tool]


# -- the checks ---------------------------------------------------------------
FAILS = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  -- " + str(detail)) if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def flow_lines(sim):
    return [s for s in sim.said if "FLOW" in s]


def test_healthy():
    for rate in (0.3, 2.3, 6.0):
        for seen in (False, True):
            sim = Sim()
            sim.retract_seen = seen
            sim.run(600 / max(rate, 1.), rate=rate, retract_every=8.)
            r = sim.fw.ratios[0]
            check("healthy at %.1fmm/s (retractions %s): no warning, no pause"
                  % (rate, "seen" if seen else "unseen"),
                  sim.paused_at is None and not flow_lines(sim),
                  (sim.said[:2], r))
            # A retraction the encoder sees counts again on the prime, so the
            # ratio can only read high then: never a false alarm.
            top = 99. if seen else 1.06
            check("healthy at %.1fmm/s (retractions %s): ratio near 1%s"
                  % (rate, "seen" if seen else "unseen",
                     " or above" if seen else ""),
                  r is not None and 0.9 <= r <= top, r)


def test_stuck_mid_print():
    sim = Sim()
    sim.run(20, rate=2.3, retract_every=8.)       # healthy, ~46mm
    stalled_at = sim.e[0]
    sim.grip[0] = 0.
    sim.run(60, rate=2.3)
    starved = (sim.paused_at - stalled_at) if sim.paused_at is not None else None
    check("stuck roll mid-print pauses", sim.paused_at is not None)
    check("...within 8mm plus one tick of the stall",
          starved is not None and starved <= 8. + 2.3 * 0.25 + MM_PER_PULSE,
          "starved %.1fmm" % starved if starved is not None else "never")
    cmds = [b[1] for b in sim.dialogs[0][3]] if sim.dialogs else []
    check("...says not feeding, offers PURGE first, then RESUME",
          sim.dialogs and "not feeding" in sim.dialogs[0][0]
          and cmds[:2] == ["SA_PURGE TOOL=0", "RESUME"], sim.dialogs[:1])
    old = 2 * 50. + 50.   # reach of a rule judging two full 50mm windows
    check("...far sooner than the old 50mm twice-running rule",
          starved is not None and starved < old / 5., starved)


def test_stuck_from_pickup():
    sim = Sim()
    sim.run(10, rate=2.3)
    sim.change_tool(1)
    sim.grip[1] = 0.
    start = sim.e[1]
    sim.run(60, rate=2.3)
    starved = sim.paused_at - start if sim.paused_at is not None else None
    check("roll stuck from the pickup pauses at about twice the limit",
          starved is not None and 16. <= starved <= 16. + 2.3 * 0.25 + 0.5,
          starved)


def test_pickup_slack():
    sim = Sim()
    sim.run(10, rate=2.3)
    sim.change_tool(1)
    sim.slack[1] = 12.   # more than the limit, less than twice it
    sim.run(120, rate=2.3, retract_every=8.)
    check("12mm of slack after a pickup does not pause",
          sim.paused_at is None and not flow_lines(sim), sim.said[:2])


def test_runout():
    sim = Sim()
    sim.run(20, rate=2.3)
    sim.entry[0] = False      # the tail has passed the entry...
    sim.grip[0] = 0.          # ...and the encoder
    sim.run(60, rate=2.3)
    d = sim.dialogs[0] if sim.dialogs else None
    check("a run-out pauses as a run-out, offering PURGE TAIL",
          d is not None and "ran out" in d[0]
          and d[3][0][1] == "SA_PURGE_TAIL TOOL=0", d)


def test_partial_slip():
    sim = Sim()
    sim.run(20, rate=2.3)
    sim.grip[0] = 0.3
    start = sim.e[0]
    sim.run(120, rate=2.3)
    fed = sim.paused_at - start if sim.paused_at is not None else None
    check("30% grip pauses on the ratio, after a short window",
          sim.paused_at is not None and any("short windows in a row" in l
                                            for d in sim.dialogs for l in d[1]),
          sim.dialogs[:1])
    check("...within three 20mm windows of it starting",
          fed is not None and fed <= 60., fed)


def test_resume_after_unload():
    sim = Sim()
    sim.run(20, rate=2.3)
    sim.grip[0] = 0.
    sim.run(30, rate=2.3)
    first = sim.paused_at is not None
    # In the pause: unload (E far down), fix the roll, reload (E up, less).
    # The drive moved the filament both ways past the encoder, so the next
    # mm the extruder pulls is new filament at the encoder again.
    sim.e[0] -= 120.
    sim.history.append((sim.t, sim.e[0]))
    sim.e[0] += 70.
    sim.history.append((sim.t, sim.e[0]))
    sim.e_max[0] = sim.e[0]
    sim.grip[0] = 1.
    sim.run(5, rate=2.3, until_paused=False)   # still paused: the watch resets
    sim.state, sim.paused_at = "printing", None
    sim.run(30, rate=2.3)         # healthy after RESUME
    ok_after = sim.paused_at is None
    sim.grip[0] = 0.
    stalled_at = sim.e[0]
    sim.run(30, rate=2.3)
    starved = sim.paused_at - stalled_at if sim.paused_at is not None else None
    check("after a pause with an unload, RESUME prints on without a pause",
          first and ok_after, (first, ok_after))
    check("...and a second stall is still caught in time",
          starved is not None and starved <= 8. + 2.3 * 0.25 + MM_PER_PULSE,
          starved)


def test_log_lines():
    h = Log()
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.INFO)
    sim = Sim()
    sim.run(30, rate=2.3)
    sim.grip[0] = 0.
    sim.run(30, rate=2.3)
    logging.getLogger().removeHandler(h)
    wins = [l for l in h.lines if l.startswith("sa_flow: T0 saw")]
    stalls = [l for l in h.lines if l.startswith("sa_flow: T0 stalled")]
    check("each judged window logs an sa_flow line", len(wins) >= 2, h.lines)
    check("a stall logs an sa_flow line", len(stalls) == 1, h.lines)


def test_off():
    sim = Sim(stall=0.)
    sim.run(20, rate=2.3)
    sim.grip[0] = 0.
    start = sim.e[0]
    sim.run(60, rate=2.3)
    fed = sim.paused_at - start if sim.paused_at is not None else None
    check("flow_watch_stall 0: only the ratio rule pauses (two windows)",
          fed is not None and fed > 30., fed)


def stuck_after(sim, seconds=20):
    """Healthy for *seconds*, then the roll sticks: mm fed before the pause."""
    sim.run(seconds, rate=2.3)
    stalled_at = sim.e[0]
    sim.grip[0] = 0.
    sim.run(60, rate=2.3)
    return sim.paused_at - stalled_at if sim.paused_at is not None else None


def test_level_limits():
    sim = Sim()
    want = {"high": (4., 0.86, 0.65), "normal": (8., 0.80, 0.50),
            "low": (16., 0.72, 0.30)}
    for lv, (st, w, pz) in want.items():
        sim.levels[0] = lv
        got = sim.fw.limits(0)
        check("%s scales parameters.cfg to %s" % (lv, (st, w, pz)),
              got is not None and abs(got[0] - st) < 1e-6
              and abs(got[1] - w) < 1e-6 and abs(got[2] - pz) < 1e-6, got)
    sim.levels[0] = "off"
    check("off has no limits", sim.fw.limits(0) is None, sim.fw.limits(0))
    sim.levels[0] = "garbage"
    check("an unknown level reads as normal (the owner filters it)",
          sim.fw.limits(0) is not None)
    low = Sim(stall=4.)
    low.levels[0] = "high"
    check("high never asks for under ~3 pulses of silence",
          abs(low.fw.limits(0)[0] - 3.) < 1e-6, low.fw.limits(0))


def test_level_stall_distances():
    tick = 2.3 * 0.25 + MM_PER_PULSE
    for lv, limit in (("high", 4.), ("low", 16.)):
        sim = Sim()
        sim.levels[0] = lv
        starved = stuck_after(sim)
        check("%s pauses a stuck roll at about %.0fmm" % (lv, limit),
              starved is not None and limit - 1. <= starved <= limit + tick,
              starved)


def test_level_change_mid_print():
    sim = Sim()
    sim.run(20, rate=2.3)
    sim.levels[0] = "low"          # set from the screen, mid-print
    starved = stuck_after(sim, seconds=5)
    check("a level changed mid-print applies at once (low: 16mm)",
          starved is not None and starved >= 15., starved)


def test_off_measures_only():
    h = Log()
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.INFO)
    sim = Sim()
    sim.levels[0] = "off"
    stuck_after(sim)
    logging.getLogger().removeHandler(h)
    check("off: a stuck roll never pauses or warns",
          sim.paused_at is None and not flow_lines(sim), sim.said[:2])
    check("off: still measured and logged",
          sim.fw.ratios[0] == 0. and any("sa_flow: T0 saw" in l and "off" in l
                                         for l in h.lines), sim.fw.ratios)


def test_less_sensitive_button():
    for lv, lower in (("high", "normal"), ("normal", "low"), ("low", None)):
        sim = Sim()
        sim.levels[0] = lv
        stuck_after(sim)
        d = sim.dialogs[0] if sim.dialogs else None
        cmds = [b[1] for b in d[3]] if d else []
        if lower:
            check("%s: the dialog offers LESS SENSITIVE -> %s, resuming"
                  % (lv, lower),
                  "SA_FLOW_SENSITIVITY TOOL=0 LEVEL=%s RESUME=1" % lower in cmds
                  and "LESS SENSITIVE" in d[2], d)
        else:
            check("low: no LESS SENSITIVE (Off is chosen in Settings)",
                  d is not None and cmds == ["SA_PURGE TOOL=0", "RESUME"], d)


def test_readings_per_print():
    sim = Sim()
    sim.run(30, rate=2.3)
    r, g, w = sim.fw.ratios[0], sim.fw.gaps[0], sim.fw.worst[0]
    check("a window records share, longest still and worst this print",
          r is not None and g is not None and w is not None and w >= g
          and g <= 2. * MM_PER_PULSE, (r, g, w))
    st = sim.fw.get_status()
    check("status carries the readings, levels and limits per tool",
          st["flow_gap"][0] == g and st["flow_gap_worst"][0] == w
          and st["flow_sensitivity"] == ["normal", "normal"]
          and st["flow_limits"][0] == [8., 0.8, 0.5], st)
    sim.grip[0] = 0.
    sim.run(30, rate=2.3)                 # a stall: paused
    check("a stall's own gap is not the worst healthy gap",
          sim.paused_at is not None and sim.fw.worst[0] == w, sim.fw.worst)
    sim.run(2, rate=2.3, until_paused=False)
    sim.state, sim.paused_at, sim.grip[0] = "printing", None, 1.
    sim.run(2, rate=2.3)
    check("RESUME keeps this print's readings", sim.fw.worst[0] == w,
          sim.fw.worst)
    sim.state = "complete"
    sim.run(1, rate=2.3)
    sim.state = "printing"
    sim.run(1, rate=2.3)
    check("a new print starts with no readings",
          sim.fw.ratios[0] is None and sim.fw.worst[0] is None,
          (sim.fw.ratios, sim.fw.worst))


def test_pause_notes_the_print_temperatures_at_once():
    # The print temperatures must be noted as the pause happens, before a
    # stock unload macro in the pause can change them.
    sim = Sim()
    sim.run(20, rate=2.3)
    check("a print starting notes nothing", sim.notes == [], sim.notes)
    sim.grip[0] = 0.
    sim.run(30, rate=2.3)
    paused_at = sim.t
    sim.run(3, rate=2.3, until_paused=False)
    check("the pause is noted once, within a tick of it",
          len(sim.notes) == 1 and sim.notes[0] - paused_at <= 0.25 + 1e-6,
          (sim.notes, paused_at))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("\n%d failed" % len(FAILS) if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
