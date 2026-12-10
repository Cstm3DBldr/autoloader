#!/usr/bin/env python3
# Tests for what stays alive under a load's or unload's what-next menu, run
# without a printer
#
# `load_purge` and `unload_done` are a menu waiting for an answer, not a
# calibration. Taking one for a calibration hid the RESTORE dialog from a
# spool put back after an unload, and left a hot nozzle dark.
#
#     python3 tests/test_whatnext_menu.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import autoloader  # noqa: E402
import sa_led_animator  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


# ── The RESTORE dialog ──────────────────────────────────────────────────────
def asked(cal_state, print_state="standby", parking=False, started=True):
    """True if a spool put back on a wiped path is asked about."""
    a = object.__new__(autoloader.Autoloader)
    shown = []
    a._cal_state = cal_state
    a._stashed_profiles = {1: {"material": "PLA", "color_name": "Peanut"}}
    a._stash_announced = set()
    a._stash_ask_after = 20.
    a.reactor = types.SimpleNamespace(
        monotonic=lambda: 21. if started else 11.)
    a._park_active = parking
    a._park_queue = []
    a._has_material_profile = lambda path: False
    a._print_state = lambda: print_state
    a.gcode = types.SimpleNamespace(respond_info=lambda msg: None)
    a.show_dialog = lambda *args, **kw: shown.append(args)
    a._announce_stash(1)
    a._announce_stash(1)              # the monitor calls it every pass
    return len(shown)


check("asked with nothing open", asked(None), 1)
check("asked over the unload menu", asked("unload_done"), 1)
check("asked over the load menu", asked("load_purge"), 1)
check("not asked over a calibration", asked("enc_speed_run"), 0)
check("not asked in a print", asked(None, "printing"), 0)
check("not asked in a pause", asked("unload_done", "paused"), 0)
check("not asked during a park", asked("unload_done", parking=True), 0)
check("not asked while the screens reconnect", asked(None, started=False), 0)


# ── The nozzle light ────────────────────────────────────────────────────────
class Led:
    led_state = [(0., 0., 0., 0.)] * 3


def nozzle(cal_state, warm, worklight=None, busy=False):
    """The state the animator paints on T1's nozzle, T1 mounted."""
    sa = object.__new__(autoloader.Autoloader)
    sa._cal_state = cal_state
    sa._worklight_path = worklight
    sa.path_states = ["partial", "partial"]
    sa.path_color_hexes = ["", ""]
    an = object.__new__(sa_led_animator.SaLedAnimator)
    painted = []
    an._hold_until = 0.
    an.breathing_period, an.smoothing = 4., 0.1
    an.min_brightness, an.max_brightness = 0., 1.
    an._led_chains = [(1, "et1_leds", Led())]
    an._current, an._warm_prev = {}, {}
    an.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=None:
            sa if name == "autoloader" else default)
    an._active_tool_number = lambda: 1
    an._idle_state = lambda t: "ready"
    an._is_tool_warm = lambda tool, t: warm
    an._gcode_busy = lambda: busy
    an._get_nozzle_color = lambda name: name
    an._read_nozzle_state = lambda led: None
    an._emit_nozzle = lambda led, color: painted.append(color)
    an._tick(1.)
    return painted


check("hot under the unload menu", nozzle("unload_done", True), ["heating"])
check("cool under the unload menu", nozzle("unload_done", False), ["staged"])
check("white under the load menu",
      nozzle("load_purge", True, worklight=1), ["ready"])
check("white during an unload",
      nozzle(None, True, worklight=1, busy=True), ["ready"])
check("left alone in a calibration", nozzle("enc_speed_run", True), [])

if failures:
    print("FAILED:")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("test_whatnext_menu: ok")
