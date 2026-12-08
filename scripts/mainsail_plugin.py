#!/usr/bin/env python3
# Install, refresh or remove the autoloader's Mainsail panel plugin
#
#     mainsail_plugin.py install   copy the plugin and register it
#     mainsail_plugin.py refresh   only if installed: restore a changed or
#                                  missing file and point the registration at it
#     mainsail_plugin.py remove    delete the file and the registration
#     mainsail_plugin.py status    print installed / not installed / unsupported
#
# The panel is registered under mainsail / view.customPanels in Moonraker's
# database, with the file's hash in its URL so browsers never serve a stale copy.
# A Mainsail update replaces plugins/, which is why post_update.sh runs refresh.
#
# Environment: SA_REPO (~/autoloader), SA_MAINSAIL_PATH (~/mainsail),
# SA_MOONRAKER_URL (http://localhost:7125).
# Exit 0 done or nothing to do; 1 an error; 2 no custom-panel support (install).
import glob
import hashlib
import json
import os
import shutil
import sys
import urllib.request

REPO = os.path.expanduser(os.environ.get("SA_REPO", "~/autoloader"))
MAINSAIL = os.path.expanduser(os.environ.get("SA_MAINSAIL_PATH", "~/mainsail"))
MOONRAKER = os.environ.get("SA_MOONRAKER_URL", "http://localhost:7125").rstrip("/")
FILE = "autoloader-panel-plugin.js"
SRC = os.path.join(REPO, "web", "mainsail-plugin", "dist", FILE)
DEST = os.path.join(MAINSAIL, "plugins", FILE)
DB = MOONRAKER + "/server/database/item"
ICON = ("M11 9.8H20L23.4 12L20 14.2H11ZM6.6 9.8h3.2v4.4H6.6Z"
        "M2.9 9.8h2.6v4.4H2.9ZM0.3 9.8h1.7v4.4H0.3Z")


def supported():
    """Does this Mainsail build know about custom panels at all?"""
    for path in glob.glob(os.path.join(MAINSAIL, "assets", "*.js")):
        try:
            with open(path, "rb") as f:
                if b"customPanels" in f.read():
                    return True
        except OSError:
            continue
    return False


def file_hash(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:10]


def get_panels():
    url = DB + "?namespace=mainsail&key=view.customPanels"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return json.load(r)["result"]["value"] or []
    except urllib.error.HTTPError as e:
        if e.code == 404:          # key not created yet: no panels
            return []
        raise


def put_panels(panels):
    data = json.dumps({"namespace": "mainsail", "key": "view.customPanels",
                       "value": panels}).encode()
    req = urllib.request.Request(DB, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=5).read()


def ours(panels):
    return next((p for p in panels if p.get("id") == "autoloader"), None)


def register(hsh, panels):
    entry = "/plugins/%s?v=%s" % (FILE, hsh)
    mine = ours(panels)
    if mine is None:
        panels.append({"id": "autoloader", "title": "Autoloader", "icon": ICON,
                       "collapsible": True, "requiresPrinterObject": "autoloader",
                       "entryUrl": entry})
    elif mine.get("entryUrl") == entry:
        return False
    else:
        mine["entryUrl"] = entry
    put_panels(panels)
    return True


def copy():
    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    if os.path.exists(DEST) and file_hash(DEST) == file_hash(SRC):
        return False
    shutil.copy2(SRC, DEST)
    return True


def main(argv):
    action = argv[1] if len(argv) > 1 else "status"
    try:
        if action == "status":
            if not supported():
                print("unsupported")
            else:
                print("installed" if ours(get_panels()) else "not installed")
            return 0
        if action == "remove":
            if os.path.exists(DEST):
                os.remove(DEST)
            try:
                panels = get_panels()
            except OSError:
                # Moonraker is down. The registration stays, but Mainsail
                # hides it once the autoloader object no longer exists.
                return 0
            if ours(panels):
                put_panels([p for p in panels if p.get("id") != "autoloader"])
                print("removed the Mainsail panel")
            return 0
        if not os.path.isfile(SRC):
            print("the built panel is missing from the repository (%s)" % SRC)
            return 1
        if not os.path.isdir(MAINSAIL):
            print("Mainsail not found at %s" % MAINSAIL)
            return 0 if action == "refresh" else 1
        if action == "install":
            if not supported():
                print("this Mainsail has no custom-panel support")
                return 2
            copied = copy()
            register(file_hash(SRC), get_panels())
            print("installed the Mainsail panel%s" % ("" if copied else " (file already current)"))
            return 0
        if action == "refresh":
            panels = get_panels()
            if not ours(panels):
                return 0           # never installed, or removed: leave it so
            copied = copy()
            moved = register(file_hash(SRC), panels)
            if copied or moved:
                print("Mainsail panel updated -- reload the page once")
            return 0
        print("usage: mainsail_plugin.py install|refresh|remove|status")
        return 1
    except (OSError, ValueError, KeyError) as e:
        print("Mainsail panel: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
