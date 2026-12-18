# Setup

`vitactl` needs a Vita with HENkaku/taiHEN and VitaCompanion, on the same trusted network as the PC. Installing
a kernel plugin always carries some risk, so make a backup first.

## Install VitaCompanion

1. In VitaShell, press **Select** to start its FTP server. Download a copy of the whole `ur0:tai` directory to
   `tools/vita-backup/`, which Git ignores.
2. If `ux0:tai/config.txt` exists, taiHEN reads that file instead of `ur0:tai/config.txt`. Edit the one in use.
3. Download `vitacompanion.suprx` and `vitacompanion_kernel.skprx` from the
   [VitaCompanion releases](https://github.com/devnoname120/vitacompanion/releases) and compare their SHA-256
   hashes with the ones GitHub shows. Version 1.12 is the one used here.
4. Copy both files to `ur0:tai/`. Add one line under each existing section of the config, and leave every other
   line as it is:

   ```text
   *KERNEL
   ur0:tai/vitacompanion_kernel.skprx

   *main
   ur0:tai/vitacompanion.suprx
   ```

5. Optional: record what you added in `tools/vita-backup/setup-manifest.json`, so that `vitactl restore` can
   remove it later. The format is in [rollback.md](rollback.md).
6. Reboot the Vita. The command service starts only at boot.

## Configure the PC

```sh
cp tools/vita-config.example.json tools/vita-config.json
python tools/vitactl.py wait-online
```

| Key | Meaning |
|---|---|
| `host` | The Vita's address. `VITA_HOST` overrides it. |
| `work_dir` | Directory for uploads and VPK staging. It must be inside `write_roots`. |
| `write_roots` | What `vitactl` may change. An entry ending in `/` is a directory, any other entry is one exact file. |
| `allowed_titleids` | Titles it may install, launch, quit or uninstall. List only your own test apps. |
| `lock_timeout_seconds` | How long to wait for another `vitactl` process. |
| `setup_manifest` | The record used by `restore`. |

Lock files are kept in `.vitactl` in your home directory. `VITACTL_LOCK_DIR` changes that.

## Good to know

- VitaShell and VitaCompanion both use FTP port 1337. If VitaShell already holds the port, VitaCompanion still
  starts its command service on 1338.
- FTPVita ignores the path given to `LIST` and lists the current directory instead. `vitactl` changes directory
  first. Other FTP scripts may silently show the wrong directory.
- VitaCompanion keeps the Vita from suspending by default. Use `vitactl nosleep off` to allow it again. The screen
  still turns off and locks; `vitactl` unlocks it before a launch. This does not work with a passcode.
- VitaCompanion cannot install VPK files. `vitactl install` extracts the VPK on the PC, uploads the files and
  asks VitaCompanion to promote the directory.
