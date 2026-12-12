#!/usr/bin/env python3
# Photograph every calibration guide page, on the touchscreen and in Mainsail
#
# docs/SETUP.md shows each guide step as it looks on both screens. Run this
# after changing a page in _GUIDE, then `python3 scripts/gen_docs.py`.
# check_drift.py says when a step has no pictures.
#
# Runs on a PC, against a printer with the autoloader, KlipperScreen and
# Mainsail. It moves nothing: SA_GUIDE only changes which page the screens
# show, and the guide is closed again at the end. It refuses while a print or
# a calibration is running.
#
#     pip install playwright pillow
#     SA_HOST=<printer address> python3 scripts/shoot_guide.py [first-last]
#
# SA_SSH (default pi@$SA_HOST) is the ssh login used to photograph the
# touchscreen; set up key login first. Mainsail is photographed in a headless
# Chrome, or Playwright's own Chromium if Chrome is not installed
# (`python3 -m playwright install chromium`).
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "images", "guide")
HOST = os.environ.get("SA_HOST") or sys.exit("Set SA_HOST to the printer's address.")
SSH = os.environ.get("SA_SSH", "pi@" + HOST)

# Saves the whole X screen KlipperScreen draws on, as PNG bytes on stdout.
KS_GRAB = """
import sys, gi
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk
w = Gdk.get_default_root_window()
pb = Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height())
ok, data = pb.save_to_bufferv('png', [], [])
sys.stdout.buffer.write(data)
"""


def gcode(script):
    url = "http://%s:7125/printer/gcode/script?script=%s" % (HOST, urllib.parse.quote(script))
    with urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=30) as r:
        return json.load(r)


def status():
    url = ("http://%s:7125/printer/objects/query?"
           "autoloader=cal_state&print_stats=state" % HOST)
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)["result"]["status"]


def save(png_bytes, name):
    """Down to 128 colors: these are flat screens, and it saves two thirds."""
    from PIL import Image
    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    im.quantize(colors=128, method=Image.Quantize.MEDIANCUT,
                dither=Image.Dither.NONE).save(os.path.join(OUT, name), optimize=True)


def touchscreen(name):
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=10", SSH,
                        "DISPLAY=:0 ~/.KlipperScreen-env/bin/python -"],
                       input=KS_GRAB.encode(), capture_output=True, timeout=60)
    if r.returncode or not r.stdout.startswith(b"\x89PNG"):
        sys.exit("Could not photograph the touchscreen: %s" % r.stderr.decode()[-300:])
    save(r.stdout, name)


def main():
    from playwright.sync_api import sync_playwright
    spec = sys.argv[1] if len(sys.argv) > 1 else ""
    s = status()
    if s["print_stats"]["state"] in ("printing", "paused") or s["autoloader"]["cal_state"]:
        sys.exit("The printer is busy (%s); run this when it is idle." % s)
    os.makedirs(OUT, exist_ok=True)

    with sync_playwright() as p:
        try:
            br = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            br = p.chromium.launch(headless=True)
        # Tall enough that the longest page is not cut off by its own scrollbar.
        pg = br.new_page(viewport={"width": 1440, "height": 2400})
        pg.goto("http://%s/" % HOST, wait_until="networkidle", timeout=60000)
        pg.wait_for_timeout(4000)

        # The number of pages is whatever the printer says it is.
        url = "http://%s:7125/printer/objects/query?autoloader=guide_pages" % HOST
        with urllib.request.urlopen(url, timeout=10) as r:
            total = len(json.load(r)["result"]["status"]["autoloader"]["guide_pages"])
        a, _, b = spec.partition("-")
        steps = range(int(a or 1), int(b or a or total) + 1)

        # The touchscreen draws the guide as its own panel.
        for n in steps:
            gcode("SA_GUIDE OPEN=1 STEP=%d" % n)
            time.sleep(3.5)
            touchscreen("ks_step_%02d.png" % n)
            print("touchscreen, step %d" % n)

        # Stock Mainsail and Fluidd show it as dialogs. Close the panel's copy
        # first, or its window is still on its way out when the dialog opens.
        gcode("SA_GUIDE OPEN=0")
        pg.wait_for_timeout(2500)
        for n in steps:
            gcode("SA_GUIDE DIALOG=1 STEP=%d" % n)
            title = re.compile(r"Calibration guide . Step %d /" % n)
            dlg = pg.locator(".v-dialog--active").filter(has_text=title).first
            dlg.wait_for(state="visible", timeout=15000)
            pg.wait_for_timeout(600)
            save(dlg.screenshot(), "ms_dialog_step_%02d.png" % n)
            print("Mainsail, step %d" % n)

        gcode("SA_GUIDE OPEN=0")
        br.close()
    print("Done. Now: python3 scripts/gen_docs.py")


if __name__ == "__main__":
    main()
