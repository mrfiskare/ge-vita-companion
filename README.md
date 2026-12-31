<p align="center"><img src="docs/assets/banner.svg" alt="ge-vita-companion banner: a handheld console linked to a command prompt" width="760"></p>

# ge-vita-companion

Lets scripts and AI agents use a physical PS Vita: transfer files, install, launch and quit test apps, press
buttons and collect logs, through [VitaCompanion](https://github.com/devnoname120/vitacompanion).

**Status: in use.** File transfer, installing, launching and removing test apps, log collection, input and
unlocking the screen work on a real Vita. Rebooting works too; the rollback has not been tried there. See [validation](docs/validation.md).

## Purpose

The other projects in this ecosystem are developed on a PC and in an emulator, which says little about a real
handheld. ge-vita-companion gives them one small command-line tool for running something on a Vita and getting
the evidence back. Every call prints one JSON object. If no Vita is available the tool says so with its own exit
code, so a project can report a hardware check as *not run* instead of failed.

## Scope and non-goals

- **In scope:** availability checks, verified file transfer, installing and removing allowed test apps, launch
  and quit, synthetic input, reboot, log collection, and rollback of a recorded VitaCompanion setup.
- **Non-goals:** a new console plugin, plugin installation, screenshots, performance telemetry, remote access
  over the internet, or anything involving games, saves or licences. Apps under test write their own results;
  [ge-bench](https://github.com/mrfiskare/ge-bench) interprets measurements.

## Ecosystem position

The ecosystem draws PSP games at the Vita's native 960×544 with GXM, alongside Sony's untouched PSP GE
(dual rendering), in an optimized fork of [NativeRes](https://github.com/Divi-0/adrenaline-native-res).

| Repository | Role | Status |
|---|---|---|
| [ge-gxm](https://github.com/mrfiskare/ge-gxm) | PSP GE → Vita GXM translation core | Paused since 29 December 2026: accurate, but too slow in heavy games |
| [ge-bench](https://github.com/mrfiskare/ge-bench) | Baselines, profiling and regression measurements | In use, on a real Vita with real games too |
| [adrenaline-native-res](https://github.com/mrfiskare/adrenaline-native-res) | Integration fork of NativeRes; holds the current renderer, KZODG | Feature work paused for a review, 31 December 2026 |
| [ge-capture](https://github.com/mrfiskare/ge-capture) | Low-overhead, faithful live GE capture and transport | Implemented in the fork for ge-gxm; documentation only; paused |
| [ge-cache](https://github.com/mrfiskare/ge-cache) | Graphics resource reuse and invalidation | First work merged into ge-gxm; documentation only; paused |
| [ge-fast](https://github.com/mrfiskare/ge-fast) | Measured performance patches for ge-gxm | Patches taken into ge-gxm; paused |
| [ge-present](https://github.com/mrfiskare/ge-present) | Nonblocking frame delivery and pacing | Implemented for the ge-gxm build; paused |
| **ge-vita-companion** (this repository) | Optional access to a physical Vita for hardware checks | In use |

This repository is a support tool outside the development order. No project needs it, or a Vita, to build or
to run its host tests.

## Quick start

You need Python 3.10 or newer (no packages) and a Vita running taiHEN and VitaCompanion on the same network.
See [setup](docs/setup.md).

```sh
cp tools/vita-config.example.json tools/vita-config.json   # ignored by Git; set "host" in it
python tools/vitactl.py status                             # exit 0: available, 4: not available
python tools/vitactl.py upload local.bin ux0:data/agent-test/local.bin
python tools/vitactl.py --help
```

You can set `VITA_HOST` instead of `host`, and `VITACTL_CONFIG` to use another config file.

### Run an app and collect its log

`run-app` installs a VPK, launches it, waits for a line in its log, downloads the log and removes the app again:

```sh
python ../ge-vita-companion/tools/vitactl.py run-app --vpk build/vita/gecheck.vpk \
  --log ux0:data/gegpu0001.log --until "^SUITE cases=" \
  --stop-file ux0:data/gegpu0001.stop --stopped "^DONE " \
  --out build/hardware/gegpu0001.log
```

Success means that the run completed and the log was collected. The caller still has to read the log to decide
whether the app's tests passed. The full contract is in [docs/integration.md](docs/integration.md).

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Refused or failed |
| 2 | Not supported, or invalid command-line usage |
| 3 | Timed out; inspect the Vita before retrying |
| 4 | No Vita configured or reachable: report the check as *not run* |
| 5 | Another `vitactl` process is using the Vita |

### Screen lock

The Vita locks itself after some minutes without input, and suspends an app behind the lock page. `launch` and
`run-app` therefore turn the screen on and swipe the lock page away first; `unlock` does only that. An app that runs
for longer should [reset the timer itself](docs/integration.md#app-requirements-for-run-app).

## Safety

> **Trusted networks only.** VitaCompanion's FTP and command services have no authentication or encryption.
> Anyone who can reach ports 1337 and 1338 controls the console. Never forward or tunnel them.

`vitactl` limits its own actions to reduce accidents. It is not a security boundary.

- It changes files only under `write_roots`, and touches only titles listed in `allowed_titleids`.
- It reads every upload back and compares SHA-256 hashes, and checks that installs and uninstalls took effect.
- It runs one device action at a time, across all checkouts of the same user.
- It never retries an action that may have taken effect.
- `reboot` needs `--yes`, and `restore` is a dry run unless you pass `--apply`.

## Test

```sh
python -m unittest discover -s tests -v
```

The tests run against fake services, so they need no Vita. Results from a real console are listed separately in
[docs/validation.md](docs/validation.md).

## Privacy

Your Vita's address, plugin backups and setup records stay in ignored files: `tools/vita-config.json`,
`tools/vita-backup/` and `local/`. Remove addresses, title lists and personal paths before you share output.

## License and attribution

GPL-3.0-or-later; see [LICENSE](LICENSE). VitaCompanion (MIT) is a separate project that you install yourself.
Its code and binaries are not included here. Sources are listed in [docs/references.md](docs/references.md).
Game data, firmware and device backups are never committed. This is an independent community project, not
affiliated with Sony or with the upstream projects it builds on.

## Contributing

Issues and pull requests are welcome. Keep changes small and measured. Include the commands you ran and
their real output, report host, Vita3K and hardware results separately, and never commit game content or
private dumps.

## AI disclosure

AI assistance is used for project planning, documentation and development. AI-generated changes are subject to testing and review; no claim of hardware validation is made without measured evidence. Contributions and issue reports are welcome.
