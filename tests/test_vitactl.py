# SPDX-License-Identifier: GPL-3.0-or-later
"""Host tests for vitactl against in-process fake Vita services. No console is needed."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import vitactl  # noqa: E402

TITLE = "VITACT001"
LOG = "/ux0:/data/agent-test/app.log"
STOP = "/ux0:/data/agent-test/app.stop"
TAI = "/ur0:/tai/config.txt"


def make_sfo(title_id: str) -> bytes:
    keys, value = b"TITLE_ID\0\0\0\0", title_id.encode() + b"\0"
    entry = ((0).to_bytes(2, "little") + (0x0204).to_bytes(2, "little")
             + len(value).to_bytes(4, "little") * 2 + (0).to_bytes(4, "little"))
    header = (b"\0PSF" + (0x101).to_bytes(4, "little") + (36).to_bytes(4, "little")
              + (36 + len(keys)).to_bytes(4, "little") + (1).to_bytes(4, "little"))
    return header + entry + keys + value


def make_vpk(path: Path, title_id: str = TITLE, extra: dict[str, bytes] | None = None) -> str:
    with zipfile.ZipFile(path, "w") as archive:
        files = {"eboot.bin": b"code", "sce_sys/param.sfo": make_sfo(title_id), **(extra or {})}
        for name, data in files.items():
            archive.writestr(name, data)
    return str(path)


class FakeVita:
    """File system and app state shared by the fake FTP and command servers."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {TAI: b"*KERNEL\n"}
        self.dirs = {"/", "/ux0:", "/ux0:/app", "/ux0:/data", "/ux0:/data/agent-test",
                     "/ur0:", "/ur0:/tai"}
        self.commands: list[str] = []
        self.replies: dict[str, str | None] = {}
        self.log_on_launch = b"START\nSUITE cases=2 failed=0\n"
        self.corrupt_uploads = False

    def children(self, path: str) -> list[tuple[str, bool, int]]:
        prefix = path.rstrip("/") + "/"
        found = [(d, True, 0) for d in self.dirs] + [(f, False, len(b)) for f, b in self.files.items()]
        return [(p[len(prefix):], is_dir, size) for p, is_dir, size in found
                if p.startswith(prefix) and p != "/" and "/" not in p[len(prefix):]]

    def move(self, old: str, new: str) -> None:
        self.dirs = {new + d[len(old):] if d == old or d.startswith(old + "/") else d
                     for d in self.dirs}
        self.files = {new + f[len(old):] if f.startswith(old + "/") else f: b
                      for f, b in self.files.items()}

    def stored(self, path: str) -> None:
        if path == STOP:
            self.files[LOG] = self.files.get(LOG, b"") + b"DONE rc=0\n"

    def run(self, text: str) -> str | None:
        self.commands.append(text)
        name, _, arg = text.partition(" ")
        if name in self.replies:
            return self.replies[name]
        app = f"/ux0:/app/{arg}"
        if name == "promote":
            self.move("/" + arg, f"/ux0:/app/{arg[-9:]}")
            return "Promoted.\n"
        if name == "uninstall":
            self.dirs = {d for d in self.dirs if d != app and not d.startswith(app + "/")}
            self.files = {f: b for f, b in self.files.items() if not f.startswith(app + "/")}
            return "Uninstalled.\n"
        if name == "launch":
            self.files[LOG] = self.log_on_launch
            return "Launched.\n"
        return {"version": "vitacompanion 1.12\n", "quit": "Quit.\n"}.get(name, "OK.\n")


class FtpHandler(socketserver.StreamRequestHandler):
    def say(self, text: str) -> None:
        self.wfile.write((text + "\r\n").encode())

    def transfer(self, data: bytes | None = None) -> bytes:
        self.say("150 Opening")
        conn, _ = self.passive.accept()
        self.passive.close()
        with conn:
            received = b""
            if data is not None:
                conn.sendall(data)
            else:
                while block := conn.recv(65536):
                    received += block
        return received

    def handle(self) -> None:
        import socket
        vita: FakeVita = self.server.vita  # type: ignore[attr-defined]
        cwd = "/"
        self.say("220 FTPVita Server ready.")
        while line := self.rfile.readline().decode().strip():
            verb, _, arg = line.partition(" ")
            if verb == "USER":
                self.say("230 User logged in!")
            elif verb == "TYPE":
                self.say("200 OK")
            elif verb == "PASV":
                self.passive = socket.create_server(("127.0.0.1", 0))
                port = self.passive.getsockname()[1]
                self.say(f"227 Entering passive mode (127,0,0,1,{port >> 8},{port & 255})")
            elif verb == "CWD":
                ok = arg in vita.dirs
                cwd = arg if ok else cwd
                self.say("250 OK" if ok else "550 Invalid directory.")
            elif verb == "LIST":
                # Like FTPVita: the argument is ignored and the current directory is listed.
                self.transfer("".join(
                    f"{'d' if is_dir else '-'}rw-r--r-- 1 vita vita {size} Jan 1  2000 {name}\r\n"
                    for name, is_dir, size in vita.children(cwd)).encode())
                self.say("226 Done")
            elif verb == "SIZE":
                data = vita.files.get(arg)
                self.say("550 The file doesn't exist." if data is None else f"213 {len(data)}")
            elif verb == "RETR":
                if arg in vita.files:
                    self.transfer(vita.files[arg])
                    self.say("226 Done")
                else:
                    self.say("550 The file doesn't exist.")
            elif verb == "STOR":
                data = self.transfer()
                vita.files[arg] = data[:-1] if vita.corrupt_uploads else data
                vita.stored(arg)
                self.say("226 Done")
            elif verb == "DELE":
                vita.files.pop(arg, None)
                self.say("250 OK")
            elif verb == "MKD":
                vita.dirs.add(arg)
                self.say("257 Created")
            elif verb == "RMD":
                vita.dirs.discard(arg)
                self.say("250 OK")
            elif verb == "QUIT":
                self.say("221 Bye")
                return
            else:
                self.say("502 Sorry, command not implemented. :(")


class CommandHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        text = self.rfile.readline().decode().strip()
        if not text:
            return
        reply = self.server.vita.run(text)  # type: ignore[attr-defined]
        if reply is None:  # Send part of an answer and never finish it.
            self.wfile.write(b"Partial")
            self.server.released.wait(5)  # type: ignore[attr-defined]
        else:
            self.wfile.write(reply.encode())


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class VitactlTest(unittest.TestCase):
    def test_psp_path_validation(self):
        self.assertEqual(vitactl.psp_game_path("ux0:pspemu/iso/A Game.cso"), "ms0:/ISO/A Game.cso")
        self.assertEqual(vitactl.psp_game_path("ms0:/psp/game/TEST/eboot.pbp"), "ms0:/PSP/GAME/TEST/eboot.pbp")
        for path in ("ms0:/ISO/../A.iso", "ms0:/ISO/A\n.iso", "ur0:/ISO/A.iso", "ms0:/ISO//A.iso",
                     "ms0:/PSP/GAME/BOOT/EBOOT.PBP", "ms0:/PSP/SAVEDATA/A/EBOOT.PBP"):
            with self.subTest(path=path), self.assertRaises(vitactl.VitaError):
                vitactl.psp_game_path(path)

    def test_psp_launch_timeout_and_success_restore_original_files(self):
        helper = self.temp / "launcher.prx"
        helper.write_bytes(b"not a hardware executable")
        path = "ms0:/ISO/fixture.iso"
        config = {**vitactl.DEFAULTS, **self.settings,
            "allowed_titleids": ["PSPEMUCFW"], "allowed_psp_paths": [path],
            "write_roots": [vitactl.PSP_LIST, vitactl.PSP_PRX, *vitactl.PSP_STATE.values()]}
        paths = vitactl.psp_paths(config)
        self.vita.files[paths["list"]] = b"game, ms0:/seplugins/existing.prx, on\r\n"
        self.vita.files["/ux0:/pspemu/ISO/fixture.iso"] = b"fixture"
        before = self.vita.files.copy()
        args = vitactl.parser().parse_args(["psp-launch", "--path", path, "--idle", "--helper", str(helper), "--timeout", ".1"])

        def boot(_config, request):
            self.assertEqual(request, "launch PSPEMUCFW")
            staged = self.vita.files.pop(paths["request"])
            self.assertEqual(staged.splitlines()[1], path.encode())
            self.vita.files[paths["claimed"]] = staged
            self.vita.files[paths["status"]] = staged[:16] + b"\tgame\t0\n"

        with mock.patch.object(vitactl, "ROOT", self.temp):
            with self.assertRaisesRegex(vitactl.VitaError, "No PSP game acknowledgement"):
                vitactl.op_psp_launch(args, config)
            self.assertEqual(self.vita.files, {**before, LOG: self.vita.log_on_launch})
            with mock.patch.object(vitactl, "command", side_effect=boot):
                self.assertTrue(vitactl.op_psp_launch(args, config)["game_acknowledged"])
            self.assertEqual(self.vita.files, {**before, LOG: self.vita.log_on_launch})
            self.assertFalse((self.temp / "local/psp-launch.json").exists())

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.vita = FakeVita()
        self.ftp = self.serve(FtpHandler)
        self.cmd = self.serve(CommandHandler)
        self.settings = {
            "host": "127.0.0.1", "ftp_port": self.ftp.server_address[1],
            "command_port": self.cmd.server_address[1], "operation_timeout_seconds": 1,
            "connect_timeout_seconds": 2, "lock_timeout_seconds": 0.2, "retry_delay_seconds": 0,
            "setup_manifest": str(self.temp / "setup.json"),
        }
        config = self.temp / "config.json"
        config.write_text(json.dumps(self.settings))
        env = mock.patch.dict(os.environ, {"VITACTL_CONFIG": str(config),
                                           "VITACTL_LOCK_DIR": str(self.temp / "locks")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("VITA_HOST", None)

    def serve(self, handler: type) -> Server:
        server = Server(("127.0.0.1", 0), handler)
        server.vita = self.vita  # type: ignore[attr-defined]
        server.released = threading.Event()  # type: ignore[attr-defined]
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.released.set)  # type: ignore[attr-defined]
        return server

    def stop(self, server: Server) -> None:
        server.shutdown()
        server.server_close()

    def call(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = vitactl.main(list(argv))
        result = json.loads(out.getvalue())
        self.assertEqual(result["exit_code"], code)
        self.assertEqual(result["ok"], code == 0)
        return code, result

    def run_app(self, *extra: str) -> tuple[int, dict]:
        return self.call("run-app", "--log", LOG, "--until", "SUITE cases", "--interval", "0.02",
                         "--timeout", "0.3", *extra)

    # Availability

    def test_status_available(self) -> None:
        code, result = self.call("status")
        self.assertEqual((code, result["available"]), (0, True))

    def test_status_without_command_service(self) -> None:
        self.stop(self.cmd)
        code, result = self.call("status")
        self.assertEqual((code, result["ftp"], result["available"]), (4, "online", False))
        self.assertEqual(self.call("status", "--ftp-only")[0], 0)

    def test_status_unreachable(self) -> None:
        self.stop(self.ftp)
        self.assertEqual(self.call("status")[0], 4)

    def test_status_unconfigured(self) -> None:
        with mock.patch.object(vitactl, "ROOT", self.temp):
            del os.environ["VITACTL_CONFIG"]
            self.assertEqual(self.call("status")[0], 4)

    def test_host_override(self) -> None:
        with mock.patch.dict(os.environ, {"VITA_HOST": "vita.example"}):
            self.assertEqual(vitactl.load_config()["host"], "vita.example")

    def test_wait_online_times_out(self) -> None:
        self.stop(self.cmd)
        self.assertEqual(self.call("wait-online", "--attempts", "2")[0], 3)

    def test_screenshot_is_unsupported(self) -> None:
        self.assertEqual(self.call("screenshot")[0], 2)

    def test_app_info_checks_installed_identity_without_allowing_launch(self) -> None:
        other = "TEST00001"
        path = f"/ux0:/app/{other}/sce_sys/param.sfo"
        self.vita.files[path] = make_sfo(other)
        code, result = self.call("app-info", other)
        self.assertEqual((code, result["titleid"], result["launch_allowed"]), (0, other, False))
        self.vita.files[path] = make_sfo(TITLE)
        self.assertEqual(self.call("app-info", other)[0], 1)
        self.assertEqual(self.vita.commands, [])

    def test_launch_can_skip_touch_input_on_an_unlocked_screen(self) -> None:
        self.assertEqual(self.call("launch", TITLE, "--no-unlock")[0], 0)
        self.assertEqual(self.vita.commands, [f"launch {TITLE}"])

    def test_timed_input_uses_one_request_for_press_and_release(self) -> None:
        self.vita.replies["press"] = "Input pressed.\nWaited.\nInput released.\n"
        self.assertEqual(self.call("timed-input", "10000", "left-stick", "128", "255")[0], 0)
        self.assertEqual(self.call("timed-input", "100", "cross")[0], 0)
        self.assertEqual(self.vita.commands, ["press left-stick 128 255; wait 10000ms; release left-stick",
                                              "press cross; wait 100ms; release cross"])

    def test_timed_input_rejects_bad_arguments_and_incomplete_reply(self) -> None:
        for args in (("10001", "cross"), ("100", "left-stick", "128", "256"), ("100", "cross", "0")):
            self.assertEqual(self.call("timed-input", *args)[0], 1)
        self.assertEqual(self.vita.commands, [])
        self.vita.replies["press"] = "Input pressed.\nWaited.\nError: Could not release synthetic input.\n"
        self.assertEqual(self.call("timed-input", "100", "cross")[0], 1)
        self.assertEqual(len(self.vita.commands), 1)

    # Files

    def test_ls_lists_the_requested_directory(self) -> None:
        self.vita.files["/ux0:/data/agent-test/a b.txt"] = b"123"
        code, result = self.call("ls", "ux0:data/agent-test")
        self.assertEqual(code, 0)
        self.assertEqual(result["entries"], [{"name": "a b.txt", "directory": False, "size": 3}])

    def test_ls_missing_directory_fails(self) -> None:
        self.assertEqual(self.call("ls", "ux0:missing")[0], 1)

    def test_transfer_roundtrip_and_delete(self) -> None:
        source, copy = self.temp / "in.bin", self.temp / "out.bin"
        source.write_bytes(bytes(range(256)) * 1000)
        remote = "ux0:/data/agent-test/in.bin"
        self.assertEqual(self.call("upload", str(source), remote)[0], 0)
        self.assertEqual(self.call("download", remote, str(copy))[0], 0)
        self.assertEqual(copy.read_bytes(), source.read_bytes())
        self.assertTrue(self.call("delete", remote)[1]["existed"])
        self.assertFalse(self.call("delete", remote)[1]["existed"])

    def test_corrupt_upload_is_detected(self) -> None:
        self.vita.corrupt_uploads = True
        source = self.temp / "in.bin"
        source.write_bytes(b"abc")
        self.assertEqual(self.call("upload", str(source), "ux0:data/agent-test/x")[0], 1)

    def test_writes_outside_roots_are_refused(self) -> None:
        for path in ("ur0:/tai/config.txt", "ux0:data/agent-test/../../app/x", "ux0:data",
                     "ux0:data/agent-test-other/x", "ux0:data/agent-test/x\r\nDELE y", "relative"):
            with self.subTest(path=path):
                self.assertEqual(self.call("delete", path)[0], 1)
                self.assertEqual(self.call("mkdir", path)[0], 1)
        self.assertEqual(self.vita.files[TAI], b"*KERNEL\n")

    def test_write_root_rules(self) -> None:
        config = {"write_roots": ["ux0:data/work/", "ux0:data/app.log"]}
        self.assertEqual(vitactl.writable_path(config, "UX0:/DATA/Work//x"), "/ux0:/DATA/Work/x")
        self.assertEqual(vitactl.writable_path(config, "ux0:data/app.log"), "/ux0:/data/app.log")
        for path in ("ux0:data/app.log/x", "ux0:data/app.log2"):
            with self.assertRaises(vitactl.VitaError):
                vitactl.writable_path(config, path)
        for broad in ("/", "ux0:", "ux0:data/"):
            with self.assertRaises(vitactl.VitaError):
                vitactl.writable_path({"write_roots": [broad]}, "ux0:data/x")

    # Commands

    def test_partial_reply_is_a_timeout(self) -> None:
        self.vita.replies["press"] = None
        code, result = self.call("press", "cross")
        self.assertEqual((code, result["partial"]), (3, "Partial"))
        self.assertEqual(self.vita.commands, ["press cross"])  # Not retried.

    def test_error_reply_fails(self) -> None:
        self.vita.replies["release"] = "Error: no.\n"
        self.assertEqual(self.call("release", "all")[0], 1)

    def test_command_injection_is_refused(self) -> None:
        self.assertEqual(self.call("press", "cross;reboot")[0], 1)
        self.assertEqual(self.vita.commands, [])

    def test_titles_must_be_allowed(self) -> None:
        for operation in ("launch", "quit", "uninstall"):
            self.assertEqual(self.call(operation, "VITASHELL")[0], 1)
        self.assertEqual(self.call("quit", "all")[0], 1)
        self.assertEqual(self.vita.commands, [])

    def test_reboot_needs_confirmation(self) -> None:
        self.assertEqual(self.call("reboot")[0], 1)
        self.assertEqual(self.vita.commands, [])
        self.assertEqual(self.call("reboot", "--yes")[0], 0)

    def test_lock_wait_is_bounded(self) -> None:
        with vitactl.device_lock(vitactl.load_config()):
            started = time.monotonic()
            self.assertEqual(self.call("press", "cross")[0], 5)
            self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.call("press", "cross")[0], 0)

    # VPKs

    def test_install_and_uninstall(self) -> None:
        vpk = make_vpk(self.temp / "a.vpk", extra={"data/x/y.bin": b"1"})
        self.assertEqual(self.call("install", vpk)[0], 0)
        self.assertEqual(self.vita.files[f"/ux0:/app/{TITLE}/data/x/y.bin"], b"1")
        self.assertFalse([d for d in self.vita.dirs if "vitactl-vpk" in d])
        self.assertEqual(self.call("install", vpk)[0], 1)
        self.assertTrue(self.call("install", vpk, "--replace")[1]["replaced"])
        self.assertEqual(self.call("uninstall", TITLE)[0], 0)

    def test_false_uninstall_success_is_detected(self) -> None:
        self.vita.dirs.add(f"/ux0:/app/{TITLE}")
        self.vita.replies["uninstall"] = "Uninstalled.\n"
        self.assertEqual(self.call("uninstall", TITLE)[0], 1)

    def test_failed_staging_is_removed(self) -> None:
        self.vita.corrupt_uploads = True
        self.assertEqual(self.call("install", make_vpk(self.temp / "a.vpk"))[0], 1)
        self.assertFalse([d for d in self.vita.dirs if "vitactl-vpk" in d])
        self.assertEqual(self.vita.commands, [])

    def test_bad_vpks_are_refused(self) -> None:
        bad = {"traversal": make_vpk(self.temp / "1.vpk", extra={"../evil": b""}),
               "title": make_vpk(self.temp / "2.vpk", "PCSE00001"),
               "duplicate": make_vpk(self.temp / "3.vpk", extra={"EBOOT.BIN": b""})}
        (self.temp / "4.vpk").write_bytes(b"not a zip")
        bad["zip"] = str(self.temp / "4.vpk")
        with zipfile.ZipFile(self.temp / "5.vpk", "w") as archive:
            archive.writestr("eboot.bin", b"")
        bad["sfo"] = str(self.temp / "5.vpk")
        for name, path in bad.items():
            with self.subTest(name):
                self.assertEqual(self.call("install", path)[0], 1)
        self.assertEqual(self.vita.commands, [])

    # run-app

    def test_run_app_full_cycle(self) -> None:
        self.vita.files[LOG] = b"SUITE cases=stale\n"
        out = self.temp / "logs" / "app.log"
        code, result = self.run_app("--vpk", make_vpk(self.temp / "a.vpk"), "--stop-file", STOP,
                                    "--stopped", "^DONE", "--out", str(out))
        self.assertEqual(code, 0, result)
        self.assertEqual(result["matched"], "SUITE cases=2 failed=0")
        self.assertEqual(result["stopped"], "DONE rc=0")
        self.assertIn(b"DONE rc=0", out.read_bytes())
        self.assertNotIn(STOP, self.vita.files)
        self.assertNotIn(f"/ux0:/app/{TITLE}", self.vita.dirs)
        self.assertFalse([c for c in self.vita.commands if c.startswith("quit")])

    def test_the_screen_is_unlocked_before_a_launch(self) -> None:
        self.vita.dirs.add(f"/ux0:/app/{TITLE}")
        for argv in (("launch", TITLE), ("run-app", "--titleid", TITLE, "--log", LOG, "--until", "SUITE")):
            self.vita.commands.clear()
            self.assertEqual(self.call(*argv)[0], 0)
            launch = self.vita.commands.index(f"launch {TITLE}")
            swipe = [c for c in self.vita.commands[:launch] if c != "version"]
            self.assertEqual(swipe[:2], ["screen on", "press front-touch 0 1880 40"])
            self.assertEqual(swipe[-2:], ["press front-touch 0 200 940", "release front-touch 0"])

    def test_unlock_releases_the_touch_after_a_failure(self) -> None:
        self.vita.replies["press"] = "Error: no.\n"
        self.assertEqual(self.call("launch", TITLE)[0], 1)
        self.assertEqual(self.vita.commands[-1], "release front-touch 0")

    def test_run_app_ignores_a_stale_log_and_cleans_up_on_timeout(self) -> None:
        self.vita.files[LOG] = b"SUITE cases=stale\n"
        self.vita.log_on_launch = b"START\n"
        code, result = self.run_app("--vpk", make_vpk(self.temp / "a.vpk"))
        self.assertEqual((code, result["log_tail"]), (3, ["START"]))
        self.assertIn(f"quit {TITLE}", self.vita.commands)
        self.assertNotIn(f"/ux0:/app/{TITLE}", self.vita.dirs)

    def test_run_app_keeps_an_app_it_did_not_install(self) -> None:
        self.vita.dirs.add(f"/ux0:/app/{TITLE}")
        self.vita.replies["quit"] = "Error: cannot quit the app.\n"  # It already exited.
        code, _ = self.run_app("--titleid", TITLE)
        self.assertEqual(code, 0)
        self.assertIn(f"/ux0:/app/{TITLE}", self.vita.dirs)

    def test_run_app_changes_nothing_when_unavailable(self) -> None:
        self.stop(self.cmd)
        before = (dict(self.vita.files), set(self.vita.dirs))
        self.assertEqual(self.run_app("--vpk", make_vpk(self.temp / "a.vpk"))[0], 4)
        self.assertEqual((self.vita.files, self.vita.dirs), before)

    def test_run_app_reports_failed_cleanup(self) -> None:
        self.vita.replies["uninstall"] = "Error: busy.\n"
        self.assertEqual(self.run_app("--vpk", make_vpk(self.temp / "a.vpk"))[0], 1)

    # Rollback

    def test_restore(self) -> None:
        module, edited = "/ur0:/tai/vc.suprx", "/ur0:/tai/vc.skprx"
        config = b"*KERNEL\r\nur0:tai/vc.skprx\r\nur0:tai/other.skprx\r\n*main\r\nur0:tai/vc.suprx\r\n"
        self.vita.files.update({TAI: config, module: b"mine", edited: b"changed"})
        digest = hashlib.sha256(b"mine").hexdigest()
        (self.temp / "setup.json").write_text(json.dumps({
            "config_path": "ur0:/tai/config.txt",
            "inserted_config_lines": ["ur0:tai/vc.skprx", "ur0:tai/vc.suprx"],
            "created_files": [{"remote": module, "sha256": digest},
                              {"remote": edited, "sha256": digest}]}))
        code, result = self.call("restore")
        self.assertEqual((code, result["dry_run"], self.vita.files[TAI]), (0, True, config))
        self.assertEqual(self.call("restore", "--apply")[0], 0)
        self.assertEqual(self.vita.files[TAI], b"*KERNEL\r\nur0:tai/other.skprx\r\n*main\r\n")
        self.assertNotIn(module, self.vita.files)
        self.assertIn(edited, self.vita.files)


if __name__ == "__main__":
    unittest.main()
