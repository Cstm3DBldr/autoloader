# Autoloader add-on for KlipperScreen, run once at startup
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# KlipperScreen delivers status only to the panel on screen, so the watcher
# that lets the touchscreen follow a guide opened in Mainsail is installed
# here, before any autoloader panel has been opened. Loaded by the `addons/`
# hook in screen.py (see scripts/patch_klipperscreen.sh).
import logging


def init(screen):
    """Called once by KlipperScreen at startup, with the screen instance."""
    try:
        import sa_subscription
    except Exception:
        logging.exception("sa_autoloader: sa_subscription is not importable")
        return
    sa_subscription.install_global_popup_watcher(screen)
    logging.info("sa_autoloader: watching for autoloader events from startup")
