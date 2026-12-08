# UI preferences for the Autoloader KlipperScreen panels
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Stored beside user.cfg and variables.cfg, outside the repo checkout:
# post_update.sh never overwrites that directory and config backups include it.
import json
import logging
import os

_PREFS_PATH = os.path.expanduser(
    "~/printer_data/config/autoloader/sa_ui_prefs.json")

_DEFAULTS = {
    "accent_color":  "#1565C0",   # button underline accent
    "hover_color":   "#1976D2",
    "active_color":  "#0D47A1",
}

_prefs = None


def _write(path, prefs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, 'w') as f:
        json.dump(prefs, f, indent=2)
    os.replace(tmp, path)


def load():
    global _prefs
    _prefs = dict(_DEFAULTS)
    try:
        if os.path.isfile(_PREFS_PATH):
            with open(_PREFS_PATH) as f:
                _prefs.update(json.load(f))
    except (OSError, ValueError) as e:
        logging.warning("sa_ui_prefs: could not read %s, using defaults: %s",
                        _PREFS_PATH, e)
    return _prefs


def save(updates):
    if _prefs is None:
        load()
    _prefs.update(updates)
    try:
        _write(_PREFS_PATH, _prefs)
    except OSError as e:
        logging.warning("sa_ui_prefs: could not save %s: %s", _PREFS_PATH, e)


def get(key, default=None):
    if _prefs is None:
        load()
    return _prefs.get(key, _DEFAULTS.get(key, default))
