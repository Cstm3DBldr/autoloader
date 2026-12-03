"""KlipperScreen add-on used ONLY by the update test (never shipped).

Installed as addons/zz_sa_test_driver.py so it loads after sa_autoloader.
Once the printer reads ready it opens every autoloader panel in turn, waits
for it to settle, records what the panel received, screenshots it, and then
checks the add-on's own purpose: with KlipperScreen sitting on the home
panel, the runner opens the guide from outside (as Mainsail would) and this
watches for the touchscreen to follow.

Progress goes to $SA_DRIVER_OUT as JSON, rewritten after every step, so the
runner can read it while KlipperScreen is still running.
"""
import json
import logging
import os
import subprocess
import time
import traceback

from gi.repository import GLib

OUT = os.environ.get("SA_DRIVER_OUT", "/tmp/sa_driver.json")
SHOTS = os.environ.get("SA_DRIVER_SHOTS", "/tmp")

PANELS = [
    ("sa_home", "Autoloader"),
    ("sa_main", "Status"),
    ("sa_load_unload", "Load / Unload"),
    ("sa_macros", "Macros"),
    ("sa_calibration_guide", "Calibration Guide"),
    ("sa_settings", "Settings"),
    ("sa_config", "Config"),
    ("sa_post_load", "Action"),
]

state = {"phase": "loaded", "panels": {}, "errors": [], "t0": time.time()}


def _write():
    try:
        with open(OUT + ".tmp", "w") as f:
            json.dump(state, f, indent=1, default=str)
        os.replace(OUT + ".tmp", OUT)
    except Exception:
        logging.exception("sa_test_driver: cannot write %s", OUT)


def _shot(name, screen=None):
    # The container has no D-Bus, and Moonraker's warning about it pops up
    # over whatever is on screen. Close it so the picture shows the panel.
    try:
        if screen is not None and hasattr(screen, "close_popup_message"):
            screen.close_popup_message()
    except Exception:
        pass
    try:
        subprocess.run(["import", "-window", "root",
                        os.path.join(SHOTS, name + ".png")],
                       timeout=15, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def init(screen):
    state["phase"] = "waiting_for_ready"
    _write()
    GLib.timeout_add(1000, _wait_ready, screen)


def _wait_ready(screen):
    st = getattr(getattr(screen, "printer", None), "state", None)
    state["printer_state"] = st
    if st != "ready":
        _write()
        return True
    state["phase"] = "walking"
    _write()
    GLib.timeout_add(3000, _show, screen, 0)
    return False


def _show(screen, i):
    if i >= len(PANELS):
        return _go_home(screen)
    name, title = PANELS[i]
    info = state["panels"].setdefault(name, {})
    try:
        screen.show_panel(name, title)
        info["shown"] = True
    except Exception as e:
        info["shown"] = False
        info["error"] = "".join(traceback.format_exception_only(type(e), e)).strip()
        state["errors"].append({"panel": name, "where": "show_panel",
                                "trace": traceback.format_exc()})
    _write()
    GLib.timeout_add(4000, _inspect, screen, i)
    return False


def _inspect(screen, i):
    name = PANELS[i][0]
    info = state["panels"][name]
    p = getattr(screen, "panels", {}).get(name)
    info["created"] = p is not None
    cur = getattr(screen, "_cur_panels", None) or []
    info["on_screen"] = bool(cur) and cur[-1] == name
    if p is not None:
        last = getattr(p, "_last_sa", None)
        info["last_sa_fields"] = len(last) if isinstance(last, dict) else None
        info["num_paths"] = getattr(p, "_num_paths", None)
        if name == "sa_load_unload":
            info["path_states"] = getattr(p, "_path_states", None)
        if name == "sa_config":
            info["config_values"] = len(getattr(p, "_current", {}) or {})
        if name == "sa_main":
            info["encoders"] = len(getattr(p, "_enc_distances", {}) or {})
            try:
                p._send(None, "SA_STATUS")     # the panel's own send path
                info["sent_gcode"] = True
            except Exception as e:
                info["sent_gcode"] = repr(e)
                state["errors"].append({"panel": name, "where": "_send",
                                        "trace": traceback.format_exc()})
    _shot("%02d_%s" % (i, name), screen)
    _write()
    GLib.timeout_add(500, _show, screen, i + 1)
    return False


def _go_home(screen):
    # The way the home button does it. show_panel("sa_home", remove_all=True)
    # on a panel already in the stack goes back home AND re-attaches it, which
    # left KlipperScreen's main menu attached under whatever opened next --
    # the guide then drew in half the screen (2026-12-03). That was this
    # driver, not the add-on.
    try:
        screen._menu_go_back(home=True)
    except Exception:
        state["errors"].append({"panel": "sa_home", "where": "home",
                                "trace": traceback.format_exc()})
    state["phase"] = "await_guide"       # the runner opens the guide now
    state["await_since"] = time.time()
    _write()
    GLib.timeout_add(500, _watch_guide, screen)
    return False


def _guide_total(screen):
    p = getattr(screen, "panels", {}).get("sa_calibration_guide")
    return int(getattr(p, "_n_steps", 0) or 0)


def _walk_step(screen, n):
    total = _guide_total(screen)
    if n > max(total, 1):
        state["phase"] = "done"
        _write()
        return False
    try:
        import sa_subscription as _sasub
        _sasub.klippy_api(screen).gcode_script("SA_GUIDE STEP=%d" % n)
    except Exception:
        state["errors"].append({"panel": "sa_calibration_guide",
                                "where": "walk %d" % n,
                                "trace": traceback.format_exc()})
    GLib.timeout_add(3000, _walk_check, screen, n)
    return False


def _walk_check(screen, n):
    p = getattr(screen, "panels", {}).get("sa_calibration_guide")
    cur = getattr(screen, "_cur_panels", None) or []
    shown = (getattr(p, "_step", -1) + 1) if p is not None else None
    child = None
    try:
        child = p._page_stack.get_visible_child_name()
    except Exception:
        pass
    state["guide_walk"].append({
        "want": n, "shown": shown, "child": child,
        "total": _guide_total(screen),
        "on_screen": bool(cur) and cur[-1] == "sa_calibration_guide"})
    _shot("guide_%02d" % n, screen)
    _write()
    GLib.timeout_add(300, _walk_step, screen, n + 1)
    return False


def _watch_guide(screen):
    cur = getattr(screen, "_cur_panels", None) or []
    top = cur[-1] if cur else None
    state["top_panel"] = top
    if top == "sa_calibration_guide":
        state["guide_followed"] = True
        state["guide_followed_after"] = round(time.time() - state["await_since"], 1)
        _shot("98_guide_followed", screen)
        # Then walk it: page every step from the printer side, the way the
        # other screen pages it, and see the touchscreen follow each one
        # (TODO "Walk the CALIBRATION GUIDE on KLIPPERSCREEN").
        state["phase"] = "guide_walk"
        state["guide_walk"] = []
        _write()
        GLib.timeout_add(1000, _walk_step, screen, 1)
        return False
    if time.time() - state["await_since"] > 30:
        state["guide_followed"] = False
        _shot("98_guide_not_followed", screen)
        state["phase"] = "done"
        _write()
        return False
    _write()
    return True
