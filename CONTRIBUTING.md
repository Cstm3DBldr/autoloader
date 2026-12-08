# Contributing

Thank you for helping. Start with [AGENTS.md](AGENTS.md): it is written for
people as much as for AI coding agents, and it covers the project's scope,
where everything lives, and the rules each change is held to.

## Reporting a problem

Open an issue and include:

- what you ran, and what happened instead
- the console lines starting `SA` around the problem
- the matching part of `~/printer_data/logs/klippy.log`
- the version you run:

  ```
  git -C ~/autoloader log -1 --oneline
  ```

- your autoloader board, and the toolhead boards if sensors are involved

[Troubleshooting](docs/TROUBLESHOOTING.md) lists the known messages. Check
there first; it may already have the fix.

## Changing something

1. **Keep it in scope.** This is an autoloader for a toolchanger, not an MMU.
   See "What this is" in [AGENTS.md](AGENTS.md), and [ROADMAP.md](ROADMAP.md)
   for what is planned.
2. **Run it on a printer.** A change is confirmed when it has run on a machine
   and been measured. Say in the pull request what you ran and what you saw.
   A change you could not test on hardware is still welcome; say so plainly,
   and it waits for someone who can.
3. **Run the checks** in "Before you commit" in [AGENTS.md](AGENTS.md). They
   need no printer.
4. **One change per pull request, against `dev`.** GitHub offers `main`
   first; change the base to `dev`. `main` is what users install, and a
   change reaches it from `dev` once it has run on a printer.

### Adding a board

A board is one file, `installer/boards/Kconfig.<board>`, with its pin map,
plus one `source` line in `installer/boards/Kconfig`. Copy
`Kconfig.mmb_2_0` as the starting point.

### Writing

US English, plain words, the instruction first. `docs/COMMANDS.md`,
`docs/CONFIGURATION.md` and the version table in `docs/INSTALL.md` are
generated: change the source and run `python3 scripts/gen_docs.py`.

## License

Contributions are accepted under the project's license, GPL-3.0-or-later.
