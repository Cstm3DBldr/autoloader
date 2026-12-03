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
FIL = 2.405      # mm2, 1.75mm filament


# ── trees ────────────────────────────────────────────────────────────────────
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
    """Contiguous runs of moves inside the brush, with tool and lowest z."""
    runs, cur = [], None
    for m in trace:
        if m.get("kind") != "move":
            continue
        if m["brush"]:
            if cur is None:
                cur = {"tool": m["tool"], "zmin": m["zp"], "moves": 0,
                       "crash_active": False}
            cur["moves"] += 1
            cur["zmin"] = min(cur["zmin"], m["zp"])
            cur["crash_active"] |= bool(m["crash"])
        elif cur is not None:
            runs.append(cur)
            cur = None
    if cur:
        runs.append(cur)
    return runs


# ── scenarios ────────────────────────────────────────────────────────────────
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

    The part stands UNDER the route from the brush back to the print
    (X60-100, Y260-300) and is 12mm tall at the first change -- taller than
    the brush -- so a wipe that left the brush at bristle height would pass
    through it. Proves from the move record: every hot pickup wipes at the
    brush height, crash detection is never active while the nozzle is in the
    bristles, no travel goes below printed material, and a cold pickup does
    not wipe."""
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
    brush_z = 10.0
    hot = [v for v in visits if v["tool"] in (0, 1)]
    checks.append(chk("each hot pickup wipes at the brush",
                      len(hot) >= 2 and all(abs(v["zmin"] - brush_z) < 0.15 for v in hot),
                      "visits %s; changes %s" % (visits, changes)))
    checks.append(chk("cold pickup (T2) does not wipe",
                      not any(v["tool"] == 2 for v in visits),
                      "T2 visits %s" % [v for v in visits if v["tool"] == 2]))
    taps = [e for e in tr if e.get("kind") == "event"
            and e.get("name") == "tap_pressed" and e.get("crash_active")]
    checks.append(chk("crash detection off in the bristles", not taps,
                      "%d presses with crash detection on" % len(taps)))
    hits = collisions(tr)
    checks.append(chk("no travel through printed material", not hits,
                      "%d: %s" % (len(hits), hits[:5])))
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


WIPE_CLIMB = "      G0 Z{clear_z} F{fast}\n"
WIPE_STOP = "      STOP_TOOL_PROBE_CRASH_DETECTION\n      G0 Z{brush_z}"

SCENARIOS = {
    "pickup_wipe": (sc_pickup_wipe, [("candidate", None)]),
    "pickup_wipe_neg_no_climb": (negative(
        sc_pickup_wipe, "no travel through printed material",
        mutate_cfg("Toolchanger/toolchanger.cfg", WIPE_CLIMB, "")),
        [("candidate", None)]),
    "pickup_wipe_neg_crash_on": (negative(
        sc_pickup_wipe, "crash detection off in the bristles",
        mutate_cfg("Toolchanger/toolchanger.cfg", WIPE_STOP,
                   "      G0 Z{brush_z}")),
        [("candidate", None)]),
}


def run_scenario(name, variant, ref):
    fn = SCENARIOS[name][0]
    tree = tree_for(variant, ref or "origin/printer-dev")
    tag = "%s__%s" % (name, variant if variant == "candidate" else tree)
    outdir = os.path.join(RESULTS, "sim", tag)
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir, exist_ok=True)   # a bind-mounted dir can refuse rmtree
    print("\n--- sim %s" % tag, flush=True)
    res = {"scenario": name, "variant": variant, "tree": tree,
           "doc": (fn.__doc__ or "").strip()}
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
    ok = (not res.get("runner_error") and not res["log_problems"]
          and all(c["outcome"] == "PASS" for c in res.get("checks", [])))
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
        rows.append("| %s | %s | %d/%d | %s |" % (
            r["scenario"], r["tree"], npass, len(cs),
            "; ".join(c["check"] for c in cs if c["outcome"] != "PASS")
            or ("runner error" if r.get("runner_error") else "")))
    with open(os.path.join(base, "summary.md"), "w") as f:
        f.write("| scenario | tree | checks | failing |\n|---|---|---|---|\n")
        f.write("\n".join(rows) + "\n")


def main(names):
    rc = 0
    for name, (fn, variants) in SCENARIOS.items():
        if names and name not in names:
            continue
        for variant, ref in variants:
            ok, _r = run_scenario(name, variant, ref)
            rc |= 0 if ok else 1
    summary()
    return rc


if __name__ == "__main__":
    sys.exit(main([n for a in sys.argv[1:] for n in a.split(",") if n]))
