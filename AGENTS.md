# Agent guide

ge-vita-companion gives agents access to a physical PS Vita that belongs to a person. Read
[docs/integration.md](docs/integration.md) before you use it from another repository, and
[docs/validation.md](docs/validation.md) for what has been verified.

## Using the Vita

- Use `python tools/vitactl.py ...` for Vita operations. Start with `status`; exit code 4 means that no Vita is
  available, so report hardware checks as not run.
- Do not reinstall or replace console plugins as part of routine work. Read [docs/rollback.md](docs/rollback.md)
  before any system-level change.
- Keep tests on their own title IDs and on files under `ux0:data/agent-test/`. Check that a title ID is unused
  before its first installation. `VITACT001` is reserved for disposable test apps.
- Do not widen `write_roots` or `allowed_titleids` without the owner's approval.
- Keep FTP and command traffic on the trusted LAN. Do not expose ports or create tunnels.
- Never reboot during a transfer or installation. After a timeout, inspect the Vita before you retry.
- Preserve existing taiHEN config entries, storage plugins, clock settings, VitaShell, saves and unrelated user
  files. Do not add a competing service.
- Do not claim that a benchmark, screenshot, VPK install or application state was verified unless you observed
  the resulting state on the console.

## Comparing with Vita3K

- Use only the official Vita3K build pinned in [ge-gxm's `tools/vita3k.py`](https://github.com/mrfiskare/ge-gxm/blob/master/tools/vita3k.py) (build 4691,
  `8041ef142`). That script downloads and verifies it. Never use another Vita3K found on the machine, modified or
  not: results are only comparable between runs of the same build, and contributors can only repeat those from an
  official one.
- Report host, Vita3K and physical-Vita results separately, and name the Vita3K build.
- To move to a newer Vita3K, change the pin in ge-gxm and measure its documented results again. Do not do it in passing.

## Changing this repository

- Keep `vitactl.py` in one file, using only the Python standard library, with one JSON object per call. Sibling
  projects depend on the exit codes and on the `run-app` fields.
- Run `python -m unittest discover -s tests -v`. Add a test for every behaviour change; the fake FTP server
  must keep the `LIST` quirk.
- Never commit `tools/vita-config.json`, `tools/vita-backup/` or `local/`. Check `git status` and the staged diff
  for addresses, personal paths and title lists.
- Use a GitHub noreply address for commits.
- Record hardware results in `docs/validation.md` only after running them.
