# Validation

Only observed results are listed here. Host tests use fake services and say nothing about a real console.

## Host

| Check | Result |
|---|---|
| `python -m unittest discover -s tests` on Windows, Python 3.13 | 31/31 passed |

## Physical Vita

Checked on 2026-12-18 with one console. VitaCompanion 1.12 was installed but not yet active, because the Vita had
not been rebooted since. FTP was served by another FTPVita instance.

| Check | Result |
|---|---|
| `status` with the command service down | Passed: exit 4, FTP reported online |
| `status` with an unreachable address | Passed: exit 4 |
| `ls` of an existing directory | Passed |
| `ls` of a missing directory | Passed: exit 1 |
| Installed VitaCompanion modules match the uploaded release files (SHA-256) | Passed |
| Upload, download and delete | Passed, after a reboot had started the command service |
| `version`, `nosleep status`, `screen`, `press`, `release` | Passed |
| `launch` and `run-app` with the screen locked | Passed: the app runs. Without the swipe it is suspended after about 10 seconds |
| `reboot --yes --wait`, and whether the plugin survives a reboot | Not run |
| `install`, `launch`, `quit`, `uninstall` with ge-gxm's `gecheck.vpk` | Passed: 226 of 226 cases |
| `restore --apply` | Not run; tested on the host only |

The firmware is 3.65. [ge-bench](https://github.com/mrfiskare/ge-bench/blob/main/docs/verification.md#without-a-person)
has the measurements behind the screen lock, and runs everything here except reboots and `restore`.
