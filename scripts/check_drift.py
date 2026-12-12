#!/usr/bin/env python3
# Fail when two places that describe the same thing disagree
#
# Every restated fact goes stale eventually; this compares the copies and
# exits non-zero on drift. No arguments, no dependencies, no printer:
#
#     python3 scripts/check_drift.py

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Poll and response callbacks are machinery, not operator commands, and
# documenting them would invite someone to run them by hand mid-calibration.
# SA_PICK_MATERIAL is a dialog button's plumbing: it asks the UIs to open a
# path's material list. Their descriptions start "Internal:", which keeps
# them out of COMMANDS.md.
INTERNAL_COMMANDS = {"SA_ENCSPEED_STEP", "SA_ENDSTOP_POLL", "SA_SENSOR_POLL",
                     "SA_PICK_MATERIAL"}

failures = []


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def report(name, problems, detail=""):
    if problems:
        failures.append(name)
        print("  FAIL  %s" % name)
        for p in problems:
            print("          %s" % p)
        if detail:
            print("          -> %s" % detail)
    else:
        print("  ok    %s" % name)


# 1. every registered command reaches docs/COMMANDS.md
#
# The reference is generated from the registration table, so this checks the
# one thing generation cannot: a command registered in a form gen_docs.py's
# pattern does not recognise would silently drop out of the reference.
def check_commands():
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import gen_docs
    code = read("klipper", "extras", "autoloader.py")
    registered = set(re.findall(r"'(SA_[A-Z_]+)'", code)) - INTERNAL_COMMANDS
    documented = {name for name, _ in gen_docs.registered()}
    problems = []
    for c in sorted(registered - documented):
        problems.append("registered but missing from docs/COMMANDS.md: %s" % c)
    for c in sorted(documented - registered):
        problems.append("in docs/COMMANDS.md but not registered: %s" % c)
    report("every registered command is in docs/COMMANDS.md", problems,
           "register it in _register_commands the way the others are, with a "
           "description; an internal one starts its description 'Internal:' "
           "and goes in INTERNAL_COMMANDS here")


# 2. the guide's step numbering agrees with itself
def check_guide_numbering():
    src = read("klipper", "extras", "sa_calibration.py")
    problems = []

    total = re.search(r"_STEP_TOTAL\s*=\s*(\d+)", src)
    names = re.search(r"_STEP_NAMES\s*=\s*\{(.*?)\n    \}", src, re.S)
    by_cmd = re.search(r"_STEP_BY_COMMAND\s*=\s*\((.*?)\n    \)", src, re.S)
    by_state = re.search(r"_STEP_BY_STATE\s*=\s*\((.*?)\n    \)", src, re.S)
    if not all((total, names, by_cmd, by_state)):
        report("guide step numbering is self-consistent",
               ["could not locate _STEP_TOTAL / _STEP_NAMES / the lookup tables"])
        return

    total_n = int(total.group(1))
    name_ns = sorted(int(n) for n in re.findall(r"^\s*(\d+):", names.group(1), re.M))
    cmd_ns = [int(n) for n in re.findall(r'\("[A-Z_]+",\s*(\d+)\)', by_cmd.group(1))]
    state_ns = [int(n) for n in re.findall(r'\("[a-z_]+",\s*(\d+)\)', by_state.group(1))]

    # The pages themselves: one dict per step in the _GUIDE list.
    pages = len(re.findall(r"\n        \{'title': ", src))

    if pages != total_n:
        problems.append("_GUIDE has %d pages but _STEP_TOTAL is %d" % (pages, total_n))
    if name_ns != list(range(1, total_n + 1)):
        problems.append("_STEP_NAMES keys are %s, expected 1..%d" % (name_ns, total_n))
    for label, ns in (("_STEP_BY_COMMAND", cmd_ns), ("_STEP_BY_STATE", state_ns)):
        bad = [n for n in ns if not 1 <= n <= total_n]
        if bad:
            problems.append("%s points at steps outside 1..%d: %s" % (label, total_n, bad))
        if len(set(ns)) != len(ns):
            dupes = sorted({n for n in ns if ns.count(n) > 1})
            problems.append("%s maps two entries to the same step: %s" % (label, dupes))

    # A shorter prefix listed first swallows the longer one (e.g.
    # SA_CALIBRATE_ENCODER before SA_CALIBRATE_ENCODER_SPEED), and the only
    # symptom is a wrong step number.
    prefixes = re.findall(r'\("([A-Z_]+)",\s*\d+\)', by_cmd.group(1))
    for i, p in enumerate(prefixes):
        for q in prefixes[i + 1:]:
            if q.startswith(p):
                problems.append(
                    "%s is listed before %s, so %s can never match" % (p, q, q))
    report("guide step numbering is self-consistent", problems,
           "_GUIDE, _STEP_TOTAL, _STEP_NAMES and both lookup tables must agree")


# 3. parameters.cfg and the code read the same settings
def check_parameters():
    cfg = read("autoloader", "parameters.cfg")
    code = read("klipper", "extras", "autoloader.py")

    declared = set()
    for line in cfg.splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"^([a-z_][a-z_0-9]*)\s*:", line)
        if m:
            declared.add(m.group(1))

    # \s* before the paren: aligned calls such as getint  ('x') are common.
    reads = set(re.findall(r"config\.get[a-z_]*\s*\(\s*'([a-z_0-9%]+)'", code))
    # Per-path settings are read as a format string and written out per path.
    families = {r[:-3] for r in reads if r.endswith("_%d")}
    plain = {r for r in reads if not r.endswith("_%d")}
    # Whole families are read by prefix: get_prefix_options('tip_form_') takes
    # every per-material variant without naming one.
    prefixes = tuple(re.findall(r"get_prefix_options\(\s*'([a-z_0-9]+)'", code))

    def is_read(name):
        if name in plain:
            return True
        if any(name.startswith(pre) for pre in prefixes):
            return True
        base = re.sub(r"_\d+$", "", name)
        return base in families

    problems = []
    for name in sorted(declared):
        if not is_read(name):
            problems.append("declared in parameters.cfg but never read: %s" % name)
    report("parameters.cfg settings are all read by the code", problems,
           "delete the line, or wire it up -- a setting nothing reads is a "
           "promise the machine does not keep")


# 4. every Klipper extra is installed and documented
def check_extras():
    import glob

    on_disk = {os.path.basename(p)
               for p in glob.glob(os.path.join(ROOT, "klipper", "extras", "*.py"))}
    # install.sh links klipper/extras/ by glob; check that it still does.
    doc = read("AGENTS.md")
    problems = []
    if 'klipper/extras/*.py' not in read("install.sh"):
        problems.append("install.sh no longer links klipper/extras/*.py by glob")
    for f in sorted(on_disk):
        if f not in doc:
            problems.append("in klipper/extras/ but AGENTS.md never mentions it: %s" % f)
    report("Klipper extras are installed and documented", problems,
           "add it to the 'Where things are' table in AGENTS.md")


# 5. every installer question changes something
def check_kconfig():
    import glob

    opts = set()
    kconfig_text = ""
    for path in glob.glob(os.path.join(ROOT, "installer", "**", "*"), recursive=True):
        if os.path.isfile(path) and "Kconfig" in os.path.basename(path):
            body = open(path, encoding="utf-8", errors="replace").read()
            kconfig_text += body
            opts |= set(re.findall(r"^config ([A-Z_0-9]+)", body, re.M))

    consumers = ""
    # post_update.sh reads answers too, via sa_answer(); leaving it out makes
    # this check report working questions as unused.
    for rel in ("installer/generate.py", "installer/detect.py", "install.sh",
                "post_update.sh"):
        consumers += read(rel)
    for path in glob.glob(os.path.join(ROOT, "installer", "templates", "*")):
        if os.path.isfile(path):
            consumers += open(path, encoding="utf-8", errors="replace").read()

    problems = []
    for o in sorted(opts):
        # Its own declaration does not count; a Kconfig "depends on", a
        # template or generate.py does.
        internal = len(re.findall(r"\b%s\b" % o, kconfig_text)) - 1
        external = o in consumers or ("CONFIG_" + o) in consumers
        if internal <= 0 and not external:
            problems.append("asked but never acted on: %s" % o)
    report("every installer question changes something", problems,
           "the menu asks, the user answers, and nothing reads it -- wire it "
           "up in generate.py or install.sh, or drop the question")


print("Drift checks -- places that describe the same thing twice\n")
# 6. the generated docs match the code
def check_generated_docs():
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "gen_docs.py"), "--check"],
                       capture_output=True, text=True)
    problems = [ln for ln in r.stdout.splitlines() if ln.strip()] if r.returncode else []
    report("the generated docs and wiring diagrams are current", problems,
           "run python3 scripts/gen_docs.py and commit the result")


# 7. the touchscreen CONFIG page offers exactly what SA_SET_CONFIG accepts
def check_settable():
    s = read("klipper", "extras", "autoloader.py")
    block = s[s.index("SETTABLE = {"):]
    backend = set(re.findall(r"'([a-z_0-9]+)'\s*:", block[:block.index("}")]))
    page = read("KlipperScreen", "panels", "sa_config.py")
    block = page[page.index("_PARAMS = ["):]
    panel = set(re.findall(r'\("[A-Z ]+",\s*"([a-z_0-9]+)"', block[:block.index("]")]))
    problems = ["on the CONFIG page but SA_SET_CONFIG refuses it: %s" % k
                for k in sorted(panel - backend)]
    problems += ["SA_SET_CONFIG accepts it but the CONFIG page never offers it: %s" % k
                 for k in sorted(backend - panel)]
    report("CONFIG page matches SA_SET_CONFIG's settings", problems,
           "Autoloader.SETTABLE and _PARAMS in KlipperScreen/panels/sa_config.py")


# 8. every guide step has its screenshots in docs/SETUP.md
# A picture cannot be compared with the code, but a missing one can be found:
# a step added to _GUIDE shows up here until someone photographs it.
def check_guide_shots():
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import gen_docs
    total = len(gen_docs.guide())
    want = set()
    for n in range(1, total + 1):
        want.update(gen_docs.guide_shots(n))
    shots = os.path.join(ROOT, "docs", "images", "guide")
    have = {"images/guide/" + f for f in os.listdir(shots)} if os.path.isdir(shots) else set()
    problems = ["missing: docs/%s" % f for f in sorted(want - have)]
    problems += ["for no step: docs/%s" % f for f in sorted(have - want)]
    report("every calibration guide step has its two screenshots", problems,
           "SA_HOST=<printer> python3 scripts/shoot_guide.py, on a PC (see its "
           "header), then python3 scripts/gen_docs.py")


check_commands()
check_guide_numbering()
check_parameters()
check_extras()
check_kconfig()
check_generated_docs()
check_settable()
check_guide_shots()

print()
if failures:
    print("DRIFT: %d check(s) failed -- %s" % (len(failures), ", ".join(failures)))
    sys.exit(1)
print("No drift.")
