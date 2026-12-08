#!/bin/bash
# post_update.sh — deploys the files that are not symlinked, after every update.
#
# Moonraker's Update Manager has no post-update hook, so sa_moonraker runs this
# at startup whenever the checkout differs from the last run; install.sh runs
# it too. It must be safe to run repeatedly (idempotent). It installs:
#
#   ~/printer_data/config/autoloader/          the .cfg files, examples/, filament_profiles/
#   ~/KlipperScreen/panels/sa_*.py             KlipperScreen panel modules
#   ~/KlipperScreen/sa_*.py, addons/           KlipperScreen helpers and startup add-on
#   ~/printer_data/config/sa_klipperscreen.conf KlipperScreen menu registration
#   the Mainsail panel plugin                  via scripts/mainsail_plugin.py
#
# If you add a new on-printer destination, add it to this script AND to the
# "Where each file goes on a printer" table in AGENTS.md.

set -e
# Overridable for a non-standard layout, and so the script can be tested
# against a scratch directory without touching a live printer.
REPO="${SA_REPO:-${HOME}/autoloader}"
CONFIG="${SA_CONFIG:-${HOME}/printer_data/config}"
KS="${SA_KS_PATH:-${HOME}/KlipperScreen}"

echo "[POST-UPDATE] Syncing the config files to ${CONFIG}/autoloader/..."
mkdir -p "${CONFIG}/autoloader"
# pin_aliases.cfg, hardware.cfg and parameters.cfg are GENERATED from your
# menuconfig answers, so copying the repo versions over them would discard
# tuned values. When a saved answer file exists, copy everything else and
# regenerate those three in refresh mode, which rebuilds them from the new
# templates and puts every value you had back. With no answer file (a manual
# install that never ran the installer), fall back to copying.
SA_ANSWERS="${CONFIG}/autoloader/.autoloader-config"
SA_GENERATED="pin_aliases.cfg hardware.cfg parameters.cfg"

if [ -f "${SA_ANSWERS}" ] && [ -f "${REPO}/installer/generate.py" ]; then
    for f in "${REPO}"/autoloader/*.cfg; do
        base=$(basename "$f")
        skip=0
        for g in ${SA_GENERATED}; do
            if [ "$base" = "$g" ]; then skip=1; fi
        done
        # `if`, not `[ ... ] && cp`: under `set -e` that form returns non-zero
        # on every SKIPPED file, so the first generated file would abort the
        # whole update.
        if [ "$skip" = "0" ]; then
            cp -f "$f" "${CONFIG}/autoloader/"
        fi
    done
    # generate.py first answers any question the saved answers predate the
    # way the printer was already set up (installer/upgrade_answers.py).
    echo "[POST-UPDATE] Regenerating config from your saved answers..."
    ( cd "${REPO}" && python3 installer/generate.py         --config "${SA_ANSWERS}"         --out "${CONFIG}/autoloader" ) || {
            echo "[POST-UPDATE] ERROR: generation failed; your config was left alone." >&2
            exit 1
        }
else
    cp -f "${REPO}"/autoloader/*.cfg  "${CONFIG}/autoloader/"
fi



# The filament database. KlipperScreen reads brand files from
# config/autoloader/filament_profiles (sa_load_unload.py); without them the
# filament picker is empty, with no error to explain why. Copied file by file,
# never with a delete: a brand file the user added is theirs to keep.
mkdir -p "${CONFIG}/autoloader/filament_profiles"
if ls "${REPO}"/filaments/brands/*.cfg >/dev/null 2>&1; then
    cp -f "${REPO}"/filaments/brands/*.cfg "${CONFIG}/autoloader/filament_profiles/"
    echo "[POST-UPDATE] Filament database: $(ls "${REPO}"/filaments/brands/*.cfg | wc -l) brand file(s)."
fi

# Worked examples the user copies and adapts. Always refreshed, because
# nobody edits these in place -- the copy they edit lives in leds/.
mkdir -p "${CONFIG}/autoloader/examples"
cp -f "${REPO}"/autoloader/examples/*.cfg "${CONFIG}/autoloader/examples/" 2>/dev/null || true

# Created empty and then left alone. autoloader.cfg includes leds/*.cfg,
# which is inert while the directory is empty, and anything the user puts
# here is theirs: NOTHING in this script may write to or delete from it, or
# an update would silently discard their LED tuning.
mkdir -p "${CONFIG}/autoloader/leds"

# Answered in the installer. Absent (an install that predates the question,
# or a hand-made one) means yes, so an existing setup is never silently
# stripped of panels it already had.
sa_answer() {
    [ -f "${SA_ANSWERS}" ] || { echo "y"; return; }
    if grep -q "^# CONFIG_${1} is not set" "${SA_ANSWERS}"; then echo "n"
    elif grep -q "^CONFIG_${1}=y" "${SA_ANSWERS}"; then echo "y"
    elif grep -q "^CONFIG_${1}=n" "${SA_ANSWERS}"; then echo "n"
    else echo "${2:-y}"; fi
}
WANT_KS_PANELS="$(sa_answer KLIPPERSCREEN_PANELS)"
WANT_KS_HOOK="$(sa_answer KLIPPERSCREEN_ADDON_HOOK)"

echo "[POST-UPDATE] Syncing KlipperScreen panels..."
if [ "${WANT_KS_PANELS}" != "y" ]; then
    echo "[POST-UPDATE]   (touchscreen panels turned off in the installer — skipping)"
elif [ -d "${KS}/panels" ]; then
    cp -f "${REPO}"/KlipperScreen/panels/sa_*.py "${KS}/panels/"
    cp -f "${REPO}"/KlipperScreen/sa_*.py        "${KS}/"        2>/dev/null || true
    cp -f "${REPO}"/KlipperScreen/sa_klipperscreen.conf "${CONFIG}/" 2>/dev/null || true

    # The add-on that starts watching at boot, plus the hook that runs it.
    # A KlipperScreen update replaces screen.py and silently takes the hook
    # with it, so this re-applies on every update rather than once. It is
    # idempotent and refuses to touch a screen.py it does not recognize.
    if [ "${WANT_KS_HOOK}" = "y" ]; then
        mkdir -p "${KS}/addons"
        cp -f "${REPO}"/KlipperScreen/addons/*.py "${KS}/addons/" 2>/dev/null || true
        bash "${REPO}/scripts/patch_klipperscreen.sh" || true

        # KlipperScreen may carry its own hook (upstream #1770), in which case
        # our patch stands aside and the add-on loads only if `enable_addons`
        # is on. That flag is OFF by default and the failure is silent: the
        # touchscreen just stops following a guide opened in Mainsail. Say so
        # rather than switching on code execution the operator never agreed to.
        #
        # The answer is the exit code, and this script runs under `set -e`:
        # called bare, a 1 or a 2 (both normal answers) would abort the update.
        KS_ADDON_STATE=0
        bash "${REPO}/scripts/ks_addons_state.sh" "${KS}" "${CONFIG}/KlipperScreen.conf" \
            || KS_ADDON_STATE=$?
        case "${KS_ADDON_STATE}" in
            1)
                echo "[POST-UPDATE]   NOTE: KlipperScreen now has its own add-on"
                echo "[POST-UPDATE]         loader, and it is OFF by default."
                echo "[POST-UPDATE]         sa_autoloader will NOT run until you"
                echo "[POST-UPDATE]         add this under [main] in"
                echo "[POST-UPDATE]         ${CONFIG}/KlipperScreen.conf :"
                echo "[POST-UPDATE]"
                echo "[POST-UPDATE]             enable_addons: True"
                echo "[POST-UPDATE]"
                echo "[POST-UPDATE]         or turn on Settings > Enable Add-ons."
                echo "[POST-UPDATE]         Everything else keeps working without it;"
                echo "[POST-UPDATE]         the touchscreen just will not follow a"
                echo "[POST-UPDATE]         guide opened in Mainsail until a panel"
                echo "[POST-UPDATE]         has been opened once."
                ;;
            0) echo "[POST-UPDATE]   (KlipperScreen's own add-on loader, enabled)" ;;
        esac
    else
        # Turned off after having been on: take the hook and the add-on back
        # out rather than leaving a modified screen.py behind.
        rm -f "${KS}/addons/sa_autoloader.py" 2>/dev/null || true
        bash "${REPO}/scripts/patch_klipperscreen.sh" --revert 2>/dev/null || true
        echo "[POST-UPDATE]   (startup hook turned off — KlipperScreen left unmodified)"
    fi

    # Icons are per-theme in KlipperScreen, so the file goes into every theme
    # that is installed rather than just the active one — the active theme is
    # not always pinned in config, and a missing icon renders as a blank tile.
    for theme_images in "${KS}"/styles/*/images; do
        [ -d "$theme_images" ] && cp -f "${REPO}"/KlipperScreen/images/*.svg "$theme_images/" 2>/dev/null || true
    done
else
    echo "[POST-UPDATE]   (KlipperScreen not installed — skipping panel sync)"
fi

# Rename backups named <file>.bak.<epoch> to names Mainsail's "Hide backup
# files" actually hides: .bkp for ours, Klipper's printer-YYYYMMDD_HHMMSS.cfg
# for printer.cfg. Only files our own code wrote (everything in autoloader/,
# and the installer's printer.cfg backup), so another tool's files are never
# touched. The timestamp is kept, converted from the epoch. Idempotent:
# renamed files no longer match, and a name already taken is left alone.
sa_rename_backup() {
    local f="$1" epoch stamp dir base new
    epoch="${f##*.bak.}"
    dir="$(dirname "$f")"; base="$(basename "$f" ".bak.${epoch}")"
    if [ "$base" = "printer.cfg" ]; then
        stamp="$(date -d "@${epoch}" +%Y%m%d_%H%M%S 2>/dev/null)" || return 0
        new="${dir}/printer-${stamp}.cfg"
    else
        stamp="$(date -d "@${epoch}" +%Y-%m-%d-%H%M%S 2>/dev/null)" || return 0
        new="${dir}/${base}.${stamp}.bkp"
    fi
    [ -e "$new" ] && return 0
    mv -n "$f" "$new" && SA_RENAMED=$((SA_RENAMED + 1))
}
SA_RENAMED=0
for f in "${CONFIG}"/autoloader/*.bak.[0-9]*[0-9] "${CONFIG}"/printer.cfg.bak.[0-9]*[0-9]; do
    [ -f "$f" ] || continue
    case "${f##*.bak.}" in *[!0-9]*|'') continue ;; esac
    sa_rename_backup "$f"
done
if [ "$SA_RENAMED" -gt 0 ]; then
    echo "[POST-UPDATE] Renamed ${SA_RENAMED} old backup(s) so Mainsail's \"Hide backup files\" hides them."
fi

# The Klipper modules are symlinks into this checkout, made by install.sh.
# An update can add a module or retire one, so keep the links in step: link a
# new module (never over a file that is not a link), and remove links into
# this checkout that point at nothing, which a retired module leaves behind.
EXTRAS="${SA_KLIPPER_PATH:-${HOME}/klipper}/klippy/extras"
if [ -d "${EXTRAS}" ]; then
    for src in "${REPO}"/klipper/extras/*.py; do
        dst="${EXTRAS}/$(basename "$src")"
        if [ ! -e "$dst" ] && [ ! -L "$dst" ]; then
            ln -s "$src" "$dst"
            echo "[POST-UPDATE] Linked the new Klipper module $(basename "$src")."
        fi
    done
    for dst in "${EXTRAS}"/*.py; do
        if [ -L "$dst" ] && [ ! -e "$dst" ]; then
            case "$(readlink "$dst")" in
                "${REPO}"/klipper/extras/*)
                    rm -f "$dst"
                    echo "[POST-UPDATE] Removed the link to the retired module $(basename "$dst")." ;;
            esac
        fi
    done
fi

# The Mainsail panel, where it was installed. A Mainsail update replaces its
# web root and takes the plugin file with it; this puts it back, and points
# the registration at the new file so browsers fetch it without a hard refresh.
SA_REPO="${REPO}" python3 "${REPO}/scripts/mainsail_plugin.py" refresh 2>/dev/null \
    | sed 's/^/[POST-UPDATE] /' || true

# Which version these files came from. sa_moonraker compares it with the
# checkout at startup and runs this script when they differ -- Moonraker's
# Update Manager pulls the code but has no hook to run anything afterwards.
git -C "${REPO}" rev-parse HEAD > "${CONFIG}/autoloader/.post_update_rev" 2>/dev/null || true

echo "[POST-UPDATE] Sync complete."
