# Using ge-vita-companion from another project

This is the contract for sibling repositories and their agents.

## Rules

1. **Optional.** Builds, host tests and CI must never need this repository or a Vita.
2. **Find it** through `GE_VITA_COMPANION`, or else at `../ge-vita-companion`. Do not copy `vitactl.py`.
3. **Ask first.** Run `python "$GE_VITA_COMPANION/tools/vitactl.py" status`. If the repository is missing or the
   exit code is 4, report the hardware check as **not run**, with the reason. That is neither a pass nor a fail.
4. **Stay within the config.** Do not widen `write_roots` or `allowed_titleids`, install plugins, or reboot
   without the owner's approval.
5. **Keep device data private.** Save logs in an ignored directory, and check them before you quote them.
6. **Report physical-Vita results separately** from host and Vita3K results. Include the app's hash, the firmware
   version, the clocks if known, and the exact command.

## App requirements for `run-app`

- The title ID is in `allowed_titleids`, and the log and stop files are covered by `write_roots`.
- The app writes a log to a fixed path and closes the file after each write, so that FTP can read it.
- One log line marks the end of the work. Printing `failed=<count>` in that line makes the result easy to read.
- An app that runs for more than about two minutes calls `sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DEFAULT)` now and
  then. Otherwise the Vita locks and suspends it; `nosleep` does not prevent that. If you cannot change the app and it
  reads the touch panels, `press rear-touch 0 960 540` keeps the Vita awake until `release rear-touch 0`.
- Optional: the app exits when a stop file appears, and logs a final line.

`run-app` deletes the old log and stop file before launch, so an earlier run cannot be mistaken for a new one.
If it installed the app, it uninstalls it afterwards, also after a failure, unless you pass `--keep`.

| JSON field | Meaning |
|---|---|
| `ok`, `exit_code`, `error` | Result of the run itself, **not** of the app's tests |
| `matched`, `stopped` | The log lines that matched `--until` and `--stopped` |
| `log_tail`, `log_bytes`, `local` | Last 20 lines, log size, and where the log was saved |
| `seconds` | Time from launch until the match was seen. Includes polling, so it is not a benchmark |
| `cleanup` | Each cleanup step and whether it succeeded |

## Timing-sensitive runs

FTP traffic uses the Vita's CPU, storage and Wi-Fi. Pass `--settle <seconds>` so that nothing is polled until
the measurement is over, and let the app buffer its results until then. VitaCompanion itself keeps running,
so state that it was loaded.

For an already installed bubble, `app-info TITLEID` reads its `param.sfo`, checks the installed ID and reports
whether the configured allowlist permits launch. It does not report whether an app is running.
`launch TITLEID --no-unlock` skips the synthetic unlock swipe when you already know the screen is unlocked.

On VitaCompanion 1.12, `timed-input 100 cross` or `timed-input 10000 left-stick 128 255` sends one
validated `press; wait; release` request. The release runs on the Vita once the full request is accepted,
even if the host caller exits. A lost reply is ambiguous: clear synthetic input and inspect the game instead
of retrying the press. The acknowledgement verifies the service's execution, not PSP-side input delivery.

## What it cannot do

- Install taiHEN plugins or edit the taiHEN config, apart from rolling back its own setup.
- Take screenshots, read clocks or the firmware version, or list running apps. `launch` and `quit` are only
  acknowledged, so use a log line as evidence that an app ran.
