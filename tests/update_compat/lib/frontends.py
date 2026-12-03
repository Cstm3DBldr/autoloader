"""Moonraker and KlipperScreen stages of the update test (in the container).

    scenarios.py moonraker [name ...]   Klipper + Moonraker, our endpoints
    scenarios.py ks [name ...]          ... + KlipperScreen under Xvfb

Each scenario boots the whole stack the way the printer runs it: the Voron's
config, Klipper (file-output mode, see sa_testkit.py), Moonraker with the
sa_moonraker component, and for `ks` the autoloader's post_update.sh run
against a KlipperScreen checkout before KlipperScreen starts on a virtual
display. Python environments are rebuilt from the Voron's own `pip freeze`
and then updated the way an update would update them, so a dependency that
cannot install on the printer's Python 3.9 fails here too.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import scenarios as S
from klippy_api import KlippyAPI

E = os.environ
HERE, WORK, RESULTS, VENVS = E["HERE"], E["WORK"], E["RESULTS"], E["VENVS"]
MOON_CUR, MOON_TGT = E["MOONRAKER_CURRENT"], E["MOONRAKER_TARGET"]
KS_CUR, KS_TGT = E["KS_CURRENT"], E["KS_TARGET"]
BASE = "http://127.0.0.1:7125"

FRONT_SCENARIOS = [
    # name, klipper, toolchanger, firmware, moonraker, klipperscreen,
    #   variants (ks stage), purpose
    ("current", S.K_CUR, S.TC_CUR, "flashed", MOON_CUR, KS_CUR,
     ["baseline", "candidate"], "what the Voron runs today"),
    ("target", S.K_TGT, S.TC_TGT, S.K_TGT, MOON_TGT, KS_TGT,
     ["baseline", "candidate"], "the update"),
]


# ── Python environments ──────────────────────────────────────────────────────
def _run(cmd, cwd=None, timeout=3600):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       timeout=timeout)
    return {"cmd": " ".join(cmd), "ok": r.returncode == 0,
            "tail": (r.stdout + r.stderr)[-2500:]}


def build_env(name, pip_version, freeze, update=()):
    """venv = the printer's env (pip + frozen packages), then *update*:
    a list of pip argument lists run in order, exactly as an update would.
    Cached on the volume, keyed by everything that goes into it."""
    h = hashlib.sha1()
    for part in [pip_version, open(freeze).read()] + [" ".join(u) for u in update]:
        h.update(part.encode())
    for u in update:
        for a in u:
            if os.path.isfile(a):
                h.update(open(a, "rb").read())
    v = os.path.join(VENVS, "%s-%s" % (name, h.hexdigest()[:10]))
    marker = v + ".json"
    if os.path.exists(marker) and os.path.exists(v + "/bin/python"):
        return v, json.load(open(marker))
    shutil.rmtree(v, ignore_errors=True)
    steps = [_run(["python3", "-m", "venv", v])]
    steps.append(_run([v + "/bin/pip", "install", "-q", "pip==" + pip_version]))
    steps.append(_run([v + "/bin/pip", "install", "-q", "-r", freeze]))
    steps[-1]["what"] = "the printer's environment as it is"
    for u in update:
        steps.append(_run([v + "/bin/pip"] + u))
        steps[-1]["what"] = "update"
    res = {"ok": all(s["ok"] for s in steps), "steps": steps}
    json.dump(res, open(marker, "w"), indent=1)
    return v, res


def moonraker_env(rev, update):
    src = S.wt("moonraker", rev)
    upd = []
    if update:
        # What the update manager does on update (app_deploy.py
        # _update_python_requirements): pip itself up to the new code's
        # MAX_PIP_VERSION, then `install -U -r` the new requirements.
        m = re.search(r"MAX_PIP_VERSION\s*=\s*\((\d+),\s*(\d+)\)",
                      open(src + "/moonraker/utils/pip_utils.py").read())
        upd.append(["install", "-q", "-U", "pip<=%s.%s" % m.groups()])
        upd.append(["install", "-U", "-r",
                    src + "/scripts/moonraker-requirements.txt"])
    return build_env("moonraker-" + rev[:12], "20.3.4",
                     os.path.join(HERE, "envs/moonraker-env.freeze"), upd)


def ks_env(rev, update):
    src = S.wt("KlipperScreen", rev)
    upd = [["install", "-U", "-r",
            src + "/scripts/KlipperScreen-requirements.txt"]] if update else []
    return build_env("klipperscreen-" + rev[:12], "24.0",
                     os.path.join(HERE, "envs/klipperscreen-env.freeze"), upd)


# ── Moonraker ────────────────────────────────────────────────────────────────
DROP_MOON = re.compile(r"^\[(update_manager|timelapse)")


def adapt_moonraker_conf(pd):
    """Drop [update_manager*] (it would fetch every repo from GitHub on
    start) and [timelapse] (moonraker-timelapse is not installed here)."""
    p = os.path.join(pd, "config/moonraker.conf")
    out, drop, dropped = [], False, []
    for line in open(p):
        if line.startswith("["):
            drop = bool(DROP_MOON.match(line))
            if drop:
                dropped.append(line.strip())
        if not drop:
            out.append(line)
    open(p, "w").writelines(out)
    return dropped


def http(method, path, params=None, timeout=30):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:
            body = {}
        return e.code, body
    except Exception as e:
        return None, {"exception": repr(e)}


def start_moonraker(run_dir, rev, venv, variant):
    mdir = os.path.join(run_dir, "moonraker")
    S.run(["rsync", "-a", "--delete", S.wt("moonraker", rev) + "/", mdir + "/"])
    comp = os.path.join(mdir, "moonraker/components/sa_moonraker.py")
    if os.path.exists(comp):
        os.remove(comp)
    os.symlink(os.path.join(WORK, "autoloader-" + variant, "moonraker/sa_moonraker.py"), comp)
    env = dict(os.environ, HOME=S.HOME)
    out = open(os.path.join(run_dir, "moonraker.stdout"), "w")
    proc = subprocess.Popen([venv + "/bin/python", mdir + "/moonraker/moonraker.py",
                             "-d", S.PD],
                            stdout=out, stderr=subprocess.STDOUT, env=env,
                            cwd=S.HOME, start_new_session=True)
    deadline = time.time() + 90
    info = {}
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        st, body = http("GET", "/server/info", timeout=5)
        if st == 200:
            info = body.get("result", {})
            if info.get("klippy_state") == "ready":
                break
        time.sleep(1)
    return proc, info


def moonraker_checks(variant):
    """Our endpoints, and the standard ones the UIs use to reach the
    autoloader. Each: (name, ok, detail)."""
    out = []

    def check(name, ok, detail):
        out.append({"check": name, "outcome": "PASS" if ok else "FAIL",
                    "detail": detail})

    st, b = http("GET", "/server/info")
    r = b.get("result", {})
    check("server/info: Klippy ready, sa_moonraker loaded, nothing failed",
          st == 200 and r.get("klippy_state") == "ready"
          and "sa_moonraker" in r.get("components", [])
          and not r.get("failed_components"),
          {"status": st, "klippy_state": r.get("klippy_state"),
           "failed_components": r.get("failed_components"),
           "moonraker_version": r.get("moonraker_version"),
           "python": (r.get("python_version") or "")[:20],
           "warnings": r.get("warnings")})
    st, b = http("GET", "/machine/autoloader/status")
    r = b.get("result", {})
    check("GET /machine/autoloader/status", st == 200 and r.get("num_paths") == 6,
          {"status": st, "num_paths": r.get("num_paths"), "fields": len(r)})
    # KNOWN, pre-existing: sa_moonraker looks for sa_filament_db in
    # ~/autoloader/klipperscreen (lower case) and the repo directory is
    # KlipperScreen, so both brand endpoints answer 503 "sa_filament_db not
    # available" -- the Voron itself returned exactly that on 2026-12-02.
    # Not the update's doing; recorded so a change in either direction shows.
    st, b = http("GET", "/machine/autoloader/brands")
    brands = b.get("result", {}).get("brands", [])
    msg = (b.get("error") or {}).get("message")
    out.append({"check": "GET /machine/autoloader/brands",
                "outcome": "PASS" if st == 200 and len(brands) > 5 else
                ("KNOWN" if st == 503 and msg == "sa_filament_db not available" else "FAIL"),
                "detail": {"status": st, "brands": len(brands), "message": msg}})
    poly = [x for x in brands if "polymaker" in x.get("display_name", "").lower()]
    pick = (poly or brands or [{}])[0].get("filepath", "")
    st, b = http("GET", "/machine/autoloader/filaments",
                 {"brand": pick or "/home/pi/autoloader/filaments/brands/polymaker.cfg",
                  "material": "PLA"})
    lines = b.get("result", {}).get("product_lines", [])
    msg = (b.get("error") or {}).get("message")
    out.append({"check": "GET /machine/autoloader/filaments (PLA)",
                "outcome": "PASS" if st == 200 and len(lines) > 0 else
                ("KNOWN" if st == 503 and msg == "sa_filament_db not available" else "FAIL"),
                "detail": {"status": st, "product_lines": len(lines), "message": msg}})
    st, b = http("POST", "/machine/autoloader/set_material",
                 {"tool": 2, "material": "PETG", "brand": "Polymaker",
                  "line": "PolyLite", "color_name": "Blue", "color_hex": "0000FF",
                  "load_temp": 240, "unload_temp": 220})
    st2, b2 = http("GET", "/printer/objects/query",
                   {"autoloader": "path_materials,path_color_hexes"})
    sa = b2.get("result", {}).get("status", {}).get("autoloader", {})
    check("POST /machine/autoloader/set_material -> path 2 reads PETG",
          st == 200 and (sa.get("path_materials") or [None] * 3)[2] == "PETG",
          {"status": st, "path_2": (sa.get("path_materials") or [None] * 3)[2]})
    st, b = http("POST", "/machine/autoloader/home", timeout=60)
    check("POST /machine/autoloader/home", st == 200, {"status": st, "body": str(b)[:200]})
    st, b = http("POST", "/machine/autoloader/load", {"tool": 4}, timeout=60)
    check("POST /machine/autoloader/load tool=4 (empty path: declines)",
          st == 200, {"status": st, "body": str(b)[:200]})
    st, b = http("POST", "/machine/autoloader/unload", {"tool": 4}, timeout=90)
    check("POST /machine/autoloader/unload tool=4", st in (200, 500),
          {"status": st, "body": str(b)[:200]})
    st, b = http("POST", "/machine/autoloader/load")
    check("POST /machine/autoloader/load without tool -> 400", st == 400,
          {"status": st})
    st, b = http("POST", "/printer/gcode/script", {"script": "SA_STATUS"}, timeout=30)
    st2, b2 = http("GET", "/server/gcode_store", {"count": 40})
    store = " ".join(x.get("message", "") for x in
                     b2.get("result", {}).get("gcode_store", []))
    check("POST /printer/gcode/script SA_STATUS -> console shows it",
          st == 200 and "Autoloader Status" in store, {"status": st})
    return out


def moonraker_log_problems():
    p = os.path.join(S.PD, "logs/moonraker.log")
    if not os.path.exists(p):
        return ["no moonraker.log"]
    text = open(p, errors="replace").read()
    # Only ours: the container has no `ip`, no systemd and no D-Bus, and
    # Moonraker's machine component logs tracebacks about each of them.
    probs = [b for b in S.log_problems(text)
             if "sa_moonraker" in b or "autoloader" in b.lower()]
    probs += [l for l in text.splitlines()
              if "sa_moonraker" in l and ("warn" in l.lower() or "error" in l.lower())]
    return probs[:30]


# ── KlipperScreen ────────────────────────────────────────────────────────────
def install_klipperscreen(run_dir, rev):
    kdir = os.path.join(run_dir, "KlipperScreen")
    S.run(["rsync", "-a", "--delete", S.wt("KlipperScreen", rev) + "/", kdir + "/"])
    return kdir


def post_update(variant):
    """The autoloader's own post_update.sh, as Update Manager runs it."""
    env = dict(os.environ, HOME=S.HOME)
    r = subprocess.run(["bash", os.path.join(WORK, "autoloader-" + variant,
                                             "post_update.sh")],
                       env=env, cwd=S.HOME, capture_output=True, text=True,
                       timeout=300)
    return {"ok": r.returncode == 0, "output": (r.stdout + r.stderr)[-4000:]}


def addons_state(variant):
    r = subprocess.run(["bash", os.path.join(WORK, "autoloader-" + variant,
                                             "scripts/ks_addons_state.sh"),
                        S.HOME + "/KlipperScreen",
                        S.PD + "/config/KlipperScreen.conf"],
                       capture_output=True, text=True)
    return r.returncode


KS_MARK = "#~# --- Do not edit below this line"


def enable_addons(conf):
    """Set enable_addons: True under [main] -- the update plan's step for
    KlipperScreen #1770's gate. Put above KlipperScreen's own saved block."""
    s = open(conf).read()
    block = "[main]\nenable_addons: True\n\n"
    if re.search(r"^\[main\]", s, re.M):
        s = re.sub(r"^\[main\]\n", block, s, count=1, flags=re.M)
    elif KS_MARK in s:
        s = s.replace(KS_MARK, block + KS_MARK, 1)
    else:
        s += "\n" + block
    open(conf, "w").write(s)


def run_klipperscreen(run_dir, kdir, venv, outdir):
    shots = os.path.join(outdir, "screens")
    os.makedirs(shots, exist_ok=True)
    driver_out = os.path.join(run_dir, "driver.json")
    os.makedirs(os.path.join(kdir, "addons"), exist_ok=True)
    shutil.copy(os.path.join(HERE, "lib/ks_driver.py"),
                os.path.join(kdir, "addons/zz_sa_test_driver.py"))
    xvfb = subprocess.Popen(["Xvfb", ":99", "-screen", "0", "800x480x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    time.sleep(2)
    env = dict(os.environ, HOME=S.HOME, DISPLAY=":99",
               SA_DRIVER_OUT=driver_out, SA_DRIVER_SHOTS=shots)
    log = os.path.join(S.PD, "logs/KlipperScreen.log")
    ks = subprocess.Popen([venv + "/bin/python", kdir + "/screen.py",
                           "-c", S.PD + "/config/KlipperScreen.conf", "-l", log],
                          stdout=open(os.path.join(run_dir, "ks.stdout"), "w"),
                          stderr=subprocess.STDOUT, env=env, cwd=kdir,
                          start_new_session=True)
    state, guide_sent = {}, False
    deadline = time.time() + 360     # panels, the follow, then the guide walk
    while time.time() < deadline and ks.poll() is None:
        try:
            state = json.load(open(driver_out))
        except Exception:
            state = {}
        if state.get("phase") == "await_guide" and not guide_sent:
            time.sleep(2)
            http("POST", "/printer/gcode/script", {"script": "SA_GUIDE OPEN=1"})
            guide_sent = True
        if state.get("phase") == "done":
            break
        time.sleep(1)
    if guide_sent:
        http("POST", "/printer/gcode/script", {"script": "SA_GUIDE OPEN=0"})
    if not state:
        state = {"phase": "driver never reported",
                 "ks_exit": ks.poll()}
    S.stop(ks)
    S.stop(xvfb)
    text = open(log, errors="replace").read() if os.path.exists(log) else ""
    state["ks_log_problems"] = S.log_problems(text)[:30]
    state["ks_log_lines"] = [l for l in text.splitlines()
                             if "sa_subscription" in l or "sa_autoloader" in l
                             or "Addon" in l or "addon" in l][:40]
    if os.path.exists(log):
        shutil.copy(log, outdir)
    return state


def ks_verdict(state, variant):
    """Checks on what the driver saw. Each: (name, ok, detail)."""
    out = []
    panels = state.get("panels", {})
    for name, info in panels.items():
        ok = info.get("shown") and info.get("created") and info.get("on_screen")
        data = True
        if name in ("sa_home", "sa_main", "sa_calibration_guide", "sa_settings",
                    "sa_post_load"):
            data = (info.get("last_sa_fields") or 0) > 20
        if name == "sa_load_unload":
            data = isinstance(info.get("path_states"), list) and len(info["path_states"]) == 6
        if name == "sa_config":
            data = (info.get("config_values") or 0) > 0
        if name == "sa_main":
            data = data and info.get("num_paths") == 6 and info.get("sent_gcode") is True
        out.append({"check": "panel %s opens and receives the autoloader's data" % name,
                    "outcome": "PASS" if ok and data else "FAIL",
                    "detail": info})
    out.append({"check": "all 8 autoloader panels reached",
                "outcome": "PASS" if len(panels) == 8 else "FAIL",
                "detail": sorted(panels)})
    out.append({"check": "guide opened from outside -> touchscreen follows (add-on)",
                "outcome": "PASS" if state.get("guide_followed") else "FAIL",
                "detail": {"followed": state.get("guide_followed"),
                           "after_s": state.get("guide_followed_after"),
                           "top_panel": state.get("top_panel")}})
    walk = state.get("guide_walk") or []
    total = max([w.get("total") or 0 for w in walk] or [0])
    bad = [w for w in walk if w.get("shown") != w.get("want")
           or not w.get("on_screen") or w.get("child") != "step%d" % (w["want"] - 1)]
    out.append({"check": "guide walked page by page on the touchscreen (%d pages)" % total,
                "outcome": "PASS" if walk and total and len(walk) == total and not bad
                else "FAIL",
                "detail": {"pages": len(walk), "total": total, "mismatched": bad[:4]}})
    sa_probs = [p for p in state.get("ks_log_problems", [])
                if "sa_" in p or "autoloader" in p.lower()]
    out.append({"check": "no autoloader tracebacks in KlipperScreen.log",
                "outcome": "PASS" if not sa_probs and not state.get("errors") else "FAIL",
                "detail": (sa_probs + [e.get("trace", "")[-600:] for e in state.get("errors", [])])[:6]})
    return out


# ── scripts: the KlipperScreen hook scripts on both KlipperScreens ───────────
def scripts_stage():
    """patch_klipperscreen.sh and ks_addons_state.sh against a fresh checkout
    of each KlipperScreen, in a scratch HOME. Each check: (name, ok, detail)."""
    out = []
    tree = os.path.join(WORK, "autoloader-candidate")

    def check(name, ok, detail):
        out.append({"check": name, "outcome": "PASS" if ok else "FAIL",
                    "detail": detail})
        print("    %-5s %s" % ("PASS" if ok else "FAIL", name), flush=True)

    def sh(script, *args, env=None):
        r = subprocess.run(["bash", os.path.join(tree, "scripts", script)] + list(args),
                           capture_output=True, text=True, env=env)
        return r.returncode, (r.stdout + r.stderr).strip()

    for label, rev in (("current", KS_CUR), ("target", KS_TGT)):
        print("\n--- scripts: KlipperScreen %s (%s)" % (label, rev[:12]), flush=True)
        d = os.path.join(WORK, "run", "scripts-" + label)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        ks = os.path.join(d, "KlipperScreen")
        S.run(["rsync", "-a", S.wt("KlipperScreen", rev) + "/", ks + "/"])
        conf = os.path.join(d, "KlipperScreen.conf")
        import tarfile
        with tarfile.open(os.path.join(HERE, ".cache/printer/config.tgz")) as t:
            data = t.extractfile("config/KlipperScreen.conf").read()
        open(conf, "wb").write(data)     # the Voron's: no enable_addons
        orig = open(os.path.join(ks, "screen.py")).read()
        env = dict(os.environ, HOME=d, SA_KLIPPERSCREEN_PATH=ks,
                   SA_KS_PYTHON="/usr/bin/python3")
        rc, msg = sh("ks_addons_state.sh", ks, conf)
        upstream = "enable_addons" in orig
        check("ks_addons_state.sh on %s KlipperScreen -> %s" % (
              label, "1 (upstream hook, flag off)" if upstream else "2 (no upstream hook)"),
              rc == (1 if upstream else 2), {"exit": rc})
        rc1, msg1 = sh("patch_klipperscreen.sh", env=env)
        after = open(os.path.join(ks, "screen.py")).read()
        compiled = subprocess.run(["python3", "-m", "py_compile",
                                   os.path.join(ks, "screen.py")]).returncode == 0
        if upstream:
            check("patch_klipperscreen.sh stands aside on %s KlipperScreen" % label,
                  rc1 == 0 and after == orig, {"exit": rc1, "said": msg1[-300:]})
        else:
            check("patch_klipperscreen.sh adds the hook on %s KlipperScreen" % label,
                  rc1 == 0 and "_load_addons" in after and after != orig and compiled,
                  {"exit": rc1, "said": msg1[-300:], "compiles": compiled})
            rc2, msg2 = sh("patch_klipperscreen.sh", env=env)
            check("patch_klipperscreen.sh is idempotent",
                  rc2 == 0 and open(os.path.join(ks, "screen.py")).read() == after,
                  {"exit": rc2, "said": msg2[-200:]})
            rc3, msg3 = sh("patch_klipperscreen.sh", "--revert", env=env)
            check("patch_klipperscreen.sh --revert restores the original",
                  rc3 == 0 and open(os.path.join(ks, "screen.py")).read() == orig,
                  {"exit": rc3, "said": msg3[-200:]})
        if upstream:
            enable_addons(conf)
            rc4, _m = sh("ks_addons_state.sh", ks, conf)
            check("ks_addons_state.sh after enable_addons: True -> 0", rc4 == 0,
                  {"exit": rc4})
    # The update itself, as git sees it. The Voron's ~/KlipperScreen is a
    # checkout of master at KS_CURRENT carrying our screen.py patch and the
    # copied sa_* files. Updating it is a fast-forward to KS_TARGET.
    print("\n--- scripts: KlipperScreen update by git, current -> target", flush=True)
    d = os.path.join(WORK, "run", "scripts-pull")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    ks = os.path.join(d, "KlipperScreen")
    S.run(["git", "clone", "-q", "--no-checkout", os.path.join(E["SRC"], "KlipperScreen"), ks])
    S.run(["git", "-C", ks, "checkout", "-q", "-B", "master", KS_CUR])
    env = dict(os.environ, HOME=d, SA_KLIPPERSCREEN_PATH=ks,
               SA_KS_PYTHON="/usr/bin/python3")
    for sub, pat in (("panels", "KlipperScreen/panels/sa_*.py"),
                     ("", "KlipperScreen/sa_*.py"), ("addons", "KlipperScreen/addons/*.py")):
        os.makedirs(os.path.join(ks, sub), exist_ok=True)
        for f in __import__("glob").glob(os.path.join(tree, pat)):
            shutil.copy(f, os.path.join(ks, sub))
    sh("patch_klipperscreen.sh", env=env)

    def ff():
        r = subprocess.run(["git", "-C", ks, "merge", "-q", "--ff-only", KS_TGT],
                           capture_output=True, text=True)
        return r.returncode, (r.stdout + r.stderr).strip()
    rc, msg = ff()
    check("git pull of KlipperScreen over our patched screen.py is REFUSED",
          rc != 0 and "screen.py" in msg, {"exit": rc, "git": msg[-300:]})
    rc, msg = sh("patch_klipperscreen.sh", "--revert", env=env)
    rc2, msg2 = ff()
    check("after patch_klipperscreen.sh --revert the pull fast-forwards "
          "(the copied sa_* files do not block it)",
          rc2 == 0 and subprocess.run(["git", "-C", ks, "rev-parse", "HEAD"],
                                      capture_output=True, text=True).stdout.strip() == KS_TGT,
          {"revert": msg[-200:], "exit": rc2, "git": msg2[-300:]})

    os.makedirs(os.path.join(RESULTS, "scripts"), exist_ok=True)
    json.dump(out, open(os.path.join(RESULTS, "scripts", "result.json"), "w"), indent=2)
    return 0 if all(c["outcome"] == "PASS" for c in out) else 1


# ── stage driver ─────────────────────────────────────────────────────────────
def front_scenario(sc, variant, with_ks):
    name, krev, tc, fw, mrev, ksrev, _v, purpose = sc
    update = name != "current"
    tag = "%s__%s" % (name, variant)
    stage = "ks" if with_ks else "moonraker"
    print("\n--- %s %s: %s" % (stage, tag, purpose), flush=True)
    outdir = os.path.join(RESULTS, stage, tag)
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir, exist_ok=True)
    res = {"scenario": name, "variant": variant, "purpose": purpose,
           "klipper": krev, "toolchanger": tc, "firmware": fw,
           "moonraker": mrev, "klipperscreen": ksrev if with_ks else None,
           "checks": []}
    run_dir = os.path.join(WORK, "run", stage + "-" + tag)
    shutil.rmtree(run_dir, ignore_errors=True)
    os.makedirs(run_dir)
    pd = os.path.join(run_dir, "printer_data")
    S.extract_config(pd)
    S.add_test_include(os.path.join(pd, "config"))
    S.point_home(run_dir, variant)
    procs = []
    try:
        # Klipper first: post_update.sh regenerates the config with
        # kconfiglib from ~/klipper/lib, as it does on the printer.
        kdir_k, kvenv_k = S.prepare_klipper(run_dir, krev, tc, variant)
        mvenv, mres = moonraker_env(mrev, update)
        res["moonraker_env"] = mres
        print("    moonraker env (%s): %s" % ("printer env + update" if update else
              "printer env", "ok" if mres["ok"] else "FAILED"), flush=True)
        if with_ks:
            kvenv, kres = ks_env(ksrev, update)
            res["ks_env"] = kres
            print("    klipperscreen env: %s" % ("ok" if kres["ok"] else "FAILED"), flush=True)
            kdir = install_klipperscreen(run_dir, ksrev)
            link = os.path.join(S.HOME, "KlipperScreen")
            if os.path.islink(link) or os.path.exists(link):
                os.remove(link)
            os.symlink(kdir, link)
            pu = post_update(variant)
            res["post_update"] = pu
            res["addons_state_after_post_update"] = addons_state(variant)
            if res["addons_state_after_post_update"] == 1:
                enable_addons(os.path.join(pd, "config/KlipperScreen.conf"))
                res["addons_state_after_enable"] = addons_state(variant)
            screen = open(os.path.join(kdir, "screen.py")).read()
            res["screen_py_has_upstream_gate"] = "enable_addons" in screen
            res["screen_py_has_addon_hook"] = "_load_addons" in screen
            print("    post_update.sh: %s; addon hook: %s; ks_addons_state: %s%s" % (
                "ok" if pu["ok"] else "FAILED",
                "upstream" if res["screen_py_has_upstream_gate"] else
                ("ours" if res["screen_py_has_addon_hook"] else "none"),
                res["addons_state_after_post_update"],
                (" -> %s after enable_addons" % res["addons_state_after_enable"])
                if "addons_state_after_enable" in res else ""), flush=True)
        res["moonraker_conf_dropped"] = adapt_moonraker_conf(pd)
        kproc = S.start_klippy(run_dir, kdir_k, kvenv_k, S.firmware(fw))
        procs.append(kproc)
        api = KlippyAPI(S.UDS, 120)
        info = S.wait_state(api)
        api.close()
        res["klippy_state"] = info.get("state")
        print("    klippy: %s" % info.get("state"), flush=True)
        mproc, minfo = start_moonraker(run_dir, mrev, mvenv, variant)
        procs.append(mproc)
        res["moonraker_info"] = {k: minfo.get(k) for k in
                                 ("klippy_state", "moonraker_version",
                                  "failed_components", "warnings", "python_version")}
        print("    moonraker: %s %s" % (minfo.get("moonraker_version"),
                                       minfo.get("klippy_state")), flush=True)
        res["checks"] += moonraker_checks(variant)
        if with_ks:
            state = run_klipperscreen(run_dir, kdir, kvenv, outdir)
            res["ks_driver"] = state
            res["checks"] += ks_verdict(state, variant)
        res["moonraker_log_problems"] = moonraker_log_problems()
    except Exception as e:
        import traceback
        res["runner_error"] = traceback.format_exc()
        print("    runner error: %r" % e, flush=True)
    finally:
        for p in reversed(procs):
            S.stop(p)
    for c in res["checks"]:
        print("    %-5s %s" % (c["outcome"], c["check"]), flush=True)
    for f in ("logs/moonraker.log", "logs/klippy.log", "config/KlipperScreen.conf"):
        src = os.path.join(pd, f)
        if os.path.exists(src):
            shutil.copy(src, outdir)
    json.dump(res, open(os.path.join(outdir, "result.json"), "w"), indent=2,
              default=str)
    return res


def main(stage, names):
    rc = 0
    with_ks = stage == "ks"
    for sc in FRONT_SCENARIOS:
        if names and sc[0] not in names:
            continue
        variants = sc[6] if with_ks else ["candidate"]
        for v in variants:
            r = front_scenario(sc, v, with_ks)
            if r.get("runner_error") or any(c["outcome"] not in ("PASS", "KNOWN")
                                            for c in r["checks"]):
                rc = 1
    return rc
