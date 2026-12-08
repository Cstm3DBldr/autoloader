#!/bin/bash
# Report whether KlipperScreen's own add-on loader is present and switched on.
#
# Current KlipperScreen (upstream PR #1770) has its own startup hook for
# add-ons, gated behind `enable_addons` in [main], default False.
# scripts/patch_klipperscreen.sh stands aside once that hook exists (both guard
# on the `_load_addons` marker), so with the flag off the add-on silently stops
# loading: nothing errors, but the touchscreen no longer follows a guide opened
# in Mainsail until an autoloader panel has been opened.
#
# Exit codes:
#   0  upstream hook present AND enable_addons is on   -- nothing to do
#   1  upstream hook present but enable_addons is OFF  -- needs the operator
#   2  no upstream hook (older KlipperScreen)          -- our patch is in charge
#
# Usage: bash scripts/ks_addons_state.sh [ks_path] [klipperscreen.conf]

KS="${1:-${SA_KS_PATH:-${HOME}/KlipperScreen}}"
CONF="${2:-${SA_KS_CONF:-${HOME}/printer_data/config/KlipperScreen.conf}}"

# Only the upstream hook reads `enable_addons`; ours has no gate. So the flag
# appearing in screen.py says which hook is installed.
if ! grep -q "enable_addons" "${KS}/screen.py" 2>/dev/null; then
    exit 2
fi

# Read the flag the way KlipperScreen reads it, not with a grep: KlipperScreen
# drops any line below its auto-generated block that lacks the `#~#` prefix,
# and lets that block override the rest. ks_addons_flag.py mirrors its parser.
if python3 "$(dirname "$0")/ks_addons_flag.py" "${CONF}" get; then
    exit 0
fi
exit 1
