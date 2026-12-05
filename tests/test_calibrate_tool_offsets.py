#!/usr/bin/env python3
"""CALIBRATE_TOOL_OFFSETS (tests/update_compat/lib/printer_edits.py) without
a printer: its macros parsed the way Klipper parses config, rendered with
Klipper's own Jinja settings against a fake printer, and the commands they
emit played by a small interpreter -- SET_GCODE_VARIABLE included, which is
how the steps hand results to each other.

Nothing here talks to Klipper. Needs jinja2 (Klipper's venv has it):

    ~/klippy-env/bin/python tests/test_calibrate_tool_offsets.py

What it proves: the sequence and the heaters, the table, every refusal
(drift, a big change, passes that disagree, SAVE=0, a bad argument, a
print running), and that a run stopped part way stages and applies
nothing -- the fault in the version it replaced.
"""
import ast
import configparser
import json
import os
import random
import shlex
import sys

import jinja2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "update_compat", "lib"))
import printer_edits  # noqa: E402

# The printer's saved offsets on 2026-12-04 (printer.cfg SAVE_CONFIG).
SAVED = {1: [0.575, -1.48125, 0.365], 2: [0.90625, -0.7625, 0.4175],
         3: [0.41, -0.51, 0.07], 4: [0.92, -1.47, 0.25],
         5: [1.17, -0.70, -0.025]}
SENSOR = [230.4, 342.7, 4.21]


class Abort(Exception):
    pass


def load_macros():
    cp = configparser.RawConfigParser(strict=False,
                                      inline_comment_prefixes=(';', '#'))
    cp.read_string(printer_edits.CAL_NEW)
    env = jinja2.Environment('{%', '%}', '{', '}')
    macros = {}
    for sect in cp.sections():
        if not sect.startswith("gcode_macro "):
            continue
        name = sect.split(None, 1)[1].upper()
        vars_ = {o[9:]: ast.literal_eval(cp.get(sect, o))
                 for o in cp.options(sect) if o.startswith("variable_")}
        macros[name] = (env.from_string(cp.get(sect, "gcode")), vars_)
    return macros


class Obj:
    """A tool object: records what is set on it."""
    def __init__(self, log, name):
        self.log, self.name = log, name

    def __setattr__(self, k, v):
        if k in ("log", "name"):
            object.__setattr__(self, k, v)
        else:
            self.log.append(("setattr", self.name, k, v))


class ConfigFile:
    def __init__(self, log):
        self.log = log

    def set(self, section, option, value):
        self.log.append(("cfg.set", section, option, value))


class PrinterObj:
    def __init__(self, log):
        self.log = log

    def lookup_object(self, name, default=None):
        if name == "configfile":
            return ConfigFile(self.log)
        return Obj(self.log, name)


class Machine:
    """The fake printer and the interpreter for what the macros emit."""

    def __init__(self, true=None, drift=(0., 0., 0.), seat_noise=0.,
                 state="standby", bed=25.0, fail_on=None, seed=1):
        self.macros = load_macros()
        self.vars = {n: dict(v) for n, (t, v) in self.macros.items()}
        self.true = true or {n: list(v) for n, v in SAVED.items()}
        self.drift = list(drift)
        self.seat_noise = seat_noise
        self.fail_on = fail_on
        self.rng = random.Random(seed)
        self.tool = 4
        self.seat = [0., 0., 0.]
        self.calls = 0          # tools_calibrate measurements so far
        self.sensor = None
        self.state = state
        self.bed = bed
        self.targets = {}
        self.out = []           # every primitive command, in order
        self.log = []           # cfg.set / setattr
        self.msgs = []
        self.last_result = [0., 0., 0.]

    # -- what the templates read -------------------------------------------
    def status(self):
        s = {
            "toolchanger": {"tool_numbers": [0, 1, 2, 3, 4, 5]},
            "print_stats": {"state": self.state},
            "heater_bed": {"temperature": self.bed},
            "tools_calibrate": {"last_result": list(self.last_result)},
            "printer": PrinterObj(self.log),
        }
        for n in range(6):
            off = SAVED.get(n, [0., 0., 0.])
            s["tool T%d" % n] = {
                "extruder": "extruder" if n == 0 else "extruder%d" % n,
                "gcode_x_offset": off[0], "gcode_y_offset": off[1],
                "gcode_z_offset": off[2]}
        for name, v in self.vars.items():
            s["gcode_macro " + name] = dict(v)  # a shallow copy, as Klipper
        s["gcode_macro _WIPE_NOZZLE"] = {"x": 80, "y": 350, "max_z": 540}
        return s

    def raise_error(self, msg):
        raise Abort(msg)

    # -- running -----------------------------------------------------------
    def run(self, line):
        line = line.strip()
        if not line:
            return
        assert ";" not in line, "Klipper would cut this line at ';': " + line
        cmd, _, rest = line.partition(" ")
        cmd = cmd.upper()
        if cmd in self.macros:
            return self.macro(cmd, rest)
        params = self.params(rest)
        self.out.append((cmd, params))
        if cmd == "SET_GCODE_VARIABLE":
            value = ast.literal_eval(params["VALUE"])
            json.dumps(value)               # Klipper refuses what JSON can't
            var = params["VARIABLE"].lower()
            assert var in self.vars[params["MACRO"].upper()], var
            self.vars[params["MACRO"].upper()][var] = value
        elif cmd in ("T0", "T1", "T2", "T3", "T4", "T5"):
            n = int(cmd[1:])
            if n != self.tool:
                self.tool = n
                self.seat = [self.rng.uniform(-1, 1) * self.seat_noise
                             for _ in range(3)]
        elif cmd == "SET_HEATER_TEMPERATURE":
            self.targets[params["HEATER"]] = float(params["TARGET"])
        elif cmd == "TURN_OFF_HEATERS":
            self.targets = {h: 0. for h in self.targets}
        elif cmd in ("TOOL_LOCATE_SENSOR", "TOOL_CALIBRATE_TOOL_OFFSET"):
            self.calls += 1
            if self.fail_on == (self.tool, self.calls):
                raise Abort("Probe samples exceed samples_tolerance")
            d = [x * (self.calls - 1) / 6. for x in self.drift]
            here = [SENSOR[i] + d[i] + self.seat[i] + (
                self.true[self.tool][i] if self.tool else 0.)
                for i in range(3)]
            if cmd == "TOOL_LOCATE_SENSOR":
                assert self.tool == 0
                self.sensor = here
                self.last_result = here
            else:
                assert self.sensor, "offset measured before the sensor"
                self.last_result = [here[i] - self.sensor[i] for i in range(3)]
        elif cmd == "RESPOND":
            self.msgs.append((params.get("TYPE", "echo"), params["MSG"]))

    def params(self, rest):
        s = shlex.shlex(rest, posix=True)        # Klipper's own parsing
        s.whitespace_split = True
        s.commenters = '#;'
        out = {}
        for arg in s:
            if "=" in arg:
                k, v = arg.split("=", 1)
            else:                   # traditional G-code: G0 Z30, M140 S60
                k, v = arg[0], arg[1:]
            out[k.upper()] = v
        return out

    def macro(self, name, rest):
        tmpl, own = self.macros[name]
        ctx = dict(self.vars[name])
        ctx.update({"printer": self.status(),
                    "params": self.params(rest),
                    "action_raise_error": self.raise_error,
                    "action_respond_info": lambda m: ""})
        text = tmpl.render(ctx)      # rendered first, as in Klipper ...
        for line in text.split("\n"):  # ... then each line runs
            self.run(line)

    # -- reading the result ------------------------------------------------
    def cmds(self, name):
        return [p for c, p in self.out if c == name]

    def staged(self):
        return {(s, o): float(v) for k, s, o, v in
                (e for e in self.log if e[0] == "cfg.set")}

    def errors(self):
        return [m for t, m in self.msgs if t == "error"]


def run(cmdline="CALIBRATE_TOOL_OFFSETS", **kw):
    m = Machine(**kw)
    m.run(cmdline)
    return m


def close(a, b, tol=1e-4):
    return abs(a - b) <= tol


def test_defaults_measure_every_tool_and_save():
    true = {n: [v[0] + 0.03, v[1] - 0.02, v[2] - 0.05]
            for n, v in SAVED.items()}
    m = run(true=true)
    # The interpreter expands every macro, so the order is read from the
    # tool changes.
    changes = [c for c, p in m.out if c in ("T0", "T1", "T2", "T3", "T4",
                                            "T5")]
    assert changes == ["T0", "T1", "T2", "T3", "T4", "T5", "T0"], changes
    st = m.staged()
    assert len(st) == 15, st
    for n in range(1, 6):
        for a, opt in enumerate(("gcode_x_offset", "gcode_y_offset",
                                 "gcode_z_offset")):
            assert close(st[("tool T%d" % n, opt)], true[n][a]), (n, opt)
    seq = [c for c, p in m.out]
    assert seq[-1] == "SAVE_CONFIG", seq[-5:]
    waits = [p for p in m.cmds("TEMPERATURE_WAIT") if p.get("MAXIMUM") == "60"]
    assert [p["SENSOR"] for p in waits] == [
        "extruder"] + ["extruder%d" % n for n in range(1, 6)], waits
    assert seq.index("TURN_OFF_HEATERS") < seq.index("SAVE_CONFIG")
    # Real time between heaters off and the restart, or a board still driving
    # a heater shuts itself down (the Manta, 2026-12-05).
    off = len(seq) - 1 - seq[::-1].index("TURN_OFF_HEATERS")
    tail = m.out[off:]
    dwell = sum(int(p.get("P", 0)) for c, p in tail if c == "G4")
    assert dwell >= 2000, tail
    assert [c for c, p in tail].index("M400") < len(tail) - 1, tail
    assert not m.errors(), m.errors()
    table = [msg for t, msg in m.msgs if msg.startswith(
        "CALIBRATE_TOOL_OFFSETS T1:")]
    assert table and "X 0.5750 -> 0.6050 (+0.0300)" in table[0], table


def test_holds_temperature_and_never_crosses_the_bed():
    m = run()
    # Every measurement waits at TEMP on its own heater, after the wipe.
    holds = [p for p in m.cmds("TEMPERATURE_WAIT") if "MINIMUM" in p]
    assert len(holds) == 7 and all(p["MINIMUM"] == "149.0" for p in holds)
    # The heater is never turned off between the wipe and the touch: the
    # old version's _CLEAN_NOZZLE did exactly that.
    order = [c for c, p in m.out]
    for i, c in enumerate(order):
        if c in ("TOOL_LOCATE_SENSOR", "TOOL_CALIBRATE_TOOL_OFFSET"):
            back = order[:i][::-1]
            j = back.index("_WIPE_NOZZLE") if "_WIPE_NOZZLE" in back else None
            assert "M104" not in back[:j], "heater touched before a touch"
    moves = m.cmds("G0") + m.cmds("G1")
    assert not any(p.get("X") == "175" for p in moves), "crossed the bed"
    # Crash detection is off only for the brush.
    assert len(m.cmds("STOP_TOOL_PROBE_CRASH_DETECTION")) == 7
    assert len(m.cmds("START_TOOL_PROBE_CRASH_DETECTION")) == 7
    # The next tool heats while this one is measured.
    first_t1 = next(i for i, (c, p) in enumerate(m.out) if c == "T1")
    heat_t1 = next(i for i, (c, p) in enumerate(m.out)
                   if c == "SET_HEATER_TEMPERATURE"
                   and p["HEATER"] == "extruder1" and p["TARGET"] == "150.0")
    first_touch = next(i for i, (c, p) in enumerate(m.out)
                       if c == "TOOL_LOCATE_SENSOR")
    assert heat_t1 < first_touch < first_t1


def test_repeat_two_averages_and_reports_spread():
    m = run("CALIBRATE_TOOL_OFFSETS REPEAT=2", seat_noise=0.01)
    changes = [c for c, p in m.out if c[:1] == "T" and c[1:].isdigit()]
    assert changes == ["T0", "T1", "T2", "T3", "T4", "T5", "T0",
                       "T1", "T2", "T3", "T4", "T5", "T0"], changes
    assert len(m.vars["_TOC_STATE"]["drift"]) == 2
    assert all(len(v) == 2 for v in m.vars["_TOC_STATE"]["results"].values())
    assert "SAVE_CONFIG" in [c for c, p in m.out]
    assert any("spread" in msg for t, msg in m.msgs)


def test_one_tool_repeat_reseats_through_t0():
    m = run("CALIBRATE_TOOL_OFFSETS TOOLS=2 REPEAT=2")
    changes = [c for c, p in m.out if c[:1] == "T" and c[1:].isdigit()]
    assert changes == ["T0", "T2", "T0", "T2", "T0"], changes
    assert set(k[0] for k in m.staged()) == {"tool T2"}


def test_seat_spread_refuses():
    m = run("CALIBRATE_TOOL_OFFSETS REPEAT=2", seat_noise=0.06, seed=3)
    assert not m.staged() and not any(e[0] == "setattr" for e in m.log)
    assert "SAVE_CONFIG" not in [c for c, p in m.out]
    assert any("passes disagree" in e for e in m.errors()), m.errors()
    assert any("NOTHING SAVED" in e for e in m.errors())


def test_drift_refuses():
    m = run(drift=(0.0, 0.0, 0.05))
    assert not m.staged()
    assert any("T0 drifted" in e for e in m.errors()), m.errors()


def test_big_change_refuses_then_max_change_allows():
    true = {n: list(v) for n, v in SAVED.items()}
    true[3][1] += 0.8
    m = run(true=true)
    assert not m.staged()
    assert any("T3 Y moved +0.8000" in e for e in m.errors()), m.errors()
    m = run("CALIBRATE_TOOL_OFFSETS MAX_CHANGE=1", true=true)
    assert close(m.staged()[("tool T3", "gcode_y_offset")], true[3][1])


def test_save_zero_reports_only():
    m = run("CALIBRATE_TOOL_OFFSETS SAVE=0")
    assert not m.staged() and "SAVE_CONFIG" not in [c for c, p in m.out]
    assert any("SAVE=0" in msg for t, msg in m.msgs)


def test_a_failed_touch_changes_nothing():
    """The old macro applied and staged each tool as it went: a failure on
    T3 left T1 and T2 changed live and waiting for any SAVE_CONFIG."""
    m = Machine(fail_on=(3, 4))
    try:
        m.run("CALIBRATE_TOOL_OFFSETS")
    except Abort as e:
        assert "samples_tolerance" in str(e)
    else:
        raise AssertionError("did not stop")
    assert not m.log, m.log
    assert len(m.vars["_TOC_STATE"]["results"]) == 2   # T1, T2 measured


def test_refuses_bad_arguments_and_a_running_print():
    for cmd, kw, words in (
            ("CALIBRATE_TOOL_OFFSETS TOOLS=0,1", {}, "the reference"),
            ("CALIBRATE_TOOL_OFFSETS TOOLS=1,9", {}, "not a tool"),
            ("CALIBRATE_TOOL_OFFSETS TEMP=230", {}, "ooze"),
            ("CALIBRATE_TOOL_OFFSETS TEMP=30", {}, "below 40"),
            ("CALIBRATE_TOOL_OFFSETS REPEAT=0", {}, "nothing to measure"),
            ("CALIBRATE_TOOL_OFFSETS", {"state": "paused"}, "a print is"),
    ):
        m = Machine(**kw)
        try:
            m.run(cmd)
        except Abort as e:
            assert words in str(e), (cmd, e)
            assert not m.out, (cmd, m.out[:3])   # refused before any command
        else:
            raise AssertionError("%s was not refused" % cmd)


def test_cold_bed_soaks_warm_bed_does_not():
    m = run(bed=22.0)
    assert any(p.get("P") == "300000" for p in m.cmds("G4"))
    m = run(bed=60.1)
    assert not any(p.get("P") == "300000" for p in m.cmds("G4"))
    m = run("CALIBRATE_TOOL_OFFSETS BED=0", bed=22.0)
    assert not m.cmds("M190") and not m.cmds("M140")


def test_bed_is_hot_and_soaked_before_leveling():
    # The first install leveled on a bed still warming from 26C: QGL took 6
    # of its 8 retries (machine, 2026-12-04).
    m = run(bed=22.0)
    order = [c for c, p in m.out
             if c in ("M190", "G28", "G32") or (c == "G4" and p.get("P") == "300000")]
    assert order[:3] == ["M190", "G4", "G28"], order
    assert order.index("G32") > order.index("G4"), order


def test_edits_apply_once_with_one_backup(tmp=None):
    import shutil
    import tempfile
    d = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(d, "Toolchanger"))
        cal = os.path.join(d, "Toolchanger", "calibrate-offsets.cfg")
        with open(cal, "w") as f:
            f.write("[tools_calibrate]\n" + printer_edits.CAL_RETRY_OLD +
                    "\n" + printer_edits.CAL_OLD + "\n")
        with open(os.path.join(d, "macros.cfg"), "w") as f:
            f.write(printer_edits.CANCEL_NEW + printer_edits.ARCS_NEW)
        assert printer_edits.apply(d, backup=True) == [
            "Toolchanger/calibrate-offsets.cfg"]
        text = open(cal).read()
        assert "samples_tolerance_retries: 3" in text and "_TOC_STEP" in text
        baks = [f for f in os.listdir(os.path.join(d, "Toolchanger"))
                if f.endswith(".bkp")]
        assert len(baks) == 1
        assert open(os.path.join(d, "Toolchanger", baks[0])).read().count(
            "APPLY_AND_SAVE_NEW_CALIBRATION_OFFSETS") == 1   # the original
        assert printer_edits.apply(d, backup=True) == []     # idempotent
        # The copy first installed (bed heated after leveling) is upgraded.
        first = text.replace(printer_edits.CAL_BED_FIRST,
                             printer_edits.CAL_BED_LATE)
        assert first != text
        with open(cal, "w") as f:
            f.write(first)
        assert printer_edits.apply(d) == ["Toolchanger/calibrate-offsets.cfg"]
        assert open(cal).read() == text
        # So is a copy from before the save pause (2026-12-05).
        no_pause = text.replace(printer_edits.CAL_SAVE_NEW,
                                printer_edits.CAL_SAVE_OLD)
        assert no_pause != text
        with open(cal, "w") as f:
            f.write(no_pause)
        assert printer_edits.apply(d) == ["Toolchanger/calibrate-offsets.cfg"]
        assert open(cal).read() == text
        # So is a copy from before the TEMP floor (2026-12-05).
        no_floor = text.replace(printer_edits.CAL_TEMP_NEW,
                                printer_edits.CAL_TEMP_OLD)
        assert no_floor != text
        with open(cal, "w") as f:
            f.write(no_floor)
        assert printer_edits.apply(d) == ["Toolchanger/calibrate-offsets.cfg"]
        assert open(cal).read() == text
        # A file that changed underneath: nothing is written at all.
        with open(cal, "w") as f:
            f.write("[tools_calibrate]\n" + printer_edits.CAL_RETRY_OLD)
        before = open(cal).read()
        try:
            printer_edits.apply(d)
        except RuntimeError as e:
            assert "Nothing was written" in str(e)
        assert open(cal).read() == before
    finally:
        shutil.rmtree(d)



def test_every_edit_marker_is_in_its_new_text_and_not_its_old():
    # apply() skips an edit whose marker is already in the file. A marker that
    # is not in its own new text never reads as done, so apply() refuses on
    # every printer: the save-pause marker first spanned a line break
    # (2026-12-05). One in the old text would skip the edit forever.
    for rel, marker, old, new in printer_edits.EDITS:
        assert marker in new, (rel, marker)
        assert marker not in old, (rel, marker)

if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:  # report every test, then fail at the end
                failed += 1
                print("FAIL %s: %s: %s" % (name, type(e).__name__, e))
    sys.exit(1 if failed else 0)
