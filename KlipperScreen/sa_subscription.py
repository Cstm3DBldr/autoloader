# Object subscription and status watcher shared by the autoloader panels
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Moonraker's printer.objects.subscribe REPLACES a connection's previous
# subscription, so a panel subscribing to only `autoloader` would stop
# KlipperScreen's own displays (the toolhead temperature among them) from
# updating. Every subscribe goes through the union kept here instead.
import logging

# KlipperScreen API, both generations. After v0.4.6 `_ws.klippy` became
# `_ws.api` and the blocking `screen.apiclient` was removed; every panel
# goes through these two helpers so it works on either.

def klippy_api(screen):
    """KlipperScreen's Moonraker API object: `_ws.api`, or `_ws.klippy`."""
    ws = screen._ws
    api = getattr(ws, "api", None)
    return api if api is not None else ws.klippy


def query_objects(screen, objects, callback):
    """One printer.objects.query; callback({object name: fields}).

    With screen.apiclient the query is a blocking REST call and the callback
    runs before this returns; without it the callback runs on the GTK main
    loop when the websocket answers. A failed query delivers {}.
    """
    def deliver(status):
        try:
            callback(status if isinstance(status, dict) else {})
        except Exception:
            logging.exception("sa_subscription: query callback failed")

    client = getattr(screen, "apiclient", None)
    if client is not None:
        status = {}
        try:
            from urllib.parse import quote
            resp = client.send_request(
                "printer/objects/query?" + "&".join(quote(n) for n in objects))
            status = (resp or {}).get("status", {}) or {}
        except Exception:
            logging.exception("sa_subscription: query failed")
        deliver(status)
        return

    def answered(response, method, params, *extra):
        response = response or {}
        if "error" in response:
            logging.warning("sa_subscription: query failed: %s",
                            response["error"])
        deliver((response.get("result") or {}).get("status", {}) or {})
        return False   # an idle_add callback: True would run it again

    sent = False
    try:
        sent = screen._ws.send_method(
            "printer.objects.query", {"objects": dict(objects)}, answered)
    except Exception:
        logging.exception("sa_subscription: query failed")
    if not sent:
        deliver({})

# Global popup watcher. KlipperScreen forwards status updates only to the
# panel on screen, so a watcher inside a panel misses a load started from
# Mainsail. screen.process_update is wrapped once instead: the original runs
# first, then the autoloader transitions are checked whatever is on screen.

_watcher_installed = False
_screen = None              # KlipperScreen's screen, once the watcher is in
_last_guide_open = False
_last_material_pick = None  # count from material_pick, see autoloader.py
_subscribed = False
_last_cal_state    = None
_last_entry        = []
_initialized       = False  # baseline from first observation (no trigger)

# SA_RESPOND is processed asynchronously, so after the user dismisses
# sa_post_load the next updates can still carry the same cal_state and would
# reopen it. Reopening is suppressed while cal_state still equals the value
# at dismiss time.
_dismissed_at_cal_state = None


def mark_user_dismissed(cal_state):
    """Suppress reopening sa_post_load until cal_state changes."""
    global _dismissed_at_cal_state
    _dismissed_at_cal_state = cal_state

def install_global_popup_watcher(screen):
    """Wrap screen.process_update so autoloader popups open from any panel.

    Idempotent: patches once per run.
    """
    global _watcher_installed, _screen
    if _watcher_installed:
        return
    _watcher_installed = True
    _screen = screen
    install_subscription_merge()
    # Logged so the log answers "was anything watching?"; a missing watcher
    # looks exactly like a broken feature.
    logging.info("sa_subscription: global watcher installed")
    original = screen.process_update

    def wrapped(*args, **kwargs):
        result = original(*args, **kwargs)
        try:
            _on_status(screen, *args)
        except Exception:
            logging.exception("sa_subscription: popup watcher failed")
        return result

    screen.process_update = wrapped


_additive = False
_subscribed_objects = {}


def install_subscription_merge():
    """Send the union of every subscription asked for, not just the last one.

    This also keeps `autoloader` subscribed when KlipperScreen re-subscribes
    with its own list after a Klippy restart.
    """
    global _additive
    if _additive:
        return True
    try:
        # Newer KlipperScreen has a MoonrakerApi module; older ones keep the
        # class in KlippyWebsocket.
        from ks_includes.MoonrakerApi import MoonrakerApi
    except ImportError:
        try:
            from ks_includes.KlippyWebsocket import MoonrakerApi
        except Exception:
            logging.exception(
                "sa_subscription: cannot make subscriptions additive")
            return False

    original = MoonrakerApi.object_subscription

    def wrapped(self, updates):
        global _subscribed_objects
        incoming = (updates or {}).get("objects") or {}
        _subscribed_objects = merge_objects(_subscribed_objects, incoming)
        updates = {"objects": dict(_subscribed_objects)}
        ws = getattr(self, "_ws", None)
        if ws is None:
            return original(self, updates)
        # original() with one difference: it does not ask for the answer.
        return ws.send_method("printer.objects.subscribe", updates,
                              _subscribe_answered)

    MoonrakerApi.object_subscription = wrapped
    _additive = True
    logging.info("sa_subscription: subscriptions are additive")
    return True


def _subscribe_answered(response, method=None, params=None, *extra):
    """Treat a subscribe's answer as the status update it is.

    A field that changes while a connection re-subscribes reaches it in the
    answer and nowhere else: Moonraker pushes the difference to every OTHER
    subscriber. KlipperScreen drops the answer, and every panel re-subscribes
    when it opens, so a button that both changes the printer's state and
    changes panel lost the change about half the time. The what-next menu
    then never opened again: the watcher still held the old cal_state, so
    the next one was no change.
    """
    status = ((response or {}).get("result") or {}).get("status")
    screen = _screen
    if (screen is not None and isinstance(status, dict) and status
            and getattr(screen, "printer", None)):
        try:
            screen.printer.process_update(status)
            screen.process_update("notify_status_update", status)
        except Exception:
            logging.exception("sa_subscription: subscribe answer failed")
    return False   # an idle_add callback: True would run it again


def _poll_once(screen):
    """Read the autoloader object and hand it to KlipperScreen's store."""
    def got(status):
        sa = status.get("autoloader")
        if isinstance(sa, dict) and sa:
            screen.printer.process_update({"autoloader": sa})
            screen.process_update("notify_status_update", {"autoloader": sa})
    query_objects(screen, {"autoloader": None}, got)
    return True


def _start_polling(screen, interval_ms=1000):
    """Fallback for a KlipperScreen whose subscription call cannot be wrapped.

    Not a subscription: one would replace the host's and stop its
    temperatures, while a poll cannot affect anything else.
    """
    from gi.repository import GLib
    GLib.timeout_add(interval_ms, _poll_once, screen)
    logging.info("sa_subscription: cannot add to the subscription safely - "
                 "polling the autoloader object every %dms instead",
                 interval_ms)


def _ensure_subscription(screen):
    """Subscribe to the autoloader object, once.

    KlipperScreen's own subscription does not include `autoloader`, so the
    watcher alone receives nothing. Deferred to the first status update
    because the websocket is not connected yet at startup.
    """
    global _subscribed
    if _subscribed:
        return
    if not _additive:
        # Replacing the host's subscription would take its heaters, sensors,
        # fans and LEDs off the wire; poll instead.
        _start_polling(screen)
        _subscribed = True
        return
    try:
        klippy_api(screen).object_subscription(
            {"objects": build_subscription(screen)})
    except Exception:
        logging.exception("sa_subscription: could not subscribe")
        return
    _subscribed = True

    # Moonraker sends only CHANGED fields after subscribing, so a value that
    # never changes again would never arrive. One query seeds every field.
    def seeded(status):
        sa = status.get("autoloader")
        if isinstance(sa, dict) and sa:
            screen.printer.process_update({"autoloader": sa})
            logging.info("sa_subscription: subscribed and seeded %d fields"
                         % len(sa))
            return
        logging.info("sa_subscription: subscribed to the autoloader object "
                     "(not seeded - values that never change will be missing)")
    query_objects(screen, {"autoloader": None}, seeded)


def _on_status(screen, *args):
    """Open the matching panel on autoloader status transitions."""
    global _last_cal_state, _last_entry, _initialized
    if not args or args[0] != "notify_status_update":
        return
    _ensure_subscription(screen)
    if len(args) < 2 or not isinstance(args[1], dict):
        return
    sa = args[1].get("autoloader")
    if not isinstance(sa, dict):
        return


    global _dismissed_at_cal_state, _last_guide_open, _last_material_pick
    cal   = sa.get("cal_state")
    entry = sa.get("entry_filament")

    # The first observation is a baseline and opens nothing, so filament
    # already at a sensor or a stale cal_state does not pop a panel at boot.
    # guide_open is the exception: it means the guide is open on another
    # screen now, so an already-open guide is followed at once.
    if not _initialized:
        _last_cal_state = cal if cal is not None else _last_cal_state
        if isinstance(entry, list):
            _last_entry = list(entry)
        _last_guide_open = bool(sa.get("guide_open", False))
        pick = sa.get("material_pick")
        if isinstance(pick, list) and len(pick) == 2:
            _last_material_pick = pick[1]
        _initialized = True
        if _last_guide_open:
            logging.info(
                "sa_subscription: guide already open elsewhere -> following it")
            from gi.repository import GLib
            stack = getattr(screen, "_cur_panels", None) or []
            if (stack[-1] if stack else None) != "sa_calibration_guide":
                GLib.idle_add(screen.show_panel, "sa_calibration_guide",
                              "Calibration Guide")
        return

    # Re-arm the popup once cal_state moves away from the dismissed value.
    if (_dismissed_at_cal_state is not None
            and cal != _dismissed_at_cal_state):
        _dismissed_at_cal_state = None

    from gi.repository import GLib

    # guide_open transition: open or leave the calibration guide, so every UI
    # follows the printer's flag. Only transitions act; acting on the level
    # would fight an operator who navigates away from an open guide.
    guide_open = sa.get("guide_open")
    if isinstance(guide_open, bool) and guide_open != _last_guide_open:
        logging.info("sa_subscription: guide_open %r -> %r"
                     % (_last_guide_open, guide_open))
        _last_guide_open = guide_open
        # _cur_panels is a stack; its last entry is what is on screen.
        stack = getattr(screen, "_cur_panels", None) or []
        current = stack[-1] if stack else None
        if guide_open:
            if current != "sa_calibration_guide":
                GLib.idle_add(screen.show_panel, "sa_calibration_guide",
                              "Calibration Guide")
        elif current == "sa_calibration_guide":
            # Closed elsewhere: go back rather than show_panel, so the
            # touchscreen returns to where it came from.
            GLib.idle_add(screen._menu_go_back)

    # material_pick: NEW FILAMENT in the restore dialog asked for a path's
    # material list. Acts on the count changing, like guide_open.
    pick = sa.get("material_pick")
    if (isinstance(pick, list) and len(pick) == 2
            and pick[1] != _last_material_pick):
        _last_material_pick = pick[1]
        if int(pick[0]) >= 0:
            GLib.idle_add(_open_material_pick, screen, int(pick[0]))

    # cal_state transition: post-load action popup. Calibration prompts need
    # nothing here; they use Klipper's action:prompt_* protocol, which
    # KlipperScreen renders itself.
    if cal is not None and cal != _last_cal_state:
        logging.info(
            "sa_subscription: cal_state %r -> %r (dismissed_at=%r)"
            % (_last_cal_state, cal, _dismissed_at_cal_state))
        if cal == _dismissed_at_cal_state:
            logging.info("sa_subscription: suppressed (user dismissed)")
        elif cal in ("load_purge", "unload_done"):
            logging.info("sa_subscription: opening sa_post_load")
            GLib.idle_add(
                screen.show_panel, "sa_post_load", "Autoloader Action")
        _last_cal_state = cal

    # Entry sensor rising edge (filament inserted): load/unload panel. Not
    # while the guide is open or a calibration runs: their steps insert
    # filament on purpose (the entry sensor test asks for exactly that), and
    # the panel would bury the step's prompt and, by leaving the guide panel,
    # close the guide.
    if isinstance(entry, list):
        stack = getattr(screen, "_cur_panels", None) or []
        busy = (_last_guide_open
                or (stack[-1] if stack else None) == "sa_calibration_guide"
                or (bool(_last_cal_state)
                    and _last_cal_state not in ("load_purge", "unload_done")))
        for i, active in enumerate(entry):
            was = _last_entry[i] if i < len(_last_entry) else False
            if not was and active:
                if busy:
                    logging.info("sa_subscription: T%d inserted during the "
                                 "guide or a calibration -- load/unload panel "
                                 "not opened" % i)
                else:
                    GLib.idle_add(
                        screen.show_panel, "sa_load_unload", "Load / Unload")
        _last_entry = list(entry)


def _open_material_pick(screen, tool):
    """Load / Unload on *tool*'s material list."""
    from gi.repository import GLib
    stack = getattr(screen, "_cur_panels", None) or []
    if (stack[-1] if stack else None) != "sa_load_unload":
        screen.show_panel("sa_load_unload", "Load / Unload")
    panel = (getattr(screen, "panels", None) or {}).get("sa_load_unload")
    if panel is not None and hasattr(panel, "pick_material"):
        # After the panel has been built and shown, not during: a panel
        # populated before show_all() is built but not drawn.
        GLib.idle_add(panel.pick_material, tool)
    return False


def merge_objects(a, b):
    """Union of two subscription dicts. None means "every field"."""
    out = dict(a or {})
    for key, fields in (b or {}).items():
        if key not in out:
            out[key] = None if fields is None else list(fields)
        elif out[key] is None or fields is None:
            out[key] = None
        else:
            out[key] = sorted(set(out[key]) | set(fields))
    return out


def build_subscription(screen, num_paths=0, include_encoders=False):
    """Subscription dict for an autoloader panel.

    include_encoders adds each `sa_encoder N` object for N < num_paths.
    """
    objs = {
        "autoloader":         None,
        # base_panel reads toolhead.extruder to pick the temperature shown in
        # the top bar; without it that display ignores tool changes.
        "toolhead":           ["homed_axes", "extruder", "position",
                               "estimated_print_time", "print_time",
                               "max_accel", "max_velocity",
                               "minimum_cruise_ratio",
                               "square_corner_velocity"],
        # Read by KlipperScreen's own panels for state and progress.
        "gcode_move":         ["extrude_factor", "gcode_position",
                               "homing_origin", "speed_factor", "speed"],
        "idle_timeout":       ["state"],
        "pause_resume":       ["is_paused"],
        "print_stats":        ["print_duration", "total_duration",
                               "filament_used", "filename", "state",
                               "message", "info"],
        "virtual_sdcard":     ["file_position", "is_active", "progress"],
        "webhooks":           ["state", "state_message"],
        "motion_report":      ["live_position", "live_velocity",
                               "live_extruder_velocity"],
        "fan":                ["speed"],
        "display_status":     ["progress", "message"],
        # sa_main marks the mounted tool from this and pulses the marker while
        # status is "changing". tool_number is the ACTIVE tool and flips
        # partway through a change; the target tool is never exposed.
        "toolchanger":        ["status", "tool", "tool_number",
                               "detected_tool_number"],
    }
    if include_encoders:
        for i in range(num_paths):
            objs["sa_encoder %d" % i] = None
    # Every extruder, heater, sensor and fan, for base_panel's displays.
    try:
        for tool in screen.printer.get_tools():
            objs[tool] = ["target", "temperature", "pressure_advance",
                          "smooth_time", "power"]
        for h in screen.printer.get_heaters():
            objs[h] = ["target", "temperature", "power"]
        for s in screen.printer.get_temp_sensors():
            objs[s] = ["temperature"]
        for f in screen.printer.get_fans():
            objs[f] = ["speed"]
        for fs in screen.printer.get_filament_sensors():
            objs[fs] = ["enabled", "filament_detected"]
    except Exception:
        # Printer object not initialized yet: return what we have.
        pass
    return objs
