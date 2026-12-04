#!/usr/bin/env python3
"""Behaviour scenarios: the autoloader's real code against a modelled machine.

    sim.py [scenario ...]          default: all

Runs in the update test's container (stage `sim`), on the software the Voron
runs NOW -- Klipper and the toolchanger at their target revisions, the boards
on the firmware they were flashed with -- and on the Voron's own config,
pulled read-only. sa_testkit answers heaters and the selector endstop;
sa_filament_sim models the filament, the sensors, the encoders, the docked
tool probes and the brush, and records every toolhead move.

Each scenario runs against one or more autoloader trees:
  candidate   this working tree
  baseline    origin/printer-dev, or the ref a scenario names, so a fix shows
              up as a difference between the two rather than as an assertion
Results: $RESULTS/sim/<scenario>__<variant>/ (result.json, trace.jsonl,
klippy.log) and $RESULTS/sim/summary.md.
"""
import json
import os
import shutil
import subprocess
import sys
import time

E = os.environ
HERE = E["HERE"]
WORK = E["WORK"]
RESULTS = E["RESULTS"]
SRC = E.get("SRC", "/cache/src")
sys.path.insert(0, os.path.join(HERE, "lib"))
import scenarios as S  # noqa: E402
from klippy_api import KlippyAPI  # noqa: E402

GCODES = S.PD + "/gcodes"

# Edits planned for the printer's own (untracked) config, applied to the test
# copy until they are on the printer -- then the pulled config already has
# them and these are skipped. (file relative to config/, marker, text)
# Empty: the one it held (a brush height for SA_CLEAN_NOZZLE in user.cfg) was
# withdrawn on 2026-12-03 -- the brush is on the gantry and needs no height.
PRINTER_EDITS = []


GENERATED = ("pin_aliases.cfg", "hardware.cfg", "parameters.cfg")


def sync_tracked_cfgs(variant_tree, cfgdir):
    """What post_update.sh does on the printer: the tree's tracked cfgs over
    the pulled ones, so a cfg change is what gets tested. The three files the
    installer generates keep the printer's copies -- they carry its tuned
    values, and post_update regenerates rather than copies them there."""
    import glob
    src = os.path.join(WORK, "autoloader-" + variant_tree, "autoloader")
    out = []
    for f in sorted(glob.glob(os.path.join(src, "*.cfg"))):
        base = os.path.basename(f)
        if base in GENERATED:
            continue
        shutil.copy(f, os.path.join(cfgdir, "autoloader", base))
        out.append(base)
    ex = os.path.join(cfgdir, "autoloader", "examples")
    os.makedirs(ex, exist_ok=True)
    for f in glob.glob(os.path.join(src, "examples", "*.cfg")):
        shutil.copy(f, ex)
    return out


def apply_printer_edits(cfgdir):
    done = []
    for rel, marker, text in PRINTER_EDITS:
        p = os.path.join(cfgdir, rel)
        cur = open(p).read() if os.path.exists(p) else ""
        if marker in cur:
            continue
        with open(p, "a") as f:
            f.write(text)
        done.append(rel)
    return done
FIL = 2.405      # mm2, 1.75mm filament


# ── trees ────────────────────────────────────────────────────────────────────
def patched_tree(base, patches, tag):
    """A copy of tree *base* with (file, old, new) text replacements: the
    negative control for a fix in Python, which mutate_cfg cannot reach."""
    name = "patched-" + tag
    d = os.path.join(WORK, "autoloader-" + name)
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(os.path.join(WORK, "autoloader-" + base), d, symlinks=True)
    for rel, old, new in patches:
        p = os.path.join(d, rel)
        s = open(p).read()
        if old not in s:
            raise RuntimeError("negative control: %r not in %s" % (old, rel))
        open(p, "w").write(s.replace(old, new, 1))
    return name


def tree_for(variant, ref):
    """'candidate' is the mounted working tree; anything else is a git ref of
    the autoloader, archived from the fetched origin clone."""
    if variant == "candidate":
        return "candidate"
    name = "ref-" + ref.replace("/", "_")
    d = os.path.join(WORK, "autoloader-" + name)
    if not os.path.isdir(d):
        os.makedirs(d)
        arch = subprocess.run(["git", "-C", SRC + "/autoloader-origin", "archive", ref],
                              capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", d], input=arch, check=True)
        subprocess.run(["bash", "-c", "grep -rlI $'\\r' %s | xargs -r sed -i 's/\\r$//'" % d])
        rev = subprocess.run(["git", "-C", SRC + "/autoloader-origin", "rev-parse", ref],
                             capture_output=True, text=True).stdout.strip()
        open(os.path.join(d, ".rev"), "w").write(rev)
    return name


# ── a running Klipper ────────────────────────────────────────────────────────
class Machine:
    def __init__(self, tag, variant_tree, mutation=None):
        self.tag = tag
        self.run_dir = os.path.join(WORK, "run-sim", tag)
        shutil.rmtree(self.run_dir, ignore_errors=True)
        os.makedirs(self.run_dir)
        pd = os.path.join(self.run_dir, "printer_data")
        S.extract_config(pd)
        self.cfgdir = os.path.join(pd, "config")
        self.synced = sync_tracked_cfgs(variant_tree, self.cfgdir)
        self.printer_edits = apply_printer_edits(self.cfgdir)
        if mutation:
            mutation(self.cfgdir)
        S.add_test_include(self.cfgdir, "\n[sa_filament_sim]\n")
        S.point_home(self.run_dir, variant_tree)
        self.kdir, self.venv = S.prepare_klipper(
            self.run_dir, S.K_TGT, S.TC_TGT, variant_tree)
        extras = os.path.join(self.kdir, "klippy/extras")
        link = os.path.join(extras, "sa_filament_sim.py")
        if not os.path.exists(link):
            os.symlink(os.path.join(HERE, "lib/sa_filament_sim.py"), link)
        self.fw = S.firmware("flashed")
        self.logpath = S.PD + "/logs/klippy.log"
        self.proc = S.start_klippy(self.run_dir, self.kdir, self.venv, self.fw)
        self.api = KlippyAPI(S.UDS, 120)
        self.info = S.wait_state(self.api, 180)
        self.api.subscribe_output()
        self.steps = []
        # the model initializes a second after ready (see _late_init)
        deadline = time.time() + 20
        while self.ready() and time.time() < deadline:
            st = self.query({"sa_filament_sim": ["initialized"]})
            if st.get("sa_filament_sim", {}).get("initialized"):
                break
            self.api.drain(0.3)

    def ready(self):
        return self.info.get("state") == "ready"

    def g(self, script, timeout=120., expect="ok", says=None):
        """Run gcode; record it as a step. Returns (status, output text)."""
        before = os.path.getsize(self.logpath)
        self.api.output = []
        t0 = time.time()
        status, msg = self.api.gcode(script, timeout)
        self.api.drain(0.2)
        with open(self.logpath, errors="replace") as f:
            f.seek(before)
            probs = S.log_problems(f.read())
        out = "\n".join(self.api.output)
        if status == "timeout":
            outcome = "HANG"
        elif probs:
            outcome = "CRASH"
        elif expect == "ok":
            outcome = "PASS" if status == "ok" else "FAIL"
        elif expect == "refuse":
            outcome = "PASS" if status == "error" else "FAIL"
        else:
            outcome = "PASS"
        said = out + "\n" + (msg or "")
        if outcome == "PASS" and says and says not in said:
            outcome = "FAIL"
        self.steps.append({"cmd": script, "outcome": outcome, "result": status,
                           "error": msg if status == "error" else None,
                           "seconds": round(time.time() - t0, 2),
                           "says": says, "output": self.api.output[-15:],
                           "output_all": list(self.api.output),
                           "log_problems": probs})
        return status, said

    def query(self, objs):
        return self.api.query(objs)

    def wait_print(self, states, timeout=600.):
        """Wait until print_stats.state is one of *states*. Bounded."""
        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            st = self.query({"print_stats": ["state"]}).get(
                "print_stats", {}).get("state")
            if st in states:
                return st
            self.api.drain(0.5)
        return st

    def trace(self):
        path = os.path.join(self.run_dir, "trace.jsonl")
        self.g("SIM_TRACE FILE=%s" % path)
        if not os.path.exists(path):
            return []
        return [json.loads(l) for l in open(path)]

    def close(self, outdir):
        try:
            self.api.close()
        finally:
            S.stop(self.proc)
        for f in (self.logpath, os.path.join(self.run_dir, "trace.jsonl"),
                  os.path.join(self.run_dir, "klippy.stdout")):
            if os.path.exists(f):
                shutil.copy(f, outdir)


# ── gcode files ──────────────────────────────────────────────────────────────
def square_layers(x0, y0, size, z_from, n, layer_h=0.2, w=0.45, hop=0.4):
    """n layers of a hollow square, extruding, with a hop after each."""
    out = []
    e_side = size * w * layer_h / FIL
    for i in range(n):
        z = round(z_from + i * layer_h, 3)
        out += ["G1 X%.2f Y%.2f F12000" % (x0, y0), "G1 Z%.3f F1200" % z,
                "G1 E0.8 F1800",
                "G1 X%.2f Y%.2f E%.4f F3000" % (x0 + size, y0, e_side),
                "G1 X%.2f Y%.2f E%.4f" % (x0 + size, y0 + size, e_side),
                "G1 X%.2f Y%.2f E%.4f" % (x0, y0 + size, e_side),
                "G1 X%.2f Y%.2f E%.4f" % (x0, y0, e_side),
                "G1 E-0.8 F1800", "G1 Z%.3f F1200" % (z + hop)]
    return out


def write_gcode(name, lines):
    os.makedirs(GCODES, exist_ok=True)
    with open(os.path.join(GCODES, name), "w") as f:
        f.write("\n".join(lines) + "\n")
    return name


# ── checks over a trace ──────────────────────────────────────────────────────
def collisions(trace, cell=4.0, tol=0.05):
    """Travel moves that pass BELOW material already printed under them.

    Every extruding move marks the cells it covers with its physical height;
    every later non-extruding move is sampled every 1mm and must not be lower
    than the highest material in the cell it crosses. The slicer guarantees
    that for its own travel; this checks what the macros add around it."""
    height = {}
    hits = []

    def cells(m):
        x0, y0, x1, y1 = m["x0"], m["y0"], m["x"], m["y"]
        d = max(abs(x1 - x0), abs(y1 - y0), 1e-9)
        n = int(d) + 1
        for i in range(n + 1):
            t = i / float(n)
            yield (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, t)

    for m in trace:
        if m.get("kind") != "move":
            continue
        if m["e"] > 0 and m.get("print") == "printing":
            for x, y, _t in cells(m):
                k = (int(x // cell), int(y // cell))
                height[k] = max(height.get(k, -1e9), m["zp"])
            continue
        if m["e"] > 0:
            continue
        for x, y, t in cells(m):
            z = m["z0p"] + (m["zp"] - m["z0p"]) * t
            k = (int(x // cell), int(y // cell))
            if k in height and z < height[k] - tol:
                hits.append({"x": round(x, 1), "y": round(y, 1),
                             "z": round(z, 3), "material": height[k],
                             "tool": m["tool"]})
                break
    return hits


def tool_changes(trace):
    """[(index, from_tool, to_tool)] where the mounted tool changes."""
    out, last = [], None
    for i, m in enumerate(trace):
        if m.get("kind") != "move":
            continue
        if last is not None and m["tool"] != last:
            out.append((i, last, m["tool"]))
        last = m["tool"]
    return out


def brush_visits(trace):
    """Contiguous runs of moves inside the brush, with tool and z range."""
    runs, cur = [], None
    for i, m in enumerate(trace):
        if m.get("kind") != "move":
            continue
        if m["brush"]:
            if cur is None:
                cur = {"tool": m["tool"], "zmin": m["zp"], "zmax": m["zp"],
                       "raw_zmax": m["z"], "moves": 0, "crash_active": False,
                       "start": i, "end": i}
            cur["moves"] += 1
            cur["end"] = i
            cur["raw_zmax"] = max(cur["raw_zmax"], m["z"])
            cur["zmin"] = min(cur["zmin"], m["zp"])
            cur["zmax"] = max(cur["zmax"], m["zp"])
            cur["crash_active"] |= bool(m["crash"])
        elif cur is not None:
            runs.append(cur)
            cur = None
    if cur:
        runs.append(cur)
    return runs


PAD_XY = (30.0, 350.0)   # where the printer's PARK_ON_COOLING_PAD ends


def ride_after(trace, visit):
    """The first move after a brush visit that changes Z: where the ride
    down happened, and whether the nozzle sat on the cooling pad for it."""
    for m in trace[visit["end"] + 1:]:
        if m.get("kind") != "move":
            continue
        if abs(m["zp"] - m["z0p"]) > 0.01:
            on_pad = (abs(m["x"] - PAD_XY[0]) < 0.5 and abs(m["y"] - PAD_XY[1]) < 0.5
                      and abs(m["x0"] - PAD_XY[0]) < 0.5
                      and abs(m["y0"] - PAD_XY[1]) < 0.5)
            return {"tool": m["tool"], "on_pad": on_pad, "from": m["z0p"],
                    "to": m["zp"], "crash": m["crash"],
                    "xy": (m["x"], m["y"])}
    return None


# ── scenarios ────────────────────────────────────────────────────────────────
def dialogs(said):
    """Every action:prompt dialog in console output, in order: title, texts
    (KlipperScreen shows only the LAST), buttons as (label, gcode)."""
    out, cur = [], None
    for line in said.splitlines():
        line = line.strip()
        if line.startswith("// "):
            line = line[3:]
        if line.startswith("action:prompt_begin "):
            cur = {"title": line[len("action:prompt_begin "):].strip(),
                   "texts": [], "buttons": []}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("action:prompt_text "):
            cur["texts"].append(line[len("action:prompt_text "):].strip())
        elif line.startswith("action:prompt_button "):
            parts = line[len("action:prompt_button "):].split("|")
            cur["buttons"].append((parts[0].strip(),
                                   parts[1].strip() if len(parts) > 1 else ""))
    return out


def last_dialog(said):
    ds = dialogs(said)
    return ds[-1] if ds else None


def screen_line(d):
    """What the touchscreen shows of a dialog: its last prompt_text."""
    return d["texts"][-1] if d and d["texts"] else ""


def moves_between(trace, start_mark, end_mark):
    """Toolhead moves after the mark *start_mark* and before *end_mark*;
    (reached end_mark, moves)."""
    on, moves = False, []
    for r in trace:
        if r.get("kind") == "event" and r.get("name") == "mark":
            if r.get("text") == start_mark:
                on, moves = True, []
            elif on and r.get("text") == end_mark:
                return True, moves
        elif on and r.get("kind") == "move":
            moves.append(r)
    return False, moves


def chk(name, ok, detail):
    return {"check": name, "outcome": "PASS" if ok else "FAIL", "detail": detail}


def home(m):
    st, out = m.g("G28", 300, expect="any")
    if st != "ok":
        m.g("SET_KINEMATIC_POSITION X=175 Y=175 Z=30")
        return "G28 failed (%s); position set by hand" % out.strip()[-120:]
    return "G28 ok"


def sc_pickup_wipe(m):
    """The pickup wipe, in a print: T0 -> T1 (hot) -> T0, then a cold T2.

    The brush and the cooling pad are on the gantry, so they meet the nozzle
    at any height up to _WIPE_NOZZLE's max_z (540). A pickup ends at 554-555,
    so the wipe drops to max_z first, brushes there, then the nozzle rides the
    rest of the way down to the print's height parked on the pad. The part
    stands under the route from the brush back to the print (X60-100,
    Y260-300), 12mm tall at the first change. Proves from the move record:
    every hot pickup wipes at max_z with no Z move during it, then rides down
    on the pad to exactly where the print left off; crash
    detection is off in the bristles and on the pad; no travel goes below
    printed material; a cold pickup does neither; and a hot pickup with no
    Z to restore wipes but skips the pad."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    lines = ["G90", "M83", "M104 T0 S220", "M104 T1 S220", "T0", "M109 S220",
             "SIM_MARK TEXT=T0_layers"]
    lines += square_layers(60, 260, 40, 1.0, 12, layer_h=1.0)
    lines += ["SIM_MARK TEXT=to_T1", "T1", "M109 S220", "SIM_MARK TEXT=T1_layers"]
    lines += square_layers(60, 260, 40, 13.0, 2, layer_h=1.0)
    lines += ["SIM_MARK TEXT=to_T0", "T0", "SIM_MARK TEXT=T0_again"]
    lines += square_layers(60, 260, 40, 15.0, 1, layer_h=1.0)
    lines += ["M104 T1 S0", "SIM_MARK TEXT=cold_T2", "T2", "T0",
              "M104 T0 S0"]
    write_gcode("sim_pickup.gcode", lines)
    m.g("SIM_TRACE ON=1")
    m.g("SDCARD_PRINT_FILE FILENAME=sim_pickup.gcode", 60)
    end = m.wait_print(("complete", "error", "cancelled", "standby"), 600)
    tr = m.trace()
    checks.append(chk("print completes", end == "complete", "print_stats %s" % end))
    visits = brush_visits(tr)
    changes = tool_changes(tr)
    hot = [v for v in visits if v["tool"] in (0, 1)]
    checks.append(chk("each hot pickup wipes at the brush",
                      len(hot) >= 2 and all(v["moves"] >= 5 for v in hot),
                      "visits %s; changes %s" % (visits, changes)))
    st = m.query({"gcode_macro _WIPE_NOZZLE": ["max_z"]})
    max_z = float(st.get("gcode_macro _WIPE_NOZZLE", {}).get("max_z", -999))
    checks.append(chk("the wipe is at max_z (540), with no Z move",
                      bool(hot) and all(v["zmax"] - v["zmin"] < 0.01
                                        and abs(v["raw_zmax"] - max_z) < 0.01
                                        for v in hot),
                      "max_z %s; visits (tool, raw z) %s"
                      % (max_z, [(v["tool"], v["raw_zmax"]) for v in hot])))
    rides = []
    for v in hot:
        r = ride_after(tr, v)
        last_e = [x["zp"] for x in tr[:v["start"]]
                  if x.get("kind") == "move" and x["e"] > 0]
        rides.append((v["tool"], r, last_e[-1] if last_e else None))
    checks.append(chk("rides down on the cooling pad after the wipe",
                      bool(rides) and all(r and r["on_pad"] and r["tool"] == t
                                          and r["from"] - r["to"] > 50
                                          for t, r, _ in rides),
                      "rides %s" % [(t, r) for t, r, _ in rides]))
    # where it left off = the last layer plus square_layers' 0.4mm hop
    checks.append(chk("the ride ends where the print left off",
                      bool(rides) and all(r and z is not None
                                          and abs(r["to"] - (z + 0.4)) < 0.05
                                          for _t, r, z in rides),
                      "ends %s" % [(t, r and r["to"], z) for t, r, z in rides]))
    pad_t2 = [m_ for m_ in tr if m_.get("kind") == "move" and m_["tool"] == 2
              and abs(m_["x"] - PAD_XY[0]) < 0.5 and abs(m_["y"] - PAD_XY[1]) < 0.5]
    checks.append(chk("cold pickup (T2) neither wipes nor parks",
                      not any(v["tool"] == 2 for v in visits) and not pad_t2,
                      "T2 visits %s, pad moves %d"
                      % ([v for v in visits if v["tool"] == 2], len(pad_t2))))
    taps = [e for e in tr if e.get("kind") == "event"
            and e.get("name") == "tap_pressed" and e.get("crash_active")]
    on = [v for v in visits if v["crash_active"]] + \
        [r for _t, r, _z in rides if r and r["crash"]]
    checks.append(chk("crash detection off in the bristles", not taps and not on,
                      "%d brush visits or pad rides with crash detection on, "
                      "%d presses" % (len(on), len(taps))))
    hits = collisions(tr)
    checks.append(chk("no travel through printed material", not hits,
                      "%d: %s" % (len(hits), hits[:5])))
    # A hot pickup that restores X/Y only: nothing to ride down, so no pad.
    m.g("SET_HEATER_TEMPERATURE HEATER=extruder1 TARGET=220")
    m.g("SIM_MARK TEXT=xy_only")
    st, out = m.g("SELECT_TOOL T=1 RESTORE_AXIS=XY", 120, expect="any")
    tr2 = m.trace()
    mark = max([i for i, e in enumerate(tr2) if e.get("kind") == "event"
                and e.get("name") == "mark" and e.get("text") == "xy_only"] or [0])
    late = [v for v in brush_visits(tr2) if v["start"] > mark]
    r = ride_after(tr2, late[0]) if late else None
    checks.append(chk("no Z to restore: wipes, and skips the pad",
                      st == "ok" and len(late) == 1 and late[0]["tool"] == 1
                      and not (r and r["on_pad"]),
                      "%s; visits %s; ride %s" % (st, late, r)))
    m.g("SET_HEATER_TEMPERATURE HEATER=extruder1 TARGET=0")
    return checks


def status(m):
    st = m.query({"toolchanger": ["status", "tool_number"],
                  "gcode_move": ["gcode_position"],
                  "extruder1": ["target"], "extruder3": ["target"],
                  "print_stats": ["state"]})
    return {"tool": st.get("toolchanger", {}).get("tool_number"),
            "tc": st.get("toolchanger", {}).get("status"),
            "z": round(st.get("gcode_move", {}).get("gcode_position", [0, 0, 0])[2], 3),
            "t1_target": st.get("extruder1", {}).get("target"),
            "t3_target": st.get("extruder3", {}).get("target"),
            "print": st.get("print_stats", {}).get("state")}


def sc_pause_load(m):
    """Last night's fix (85abd99): loads during a paused print.

    A print pauses in T1's section at 220C. SA_LOAD on T1 (its own path,
    loaded: heat, purge, clean), then SA_LOAD on T3 (another path), then a
    refused command, then RESUME. The print must stay on T1 at 220 through
    both loads, Z must not climb with each operation, and after RESUME every
    extrusion must land at its layer height -- T1's offset intact."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    layers = []
    lines = ["G90", "M83", "M104 T0 S220", "M104 T1 S220", "T0", "M109 S220"]
    for i in range(3):
        layers.append(round(0.3 * (i + 1), 3))
    lines += square_layers(150, 150, 30, 0.3, 3, layer_h=0.3)
    lines += ["T1", "M109 S220"]
    lines += square_layers(150, 150, 30, 1.2, 1, layer_h=0.3)
    lines += ["SIM_MARK TEXT=pause", "PAUSE"]
    lines += square_layers(150, 150, 30, 1.5, 2, layer_h=0.3)
    lines += ["T0"]
    lines += square_layers(150, 150, 30, 2.1, 1, layer_h=0.3)
    lines += ["M104 T0 S0", "M104 T1 S0"]
    layers = [round(0.3 * (i + 1), 3) for i in range(7)]
    write_gcode("sim_pause.gcode", lines)
    m.g("SIM_TRACE ON=1")
    m.g("SDCARD_PRINT_FILE FILENAME=sim_pause.gcode", 60)
    st = m.wait_print(("paused", "complete", "error"), 300)
    s0 = status(m)
    checks.append(chk("print pauses on T1 at 220",
                      st == "paused" and s0["tool"] == 1 and s0["t1_target"] == 220,
                      "state %s %s" % (st, s0)))
    if st != "paused":
        return checks
    m.g("SA_LOAD TOOL=1", 600)
    s1 = status(m)
    checks.append(chk("load on T1 keeps T1 mounted at 220",
                      s1["tool"] == 1 and s1["t1_target"] == 220, str(s1)))
    m.g("SA_LOAD TOOL=3", 600)
    s2 = status(m)
    checks.append(chk("load on T3 remounts T1 at 220",
                      s2["tool"] == 1 and s2["t1_target"] == 220, str(s2)))
    checks.append(chk("no Z creep between operations",
                      abs(s2["z"] - s1["z"]) < 0.01,
                      "Z after first load %s, after second %s" % (s1["z"], s2["z"])))
    m.g("G1 X9999", 30, expect="refuse")
    m.g("RESUME", 120)
    end = m.wait_print(("complete", "error", "cancelled"), 300)
    checks.append(chk("print completes after RESUME", end == "complete",
                      "print_stats %s" % end))
    tr = m.trace()
    after = False
    first_tool = None
    for r in tr:
        if r.get("kind") == "event" and r.get("name") == "RESUME":
            after = True
        elif after and r.get("kind") == "move" and r["e"] > 0:
            first_tool = r["tool"]
            break
    checks.append(chk("print resumes on the tool it paused on (T1)",
                      first_tool == 1, "first extrusion after RESUME by T%s"
                      % first_tool))
    wrong = sorted(set(m_["zp"] for m_ in tr if m_.get("kind") == "move"
                       and m_["e"] > 0 and m_.get("print") == "printing"
                       and all(abs(m_["zp"] - z) > 0.01 for z in layers)))
    checks.append(chk("every extrusion at its layer height (offsets intact)",
                      not wrong, "off-layer heights %s" % wrong[:8]))
    hits = collisions(tr)
    checks.append(chk("no travel through printed material", not hits,
                      "%d: %s" % (len(hits), hits[:5])))
    return checks


def sc_clean_nozzle(m):
    """The autoloader's post-load wipe: SA_LOAD on a loaded path, idle.

    Heat, purge, then SA_CLEAN_NOZZLE. The brush is on the gantry, so the wipe
    brushes at load_park_z with no Z move. Also the wiggle check's wording on
    a loaded path (fix 2026-12-03): a sensor that still reads filament through
    a 5mm retract is continuous filament, not a jam."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    m.g("SIM_TRACE ON=1")
    _st, said = m.g("SA_LOAD TOOL=2", 600)
    checks.append(chk("no false 'possible jam' on a loaded path",
                      "Possible jam near sensor" not in said
                      and "The encoder saw" in said,
                      [l for l in said.splitlines() if "Toolhead sensor" in l
                       or "toolhead sensor" in l][:2]))
    tr = m.trace()
    visits = [v for v in brush_visits(tr) if v["tool"] == 2]
    checks.append(chk("the wipe brushes the nozzle",
                      bool(visits) and visits[0]["moves"] >= 5,
                      "T2 brush visits %s" % visits))
    checks.append(chk("the wipe is at load_park_z, with no Z move",
                      bool(visits) and all(v["zmax"] - v["zmin"] < 0.01
                                           and abs(v["zmin"] - 50.) < 0.15
                                           for v in visits),
                      "T2 brush visits %s" % [(v["zmin"], v["zmax"]) for v in visits]))
    st = m.query({"gcode_move": ["gcode_position"]})
    z = st.get("gcode_move", {}).get("gcode_position", [0, 0, 0])[2]
    checks.append(chk("ends at load_park_z", abs(z - 50.) < 0.01, "Z %.3f" % z))
    return checks


def heater_state(m, names):
    st = m.query({n: ["target", "temperature"] for n in names})
    return {n: (st.get(n, {}).get("target"), round(st.get(n, {}).get(
        "temperature", -1), 1)) for n in names}


def sc_pause_dialogs(m):
    """A whole reload in a pause, through the dialogs, on a tall print.

    The print pauses in T1's section with the nozzle at ~Z72 -- above
    load_park_z, so any absolute park would drop into the part. Then: unload
    T1, answer "load" (reload the same path), and answer the load dialog
    with "load:3" (load another path). Afterwards T1 must be mounted, at the
    print's 220 AND at temperature (RESUME does not wait), every other
    heater back where the print left it, and Z never below the paused
    height. RESUME must print on T1 and the print must finish clean."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    lines = ["G90", "M83", "M104 T0 S220", "M104 T1 S220", "T0", "M109 S220"]
    lines += square_layers(150, 150, 30, 2.0, 30, layer_h=2.0, w=0.3)       # to Z60
    lines += ["T1", "M109 S220"]
    lines += square_layers(150, 150, 30, 62.0, 1, layer_h=2.0, w=0.3)
    lines += ["SIM_MARK TEXT=pause", "PAUSE"]
    lines += square_layers(150, 150, 30, 64.0, 1, layer_h=2.0, w=0.3)
    lines += ["T0"]
    lines += square_layers(150, 150, 30, 66.0, 1, layer_h=2.0, w=0.3)
    lines += ["M104 T0 S0", "M104 T1 S0"]
    layers = [round(2.0 * (i + 1), 3) for i in range(33)]
    write_gcode("sim_pause_tall.gcode", lines)
    m.g("SIM_TRACE ON=1")
    m.g("SDCARD_PRINT_FILE FILENAME=sim_pause_tall.gcode", 60)
    st = m.wait_print(("paused", "complete", "error"), 300)
    s0 = status(m)
    checks.append(chk("print pauses on T1 above load_park_z",
                      st == "paused" and s0["tool"] == 1 and s0["z"] > 60,
                      "state %s %s" % (st, s0)))
    if st != "paused":
        return checks
    m.g("SIM_MARK TEXT=ops_start")
    m.g("SA_UNLOAD TOOL=1", 900)
    m.g("SA_RESPOND VALUE=load", 900)
    m.g("SA_RESPOND VALUE=load:3", 900)
    m.g("SIM_MARK TEXT=ops_end")
    s1 = status(m)
    hs = heater_state(m, ["extruder", "extruder1", "extruder3"])
    checks.append(chk("ends on T1", s1["tool"] == 1, str(s1)))
    checks.append(chk("T1 at the print's 220 and hot (RESUME will not wait)",
                      hs["extruder1"][0] == 220 and hs["extruder1"][1] >= 219,
                      "heaters %s" % hs))
    checks.append(chk("T3 back to what the print had (off)",
                      hs["extruder3"][0] == 0, "heaters %s" % hs))
    tr = m.trace()
    ops, on = [], False
    for r in tr:
        if r.get("kind") == "event" and r.get("name") == "mark":
            on = r.get("text") == "ops_start"
        elif on and r.get("kind") == "move":
            ops.append(r)
    # A reload never goes below the paused height -- the brush included, which
    # is on the gantry and needs no Z move.
    low = [r for r in ops if r["zp"] < s0["z"] - 1.0]
    checks.append(chk("Z never below the paused height",
                      bool(ops) and not low,
                      "paused at Z%.2f; %d low moves %s"
                      % (s0["z"], len(low), [(r["x"], r["y"], r["zp"])
                                             for r in low[:4]])))
    m.g("RESUME", 120)
    end = m.wait_print(("complete", "error", "cancelled"), 300)
    checks.append(chk("print completes after RESUME", end == "complete",
                      "print_stats %s" % end))
    tr = m.trace()
    after, first_tool = False, None
    for r in tr:
        if r.get("kind") == "event" and r.get("name") == "RESUME":
            after = True
        elif after and r.get("kind") == "move" and r["e"] > 0:
            first_tool = r["tool"]
            break
    checks.append(chk("print resumes on T1", first_tool == 1,
                      "first extrusion after RESUME by T%s" % first_tool))
    wrong = sorted(set(r["zp"] for r in tr if r.get("kind") == "move"
                       and r["e"] > 0 and r.get("print") == "printing"
                       and all(abs(r["zp"] - z) > 0.01 for z in layers)))
    checks.append(chk("every extrusion at its layer height", not wrong,
                      "off-layer heights %s" % wrong[:8]))
    hits = collisions(tr)
    checks.append(chk("no travel through printed material", not hits,
                      "%d: %s" % (len(hits), hits[:5])))
    return checks


def big_layers(x0, y0, size, z_from, n, layer_h=1.0, w=0.6, sleep=1.0):
    """Layers that feed a lot (~60mm of filament each at the defaults),
    with wall-time sleeps so the 1 Hz monitor watches the print."""
    out = []
    e_side = size * w * layer_h / FIL
    for i in range(n):
        z = round(z_from + i * layer_h, 3)
        out += ["G1 X%.2f Y%.2f F12000" % (x0, y0), "G1 Z%.3f F1200" % z]
        for dx, dy in ((size, 0), (size, size), (0, size), (0, 0)):
            out += ["G1 X%.2f Y%.2f E%.4f F1500" % (x0 + dx, y0 + dy, e_side),
                    "SIM_SLEEP S=%.2f" % sleep]
        out += ["G1 Z%.3f F1200" % (z + 0.4)]
    return out


def flow_print(m, setup, name):
    """T0 for two layers, then T1 for eight long layers after *setup* (gcode
    lines run inside the print, at the change), then T0 again."""
    lines = ["G90", "M83", "M104 T0 S220", "M104 T1 S220", "T0", "M109 S220"]
    lines += square_layers(140, 140, 60, 0.3, 2, layer_h=0.3)
    lines += ["T1", "M109 S220"] + setup + ["SIM_MARK TEXT=T1_section"]
    lines += big_layers(140, 140, 60, 1.0, 8, sleep=1.5)
    lines += ["T0"] + square_layers(140, 140, 60, 9.0, 1, layer_h=0.3)
    lines += ["M104 T0 S0", "M104 T1 S0"]
    write_gcode(name, lines)
    m.g("SIM_TRACE ON=1")
    m.api.output = []
    m.g("SDCARD_PRINT_FILE FILENAME=%s" % name, 60)
    st = m.wait_print(("paused", "complete", "error", "cancelled"), 900)
    m.api.drain(1.0)
    said = "\n".join(m.api.output)
    al = m.query({"autoloader": ["flow_ratio", "flow_alert", "path_states",
                                 "path_materials"]}).get("autoloader", {})
    return st, said, al


def sc_flow_healthy(m):
    """Flow watch, healthy: T1 feeds at full grip through a long section.
    No warning, no pause, and the recorded ratio is near 1."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st, said, al = flow_print(m, [], "sim_flow_ok.gcode")
    r = (al.get("flow_ratio") or [None, None])[1]
    checks.append(chk("print completes", st == "complete", "print_stats %s" % st))
    checks.append(chk("no flow warning", "FLOW" not in said,
                      [l for l in said.splitlines() if "FLOW" in l][:2]))
    checks.append(chk("T1's ratio was judged and is near 1",
                      r is not None and r >= 0.9, "flow_ratio %s" % al.get("flow_ratio")))
    return checks


def sc_flow_slip(m):
    """Flow watch, T1 slipping: its grip drops to 30% at the change (T5 read
    24% on 2026-12-03). The print must pause, saying T1 is not feeding --
    not that the roll ran out -- and T1's path must still be loaded."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st, said, al = flow_print(m, ["SIM_FILAMENT TOOL=1 GRIP=0.3"],
                              "sim_flow_slip.gcode")
    r = (al.get("flow_ratio") or [None, None])[1]
    checks.append(chk("the print pauses", st == "paused", "print_stats %s" % st))
    checks.append(chk("says T1 is not feeding", "T1 is not feeding" in said,
                      [l for l in said.splitlines() if "FLOW" in l or "PAUSED" in l][:3]))
    d = last_dialog(said)
    line = screen_line(d)
    checks.append(chk("the reason is on screen, offering RESUME",
                      d is not None and d["title"] == "Print paused: T1 is not feeding"
                      and line.startswith("Check T1's extruder tension")
                      and len(line) <= 160 and ("RESUME", "RESUME") in d["buttons"],
                      d))
    checks.append(chk("T1's ratio reads the slip", r is not None and r < 0.5,
                      "flow_ratio %s" % al.get("flow_ratio")))
    checks.append(chk("path 1 still loaded (not a runout)",
                      (al.get("path_states") or [None] * 2)[1] == "loaded",
                      "path_states %s" % al.get("path_states")))
    return checks


def sc_flow_runout(m):
    """Flow watch, T1's roll runs out mid-print: 40mm of filament left behind
    the entry sensor at the change. The entry clears, the monitor flags the
    path low and keeps its profile (stage 1 of docs/RUNOUT_MIDPRINT.md,
    never verified until now); the tail then passes the encoder and the
    print must pause saying the roll ran out."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st, said, al = flow_print(m, ["SIM_FILAMENT TOOL=1 REMAINING=40"],
                              "sim_flow_runout.gcode")
    checks.append(chk("the print pauses", st == "paused", "print_stats %s" % st))
    checks.append(chk("says the roll ran out", "roll has run out" in said,
                      [l for l in said.splitlines() if "FLOW" in l or "PAUSED" in l
                       or "LOW" in l][:4]))
    d = last_dialog(said)
    line = screen_line(d)
    checks.append(chk("the reason is on screen, offering PURGE TAIL",
                      d is not None and d["title"] == "Print paused: T1's roll ran out"
                      and line.startswith("Press PURGE TAIL") and len(line) <= 160
                      and ("PURGE TAIL", "SA_PURGE_TAIL TOOL=1") in d["buttons"],
                      d))
    checks.append(chk("path 1 flagged low", (al.get("path_states") or [None] * 2)[1]
                      == "low", "path_states %s" % al.get("path_states")))
    checks.append(chk("path 1 keeps its profile",
                      (al.get("path_materials") or [None] * 2)[1] == "PLA",
                      "path_materials %s" % al.get("path_materials")))
    return checks


def _retry_setup(m, limit):
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks, None
    checks.append(chk("home", True, home(m)))
    m.g("SIM_FILAMENT TOOL=4 STATE=parked FLOW_LIMIT=%.1f" % limit)
    m.g("SA_SET_STATE TOOL=4 STATE=partial")
    _st, said = m.g("SA_LOAD TOOL=4", 1800)
    return checks, said


def sc_load_retry(m):
    """A load that fails at the nozzle recovers and retries slower.

    Path 4's nozzle passes 6 mm3/s; the fill asks the hotend's 10. Try 1
    must fail at the fill check, unload to the gate, and try 2 at 50% (5
    mm3/s) must load -- and say it only went in slowed down."""
    checks, said = _retry_setup(m, 6.0)
    if said is None:
        return checks
    al = m.query({"autoloader": ["path_states"]}).get("autoloader", {})
    checks.append(chk("try 1 fails at the nozzle and recovers",
                      "recovering: unloading path 4" in said,
                      [l for l in said.splitlines() if "Fill" in l or "recover" in l][:3]))
    checks.append(chk("loads on try 2 at 50%",
                      "loaded on try 2, at 50% speed" in said,
                      [l for l in said.splitlines() if "try" in l][:3]))
    checks.append(chk("path 4 ends loaded",
                      (al.get("path_states") or [None] * 5)[4] == "loaded",
                      "path_states %s" % al.get("path_states")))
    return checks


def sc_load_retry_gives_up(m):
    """Three failures stop the load, heater off, and the console says why.
    Path 4's nozzle passes 1.5 mm3/s: 10, 5 and 2.5 all exceed it (2.5 at
    25%% would still read 60%%, under the fill check)."""
    checks, said = _retry_setup(m, 1.5)
    if said is None:
        return checks
    hs = heater_state(m, ["extruder4"])
    al = m.query({"autoloader": ["path_states"]}).get("autoloader", {})
    checks.append(chk("stops after three tries and says so",
                      "failed to load 3 times" in said,
                      [l for l in said.splitlines() if "ERROR" in l][:2]))
    checks.append(chk("heater off", hs["extruder4"][0] == 0, "heaters %s" % hs))
    checks.append(chk("path 4 not claimed loaded",
                      (al.get("path_states") or [None] * 5)[4] != "loaded",
                      "path_states %s" % al.get("path_states")))
    return checks


def sc_park_refuses_past_sensor(m):
    """SA_PARK with the tip already past the extruder sensor must refuse
    (TODO 'Recovery from a stopped load, unload or park', not yet seen)."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st = m.query({"autoloader": ["bowden_lengths"]}).get("autoloader", {})
    bow = (st.get("bowden_lengths") or [1400] * 5)[4]
    m.g("SIM_FILAMENT TOOL=4 STATE=parked TIP=%.1f" % (bow + 5.0))
    m.g("SA_SET_STATE TOOL=4 STATE=unknown")
    m.g("SIM_TRACE ON=1")
    status_, said = m.g("SA_PARK TOOL=4", 300, expect="any")
    tr = m.trace()
    drive_moves = sum(1 for r in tr if r.get("kind") == "move")
    sim = m.query({"sa_filament_sim": ["paths"]}).get("sa_filament_sim", {})
    tip = ((sim.get("paths") or [{}] * 5)[4] or {}).get("tip")
    checks.append(chk("refuses", status_ == "error" or "refus" in said.lower()
                      or "will not" in said.lower() or "not parking" in said.lower(),
                      (said.strip().splitlines() or [""])[-1][:200]))
    checks.append(chk("the filament did not move",
                      tip is not None and abs(tip - (bow + 5.0)) < 0.5,
                      "tip %s (was %.1f)" % (tip, bow + 5.0)))
    return checks


def sc_force_clear(m):
    """SA_LOAD force-clears a piece left in the toolhead (cfcd705).

    Path 2: the new roll parked at the gate, and a piece in the toolhead from
    3mm above the toolhead sensor to the nozzle -- on that sensor, short of
    the extruder sensor. That is Branch D: entry + toolhead, no
    extruder sensor. The load must push the piece out with the new filament,
    end with the new strand at the nozzle, and call the path loaded."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    m.g("SIM_FILAMENT TOOL=2 STATE=parked REMNANT_FROM_TH=3")
    m.g("SA_SET_STATE TOOL=2 STATE=unknown")
    _st, said = m.g("SA_LOAD TOOL=2", 1800)
    sim = m.query({"sa_filament_sim": ["paths"]}).get("sa_filament_sim", {})
    p2 = (sim.get("paths") or [{}] * 3)[2] or {}
    al = m.query({"autoloader": ["path_states"]}).get("autoloader", {})
    checks.append(chk("takes the force-clear branch",
                      "Force clearing" in said,
                      [l for l in said.splitlines() if "toolhead sensor" in l][:1]))
    checks.append(chk("the piece is pushed out", p2.get("remnant") is None,
                      "remnant %s" % p2.get("remnant")))
    checks.append(chk("the new strand reaches the nozzle",
                      p2.get("tip") is not None and p2.get("tail") is None,
                      "tip %s tail %s" % (p2.get("tip"), p2.get("tail"))))
    checks.append(chk("path 2 loaded",
                      (al.get("path_states") or [None] * 3)[2] == "loaded",
                      "path_states %s" % al.get("path_states")))
    return checks


def bambu_file(name, types, used, body, temp=220):
    """A gcode file with BambuStudio's header and config block, as the real
    3dbenchy_ASA file has them (`; filament: 1` line 11, filament_type
    line 227), then *body*."""
    head = ["; HEADER_BLOCK_START", "; BambuStudio 02.09.02.62",
            "; filament: %s" % ",".join(str(u + 1) for u in used),
            "; HEADER_BLOCK_END", "", "; CONFIG_BLOCK_START"]
    head += ["; padding_%d = 0" % i for i in range(200)]
    head += ["; filament_type = %s" % ";".join(types),
             "; nozzle_temperature = %s" % ",".join([str(temp)] * len(types)),
             "; CONFIG_BLOCK_END", ""]
    return write_gcode(name, head + body)


def heating_body(temp):
    return ["M140 S60", "M104 S%d" % temp, "G90", "M83", "T0",
            "M109 S%d" % temp, "G1 X150 Y150 Z5 F6000"]


def started(m):
    st = m.query({"print_stats": ["state"], "extruder": ["target"],
                  "heater_bed": ["target"]})
    return (st.get("print_stats", {}).get("state"),
            st.get("extruder", {}).get("target"),
            st.get("heater_bed", {}).get("target"))


RESUME_SAFE = "RESUME does not drive to where the unhomed printer stood"


def check_body(temp):
    """A file body that marks its first line, heats, and cools at the end."""
    return ["SIM_MARK TEXT=file_start"] + heating_body(temp) + ["M104 S0", "M140 S0"]


def start_paused(m, fname):
    """Start *fname*; (command status, print_stats state, output)."""
    st, said = m.g("SDCARD_PRINT_FILE FILENAME=%s" % fname, 60, expect="any")
    return st, started(m)[0], said


def resume_to_end(m, said=None):
    """RESUME and wait for the print to end. *said*, a list, gets the output
    from the RESUME on."""
    m.g("RESUME", 120, expect="any")
    end = m.wait_print(("complete", "error", "cancelled", "paused"), 300)
    m.api.drain(1.5)        # the state monitor closes a dialog within 1s
    if said is not None:
        said.append("\n".join(m.api.output))
    return end


def sc_material_check(m):
    """The material check at print start PAUSES; it never fails the print.

    Mike, 2026-12-03: "a mismatch or empty channel should pause the print
    with the error on screen, i don't want it to fail the print". Begun
    unhomed, as after a restart. An ASA file on PLA must pause before its
    first line, nothing heating, the reason on screen. Then the swap in the
    pause -- unload T0 (which homes the printer), ASA, load -- and RESUME:
    it must not drive to the 0,0,0 the unhomed printer was paused at, and
    the print must finish. Also: matching families start and finish; RESUME
    at once prints as it is; an empty used tool pauses and says to load it;
    a big PrusaSlicer file is read from its tail."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    m.g("SIM_TRACE ON=1")
    bambu_file("sim_asa.gcode", ["ASA"] * 6, [0], check_body(260), 260)
    st, ps, said = start_paused(m, "sim_asa.gcode")
    _ps, ext, bed = started(m)
    checks.append(chk("ASA on PLA: the print pauses, it does not fail",
                      st == "ok" and ps == "paused",
                      "command %s, print_stats %s; %s" % (
                          st, ps, (said.strip().splitlines() or [""])[-1][:160])))
    checks.append(chk("...before its first line: nothing heats",
                      not ext and not bed, "extruder %s, bed %s" % (ext, bed)))
    d = last_dialog(said)
    line = screen_line(d)
    checks.append(chk("...with the reason on screen",
                      d is not None and any("asks for ASA and PLA is loaded" in t
                                            for t in d["texts"])
                      and line.startswith("Swap T0 to ASA, then RESUME"), d))
    checks.append(chk("the touchscreen line stands alone, under 160 characters",
                      0 < len(line) <= 160 and "RESUME" in line, line))
    checks.append(chk("the dialog offers RESUME",
                      d is not None and ("RESUME", "RESUME") in d["buttons"], d))
    if ps != "paused":
        return checks
    # The swap, in the pause. SA_UNLOAD homes the printer first.
    m.g("SA_UNLOAD TOOL=0", 900)
    m.g("SA_SET_MATERIAL TOOL=0 MATERIAL=ASA BRAND=Sim COLOR_NAME=Black "
        "COLOR_HEX=000000 LOAD_TEMP=260 UNLOAD_TEMP=250")
    m.g("SA_RESPOND VALUE=load", 900)
    m.g("SA_RESPOND VALUE=park", 600, expect="any")
    m.g("SIM_MARK TEXT=resume")
    after = []
    end = resume_to_end(m, after)
    checks.append(chk("after the swap, RESUME finishes the print",
                      end == "complete", "print_stats %s" % end))
    checks.append(chk("the dialog closes once the print is not paused",
                      "action:prompt_end" in after[0],
                      [l for l in after[0].splitlines() if "prompt" in l][:3]))
    reached, moves = moves_between(m.trace(), "resume", "file_start")
    low = [(r["x"], r["y"], r["zp"]) for r in moves if r["zp"] < 5.0]
    checks.append(chk(RESUME_SAFE, reached and not low,
                      "file reached %s; %d moves before line 1, low: %s"
                      % (reached, len(moves), low[:4])))
    bambu_file("sim_match.gcode", ["ASA", "PLA+", "PLA Matte"] + ["PLA"] * 3,
               [0, 1, 2], check_body(250))
    st, ps, said = start_paused(m, "sim_match.gcode")
    end = m.wait_print(("complete", "error", "cancelled", "paused"), 120)
    checks.append(chk("matching families: starts and completes",
                      st == "ok" and end == "complete" and "Materials match" in said,
                      "%s %s %s" % (st, end, [l for l in said.splitlines()
                                              if "SA:" in l][:1])))
    bambu_file("sim_pla.gcode", ["PLA"] * 6, [0], check_body(220))
    st, ps, said = start_paused(m, "sim_pla.gcode")
    end = resume_to_end(m) if ps == "paused" else ps
    checks.append(chk("PLA on ASA: RESUME at once prints it as it is",
                      ps == "paused" and end == "complete",
                      "paused: %s, then %s" % (ps, end)))
    m.g("SA_SET_STATE TOOL=3 STATE=empty")
    bambu_file("sim_t3.gcode", ["ASA"] + ["PLA"] * 5, [0, 3], check_body(250))
    st, ps, said = start_paused(m, "sim_t3.gcode")
    d = last_dialog(said)
    checks.append(chk("a used tool with nothing loaded pauses, saying to load it",
                      ps == "paused" and d is not None
                      and any("path 3 is not loaded" in t for t in d["texts"])
                      and screen_line(d).startswith("Load PLA on T3"),
                      "print_stats %s; %s" % (ps, d)))
    if ps == "paused":
        resume_to_end(m)
    pad = ["; pad %06d %s" % (i, "x" * 60) for i in range(9000)]   # ~640KB
    write_gcode("sim_prusa.gcode", check_body(240) + pad + [
        "; filament used [mm] = 120.5, 0.0", "; filament_type = PETG;PLA"])
    st, ps, said = start_paused(m, "sim_prusa.gcode")
    checks.append(chk("settings at the end of a big file are read",
                      ps == "paused" and "asks for PETG and ASA is loaded" in said,
                      "print_stats %s; %s" % (ps, [l for l in said.splitlines()
                                                   if "PAUSED" in l][:1])))
    if ps == "paused":
        resume_to_end(m)
    return checks


def sc_high_speed(m):
    """The high-speed switch (TODO 'A high-speed switch, and a last guide
    page'). Absent means OFF: a load's blast runs at feed_speed. Turned on,
    the next blast runs at the encoder's measured top speed. Guide page 13
    shows the state; the choice is stored in variables.cfg."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st = m.query({"autoloader": ["high_speed_moves", "blast_speed",
                                 "encoder_max_speed", "guide_pages"]}).get("autoloader", {})
    fs = st.get("blast_speed")
    checks.append(chk("absent = off, blasting at feed_speed",
                      st.get("high_speed_moves") is False and fs and fs < 100,
                      "high_speed %s blast %s (encoder max %s)"
                      % (st.get("high_speed_moves"), fs, st.get("encoder_max_speed"))))
    pages = st.get("guide_pages") or []
    last = pages[-1] if pages else {}
    checks.append(chk("guide has 13 pages, the last is Full speed, showing slow",
                      len(pages) == 13 and last.get("title") == "Full speed"
                      and "Slow" in str(last),
                      "%d pages; last %s" % (len(pages), str(last)[:160])))
    m.g("SIM_FILAMENT TOOL=4 STATE=parked")
    m.g("SA_SET_STATE TOOL=4 STATE=partial")
    _s, said = m.g("SA_LOAD TOOL=4", 1200)
    checks.append(chk("slow: the load blasts at feed_speed",
                      ("at %.0fmm/s" % fs) in said,
                      [l for l in said.splitlines() if "Blast" in l][:1]))
    m.g("SA_RESPOND VALUE=park", 600, expect="any")
    m.g("SA_HIGH_SPEED ENABLE=1")
    st = m.query({"autoloader": ["high_speed_moves", "blast_speed",
                                 "encoder_max_speed", "guide_pages"]}).get("autoloader", {})
    mx = st.get("encoder_max_speed")
    checks.append(chk("on: blast speed is the encoder's measured top",
                      st.get("high_speed_moves") is True and st.get("blast_speed") == mx,
                      "blast %s, encoder max %s" % (st.get("blast_speed"), mx)))
    last = (st.get("guide_pages") or [{}])[-1]
    checks.append(chk("page 13 now shows full speed", "Full speed" in str(last.get("status", last)),
                      str(last)[:160]))
    _s, said = m.g("SA_UNLOAD TOOL=4", 1200)
    checks.append(chk("full: the unload blasts at the measured top",
                      ("at %.0fmm/s" % mx) in said,
                      [l for l in said.splitlines() if "Blast" in l][:1]))
    vf = open(S.PD + "/config/autoloader/variables.cfg").read()
    checks.append(chk("stored in variables.cfg", "sa_high_speed_moves = True" in vf,
                      [l for l in vf.splitlines() if "high_speed" in l]))
    return checks


def sc_runout_reload(m):
    """The whole run-out recovery, as the pause message tells it.

    The flow watch pauses for T1's run-out roll. Without SA_PURGE_TAIL a
    load over the old filament fails (2026-12-03: it purged the old piece,
    which the encoder cannot see, called it 0%, and left the heater off).
    With it: purge until the extruder sensor clears, new roll in, SA_LOAD
    force-clears the rest with the new filament, RESUME, and the print
    finishes on T1 with the NEW filament feeding."""
    checks = [chk("startup", m.ready(), m.info.get("state_message", "")[:200])]
    if not m.ready():
        return checks
    checks.append(chk("home", True, home(m)))
    st, said, al = flow_print(m, ["SIM_FILAMENT TOOL=1 REMAINING=40"],
                              "sim_runout_reload.gcode")
    # Driven through the dialogs' own buttons, as the touchscreen would be:
    # each press runs exactly the gcode that button carries.
    buttons = dict((last_dialog(said) or {}).get("buttons", []))
    checks.append(chk("pauses, with a PURGE TAIL button on screen",
                      st == "paused" and buttons.get("PURGE TAIL") == "SA_PURGE_TAIL TOOL=1",
                      buttons))
    if st != "paused" or "PURGE TAIL" not in buttons:
        return checks
    _s, said = m.g(buttons["PURGE TAIL"], 1800)
    ext = m.query({"autoloader": ["extruder_filament"]}).get("autoloader", {})
    checks.append(chk("purge stops with the extruder sensor clear",
                      _s == "ok" and not (ext.get("extruder_filament") or [0, 1])[1],
                      [l for l in said.splitlines() if "SA:" in l][-1:]))
    d = last_dialog(said)
    buttons = dict((d or {}).get("buttons", []))
    checks.append(chk("then a dialog with the next step, LOAD T1",
                      buttons.get("LOAD T1") == "SA_LOAD TOOL=1"
                      and screen_line(d).startswith("Put the new roll in T1"),
                      d))
    m.g("SIM_FILAMENT TOOL=1 OLD_TO_REMNANT=1 STATE=gate")
    m.api.drain(3.0)
    _s, said = m.g(buttons.get("LOAD T1", "SA_LOAD TOOL=1"), 1800, expect="any")
    sim = m.query({"sa_filament_sim": ["paths"]}).get("sa_filament_sim", {})
    p1 = (sim.get("paths") or [{}] * 2)[1] or {}
    checks.append(chk("the load force-clears the old column with the new roll",
                      "Force clearing" in said and p1.get("remnant") is None
                      and p1.get("tip") is not None and p1.get("tip") > 1000,
                      "%s; path %s" % ([l for l in said.splitlines()
                                        if "ERROR" in l][:1], p1)))
    m.g("SA_RESPOND VALUE=park", 600, expect="any")
    pulses0 = p1.get("pulses") or 0
    m.api.output = []
    m.g("RESUME", 120, expect="any")
    end = m.wait_print(("complete", "error", "cancelled", "paused"), 600)
    m.api.drain(1.0)
    said = "\n".join(m.api.output)
    sim = m.query({"sa_filament_sim": ["paths"]}).get("sa_filament_sim", {})
    p1 = (sim.get("paths") or [{}] * 2)[1] or {}
    checks.append(chk("the print finishes", end == "complete",
                      "print_stats %s; %s" % (end, [l for l in said.splitlines()
                                                   if "FLOW" in l or "PAUSED" in l][:2])))
    checks.append(chk("the new filament feeds T1 (its encoder counts again)",
                      (p1.get("pulses") or 0) > pulses0,
                      "encoder pulses %s -> %s" % (pulses0, p1.get("pulses"))))
    return checks


def mutate_cfg(rel, old, new):
    """A config edit for a negative control: the check must catch it."""
    def fn(cfgdir):
        p = os.path.join(cfgdir, rel)
        s = open(p).read()
        if old not in s:
            raise RuntimeError("negative control: %r not in %s" % (old, rel))
        open(p, "w").write(s.replace(old, new, 1))
    return fn


def negative(base_fn, must_fail, mutation):
    """Run *base_fn* on a deliberately broken config and pass only if the
    named check FAILS -- proof the check can see the fault it exists for."""
    def fn(m):
        checks = base_fn(m)
        hit = [c for c in checks if c["check"] == must_fail]
        ok = bool(hit) and hit[0]["outcome"] == "FAIL"
        return [chk("control: '%s' catches it" % must_fail, ok,
                    hit[0]["detail"] if hit else "check missing")]
    fn.__doc__ = "Negative control for %s." % base_fn.__name__
    fn.mutation = mutation
    return fn


def negative_code(base_fn, must_fail, patches):
    """As negative(), for a fix in the Python: the candidate tree with
    *patches* ((file, old, new) replacements) undoing it."""
    fn = negative(base_fn, must_fail, None)
    fn.tree_patch = patches
    return fn


WIPE_CALL = "      STOP_TOOL_PROBE_CRASH_DETECTION\n      _WIPE_NOZZLE\n"
CLEAN_APPROACH = "    G0 X80 Y350 F5000   ; approach brush\n"

# Trees from before a fix, by commit, so they stay put as printer-dev moves.
# 8cec081: printer-dev before the emulator work was merged (2026-12-03).
# b8fdaf4: printer-dev with it, the material check still refusing the print.
PRE_EMULATOR = "8cec081"
REFUSING_CHECK = "b8fdaf4"

SCENARIOS = {
    # (variant, ref, expect): expect "pass", or "bug" for a tree from before
    # a fix -- that run passes when it reproduces the fault.
    "pause_load": (sc_pause_load, [("candidate", None, "pass"),
                                   ("baseline", "85abd99^", "bug")]),
    "clean_nozzle": (sc_clean_nozzle, [("candidate", None, "pass"),
                                       ("baseline", PRE_EMULATOR, "bug")]),
    # The fault withdrawn on 2026-12-03: the wipe dropping to a brush height.
    "clean_nozzle_neg_z_move": (negative(
        sc_clean_nozzle, "the wipe is at load_park_z, with no Z move",
        mutate_cfg("autoloader/macros.cfg", CLEAN_APPROACH,
                   CLEAN_APPROACH + "    G0 Z10 F1500\n")),
        [("candidate", None, "pass")]),
    "high_speed": (sc_high_speed, [("candidate", None, "pass")]),
    "material_check": (sc_material_check, [("candidate", None, "pass"),
                                           ("baseline", REFUSING_CHECK, "bug")]),
    # Without the resume fix: after a swap in a pause made before line 1,
    # RESUME drives back to the 0,0,0 the unhomed printer was paused at.
    "material_check_neg_resume": (negative_code(
        sc_material_check, RESUME_SAFE,
        [("klipper/extras/autoloader.py",
          "            self._before_resume()\n", "")]),
        [("candidate", None, "pass")]),
    "force_clear": (sc_force_clear, [("candidate", None, "pass")]),
    "load_retry": (sc_load_retry, [("candidate", None, "pass")]),
    "load_retry_gives_up": (sc_load_retry_gives_up, [("candidate", None, "pass")]),
    "park_refuses_past_sensor": (sc_park_refuses_past_sensor,
                                 [("candidate", None, "pass")]),
    "runout_reload": (sc_runout_reload, [("candidate", None, "pass")]),
    "flow_healthy": (sc_flow_healthy, [("candidate", None, "pass")]),
    "flow_slip": (sc_flow_slip, [("candidate", None, "pass"),
                                 ("baseline", PRE_EMULATOR, "bug")]),
    "flow_runout": (sc_flow_runout, [("candidate", None, "pass"),
                                     ("baseline", REFUSING_CHECK, "bug")]),
    "pause_dialogs": (sc_pause_dialogs, [("candidate", None, "pass"),
                                         ("baseline", PRE_EMULATOR, "bug")]),
    "pickup_wipe": (sc_pickup_wipe, [("candidate", None, "pass")]),
    # The pickup wipe as first installed: down to Z10 at the brush.
    "pickup_wipe_neg_z_move": (negative(
        sc_pickup_wipe, "the wipe is at max_z (540), with no Z move",
        mutate_cfg("Toolchanger/toolchanger.cfg", WIPE_CALL,
                   "      STOP_TOOL_PROBE_CRASH_DETECTION\n"
                   "      G0 Z{10 + tool.gcode_z_offset|float} F{fast}\n"
                   "      _WIPE_NOZZLE\n")),
        [("candidate", None, "pass")]),
    # The second version: brushing at the pickup height, 554-555, above the
    # 540 a nozzle cleaning can be done at.
    "pickup_wipe_neg_too_high": (negative(
        sc_pickup_wipe, "the wipe is at max_z (540), with no Z move",
        mutate_cfg("Toolchanger/toolchanger.cfg",
                   "      G0 Z{wipe_z} F{fast}\n", "")),
        [("candidate", None, "pass")]),
    # No pad: the ride down happens beside the brush instead.
    "pickup_wipe_neg_no_pad": (negative(
        sc_pickup_wipe, "rides down on the cooling pad after the wipe",
        mutate_cfg("Toolchanger/toolchanger.cfg",
                   "        PARK_ON_COOLING_PAD\n", "")),
        [("candidate", None, "pass")]),
    "pickup_wipe_neg_crash_on": (negative(
        sc_pickup_wipe, "crash detection off in the bristles",
        mutate_cfg("Toolchanger/toolchanger.cfg", WIPE_CALL,
                   "      _WIPE_NOZZLE\n")),
        [("candidate", None, "pass")]),
}


def run_scenario(name, variant, ref, expect="pass"):
    fn = SCENARIOS[name][0]
    tree = tree_for(variant, ref or "origin/printer-dev")
    if getattr(fn, "tree_patch", None):
        tree = patched_tree(tree, fn.tree_patch, name)
    tag = "%s__%s" % (name, variant if variant in ("candidate",) else tree)
    outdir = os.path.join(RESULTS, "sim", tag)
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir, exist_ok=True)   # a bind-mounted dir can refuse rmtree
    print("\n--- sim %s" % tag, flush=True)
    res = {"scenario": name, "variant": variant, "tree": tree,
           "expect": expect, "doc": (fn.__doc__ or "").strip()}
    m = None
    try:
        m = Machine(tag, tree, getattr(fn, "mutation", None))
        res["checks"] = fn(m)
        res["steps"] = m.steps
    except Exception as e:  # noqa: BLE001 -- recorded, the run goes on
        import traceback
        res["runner_error"] = traceback.format_exc()
        print("    runner error: %r" % e, flush=True)
    finally:
        if m is not None:
            m.close(outdir)
    text = open(os.path.join(outdir, "klippy.log"), errors="replace").read() \
        if os.path.exists(os.path.join(outdir, "klippy.log")) else ""
    res["log_problems"] = S.log_problems(text)
    for c in res.get("checks", []):
        print("    %-5s %s  -> %s" % (c["outcome"], c["check"],
                                      str(c["detail"])[:160]), flush=True)
    bad_steps = [s for s in res.get("steps", []) if s["outcome"] != "PASS"]
    for s in bad_steps:
        print("    step %-5s %s -> %s" % (s["outcome"], s["cmd"][:60],
                                         (s.get("error") or "")[:120]), flush=True)
    if res["log_problems"]:
        print("    log problems: %d (first: %s)" % (
            len(res["log_problems"]), res["log_problems"][0][:200]), flush=True)
    with open(os.path.join(outdir, "result.json"), "w") as f:
        json.dump(res, f, indent=2)
    clean = not res.get("runner_error") and not res["log_problems"]
    all_pass = all(c["outcome"] == "PASS" for c in res.get("checks", []))
    ok = clean and (all_pass if expect == "pass" else not all_pass)
    res["ok"] = ok
    print("    => %s (%s)" % ("OK" if ok else "NOT OK",
          "all checks pass" if expect == "pass" else
          "the tree from before the fix reproduces the fault"), flush=True)
    with open(os.path.join(outdir, "result.json"), "w") as f:
        json.dump(res, f, indent=2)
    return ok, res


def summary():
    rows = []
    base = os.path.join(RESULTS, "sim")
    for tag in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        p = os.path.join(base, tag, "result.json")
        if not os.path.exists(p):
            continue
        r = json.load(open(p))
        cs = r.get("checks", [])
        npass = sum(c["outcome"] == "PASS" for c in cs)
        rows.append("| %s | %s | %s | %s | %d/%d | %s |" % (
            r["scenario"], r["tree"], r.get("expect", "pass"),
            "OK" if r.get("ok") else "NOT OK", npass, len(cs),
            "; ".join(c["check"] for c in cs if c["outcome"] != "PASS")
            or ("runner error" if r.get("runner_error") else "")))
    with open(os.path.join(base, "summary.md"), "w") as f:
        f.write("| scenario | tree | expect | result | checks pass | failing |\n"
                "|---|---|---|---|---|---|\n")
        f.write("\n".join(rows) + "\n")


def main(names):
    rc = 0
    for name, (fn, variants) in SCENARIOS.items():
        if names and name not in names:
            continue
        for variant, ref, expect in variants:
            ok, _r = run_scenario(name, variant, ref, expect)
            rc |= 0 if ok else 1
    summary()
    return rc


if __name__ == "__main__":
    sys.exit(main([n for a in sys.argv[1:] for n in a.split(",") if n]))
