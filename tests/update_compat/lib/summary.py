#!/usr/bin/env python3
"""results/*/result.json -> results/summary.md. Reports only what ran.

    python3 summary.py <results dir>
"""
import glob
import json
import os
import sys

R = sys.argv[1] if len(sys.argv) > 1 else "/results"


def short(x):
    return (x or "-")[:9]


def load(pattern):
    out = []
    for p in sorted(glob.glob(os.path.join(R, pattern))):
        try:
            out.append(json.load(open(p)))
        except Exception as e:
            out.append({"scenario": p, "runner_error": repr(e)})
    return out


lines = ["# Update test results", ""]

# ── Klipper ──
lines += ["## Klipper", "",
          "| scenario | autoloader | Klipper | toolchanger | firmware | starts | SA_ commands | steps | STOP_ON_ENDSTOP deprecations | save_variables race | drive clock after drive_to_sensor |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
for r in load("klipper/*/result.json"):
    st = r.get("steps", [])
    ok = sum(s["outcome"] == "PASS" for s in st)
    start = r.get("startup", {})
    starts = start.get("state") or "?"
    if starts != "ready":
        why = (start.get("message") or r.get("runner_error") or "").strip()
        starts += ": " + (why.splitlines() or [""])[0][:120].replace("|", "/")
    dep = [w for w in r.get("config_warnings", []) if "STOP_ON_ENDSTOP" in json.dumps(w)]
    race = [s for s in st if s["cmd"] == "SA_TESTKIT_RACE"]
    race_s = "-"
    if race:
        out = " ".join(race[0].get("output") or []) + (race[0].get("error") or "")
        race_s = ("OK" if race[0]["outcome"] == "PASS" else "LOST") + \
                 (" (threaded)" if "'threaded': True" in out else " (synchronous)")
    d2s = [s for s in st if s["cmd"].startswith("SA_TESTKIT_DRIVE_TO_SENSOR")]
    clock = "-"
    if d2s:
        txt = " ".join(d2s[0].get("output") or [])
        clock = txt.split("stepper clock ", 1)[1].split(" the toolhead", 1)[0] \
            if "stepper clock " in txt else "-"
    cmds = ("%d/%d" % (r["commands_registered"] - len(r.get("commands_missing", [])),
                       r["commands_registered"])) if "commands_registered" in r else "-"
    lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
        r.get("scenario"), r.get("variant"), short(r.get("klipper")),
        short(r.get("toolchanger")), r.get("firmware") if r.get("firmware") == "flashed"
        else "reflashed " + short(r.get("firmware")), starts, cmds,
        "%d/%d" % (ok, len(st)) if st else "-", len(dep) if st else "-", race_s, clock))
fails = [(r["scenario"] + "/" + r["variant"], s) for r in load("klipper/*/result.json")
         for s in r.get("steps", []) if s["outcome"] != "PASS"]
if fails:
    lines += ["", "Steps that did not pass:", ""]
    for tag, s in fails:
        why = (s.get("error") or s.get("detail") or "")
        if s.get("log_problems"):
            why = s["log_problems"][0].splitlines()[-1]
        lines.append("- `%s` %s `%s`: %s" % (tag, s["outcome"], s["cmd"][:60],
                                             why.splitlines()[0][:160] if why else ""))

# ── Moonraker / KlipperScreen ──
for stage in ("moonraker", "ks"):
    rs = load(stage + "/*/result.json")
    if not rs:
        continue
    lines += ["", "## " + ("Moonraker" if stage == "moonraker" else "KlipperScreen"), ""]
    for r in rs:
        checks = r.get("checks", [])
        ok = sum(c["outcome"] == "PASS" for c in checks)
        lines.append("**%s / %s** -- Klipper %s, Moonraker %s%s: %d/%d checks pass%s" % (
            r.get("scenario"), r.get("variant"), short(r.get("klipper")),
            short(r.get("moonraker")),
            (", KlipperScreen " + short(r.get("klipperscreen"))) if r.get("klipperscreen") else "",
            ok, len(checks),
            ("; runner error: " + r["runner_error"].strip().splitlines()[-1]) if r.get("runner_error") else ""))
        env = r.get("moonraker_env")
        if env:
            lines.append("- moonraker-env (Python 3.9, rebuilt from the Voron's freeze%s): %s" % (
                ", then updated" if any(s.get("what") == "update" for s in env["steps"]) else "",
                "ok" if env["ok"] else "FAILED: " + [s for s in env["steps"] if not s["ok"]][0]["tail"][-300:].replace("\n", " ")))
        env = r.get("ks_env")
        if env:
            lines.append("- KlipperScreen-env: %s" % (
                "ok" if env["ok"] else "FAILED: " + [s for s in env["steps"] if not s["ok"]][0]["tail"][-300:].replace("\n", " ")))
        if "post_update" in r:
            lines.append("- post_update.sh: %s; screen.py hook: %s; ks_addons_state.sh: %s%s" % (
                "ok" if r["post_update"]["ok"] else "FAILED",
                "upstream (gated)" if r.get("screen_py_has_upstream_gate") else
                ("ours" if r.get("screen_py_has_addon_hook") else "none"),
                r.get("addons_state_after_post_update"),
                (" -> %s after `enable_addons: True`" % r["addons_state_after_enable"])
                if "addons_state_after_enable" in r else ""))
        for c in checks:
            if c["outcome"] != "PASS":
                lines.append("  - " + c["outcome"] + " %s: `%s`" % (c["check"], json.dumps(c.get("detail"), default=str)[:300]))
        lines.append("")

# ── scripts ──
sc = os.path.join(R, "scripts/result.json")
if os.path.exists(sc):
    lines += ["## KlipperScreen hook scripts", ""]
    for c in json.load(open(sc)):
        lines.append("- %s %s" % (c["outcome"], c["check"]))

dp = os.path.join(R, "dicts.txt")
if os.path.exists(dp):
    lines += ["", "## MCU dictionaries built", "", "```"] + open(dp).read().splitlines() + ["```"]

open(os.path.join(R, "summary.md"), "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
