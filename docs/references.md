# References for ge-vita-companion

Public sources used here. Check the actual files and licenses before copying anything.

| Source | Revision inspected | License | Use here |
|---|---|---|---|
| [VitaCompanion](https://github.com/devnoname120/vitacompanion) | `3a6185f1fb7ef16abf20ab93ad65e76bd6a47283` (1.12) | MIT | FTP on port 1337 and commands on port 1338. Protocol reference; its code and binaries are not included. |
| [ge-gxm](https://github.com/mrfiskare/ge-gxm) | `15d810f` (master) | GPL-3.0-or-later | Its conformance app `GEGPU0001` is the first `run-app` target. |

## Protocol facts taken from the VitaCompanion source

- A command is one line of text. The service sends its reply and closes the connection. Failures start with
  `Error`.
- `promote` accepts an extracted app directory. It does not accept a VPK file.
- If the FTP port is already taken, the command service still starts.
- `launch` and `quit` report that the request was accepted, not the state of the app.
