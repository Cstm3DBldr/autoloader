# Security

## Reporting

Please report a vulnerability privately, through GitHub's **Report a
vulnerability** button on this repository's Security tab. Do not open a public
issue for it. Say whether you want to be credited in the fix.

## What counts

The autoloader runs inside Klipper and Moonraker, with their permissions, so
treat it as part of the printer's control software:

- **Anything that heats or moves the machine when it should not:** a heater
  left on after a failed operation, a move from an untrusted position, or a
  sequence that starts by itself when it should be started by a person. On a
  3D printer these are safety problems, not only bugs.
- **The installer and the update hook.** `install.sh` edits the user's config
  files and links code into Klipper and Moonraker. `post_update.sh` runs after
  every update, started by the Moonraker component.
- **The Moonraker component** adds two read-only endpoints,
  `/machine/autoloader/brands` and `/machine/autoloader/filaments`, behind
  Moonraker's own authorization.
- **Files read from disk,** such as filament profiles and G-code headers read
  by the material check.

## What is not in scope

Klipper, Moonraker, KlipperScreen and Mainsail themselves. Report problems in
those to their own projects.
