#!/usr/bin/env python3
"""Scenario runner for the printer-software update test (in the container).

    scenarios.py klipper [name ...]
    scenarios.py moonraker [name ...]
    scenarios.py ks [name ...]

Every result lands in $RESULTS as JSON plus a log directory, and summary.py
turns them into the tables the report quotes. Nothing here interprets a
result as a pass unless the run produced it.
"""
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time

E = os.environ
HERE = E["HERE"]
WORK = E["WORK"]
RESULTS = E["RESULTS"]
DICTS = E["DICTS"]
WT = E["WT"]
sys.path.insert(0, os.path.join(HERE, "lib"))
from klippy_api import KlippyAPI  # noqa: E402

HOME = "/home/pi"
PD = HOME + "/printer_data"
UDS = PD + "/comms/klippy.sock"

K_CUR, K_TGT, K_MAS = E["KLIPPER_CURRENT"], E["KLIPPER_TARGET"], E["KLIPPER_MASTER"]
TC_CUR, TC_TGT = E["TOOLCHANGER_CURRENT"], E["TOOLCHANGER_TARGET"]


def short(rev):
    return rev[:12] if rev else "none"


def wt(repo, rev):
    return os.path.join(WT, "%s-%s" % (repo, rev[:12]))


def bash_fn(fn, *args):
    r = subprocess.run(["bash", "-c", '%s "$@"' % fn, "_"] + list(args),
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("%s %s failed:\n%s%s" % (fn, args, r.stdout, r.stderr))
    return r.stdout.strip().splitlines()[-1]


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


# ── MCU dictionaries ─────────────────────────────────────────────────────────
MCUS = ["mcu", "autoloader", "et0", "et1", "et2", "et3", "et4", "et5"]
PROFILE = {"mcu": "manta_m8p_h723", "autoloader": "mmb_can_g0b1"}


def firmware(spec):
    """{mcu name: dict path} for 'flashed' (what the Voron's boards run) or
    a Klipper revision (every board reflashed to it)."""
    out = {}
    for m in MCUS:
        prof = PROFILE.get(m, "ebb36_g0b1")
        if spec == "flashed":
            rev = {"mcu": E["FW_MCU"], "autoloader": E["FW_AUTOLOADER"],
                   "et4": E["FW_ET4_5"], "et5": E["FW_ET4_5"]}.get(m, E["FW_ET0_3"])
        else:
            rev = spec
        out[m] = os.path.join(DICTS, "%s-%s.dict" % (rev[:12], prof))
    return out


# ── printer_data: the Voron's config, adapted only where the test forces it ──
# Each adaptation is listed here and nowhere else, with the reason, so the
# report can quote exactly what differs from the printer.
ADAPTATIONS = [
    ("printer.cfg: [include sa_update_test.cfg], which holds [sa_testkit]",
     "test-only extra (lib/sa_testkit.py): models the selector endstop, the "
     "docked tool probes and the heaters, injects sensor states, runs the "
     "drive_to_sensor and save_variables race checks"),
    ("canbus_stats polling switched off (by sa_testkit)",
     "batch mode answers its query with zeros, which Klipper b13ae529a and "
     "later cannot encode as a canbus_bus_state; klippy exits"),
    ("klippy venv gets numpy==1.23.4 (envs/klippy-env-extras.txt)",
     "the Voron's klippy-env has it; Klipper's requirements file does not"),
    ("no-toolchanger scenario only: toolchanger, tool, tool_probe*, "
     "tools_calibrate, rounded_path, probe, quad_gantry_level, bed_mesh, "
     "homing_override, resonance_tester removed, with macros that rename "
     "their commands; the opt-in LED macros (autoloader/leds/, they read "
     "tool_probe_endstop) not included; stepper_z endstop -> PF2",
     "so the autoloader can run on a Klipper the toolchanger cannot"),
]


def extract_config(pd):
    shutil.rmtree(pd, ignore_errors=True)
    os.makedirs(pd)
    with tarfile.open(os.path.join(HERE, ".cache/printer/config.tgz")) as t:
        t.extractall(pd)
    for d in ("gcodes", "logs", "database", "comms", "systemd", "certs"):
        os.makedirs(os.path.join(pd, d), exist_ok=True)


AUTOSAVE = "#*# <---------------------- SAVE_CONFIG ---------------------->"


def add_test_include(cfgdir, extra=""):
    with open(os.path.join(cfgdir, "sa_update_test.cfg"), "w") as f:
        f.write("# Added by tests/update_compat -- not on the printer.\n"
                "[sa_testkit]\n" + extra)
    p = os.path.join(cfgdir, "printer.cfg")
    s = open(p).read()
    inc = "[include sa_update_test.cfg]\n"
    if AUTOSAVE in s:
        s = s.replace(AUTOSAVE, inc + "\n" + AUTOSAVE, 1)
    else:
        s += "\n" + inc
    open(p, "w").write(s)


# The no-toolchanger config: the Voron's config with everything that needs
# klipper-toolchanger removed, so the autoloader can be run on a Klipper the
# toolchanger cannot. Sections are dropped by name; nothing else is edited
# except stepper_z's endstop (it named the toolchanger's probe).
TOOLCHANGER_SECTIONS = re.compile(
    r"^(toolchanger|tool |tool_probe|tool_probe_endstop|tools_calibrate|"
    r"rounded_path|probe$|quad_gantry_level|bed_mesh|homing_override|"
    r"resonance_tester)")


def flatten(path, skip=None):
    out = []
    base = os.path.dirname(path)
    for line in open(path):
        m = re.match(r"^\[include\s+(.+?)\s*\]", line)
        if m:
            for inc in sorted(glob.glob(os.path.join(base, m.group(1)))):
                if skip and skip.search(inc):
                    out.append("# sa_update_test: not included: %s\n" % inc)
                    continue
                out.extend(flatten(inc, skip))
            continue
        out.append(line if line.endswith("\n") else line + "\n")
    return out


def strip_toolchanger(cfgdir):
    # The Voron's LED macros (opt-in, autoloader/leds/) read
    # printer.tool_probe_endstop, so they go with the toolchanger.
    lines = flatten(os.path.join(cfgdir, "printer.cfg"),
                    skip=re.compile(r"/autoloader/leds/"))
    # Split into (header name, lines); the autosave block's "#*# [x]" headers
    # count as sections too, so a dropped module's saved values go with it.
    sections, in_auto = [[None, []]], False
    for line in lines:
        if line.startswith(AUTOSAVE):
            in_auto = True
            sections.append([None, [line]])
            continue
        body = line[4:] if in_auto and line.startswith("#*# ") else line
        m = re.match(r"^\[([^\]]+)\]", body)
        if m:
            sections.append([m.group(1).strip(), [line]])
        else:
            sections[-1][1].append(line)
    # A macro that renames a command one of the dropped modules registers
    # (rename_existing) fails at startup once that command is gone.
    renamed_gone = re.compile(r"^(BED_MESH_|QUAD_GANTRY_LEVEL|PROBE|QUERY_PROBE|"
                              r"SHAPER_CALIBRATE|TEST_RESONANCES)", re.I)
    keep, dropped = [], []
    for name, body in sections:
        drop = bool(name) and bool(TOOLCHANGER_SECTIONS.match(name))
        if (name and name.startswith("gcode_macro ")
                and any(l.strip().startswith("rename_existing") for l in body)
                and renamed_gone.match(name.split(None, 1)[1])):
            drop = True
        if drop:
            dropped.append(name)
            continue
        for line in body:
            if re.match(r"^\s*endstop_pin:\s*probe:z_virtual_endstop", line):
                line = ("endstop_pin: ^PF2   # sa_update_test: was probe:z_virtual_endstop\n"
                        "position_endstop: 0\n")
            keep.append(line)
    open(os.path.join(cfgdir, "printer.cfg"), "w").writelines(keep)
    return dropped


# ── Klipper ──────────────────────────────────────────────────────────────────
def prepare_klipper(run_dir, rev, tc_rev, variant):
    kdir = os.path.join(run_dir, "klipper")
    src = wt("klipper", rev)
    venv = bash_fn("venv_for", "klippy-" + short(rev),
                   os.path.join(src, "scripts/klippy-requirements.txt"),
                   os.path.join(HERE, "envs/klippy-env-extras.txt"))
    # Build chelper once per revision, in the cached tree, so every copy
    # inherits an up-to-date c_helper.so instead of compiling its own.
    run([venv + "/bin/python", "-c", "import chelper; chelper.get_ffi()"],
        cwd=os.path.join(src, "klippy"), stdout=subprocess.DEVNULL)
    run(["rsync", "-a", "--delete", "--exclude", "out", src + "/", kdir + "/"])
    extras = os.path.join(kdir, "klippy/extras")
    if tc_rev:
        for f in glob.glob(os.path.join(wt("klipper-toolchanger", tc_rev),
                                        "klipper/extras/*.py")):
            os.symlink(f, os.path.join(extras, os.path.basename(f)))
    al = os.path.join(WORK, "autoloader-" + variant, "klipper/extras")
    for f in glob.glob(al + "/autoloader.py") + glob.glob(al + "/sa_*.py"):
        os.symlink(f, os.path.join(extras, os.path.basename(f)))
    os.symlink(os.path.join(HERE, "lib/sa_testkit.py"),
               os.path.join(extras, "sa_testkit.py"))
    return kdir, venv


def point_home(run_dir, variant):
    os.makedirs(HOME, exist_ok=True)
    for name, target in (("printer_data", os.path.join(run_dir, "printer_data")),
                         ("autoloader", os.path.join(WORK, "autoloader-" + variant)),
                         ("klipper", os.path.join(run_dir, "klipper"))):
        link = os.path.join(HOME, name)
        if os.path.islink(link) or os.path.exists(link):
            os.remove(link)
        os.symlink(target, link)


def start_klippy(run_dir, kdir, venv, fw):
    log = PD + "/logs/klippy.log"
    if os.path.exists(UDS):
        os.remove(UDS)
    args = [venv + "/bin/python", kdir + "/klippy/klippy.py",
            PD + "/config/printer.cfg", "-a", UDS, "-l", log,
            "-o", "/dev/null", "-I", os.path.join(run_dir, "printer_tty")]
    for m, path in fw.items():
        args += ["-d", path if m == "mcu" else "%s=%s" % (m, path)]
    env = dict(os.environ, HOME=HOME)
    out = open(os.path.join(run_dir, "klippy.stdout"), "w")
    return subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT,
                            env=env, cwd=HOME, start_new_session=True)


def stop(proc):
    if proc and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)


def wait_state(api, timeout=120.):
    deadline = time.time() + timeout
    info = {}
    while time.time() < deadline:
        info = api.info()
        if info.get("state") in ("ready", "error", "shutdown"):
            return info
        time.sleep(0.5)
    return info


PROBLEM = re.compile(r"Traceback|Internal error|Unhandled exception|"
                     r"Exception in |stepcompress|Timer too close|"
                     r"Transition to shutdown|MCU '.*' shutdown|"
                     r"Error during homing")


def log_problems(text):
    """Lines (with a traceback's following lines) that signal a fault."""
    lines = text.splitlines()
    found, i = [], 0
    while i < len(lines):
        if PROBLEM.search(lines[i]):
            block = [lines[i]]
            j = i + 1
            while j < len(lines) and j < i + 25 and (
                    lines[j].startswith((" ", "\t")) or
                    re.match(r"^\w+(\.\w+)*(Error|Exception)\b", lines[j])):
                block.append(lines[j])
                j += 1
            found.append("\n".join(block))
            i = j
        else:
            i += 1
    return found


def registered_by_source(variant):
    src = open(os.path.join(WORK, "autoloader-" + variant,
                            "klipper/extras/autoloader.py")).read()
    return sorted(set(re.findall(r"\(\s*'(SA_[A-Z_]+)',\s*\n\s*self\._cmd_", src)))


# A step: (gcode, expect, timeout[, says]). expect: ok | refuse | any.
#   ok      must complete without an error
#   refuse  must fail with a clean G-code error (the hardware is not there)
#   any     either, as long as nothing crashed
#   says    text that must appear in the command's output or error -- proof
#           the intended branch ran, since several commands decline politely
#           (respond_info and return) rather than raising
# Whatever the expectation, a traceback, a shutdown or a hang fails the step.
# "{STOP}" in says is replaced by the STOP_ON_ENDSTOP form this
# Klipper/variant pair should use.
SMOKE = [
    ("SA_STATUS", "ok", 30),
    ("SA_GUIDE OPEN=1", "ok", 30),
    ("SA_HOME", "ok", 60, "Selector homed"),
    ("SA_SELECT TOOL=3", "ok", 60),
    ("SA_TESTKIT_STOP_FORM", "ok", 10, "form = {STOP}"),
    ("check:deprecations", None, None),
]

PROMPT = "prompt_show"
FULL = [
    ("SA_STATUS", "ok", 30, "Autoloader Status"),
    ("SA_GUIDE OPEN=1", "ok", 30),
    ("SA_GUIDE STEP=3", "ok", 30),
    ("SA_GUIDE OPEN=0", "ok", 30),
    ('SA_SET_MATERIAL TOOL=3 MATERIAL=PLA BRAND="Test Brand" LINE=Basic '
     'COLOR_NAME="Test Red" COLOR_HEX=FF0000 LOAD_TEMP=210 UNLOAD_TEMP=190 '
     'PURGE_SPEED=5 PURGE_LENGTH=30', "ok", 30, "Path 3 profile set"),
    ("check:material", None, None),
    ("check:heaters", None, None),
    ("SA_RESTORE_PROFILE TOOL=3", "any", 30, "already carries a profile"),
    ("SA_SET_STATE TOOL=4 STATE=empty", "ok", 30),
    ("SA_SET_STATE TOOL=4 STATE=low", "any", 30, "Only a loaded path can run low"),
    ("SA_ENCODER_QUERY", "ok", 30),
    ("SA_ENCODER_QUERY TOOL=0 RESET=1", "ok", 30),
    ("SA_ENCODER_WATCH TOOL=0 DURATION=1 INTERVAL=0.5", "ok", 30),
    ("SA_SET_CONFIG PARAM=feed_speed VALUE=50", "ok", 30),
    ("SA_SET_DIRECTION MOTOR=drive INVERT=0", "ok", 30),
    ("SA_ENGAGE", "ok", 60),
    ("SA_DISENGAGE", "ok", 60),
    ("SA_BUZZ_DRIVE", "ok", 60),
    ("SA_BUZZ_SELECTOR", "ok", 60),
    ("SA_TEST_ENDSTOP DURATION=2 INTERVAL=0.3", "any", 30),
    ("SA_HOME", "ok", 60, "Selector homed"),
    ("SA_TESTKIT_STOP_FORM", "ok", 10, "form = {STOP}"),
    ("check:deprecations", None, None),
    ("SA_SELECT TOOL=3", "ok", 60),
    ("SA_SELECT TOOL=0", "ok", 60),
    ("SA_TESTKIT_DRIVE_TO_SENSOR TOOL=0 DIST=40 SPEED=50", "ok", 60,
     "then two drive moves ok"),
    ("SA_PARK TOOL=4", "any", 60, "nothing to park"),
    ("SA_LOAD TOOL=4", "any", 60, "No filament on path 4"),
    ("SA_FORM_TIP TOOL=4", "any", 60, "nothing to load or form"),
    ("SA_RECOVER TOOL=4", "refuse", 60, "nothing at the entry sensor"),
    ("SA_UNLOAD TOOL=4", "any", 90),
    ("SA_CALIBRATE_SERVO", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_BUZZ_CHECK MOTOR=drive", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_TEST_ENTRY_SENSORS TOOL=0", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_TEST_TOOLHEAD_SENSORS TOOL=0", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_CALIBRATE_DRIVE", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_CALIBRATE_ENCODER TOOL=0", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_VERIFY_FEED TOOL=0", "any", 60, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("SA_CALIBRATE_SELECTOR", "any", 120, PROMPT),
    ("SA_RESPOND VALUE=abort", "any", 30),
    ("check:deprecations", None, None),
    ("SA_CALIBRATE_BOWDEN TOOL=0", "any", 120, "No filament at entry"),
    ("SA_TESTKIT_SENSOR NAME=entry_sensor_2 PRESENT=1", "ok", 30),
    ("wait:8", None, None),
    ("SA_STATUS", "ok", 30),
    ("SA_TESTKIT_SENSOR NAME=entry_sensor_2 PRESENT=0", "ok", 30),
    ("wait:4", None, None),
    ("SA_TESTKIT_RACE", "ok", 30, "race OK"),
    ("SA_STATUS", "ok", 30),
]


def check_material(api):
    st = api.query({"autoloader": ["path_materials", "path_brands",
                                   "path_color_hexes"]}).get("autoloader", {})
    vf = open(PD + "/config/autoloader/variables.cfg").read()
    ok = ((st.get("path_materials") or [None] * 4)[3] == "PLA"
          and (st.get("path_color_hexes") or [None] * 4)[3] == "FF0000"
          and "sa_material_3 = 'PLA'" in vf)
    return ok, "status %s / variables.cfg %s" % (
        (st.get("path_materials") or [None] * 4)[3],
        "has sa_material_3 = 'PLA'" if "sa_material_3 = 'PLA'" in vf else "missing")


def check_heaters(api):
    """The testkit's heater model: every heater off reads 25C. Checked rather
    than assumed, because nothing else here would notice if it did not."""
    st = api.query({"extruder": ["temperature", "target"],
                    "heater_bed": ["temperature", "target"]})
    temps = {k: round(v.get("temperature", -1), 1) for k, v in st.items()}
    ok = bool(temps) and all(abs(t - 25.0) < 1.0 for t in temps.values())
    return ok, "heater temperatures %s (model: 25C when off)" % temps


def check_deprecations(api, ctx):
    """STOP_ON_ENDSTOP deprecations Klipper has recorded so far.

    The candidate must never trip one; the baseline trips one on a Klipper
    past 5a877d72, which is the point of the comparison."""
    cf = api.query({"configfile": ["warnings"]}).get("configfile", {})
    hits = [w for w in cf.get("warnings", [])
            if "STOP_ON_ENDSTOP" in json.dumps(w)]
    if ctx["variant"] == "candidate":
        return not hits, "STOP_ON_ENDSTOP deprecations: %d" % len(hits)
    return True, "STOP_ON_ENDSTOP deprecations: %d (baseline, recorded)" % len(hits)


def run_steps(api, steps, logpath, restart, ctx):
    results = []
    for step in steps:
        cmd, expect, timeout = step[:3]
        says = step[3].replace("{STOP}", ctx["stop_form"]) if len(step) > 3 else None
        if cmd.startswith("wait:"):
            api.drain(float(cmd[5:]))
            continue
        if cmd.startswith("check:"):
            fn = {"material": lambda a: check_material(a),
                  "heaters": lambda a: check_heaters(a),
                  "deprecations": lambda a: check_deprecations(a, ctx)}[cmd[6:]]
            ok, detail = fn(api)
            results.append({"cmd": cmd, "expect": "ok",
                            "outcome": "PASS" if ok else "FAIL",
                            "detail": detail})
            continue
        before = os.path.getsize(logpath)
        api.output = []
        t0 = time.time()
        status, msg = api.gcode(cmd, timeout)
        dt = time.time() - t0
        api.drain(0.3)
        with open(logpath, errors="replace") as f:
            f.seek(before)
            newlog = f.read()
        probs = log_problems(newlog)
        info = api.info() if status != "timeout" else {}
        state = info.get("state")
        if status == "timeout":
            outcome = "HANG"
        elif probs or state not in ("ready",):
            outcome = "CRASH"
        elif expect == "ok":
            outcome = "PASS" if status == "ok" else "FAIL"
        elif expect == "refuse":
            outcome = "PASS" if status == "error" else "FAIL"
        else:
            outcome = "PASS"
        said = "\n".join(api.output) + "\n" + (msg if status == "error" else "")
        if outcome == "PASS" and says and says not in said:
            outcome = "FAIL"
        results.append({
            "cmd": cmd, "expect": expect, "says": says, "outcome": outcome,
            "result": status, "error": msg if status == "error" else None,
            "seconds": round(dt, 2), "state": state,
            "output": api.output[-12:], "log_problems": probs,
        })
        if outcome in ("HANG", "CRASH"):
            api = restart()
            if api is None:
                break
    return results, api


KLIPPER_SCENARIOS = [
    # name, klipper, toolchanger, firmware, config, variants, suite, purpose
    ("current", K_CUR, TC_CUR, "flashed", "printer", ["baseline", "candidate"],
     "full", "what the Voron runs today"),
    ("current+toolchanger-target", K_CUR, TC_TGT, "flashed", "printer",
     ["candidate"], "smoke", "toolchanger updated before Klipper"),
    ("target+toolchanger-current", K_TGT, TC_CUR, K_TGT, "printer",
     ["candidate"], "smoke", "Klipper updated before the toolchanger"),
    ("target-not-reflashed", K_TGT, TC_TGT, "flashed", "printer",
     ["candidate"], "smoke", "Klipper updated, boards left on their firmware"),
    ("target", K_TGT, TC_TGT, K_TGT, "printer", ["baseline", "candidate"],
     "full", "the update"),
    ("master", K_MAS, TC_TGT, K_MAS, "printer", ["candidate"], "smoke",
     "forward check: Klipper master with the toolchanger"),
    ("master-no-toolchanger", K_MAS, None, K_MAS, "no-toolchanger",
     ["baseline", "candidate"], "full",
     "forward check: the autoloader alone on Klipper master"),
]


def klipper_scenario(sc, variant):
    name, rev, tc, fwspec, cfgkind, _v, suite, purpose = sc
    tag = "%s__%s" % (name, variant)
    run_dir = os.path.join(WORK, "run", tag)
    shutil.rmtree(run_dir, ignore_errors=True)
    os.makedirs(run_dir)
    res = {"scenario": name, "variant": variant, "purpose": purpose,
           "klipper": rev, "toolchanger": tc, "firmware": fwspec,
           "config": cfgkind, "suite": suite,
           "autoloader": open(os.path.join(WORK, "autoloader-baseline/.rev")).read().strip()
           if variant == "baseline" else "working tree"}
    print("\n--- klipper %s (%s): %s" % (tag, suite, purpose), flush=True)
    pd = os.path.join(run_dir, "printer_data")
    extract_config(pd)
    cfgdir = os.path.join(pd, "config")
    if cfgkind == "no-toolchanger":
        res["dropped_sections"] = strip_toolchanger(cfgdir)
    add_test_include(cfgdir)
    point_home(run_dir, variant)
    kdir, venv = prepare_klipper(run_dir, rev, tc, variant)
    fw = firmware(fwspec)
    proc = {"p": start_klippy(run_dir, kdir, venv, fw)}
    logpath = PD + "/logs/klippy.log"

    def connect():
        api = KlippyAPI(UDS, 120)
        info = wait_state(api)
        api.subscribe_output()
        return api, info

    try:
        api, info = connect()
        res["startup"] = {"state": info.get("state"),
                          "message": (info.get("state_message") or "").strip(),
                          "software_version": info.get("software_version")}
        print("    startup: %s %s" % (info.get("state"),
              (info.get("state_message") or "").strip().splitlines()[:1]), flush=True)
        if info.get("state") == "ready":
            st, helpres = api.call("gcode/help")
            have = set((helpres or {}).keys())
            want = registered_by_source(variant)
            res["commands_registered"] = len(want)
            res["commands_missing"] = [c for c in want if c not in have]

            def restart():
                stop(proc["p"])
                proc["p"] = start_klippy(run_dir, kdir, venv, fw)
                try:
                    a, i = connect()
                    return a if i.get("state") == "ready" else None
                except Exception:
                    return None

            steps = SMOKE if suite == "smoke" else FULL
            # Both trees choose the form now: the baseline (printer-dev)
            # carries stop_on_endstop() since update-test merged 2026-12-02,
            # so "1 (hard-coded)" was an expectation of the old printer-dev.
            ctx = {"variant": variant,
                   "stop_form": "home" if rev in (K_TGT, K_MAS) else "1"}
            res["steps"], api = run_steps(api, steps, logpath, restart, ctx)
            if api is not None:
                cf = api.query({"configfile": ["warnings"]}).get("configfile", {})
                res["config_warnings"] = cf.get("warnings", [])
            for s in res["steps"]:
                print("    %-5s %-6s %s%s" % (s["outcome"], s.get("expect") or "",
                      s["cmd"][:60],
                      ("  -> " + (s.get("error") or s.get("detail") or "").splitlines()[0][:90])
                      if (s.get("error") or s.get("detail")) else ""), flush=True)
        if api is not None:
            api.close()
    except Exception as e:
        res["runner_error"] = repr(e)
        print("    runner error: %r" % e, flush=True)
    finally:
        stop(proc["p"])
    text = open(logpath, errors="replace").read() if os.path.exists(logpath) else ""
    res["log_problems"] = log_problems(text)
    res["log_deprecations"] = sorted(set(
        l.strip() for l in text.splitlines() if "deprecat" in l.lower()))[:20]
    outdir = os.path.join(RESULTS, "klipper", tag)
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir, exist_ok=True)
    for f in (logpath, os.path.join(run_dir, "klippy.stdout"),
              os.path.join(cfgdir, "printer.cfg"),
              os.path.join(cfgdir, "autoloader/variables.cfg")):
        if os.path.exists(f):
            shutil.copy(f, outdir)
    with open(os.path.join(outdir, "result.json"), "w") as f:
        json.dump(res, f, indent=2)
    return res


def stage_klipper(names):
    rc = 0
    for sc in KLIPPER_SCENARIOS:
        if names and sc[0] not in names:
            continue
        for variant in sc[5]:
            r = klipper_scenario(sc, variant)
            bad = [s for s in r.get("steps", []) if s["outcome"] != "PASS"]
            if r.get("startup", {}).get("state") != "ready" or bad:
                rc = 1
    return rc


if __name__ == "__main__":
    stage = sys.argv[1]
    names = [n for a in sys.argv[2:] for n in a.split(",") if n]
    if stage == "klipper":
        sys.exit(stage_klipper(names))
    if stage in ("moonraker", "ks"):
        import frontends
        sys.exit(frontends.main(stage, names))
    if stage == "scripts":
        import frontends
        sys.exit(frontends.scripts_stage())
    sys.exit("unknown stage " + stage)
