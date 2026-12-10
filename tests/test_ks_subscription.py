#!/usr/bin/env python3
# Tests for KlipperScreen/sa_subscription.py, run without KlipperScreen
#
# Stands in for KlipperScreen's API class, its websocket and Moonraker's
# subscribe, which hands a change that lands during a re-subscribe to the
# requester in the answer alone.
#
#     python3 tests/test_ks_subscription.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "KlipperScreen"))

FAILED = []


def check(name, ok, detail=""):
    print("  %s  %s%s" % ("ok  " if ok else "FAIL", name,
                          "" if ok else "  -- " + str(detail)))
    if not ok:
        FAILED.append(name)


class MoonrakerApi:
    """KlipperScreen's: subscribes and does not ask for the answer."""

    def __init__(self, ws):
        self._ws = ws

    def object_subscription(self, updates):
        return self._ws.send_method("printer.objects.subscribe", updates)


class Socket:
    """Moonraker, for one connection."""

    def __init__(self):
        self.truth = {"cal_state": "", "entry_filament": [True, True],
                      "guide_open": False, "material_pick": [-1, 0]}
        self.told = dict(self.truth)
        self.sent = []
        self.answers = []       # an answer comes on the main loop, later

    def send_method(self, method, params=None, callback=None, *args):
        self.sent.append((method, params))
        if callback is not None:
            # Both a subscribe and a query answer with everything asked for.
            answer = {"result": {"status": {"autoloader": dict(self.truth)}}}
            self.answers.append((callback, (answer, method, params) + args))
        if method == "printer.objects.subscribe":
            self.told = dict(self.truth)
        return True

    def changes(self):
        out = {k: v for k, v in self.truth.items() if self.told.get(k) != v}
        self.told = dict(self.truth)
        return out


class Printer:
    def __init__(self):
        self.data = {}

    def process_update(self, data):
        for k, v in data.items():
            self.data.setdefault(k, {}).update(v)


class Screen:
    def __init__(self):
        self._ws = Socket()
        self._ws.api = MoonrakerApi(self._ws)
        self.printer = Printer()
        self._cur_panels = ["sa_home"]
        self.opened = []

    def process_update(self, action, data):
        pass

    def show_panel(self, panel, title=None):
        self.opened.append(panel)

    def tick(self):
        """What came back, then Moonraker's push: changed fields only."""
        waiting, self._ws.answers = self._ws.answers, []
        for callback, args in waiting:
            callback(*args)
        diff = self._ws.changes()
        if diff:
            self.printer.process_update({"autoloader": diff})
            self.process_update("notify_status_update", {"autoloader": diff})


pkg = types.ModuleType("ks_includes")
api = types.ModuleType("ks_includes.MoonrakerApi")
api.MoonrakerApi = MoonrakerApi
sys.modules["ks_includes"] = pkg
sys.modules["ks_includes.MoonrakerApi"] = api
gi = types.ModuleType("gi")
repo = types.ModuleType("gi.repository")


class GLib:
    @staticmethod
    def idle_add(fn, *args, **kw):
        fn(*args)

    @staticmethod
    def timeout_add(ms, fn, *args):
        return 1


repo.GLib = GLib
sys.modules["gi"] = gi
sys.modules["gi.repository"] = repo

import sa_subscription as sub  # noqa: E402

screen = Screen()
sub.install_global_popup_watcher(screen)
sub.klippy_api(screen).object_subscription({"objects": {"toolhead": ["x"]}})
screen.process_update("notify_status_update",
                      {"autoloader": dict(screen._ws.truth)})
screen.tick()

print("what-next menu")
screen._ws.truth["cal_state"] = "unload_done"
screen.tick()
check("opens on the first unload", screen.opened == ["sa_post_load"],
      screen.opened)

# The button: the state clears, and the panel change re-subscribes before
# Moonraker's next push.
screen._ws.truth["cal_state"] = ""
sub.mark_user_dismissed("unload_done")
sub.klippy_api(screen).object_subscription({"objects": {"autoloader": None}})
screen.tick()
check("a change in a subscribe's answer is seen", sub._last_cal_state == "",
      sub._last_cal_state)
screen._ws.truth["cal_state"] = "unload_done"
screen.tick()
check("opens again on the next unload",
      screen.opened == ["sa_post_load"] * 2, screen.opened)

print("subscription")
sent = [p["objects"] for m, p in screen._ws.sent
        if m == "printer.objects.subscribe"][-1]
check("sends the union", "toolhead" in sent and "autoloader" in sent, sent)
check("the store took the answer",
      screen.printer.data["autoloader"]["guide_open"] is False)
for name, answer in (("an error", {"error": {"message": "x"}}),
                     ("an empty answer", {}), ("None", None)):
    check("%s is ignored" % name, sub._subscribe_answered(answer) is False)

print()
print("FAILED: %s" % ", ".join(FAILED) if FAILED else "All passed.")
sys.exit(1 if FAILED else 0)
