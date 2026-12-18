# Rollback

## Targeted rollback

1. Make sure nothing is being transferred or installed.
2. Preview the changes with `python tools/vitactl.py restore`, and read the listed lines and files.
3. Apply them with `python tools/vitactl.py restore --apply`.
4. Reboot once to unload the plugin.

`restore` removes only the config lines recorded in your local setup manifest. It deletes a recorded file only
if its SHA-256 hash still matches, and keeps every other config entry. It edits the config before it deletes a
module, so the config never names a missing file.

The manifest is `tools/vita-backup/setup-manifest.json`:

```json
{
  "config_path": "ur0:/tai/config.txt",
  "inserted_config_lines": ["ur0:tai/vitacompanion_kernel.skprx", "ur0:tai/vitacompanion.suprx"],
  "created_files": [
    {"remote": "ur0:/tai/vitacompanion_kernel.skprx", "sha256": "<hash of the file you uploaded>"},
    {"remote": "ur0:/tai/vitacompanion.suprx", "sha256": "<hash of the file you uploaded>"}
  ]
}
```

## Manual recovery

If the Vita does not start properly with the plugin, hold **L** while it boots to skip taiHEN plugins. Then open
VitaShell, remove only the two VitaCompanion lines from the taiHEN config, delete the two modules and reboot.

Do not copy an old backup over the current config. That would also undo every later change.
