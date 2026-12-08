#!/usr/bin/env bash
#
# Give KlipperScreen an add-on hook, so code can run at startup.
# post_update.sh runs it on every update; `--revert` undoes it.
#
# WHY THIS EXISTS
#
# KlipperScreen hands printer status to the panel currently on screen and to
# nothing else:
#
#     def process_update(self, *args):
#         self.base_panel.process_update(*args)
#         if self._cur_panels and hasattr(self.panels[...], "process_update"):
#             self.panels[self._cur_panels[-1]].process_update(*args)
#
# Without upstream's add-on loader there is no startup hook, and panels are
# imported lazily by import_module(f"panels.{panel}"), so an add-on can only
# start watching once one of its own panels has been opened. For the
# autoloader that means a freshly started touchscreen ignores a guide opened
# in Mainsail.
#
# This adds the smallest generic hook: at the end of __init__, import every
# module in KlipperScreen's addons/ directory and call its init(screen).
# KlipperScreen builds that ship their own loader (upstream PR #1770) carry the
# same `_load_addons` marker and are left alone.
#
# SAFETY
#
# This edits a file that runs the printer's UI, so:
#   * it refuses to run unless the exact expected anchor is present;
#   * it is idempotent -- a second run is a no-op;
#   * it backs the file up before touching it;
#   * it byte-compiles the result and restores the backup if that fails;
#   * `--revert` puts the original back.
#
# A KlipperScreen update overwrites screen.py and silently removes the hook,
# which is why post_update.sh runs this every time rather than once.

set -euo pipefail

KS_DIR="${SA_KLIPPERSCREEN_PATH:-$HOME/KlipperScreen}"
SCREEN="$KS_DIR/screen.py"
MARKER="_load_addons"
PYBIN="${SA_KS_PYTHON:-$HOME/.KlipperScreen-env/bin/python}"
[ -x "$PYBIN" ] || PYBIN="$(command -v python3 || true)"

say() { printf '  %s\n' "$*"; }

if [ ! -f "$SCREEN" ]; then
    say "KlipperScreen not found at $SCREEN - nothing to patch"
    exit 0
fi

# ── revert ────────────────────────────────────────────────────────────────
# Only OUR hook is ever reverted. Upstream's own loader (#1770) carries the
# same marker but reads enable_addons, and it is KlipperScreen's code, not ours.
# Prefer KlipperScreen's git checkout as the original: the newest .sa-bak is
# the file from before our patch, which after a KlipperScreen update is older
# than the code around it, so copying it back would put old code over new.
if [ "${1:-}" = "--revert" ]; then
    if ! grep -q "$MARKER" "$SCREEN" || grep -q "enable_addons" "$SCREEN"; then
        say "no add-on hook of ours in screen.py - nothing to revert"
        exit 0
    fi
    if git -C "$KS_DIR" ls-files --error-unmatch screen.py >/dev/null 2>&1; then
        git -C "$KS_DIR" checkout -- screen.py
        say "reverted screen.py to KlipperScreen's own copy (git checkout)"
        exit 0
    fi
    newest="$(ls -1t "$KS_DIR"/screen.py.sa-bak.* 2>/dev/null | head -1 || true)"
    if [ -z "$newest" ]; then
        say "screen.py carries our hook but there is no backup to revert to"
        exit 1
    fi
    cp "$newest" "$SCREEN"
    say "reverted screen.py from $(basename "$newest")"
    exit 0
fi

# ── already done? ─────────────────────────────────────────────────────────
if grep -q "$MARKER" "$SCREEN"; then
    # Two different reasons to find the marker. Ours has no gate; upstream's
    # (KlipperScreen#1770) reads `enable_addons` and defaults it off, so
    # "already present" on an upstream build does not mean the add-on runs.
    if grep -q "enable_addons" "$SCREEN"; then
        say "KlipperScreen has its own addon loader now (#1770) — nothing to patch."
        say "  It is gated on 'enable_addons' in [main], which defaults to False."
        say "  Run scripts/ks_addons_state.sh to see whether it is switched on."
    else
        say "addon hook already present (applied by this script)"
    fi
    exit 0
fi

# ── the anchor ────────────────────────────────────────────────────────────
# Two lines at the end of __init__. Matching both, rather than just one, so a
# reshuffle upstream fails loudly here instead of putting the call somewhere
# it does not belong.
ANCHOR_A='        self.log_notification("KlipperScreen Started", 1)'
ANCHOR_B='        self.initial_connection()'

if ! grep -qF "$ANCHOR_A" "$SCREEN" || ! grep -qF "$ANCHOR_B" "$SCREEN"; then
    say "SKIPPED: screen.py does not match the expected shape."
    say "         KlipperScreen has changed; the addon hook was not applied."
    say "         The autoloader still works, but a cold-started touchscreen"
    say "         will not follow a guide opened in Mainsail until an"
    say "         autoloader panel is opened once."
    exit 0
fi

BACKUP="$SCREEN.sa-bak.$(date +%s)"
cp "$SCREEN" "$BACKUP"

"$PYBIN" - "$SCREEN" <<'PYEOF'
import io, sys

path = sys.argv[1]
s = io.open(path, encoding='utf-8').read()

anchor = ('        self.log_notification("KlipperScreen Started", 1)\n'
          '        self.initial_connection()')
call = ('        self.log_notification("KlipperScreen Started", 1)\n'
        '        self._load_addons()\n'
        '        self.initial_connection()')
assert anchor in s, "anchor vanished between check and patch"
s = s.replace(anchor, call, 1)

method_anchor = '    def process_update(self, *args):'
method = '''    def _load_addons(self):
        """Give each addons/*.py an init(screen) call, once, at startup.

        process_update reaches only the panel currently on screen, so an
        add-on has nowhere to stand: it cannot watch the printer while the
        user is elsewhere, and has no point at which to subscribe to the
        objects it cares about. This is that point.

        Loaded by path under a private module name rather than by putting the
        directory on sys.path, so an add-on called json.py cannot shadow the
        standard library. The directory is inside the KlipperScreen install
        and not the config directory, which is writable through Moonraker's
        file API -- add-ons there would turn a remote write into code that
        runs at startup.

        A broken add-on must never stop KlipperScreen from starting.
        """
        import importlib.util
        addon_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "addons")
        if not os.path.isdir(addon_dir):
            return
        for entry in sorted(os.listdir(addon_dir)):
            if not entry.endswith(".py") or entry.startswith("_"):
                continue
            name = entry[:-3]
            try:
                spec = importlib.util.spec_from_file_location(
                    f"ks_addons.{name}", os.path.join(addon_dir, entry))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                init = getattr(module, "init", None)
                if callable(init):
                    init(self)
                    logging.info(f"Addon loaded: {name}")
            except Exception:
                logging.exception(f"Failed to load addon {name}")

'''
assert method_anchor in s, "process_update not found"
s = s.replace(method_anchor, method + method_anchor, 1)

io.open(path, 'w', encoding='utf-8', newline='\n').write(s)
PYEOF

if ! "$PYBIN" -m py_compile "$SCREEN" 2>/dev/null; then
    cp "$BACKUP" "$SCREEN"
    say "FAILED: patched screen.py does not compile - original restored"
    exit 1
fi

say "addon hook added to screen.py (backup: $(basename "$BACKUP"))"
