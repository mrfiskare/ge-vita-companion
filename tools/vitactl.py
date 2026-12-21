#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Scriptable access to a PS Vita over FTP and VitaCompanion. Prints one JSON object per call."""

from __future__ import annotations

import argparse
import ftplib
import hashlib
import io
import json
import os
import re
import socket
import sys
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from posixpath import normpath
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[1]
EXIT_OK, EXIT_ERROR, EXIT_UNSUPPORTED, EXIT_TIMEOUT, EXIT_UNAVAILABLE, EXIT_BUSY = range(6)

DEFAULTS: dict[str, Any] = {
    "host": "",
    "ftp_port": 1337,
    "command_port": 1338,
    "connect_timeout_seconds": 5,
    "operation_timeout_seconds": 60,
    "retry_delay_seconds": 2,
    "lock_timeout_seconds": 30,
    "work_dir": "ux0:data/agent-test",
    "write_roots": ["ux0:data/agent-test/"],
    "allowed_titleids": ["VITACT001"],
    "setup_manifest": "tools/vita-backup/setup-manifest.json",
}


class VitaError(Exception):
    def __init__(self, message: str, code: int = EXIT_ERROR, **details: Any):
        super().__init__(message)
        self.code = code
        self.details = details


# --- configuration and validation -------------------------------------------------------------

def load_config() -> dict[str, Any]:
    """Merge defaults, the local config file (if any) and VITA_HOST."""
    explicit = os.environ.get("VITACTL_CONFIG")
    path = Path(explicit) if explicit else ROOT / "tools" / "vita-config.json"
    config = dict(DEFAULTS)
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise VitaError(f"Cannot load the config file: {exc}") from exc
        if not isinstance(loaded, dict):
            raise VitaError("The config file must contain a JSON object")
        config.update(loaded)
    elif explicit:
        raise VitaError("VITACTL_CONFIG does not name a file")
    config["host"] = os.environ.get("VITA_HOST") or config["host"]
    if not config["host"]:
        raise VitaError("No Vita configured: set VITA_HOST or create tools/vita-config.json",
                        EXIT_UNAVAILABLE)
    return config


def remote_path(path: str) -> str:
    """Return the canonical absolute FTP form, such as /ux0:/data/file."""
    path = path.replace("\\", "/").lstrip("/")
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise VitaError("Remote path contains control characters")
    if not path:
        return "/"
    device, colon, rest = path.partition(":")
    if not colon or not re.fullmatch(r"[A-Za-z0-9]+", device) or ":" in rest:
        raise VitaError(f"Remote path must start with a device such as ux0: ({path})")
    parts = [part for part in rest.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise VitaError("Remote path must not contain '..'")
    return "/".join([f"/{device.lower()}:", *parts])


def writable_path(config: dict[str, Any], path: str) -> str:
    """Canonicalize a path and require it to be covered by write_roots.

    An entry ending in '/' allows that directory and everything below it. Any other entry allows
    exactly that file.
    """
    target = remote_path(path)
    for root in config["write_roots"]:
        base = remote_path(root)
        if base.count("/") < 3:
            raise VitaError(f"write_roots entry is too broad: {root}")
        # The Vita's file systems ignore case.
        if target.lower() == base.lower():
            return target
        if root.endswith("/") and target.lower().startswith(base.lower() + "/"):
            return target
    raise VitaError(f"Refusing to modify {target}: it is outside the configured write_roots")


def allowed_title(config: dict[str, Any], title_id: str) -> str:
    if not re.fullmatch(r"[A-Z0-9]{9}", title_id):
        raise VitaError(f"Invalid Vita title ID: {title_id!r}")
    if title_id not in config["allowed_titleids"]:
        raise VitaError(f"Refusing to touch {title_id}: it is not in allowed_titleids")
    return title_id


# --- locking ----------------------------------------------------------------------------------

if os.name == "nt":
    import msvcrt

    def _lock(stream: Any) -> None:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(stream: Any) -> None:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(stream: Any) -> None:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(stream: Any) -> None:
        fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def device_lock(config: dict[str, Any]) -> Iterator[None]:
    """Serialize device actions across processes and checkouts of this user."""
    directory = Path(os.environ.get("VITACTL_LOCK_DIR") or Path.home() / ".vitactl")
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{config['host']}:{config['ftp_port']}".encode()).hexdigest()[:16]
    deadline = time.monotonic() + float(config["lock_timeout_seconds"])
    with (directory / f"{key}.lock").open("a+b") as stream:
        while True:
            try:
                _lock(stream)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise VitaError("Another vitactl process is using the Vita", EXIT_BUSY) from exc
                time.sleep(0.1)
        try:
            yield
        finally:
            _unlock(stream)


# --- FTP --------------------------------------------------------------------------------------

@contextmanager
def ftp_session(config: dict[str, Any]) -> Iterator[ftplib.FTP]:
    ftp = ftplib.FTP(encoding="utf-8")
    try:
        ftp.connect(config["host"], int(config["ftp_port"]),
                    timeout=float(config["connect_timeout_seconds"]))
        ftp.login()
        ftp.set_pasv(True)
    except ftplib.all_errors as exc:
        ftp.close()
        raise VitaError(f"Vita FTP service is not reachable: {exc}", EXIT_UNAVAILABLE) from exc
    try:
        yield ftp
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            ftp.close()


def is_missing(exc: Exception) -> bool:
    return str(exc).startswith("550")


def dir_exists(ftp: ftplib.FTP, path: str) -> bool:
    try:
        ftp.cwd(path)
        return True
    except ftplib.error_perm as exc:
        if is_missing(exc):
            return False
        raise


def file_size(ftp: ftplib.FTP, path: str) -> int | None:
    try:
        ftp.voidcmd("TYPE I")
        return ftp.size(path)
    except ftplib.error_perm as exc:
        if is_missing(exc):
            return None
        raise


def listing(ftp: ftplib.FTP, path: str) -> list[dict[str, Any]]:
    """List a directory. FTPVita ignores LIST's argument, so change directory first."""
    if not dir_exists(ftp, path):
        raise VitaError(f"Remote directory does not exist: {path}")
    lines: list[str] = []
    ftp.retrlines("LIST", lines.append)
    entries = []
    for line in lines:
        fields = line.split(None, 8)
        if len(fields) == 9 and fields[8] not in (".", ".."):
            entries.append({"name": fields[8], "directory": line.startswith("d"),
                            "size": int(fields[4]) if fields[4].isdigit() else None})
    return entries


def read_remote(ftp: ftplib.FTP, path: str) -> bytes:
    chunks: list[bytes] = []
    ftp.retrbinary("RETR " + path, chunks.append, blocksize=65536)
    return b"".join(chunks)


def remote_hash(ftp: ftplib.FTP, path: str) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0

    def consume(block: bytes) -> None:
        nonlocal size
        digest.update(block)
        size += len(block)

    ftp.retrbinary("RETR " + path, consume, blocksize=65536)
    return digest.hexdigest(), size


def store(ftp: ftplib.FTP, path: str, data: bytes) -> str:
    """Upload and verify by reading the file back."""
    ftp.storbinary("STOR " + path, io.BytesIO(data), blocksize=65536)
    actual, size = remote_hash(ftp, path)
    if size != len(data) or actual != hashlib.sha256(data).hexdigest():
        raise VitaError(f"Read-back verification failed: {path}")
    return actual


def make_dir(ftp: ftplib.FTP, path: str) -> None:
    if not dir_exists(ftp, path):
        ftp.mkd(path)
        if not dir_exists(ftp, path):
            raise VitaError(f"Directory was not created: {path}")


def delete_file(ftp: ftplib.FTP, path: str) -> bool:
    """Delete a file and report whether it was there."""
    if file_size(ftp, path) is None:
        return False
    ftp.delete(path)
    if file_size(ftp, path) is not None:
        raise VitaError(f"File still exists after deletion: {path}")
    return True


def delete_tree(ftp: ftplib.FTP, path: str) -> None:
    for entry in listing(ftp, path):
        child = f"{path}/{entry['name']}"
        if entry["directory"]:
            delete_tree(ftp, child)
        else:
            ftp.delete(child)
    ftp.cwd("/")
    ftp.rmd(path)


# --- VitaCompanion commands -------------------------------------------------------------------

def command(config: dict[str, Any], text: str, timeout: float | None = None,
            *, timed_input: bool = False) -> str:
    """Send one command. The service answers and then closes the connection."""
    pattern = (r"press [a-z0-9-]+(?: [0-9]+ [0-9]+)?; wait [0-9]+ms; release [a-z0-9-]+"
               if timed_input else r"[A-Za-z0-9 :/._-]+")
    if not re.fullmatch(pattern, text):
        raise VitaError("Command contains unsupported characters")
    timeout = timeout or float(config["operation_timeout_seconds"])
    try:
        sock = socket.create_connection((config["host"], int(config["command_port"])),
                                        timeout=float(config["connect_timeout_seconds"]))
    except OSError as exc:
        raise VitaError(f"VitaCompanion command service is not reachable: {exc}",
                        EXIT_UNAVAILABLE) from exc
    data = b""
    deadline = time.monotonic() + timeout
    with sock:
        try:
            sock.sendall((text + "\n").encode("ascii"))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                sock.settimeout(remaining)
                block = sock.recv(4096)
                if not block:
                    break
                data += block
                if len(data) > 65536:
                    raise VitaError("Command response exceeded 64 KiB")
        except TimeoutError as exc:
            raise VitaError(f"No complete reply to '{text}'. Inspect the Vita before retrying.",
                            EXIT_TIMEOUT, partial=data.decode("utf-8", "replace")) from exc
        except OSError as exc:
            raise VitaError(f"Connection lost during '{text}'. Inspect the Vita before retrying.",
                            partial=data.decode("utf-8", "replace")) from exc
    response = data.decode("utf-8", "replace").strip()
    if not response:
        raise VitaError(f"Empty reply to '{text}'. Inspect the Vita before retrying.", EXIT_TIMEOUT)
    if response.lower().startswith("error"):
        raise VitaError(response)
    return response


def command_version(config: dict[str, Any]) -> tuple[bool, str]:
    try:
        return True, command(config, "version", timeout=5)
    except VitaError as exc:
        return False, str(exc)


def unlock(config: dict[str, Any]) -> None:
    """Turn the screen on and swipe the lock page away.

    The Vita suspends an app that starts behind the lock page after about 10 seconds. Nothing reports
    whether the page is there, so this is done before every launch. If the Vita is not locked, the
    swipe goes to whatever is on the screen.
    """
    command(config, "screen on")
    try:
        for step in range(13):  # The page peels off from its top right corner.
            command(config, f"press front-touch 0 {1880 - 140 * step} {40 + 75 * step}")
    finally:
        command(config, "release front-touch 0")


# --- VPK handling -----------------------------------------------------------------------------

def sfo_title_id(data: bytes) -> str:
    """Read TITLE_ID from a PARAM.SFO key/value table."""
    if len(data) < 20 or data[:4] != b"\x00PSF":
        raise VitaError("sce_sys/param.sfo is missing or invalid")
    key_offset, data_offset, count = (int.from_bytes(data[i:i + 4], "little") for i in (8, 12, 16))
    for index in range(count):
        start = 20 + index * 16
        if start + 16 > len(data):
            break
        key_start = key_offset + int.from_bytes(data[start:start + 2], "little")
        key_end = data.find(b"\x00", key_start)
        if key_end >= 0 and data[key_start:key_end] == b"TITLE_ID":
            length = int.from_bytes(data[start + 4:start + 8], "little")
            begin = data_offset + int.from_bytes(data[start + 12:start + 16], "little")
            title_id = data[begin:begin + length].split(b"\x00", 1)[0].decode("ascii", "replace")
            if not re.fullmatch(r"[A-Z0-9]{9}", title_id):
                raise VitaError(f"Invalid Vita title ID: {title_id!r}")
            return title_id
    raise VitaError("param.sfo has no TITLE_ID")


def safe_vpk_entries(archive: zipfile.ZipFile) -> tuple[str, list[tuple[str, bytes]]]:
    names: dict[str, zipfile.ZipInfo] = {}
    seen: set[str] = set()
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        normalized = normpath(name)
        if (name.startswith("/") or ":" in name or normalized in (".", "..")
                or normalized.startswith("../") or any(ord(char) < 32 for char in name)):
            raise VitaError(f"Unsafe VPK path: {name!r}")
        if normalized.lower() in seen:
            raise VitaError(f"Duplicate VPK path: {name!r}")
        seen.add(normalized.lower())
        names[normalized] = info
    sfo = next((name for name in names if name.lower() == "sce_sys/param.sfo"), None)
    if sfo is None:
        raise VitaError("VPK does not contain sce_sys/param.sfo")
    title_id = sfo_title_id(archive.read(names[sfo]))
    return title_id, [(name, archive.read(info)) for name, info in names.items()]


def read_vpk(config: dict[str, Any], vpk: str) -> tuple[str, list[tuple[str, bytes]]]:
    source = Path(vpk)
    if not source.is_file():
        raise VitaError(f"VPK does not exist: {vpk}")
    try:
        with zipfile.ZipFile(source) as archive:
            title_id, entries = safe_vpk_entries(archive)
    except zipfile.BadZipFile as exc:
        raise VitaError("VPK is not a valid ZIP archive") from exc
    return allowed_title(config, title_id), entries


def install(config: dict[str, Any], title_id: str, entries: list[tuple[str, bytes]],
            replace: bool) -> dict[str, Any]:
    """Stage the extracted files, verify them and promote the directory. Caller holds the lock."""
    work = writable_path(config, config["work_dir"])
    stage = writable_path(config, f"{config['work_dir']}/vitactl-vpk-{title_id}")
    with ftp_session(config) as ftp:
        present = dir_exists(ftp, f"/ux0:/app/{title_id}")
        if present and not replace:
            raise VitaError(f"{title_id} is already installed; use --replace to reinstall it")
        if dir_exists(ftp, stage):
            raise VitaError(f"Staging directory already exists; inspect it before retrying: {stage}")
        make_dir(ftp, work)
        ftp.mkd(stage)
        try:
            made = {stage}
            for name, blob in entries:
                directory = stage
                for part in name.split("/")[:-1]:
                    directory += "/" + part
                    if directory not in made:
                        make_dir(ftp, directory)
                        made.add(directory)
                store(ftp, f"{stage}/{name}", blob)
        except (VitaError, *ftplib.all_errors):
            # Nothing was promoted yet, so the partial staging directory is safe to remove.
            try:
                delete_tree(ftp, stage)
            except (VitaError, *ftplib.all_errors):
                pass
            raise
    if present:
        uninstall(config, title_id)
    response = command(config, "promote " + stage.lstrip("/"))
    with ftp_session(config) as ftp:
        if not dir_exists(ftp, f"/ux0:/app/{title_id}"):
            raise VitaError("Promote reported success but the app directory is missing")
        if dir_exists(ftp, stage):
            delete_tree(ftp, stage)
    return {"titleid": title_id, "files": len(entries), "replaced": present,
            "response": response, "verified": True}


def uninstall(config: dict[str, Any], title_id: str) -> str:
    response = command(config, f"uninstall {title_id}")
    with ftp_session(config) as ftp:
        if dir_exists(ftp, f"/ux0:/app/{title_id}"):
            raise VitaError("Uninstall reported success but the app directory remains")
    return response


# --- operations -------------------------------------------------------------------------------

def op_status(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    with ftp_session(config) as ftp:
        banner = ftp.getwelcome()
    online, detail = command_version(config)
    result = {"available": online or args.ftp_only, "ftp": "online", "ftp_banner": banner,
              "command_service": "online" if online else "offline", "command_detail": detail}
    if not result["available"]:
        raise VitaError("FTP is online but the VitaCompanion command service is not",
                        EXIT_UNAVAILABLE, **result)
    return result


def wait_online(config: dict[str, Any], attempts: int, delay: float,
                ftp_only: bool = False) -> dict[str, Any]:
    detail = ""
    for attempt in range(1, attempts + 1):
        try:
            with ftp_session(config):
                pass
            online, detail = command_version(config)
            if online or ftp_only:
                return {"attempts": attempt, "command_service": online, "detail": detail}
        except VitaError as exc:
            detail = str(exc)
        if attempt < attempts:
            time.sleep(delay)
    raise VitaError(f"Vita did not come online after {attempts} attempts: {detail}", EXIT_TIMEOUT)


def op_wait_online(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    delay = float(config["retry_delay_seconds"]) if args.delay is None else args.delay
    return wait_online(config, args.attempts, delay, args.ftp_only)


def op_ls(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    path = remote_path(args.path)
    with ftp_session(config) as ftp:
        return {"path": path, "entries": listing(ftp, path)}


def op_upload(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    target = writable_path(config, args.remote)
    source = Path(args.local)
    if not source.is_file():
        raise VitaError(f"Local file does not exist: {args.local}")
    data = source.read_bytes()
    with device_lock(config), ftp_session(config) as ftp:
        digest = store(ftp, target, data)
    return {"remote": target, "size": len(data), "sha256": digest, "verified": True}


def save_local(local: str, data: bytes) -> None:
    destination = Path(local)
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".vitactl-part")
    partial.write_bytes(data)
    os.replace(partial, destination)


def op_download(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    source = remote_path(args.remote)
    with ftp_session(config) as ftp:
        expected = file_size(ftp, source)
        if expected is None:
            raise VitaError(f"Remote file does not exist: {source}")
        data = read_remote(ftp, source)
    if len(data) != expected:
        raise VitaError(f"Downloaded {len(data)} bytes but the Vita reported {expected}")
    save_local(args.local, data)
    return {"remote": source, "local": args.local, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def op_mkdir(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    target = writable_path(config, args.path)
    with device_lock(config), ftp_session(config) as ftp:
        make_dir(ftp, target)
    return {"path": target, "verified": True}


def op_delete(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    target = writable_path(config, args.path)
    with device_lock(config), ftp_session(config) as ftp:
        if dir_exists(ftp, target):
            raise VitaError("delete removes files, not directories")
        return {"path": target, "existed": delete_file(ftp, target), "verified": True}


def op_install(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    title_id, entries = read_vpk(config, args.vpk)
    with device_lock(config):
        return install(config, title_id, entries, args.replace)


def op_title(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    title_id = allowed_title(config, args.titleid)
    with device_lock(config):
        if args.operation == "uninstall":
            return {"titleid": title_id, "response": uninstall(config, title_id), "verified": True}
        if args.operation == "launch" and not args.no_unlock:
            unlock(config)
        # The service only acknowledges launch and quit; it cannot report application state.
        return {"titleid": title_id, "verified": False,
                "response": command(config, f"{args.operation} {title_id}")}


def op_input(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    if any(not re.fullmatch(r"[A-Za-z0-9-]+", value) for value in args.values):
        raise VitaError("Invalid input target or coordinate")
    with device_lock(config):
        return {"response": command(config, " ".join([args.operation, *args.values]))}


def op_app_info(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    title = args.titleid
    if not re.fullmatch(r"[A-Z0-9]{9}", title):
        raise VitaError("Invalid Vita title ID")
    with ftp_session(config) as ftp:
        data = read_remote(ftp, f"/ux0:/app/{title}/sce_sys/param.sfo")
    if sfo_title_id(data) != title:
        raise VitaError("Installed param.sfo has a different title ID")
    return {"titleid": title, "launch_allowed": title in config["allowed_titleids"],
            "sfo_sha256": hashlib.sha256(data).hexdigest()}


PSP_ROOT = "ux0:pspemu"
PSP_LIST = f"{PSP_ROOT}/seplugins/plugins.txt"
PSP_PRX = f"{PSP_ROOT}/seplugins/vitactl_psp.prx"
PSP_STATE = {name: f"{PSP_ROOT}/seplugins/vitactl-psp.{name}" for name in ("request", "claimed", "status")}


def psp_game_path(path):
    match = re.fullmatch(r"(?:ms0:/|ux0:pspemu/)(.*)", path, re.I)
    if not match:
        raise VitaError("Expected a game on Adrenaline's ux0 Memory Stick")
    tail = match[1]
    parts = tail.split("/")
    if (len(tail) > 230 or not re.fullmatch(r"[ -~]+", tail) or any(c in tail for c in "\\,:|%")
            or any(not part or part != part.strip() or part in (".", "..") for part in parts)):
        raise VitaError("Invalid PSP game path")
    if len(parts) >= 2 and parts[0].lower() == "iso" and parts[-1].lower().endswith((".iso", ".cso")):
        parts[0] = "ISO"
    elif len(parts) >= 4 and [x.lower() for x in parts[:2]] == ["psp", "game"] and (
            parts[-1].lower() == "eboot.pbp" and parts[2].lower() != "boot"):
        parts[:2] = ["PSP", "GAME"]
    else:
        raise VitaError("Expected ISO/CSO or a PSP GAME EBOOT.PBP outside BOOT")
    return "ms0:/" + "/".join(parts)


def resolve_psp_game(ftp, config, bubble, path):
    if bubble:
        title = allowed_title(config, bubble)
        if sfo_title_id(read_remote(ftp, f"/ux0:/app/{title}/sce_sys/param.sfo")) != title:
            raise VitaError("Installed bubble ID differs")
        boot = f"/ux0:/app/{title}/data/boot.bin"
        if file_size(ftp, boot) != 320:
            raise VitaError("Unrecognized installed bubble boot metadata")
        data = read_remote(ftp, boot)
        paths = re.findall(rb"(?:ux0:pspemu/|ms0:/)[ -~]+(?=\x00)", data, re.I)
        if len(paths) != 1 or not data.startswith(b"ABB\x00"):
            raise VitaError("Cannot select one PSP game from bubble metadata")
        path = paths[0].decode("ascii")
    target = psp_game_path(path)
    if not bubble and target not in {psp_game_path(p) for p in config.get("allowed_psp_paths", [])}:
        raise VitaError("PSP path is outside allowed_psp_paths")
    if not file_size(ftp, remote_path(f"{PSP_ROOT}/{target[5:]}")):
        raise VitaError("PSP game file does not exist")
    return target


def psp_optional(ftp, path):
    return None if file_size(ftp, path) is None else read_remote(ftp, path)


def psp_paths(config):
    return {key: writable_path(config, path) for key, path in
            {"list": PSP_LIST, "prx": PSP_PRX, **PSP_STATE}.items()}


def restore_psp_launch(ftp, paths, journal):
    saved = json.loads(journal.read_text(encoding="utf-8"))
    original, activated = bytes.fromhex(saved["original"]), bytes.fromhex(saved["activated"])
    current = psp_optional(ftp, paths["list"])
    if current not in (original, activated):
        raise VitaError("PSP plugin list changed; refusing to overwrite it")
    prx = psp_optional(ftp, paths["prx"])
    if prx is not None and hashlib.sha256(prx).hexdigest() != saved["prx"]:
        raise VitaError("PSP helper was replaced; refusing to remove it")
    # Disarm before restoring the list, even if a delayed launch is still possible.
    expected = saved["request"].encode("ascii")
    for key in ("request", "claimed", "status"):
        data = psp_optional(ftp, paths[key])
        if data is not None:
            if not (data.startswith(expected[:16] + b"\t") if key == "status" else data == expected):
                raise VitaError("Unrecognized launch state; refusing to remove it")
            delete_file(ftp, paths[key])
    if current == activated:
        store(ftp, paths["list"], original)
    delete_file(ftp, paths["prx"])
    journal.unlink()


def op_psp_launch(args, config):
    import secrets

    if not args.idle:
        raise VitaError("Confirm Adrenaline is closed at the unlocked LiveArea with --idle", EXIT_UNSUPPORTED)
    paths = psp_paths(config)
    journal = ROOT / "local/psp-launch.json"
    with device_lock(config), ftp_session(config) as ftp:
        if args.restore:
            if journal.is_file():
                restore_psp_launch(ftp, paths, journal)
                return {"restored": True}
            return {"restored": False}
        allowed_title(config, "PSPEMUCFW")
        target = resolve_psp_game(ftp, config, args.bubble, args.path)
        if journal.exists() or any(file_size(ftp, paths[key]) is not None for key in paths if key != "list"):
            raise VitaError("Pending or unowned launch files; inspect before retrying")
        if file_size(ftp, remote_path(f"{PSP_ROOT}/seplugins/EPIplugins.txt")) is not None:
            raise VitaError("This launcher only supports the active plugins.txt layout")
        original = psp_optional(ftp, paths["list"])
        if original is None or b"vitactl_psp.prx" in original.lower():
            raise VitaError("Expected an existing plugins.txt without the launch helper")
        prx = Path(args.helper).read_bytes()
        if not prx or len(prx) > 512 * 1024:
            raise VitaError("Invalid PSP helper size")
        newline = b"\r\n" if b"\r\n" in original else b"\n"
        row = b", ms0:/seplugins/vitactl_psp.prx, on" + newline
        activated = original + (newline if original and not original.endswith(b"\n") else b"") + b"vsh" + row + b"game" + row
        token = secrets.token_hex(8)
        request = f"{token}\n{target}\n"
        journal.parent.mkdir(parents=True, exist_ok=True)
        temp = journal.with_suffix(".tmp")
        temp.write_text(json.dumps({"original": original.hex(), "activated": activated.hex(),
                                   "prx": hashlib.sha256(prx).hexdigest(), "request": request}), encoding="utf-8")
        temp.replace(journal)
        state = "not-started"
        try:
            store(ftp, paths["prx"], prx)
            if psp_optional(ftp, paths["list"]) != original:
                raise VitaError("PSP plugin list changed during deployment")
            store(ftp, paths["list"], activated)
            store(ftp, paths["request"], request.encode("ascii"))
            command(config, "launch PSPEMUCFW")
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                data = psp_optional(ftp, paths["status"])
                match = re.fullmatch(rb"([0-9a-f]{16})\t([a-z-]+)\t(-?\d+)\n", data or b"")
                if match and match[1].decode() == token:
                    state = match[2].decode()
                    if state == "game":
                        return {"game_acknowledged": True, "regular_adrenaline": True}
                    if state in ("failed", "wrong-game"):
                        raise VitaError(f"PSP launcher reported {state} ({int(match[3])})")
                time.sleep(.25)
            raise VitaError(f"No PSP game acknowledgement; last state: {state}", EXIT_TIMEOUT)
        finally:
            restore_psp_launch(ftp, paths, journal)


def op_timed_input(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    target, duration = args.target, args.milliseconds
    if not 1 <= duration <= 10000:
        raise VitaError("Input duration must be from 1 to 10000 ms")
    press = target
    if target in ("left-stick", "right-stick"):
        if len(args.axes) != 2 or not all(0 <= axis <= 255 for axis in args.axes):
            raise VitaError("Stick position requires two coordinates from 0 to 255")
        press += f" {args.axes[0]} {args.axes[1]}"
    elif args.axes:
        raise VitaError("Button input takes no coordinates")
    # The server parses the full chain before executing it, then releases even
    # if the calling process is gone. Never retry a press on a lost reply.
    with device_lock(config):
        response = command(config, f"press {press}; wait {duration}ms; release {target}",
                           timeout=duration / 1000 + 5, timed_input=True)
    if response.splitlines() != ["Input pressed.", "Waited.", "Input released."]:
        raise VitaError("Incomplete timed input acknowledgement", response=response)
    return {"response": response, "requested_ms": duration}


def op_unlock(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    with device_lock(config):
        unlock(config)
        return {"verified": False}


def op_switch(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    with device_lock(config):
        return {"response": command(config, f"{args.operation} {args.state}")}


def op_version(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    return {"response": command(config, "version")}


def op_reboot(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    if not args.yes:
        raise VitaError("reboot closes running apps on the Vita; pass --yes to confirm")
    with device_lock(config):
        try:
            response = command(config, "reboot")
        except VitaError as exc:
            if exc.code == EXIT_UNAVAILABLE:
                raise
            response = f"unconfirmed: {exc}"  # The connection can drop while the Vita goes down.
        if not args.wait:
            return {"requested": True, "response": response}
        deadline = time.monotonic() + 60
        while command_version(config)[0]:
            if time.monotonic() >= deadline:
                raise VitaError("The Vita did not go offline after the reboot request", EXIT_TIMEOUT)
            time.sleep(1)
        online = wait_online(config, args.attempts, float(config["retry_delay_seconds"]))
        return {"requested": True, "response": response, "went_offline": True, "online": online}


def op_logs(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    path = remote_path(config["work_dir"])
    with ftp_session(config) as ftp:
        return {"path": path, "entries": listing(ftp, path)}


def op_screenshot(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    raise VitaError("VitaCompanion has no screenshot command", EXIT_UNSUPPORTED)


def poll_log(config: dict[str, Any], path: str, pattern: re.Pattern[str], deadline: float,
             interval: float) -> tuple[bytes, str | None]:
    """Read a log until a pattern matches. Returns the last contents and the matching line."""
    data = b""
    while True:
        try:
            with ftp_session(config) as ftp:
                if file_size(ftp, path) is not None:
                    data = read_remote(ftp, path)
        except (VitaError, *ftplib.all_errors):
            pass  # The app may hold the file open, or Wi-Fi may drop briefly. Reads are repeatable.
        for line in data.decode("utf-8", "replace").splitlines():
            if pattern.search(line):
                return data, line
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return data, None
        time.sleep(min(interval, remaining))


def op_run_app(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    """Install (if given a VPK), launch, wait for a log line, collect the log and clean up."""
    if bool(args.stop_file) != bool(args.stopped):
        raise VitaError("--stop-file and --stopped must be used together")
    try:
        until = re.compile(args.until)
        stopped = re.compile(args.stopped or "")
    except re.error as exc:
        raise VitaError(f"Invalid regular expression: {exc}") from exc
    log = writable_path(config, args.log)
    stop_file = writable_path(config, args.stop_file) if args.stop_file else None
    if args.vpk:
        title_id, entries = read_vpk(config, args.vpk)
    else:
        title_id, entries = allowed_title(config, args.titleid), []

    result: dict[str, Any] = {"titleid": title_id, "log": log, "matched": None, "cleanup": []}
    failure: VitaError | None = None
    installed = launched = False
    data = b""

    def cleanup(step: str, action: Callable[[], Any], required: bool = True) -> None:
        entry: dict[str, Any] = {"step": step, "ok": True, "required": required}
        try:
            action()
        except (VitaError, *ftplib.all_errors) as exc:
            entry.update(ok=False, error=str(exc))
        result["cleanup"].append(entry)

    def remove_stop_file() -> None:
        with ftp_session(config) as ftp:
            delete_file(ftp, stop_file or "")

    with device_lock(config):
        try:
            # Fail before changing anything if the command service is down.
            command(config, "version", timeout=5)
            if args.vpk:
                result["install"] = install(config, title_id, entries, args.replace)
                installed = True
            with ftp_session(config) as ftp:
                if not dir_exists(ftp, f"/ux0:/app/{title_id}"):
                    raise VitaError(f"{title_id} is not installed")
                # A stale log could satisfy --until, and a stale stop file would end the run.
                delete_file(ftp, log)
                if stop_file:
                    delete_file(ftp, stop_file)
            unlock(config)
            launched = True  # Even a launch that times out may have started the app.
            result["launch"] = command(config, f"launch {title_id}")
            started = time.monotonic()
            time.sleep(args.settle)
            data, result["matched"] = poll_log(config, log, until, started + args.timeout,
                                               args.interval)
            result["seconds"] = round(time.monotonic() - started, 1)
            if result["matched"] is None:
                raise VitaError(f"The log did not match --until within {args.timeout:g} s",
                                EXIT_TIMEOUT)
            if stop_file:
                with ftp_session(config) as ftp:
                    store(ftp, stop_file, b"stop\n")
                latest, result["stopped"] = poll_log(config, log, stopped,
                                                     time.monotonic() + 30, 1)
                data = latest or data
                if result["stopped"] is None:
                    raise VitaError("The app did not confirm that it stopped", EXIT_TIMEOUT)
        except VitaError as exc:
            failure = exc
        except ftplib.all_errors as exc:
            failure = VitaError(f"FTP operation failed: {exc}")
        if launched and not result.get("stopped"):
            # Quitting an app that already exited is an error for VitaCompanion, not for us.
            cleanup("quit", lambda: command(config, f"quit {title_id}"), required=False)
        if launched and stop_file:
            cleanup("delete stop file", remove_stop_file)
        if installed and not args.keep:
            cleanup("uninstall", lambda: uninstall(config, title_id))

    if data and args.out:
        save_local(args.out, data)
        result["local"] = args.out
    result["log_bytes"] = len(data)
    result["log_tail"] = data.decode("utf-8", "replace").splitlines()[-20:]
    if failure:
        raise VitaError(str(failure), failure.code, **{**failure.details, **result})
    if any(step["required"] and not step["ok"] for step in result["cleanup"]):
        raise VitaError("The run finished but cleanup did not; inspect the Vita", **result)
    return result


def op_restore(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    """Remove only the taiHEN lines and files recorded in the local setup manifest."""
    path = ROOT / config["setup_manifest"]
    if not path.is_file():
        raise VitaError("No setup manifest exists, so there is nothing recorded to roll back")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    tai_config = remote_path(manifest["config_path"])
    recorded = {line.encode("utf-8") for line in manifest["inserted_config_lines"]}
    with device_lock(config), ftp_session(config) as ftp:
        before = read_remote(ftp, tai_config)
        lines = before.splitlines(keepends=True)
        doomed = [line for line in lines if line.strip() in recorded]
        after = b"".join(line for line in lines if line.strip() not in recorded)
        files = []
        for item in manifest["created_files"]:
            remote = remote_path(item["remote"])
            if file_size(ftp, remote) is None:
                action = "already-absent"
            elif remote_hash(ftp, remote)[0] != item["sha256"]:
                action = "keep-modified-file"
            else:
                action = "delete"
            files.append({"remote": remote, "action": action})
        if args.apply:
            # Config first, so it never names a module that is already gone.
            if after != before:
                store(ftp, tai_config, after)
            for entry in files:
                if entry["action"] == "delete":
                    delete_file(ftp, entry["remote"])
    return {"dry_run": not args.apply, "config_path": tai_config,
            "removed_lines": [line.strip().decode("utf-8") for line in doomed],
            "files": files, "reboot_needed": bool(args.apply and doomed)}


# --- command line -----------------------------------------------------------------------------

def non_negative(text: str) -> float:
    value = float(text)
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError("must be a non-negative number")
    return value


def positive(text: str) -> float:
    value = non_negative(text)
    if value == 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def at_least_one(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vitactl", description=__doc__)
    sub = p.add_subparsers(dest="operation", required=True)

    def add(name: str, handler: Callable[..., dict[str, Any]], text: str) -> argparse.ArgumentParser:
        q = sub.add_parser(name, help=text, description=text)
        q.set_defaults(handler=handler)
        return q

    q = add("status", op_status, "check whether the Vita is available (exit 4 if not)")
    q.add_argument("--ftp-only", action="store_true", help="do not require the command service")
    q = add("wait-online", op_wait_online, "retry until the Vita is available")
    q.add_argument("--attempts", type=at_least_one, default=30)
    q.add_argument("--delay", type=non_negative, help="seconds between attempts")
    q.add_argument("--ftp-only", action="store_true", help="do not require the command service")
    add("version", op_version, "show the VitaCompanion version")
    q = add("ls", op_ls, "list a directory")
    q.add_argument("path")
    q = add("upload", op_upload, "upload a file and verify it")
    q.add_argument("local")
    q.add_argument("remote")
    q = add("download", op_download, "download a file")
    q.add_argument("remote")
    q.add_argument("local")
    q = add("mkdir", op_mkdir, "create a directory")
    q.add_argument("path")
    q = add("delete", op_delete, "delete a file")
    q.add_argument("path")
    add("logs", op_logs, "list the work directory")
    q = add("install", op_install, "install a VPK with an allowed title ID")
    q.add_argument("vpk")
    q.add_argument("--replace", action="store_true", help="reinstall if already installed")
    for name in ("uninstall", "launch", "quit"):
        q = add(name, op_title, f"{name} an allowed title")
        q.add_argument("titleid")
        if name == "launch":
            q.add_argument("--no-unlock", action="store_true", help="launch from an already unlocked LiveArea")
    add("app-info", op_app_info, "verify an installed title and check launch permission").add_argument("titleid")
    q = add("psp-launch", op_psp_launch, "one-shot launch through regular Adrenaline")
    target = q.add_mutually_exclusive_group(required=True)
    target.add_argument("--bubble", help="read an allowed bubble's game path without launching the bubble")
    target.add_argument("--path", help="explicit allowlisted PSP game path")
    target.add_argument("--restore", action="store_true", help="restore an interrupted launch after closing Adrenaline")
    q.add_argument("--helper", default=str(ROOT / "psp/launcher/vitactl_psp.prx"))
    q.add_argument("--idle", action="store_true")
    q.add_argument("--timeout", type=positive, default=35)
    for name in ("press", "release"):
        add(name, op_input, f"{name} a synthetic input").add_argument("values", nargs="+")
    q = add("timed-input", op_timed_input, "press, wait and release in one VitaCompanion 1.12 request")
    q.add_argument("milliseconds", type=int)
    q.add_argument("target", choices=("up", "down", "left", "right", "cross", "circle", "square", "triangle",
                                     "l", "r", "start", "select", "left-stick", "right-stick"))
    q.add_argument("axes", type=int, nargs="*")
    add("unlock", op_unlock, "turn the screen on and swipe the lock page away (launch does this too)")
    q = add("nosleep", op_switch, "control automatic suspend prevention")
    q.add_argument("state", choices=("on", "off", "status"))
    q = add("screen", op_switch, "turn the screen on or off")
    q.add_argument("state", choices=("on", "off"))
    q = add("reboot", op_reboot, "reboot the Vita")
    q.add_argument("--yes", action="store_true", help="confirm the reboot")
    q.add_argument("--wait", action="store_true", help="wait for it to go down and come back")
    q.add_argument("--attempts", type=at_least_one, default=60)
    q = add("run-app", op_run_app, "install, launch, wait for a log line, collect and clean up")
    target = q.add_mutually_exclusive_group(required=True)
    target.add_argument("--vpk", help="install this VPK for the run")
    target.add_argument("--titleid", help="run an app that is already installed")
    q.add_argument("--log", required=True, help="log file that the app writes (deleted first)")
    q.add_argument("--until", required=True, metavar="REGEX", help="log line that ends the wait")
    q.add_argument("--timeout", type=positive, default=300, help="seconds to wait for --until")
    q.add_argument("--settle", type=non_negative, default=0,
                   help="seconds without vitactl traffic after launch")
    q.add_argument("--interval", type=positive, default=2, help="seconds between log reads")
    q.add_argument("--stop-file", help="file to create when the app should exit")
    q.add_argument("--stopped", metavar="REGEX", help="log line that confirms the exit")
    q.add_argument("--out", help="save the log here")
    q.add_argument("--replace", action="store_true", help="reinstall if already installed")
    q.add_argument("--keep", action="store_true", help="leave the app installed")
    add("screenshot", op_screenshot, "unsupported; always exits 2")
    q = add("restore", op_restore, "roll back the recorded VitaCompanion setup")
    q.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    result: dict[str, Any]
    try:
        config = {} if args.handler is op_screenshot else load_config()
        result, code = args.handler(args, config), EXIT_OK
    except VitaError as exc:
        result, code = {**exc.details, "error": str(exc)}, exc.code
    except TimeoutError as exc:
        result, code = {"error": f"{exc}. Inspect the Vita before retrying."}, EXIT_TIMEOUT
    except (*ftplib.all_errors, ValueError, KeyError) as exc:
        result, code = {"error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR
    print(json.dumps({**result, "ok": code == EXIT_OK, "exit_code": code,
                      "operation": args.operation}, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
