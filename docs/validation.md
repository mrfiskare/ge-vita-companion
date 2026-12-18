# Validation

Only observed results are listed here. Host tests use fake services and say nothing about a real console.

## Host

| Check | Result |
|---|---|
| `python -m unittest discover -s tests` on Windows, Python 3.13 | 29/29 passed |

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
| Upload, download and delete | Not run with the current version |
| `version`, `nosleep`, `press`, `release` | Not run: command service not active |
| `reboot --yes --wait`, and whether the plugin survives a reboot | Not run |
| `install`, `run-app`, `uninstall` with ge-gxm's `gecheck.vpk` | Not run |
| `restore --apply` | Not run; tested on the host only |

The firmware version has not been recorded.
