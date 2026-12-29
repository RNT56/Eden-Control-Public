"""Disposable socket and unit checks. No systemd, Linux log access, or SSH needed."""

from contextlib import redirect_stdout, closing
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, call
import zipfile

from deploy import guard_probe as probe, threat_install as installer, threat_reader as reader, threats
from tests.test_threats import summary


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for key, value in (
            ("DIRECTORY", self.root / "reader"),
            ("UNIT_DIR", self.root),
            ("PATH", self.root / "reader.sock"),
        ):
            guard = patch.object(reader, key, value)
            guard.start()
            self.addCleanup(guard.stop)

    def test_inactive_launcher_makes_no_remote_change(self):
        with (
            patch.object(installer, "launch") as launch,
            patch.object(sys, "argv", ["launcher"]),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch("builtins.input", return_value=""),
            redirect_stdout(io.StringIO()),
        ):
            installer.main()
        launch.assert_not_called()
        package = installer.archive()
        self.assertEqual(package, installer.archive())
        with zipfile.ZipFile(io.BytesIO(package)) as bundle:
            self.assertEqual(set(bundle.namelist()), {"guard_probe.py", "__main__.py"})
            self.assertEqual(bundle.read("guard_probe.py"), Path(probe.__file__).read_bytes())

    def test_private_socket_only(self):
        units = reader.units("deploy", ["systemd-journal"])
        config = units[reader.SOCKET]
        self.assertIn("SocketMode=0600", config)
        self.assertIn("SocketUser=deploy", config)
        self.assertIn("ListenStream=/", config)
        service = units[reader.SERVICE]
        for prop in (
            "DynamicUser=yes",
            "PrivateNetwork=yes",
            "RestrictAddressFamilies=AF_UNIX",
            "StandardOutput=socket",
            "ProtectSystem=strict",
            "NoNewPrivileges=yes",
            "MemoryMax=96M",
            "RuntimeMaxSec=960",
        ):
            self.assertIn(prop, service)
        for name, groups in (("nothost\nOther=1", ["adm"]), ("deploy", ["other"])):
            with self.assertRaises(ValueError):
                reader.units(name, groups)

    def test_install_remove_and_no_replacement(self):
        with patch.object(reader, "_trusted", return_value=True), patch.object(subprocess, "run") as run:
            reader.install("deploy", ["adm"], b"fixture")
            self.assertTrue((reader.UNIT_DIR / reader.SOCKET).exists())
            self.assertIn(
                call(["/usr/bin/systemctl", "enable", "--now", reader.SOCKET], check=True, timeout=35),
                run.call_args_list,
            )
            with self.assertRaises(ValueError):
                reader.install("deploy", ["adm"], b"new")
            with self.assertRaises(ValueError):
                reader.remove("other")
            reader.remove("deploy")
            self.assertFalse(list(self.root.iterdir()))

    def test_failed_validation_removes_owned_files(self):
        with (
            patch.object(reader, "_trusted", return_value=True),
            patch.object(
                subprocess, "run", side_effect=[subprocess.CalledProcessError(1, "verify"), None, None]
            ),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                reader.install("deploy", ["adm"], b"fixture")
            self.assertFalse(list(self.root.iterdir()))

    def test_unix_relay_rejects_non_numeric_fields(self):
        value = summary()
        self.assertEqual(probe._relay(json.dumps(value)), value)
        for data in (
            dict(value, user="private"),
            dict(value, coverage=["sensitive"] * 4),
            dict(value, buckets=[[1, 0, 0, "raw", 0, 0, 0, 0]]),
        ):
            with self.assertRaises(ValueError):
                probe._relay(json.dumps(data))
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local,
            patch.object(probe, "SOCKET_PATH", str(reader.PATH)),
        ):
            local.bind(str(reader.PATH))
            os.chmod(reader.PATH, 0o600)
            local.listen(1)
            local.settimeout(4)

            def send():
                peer, _ = local.accept()
                with peer:
                    peer.sendall(json.dumps(value).encode() + b"\n")

            thread = threading.Thread(target=send, daemon=True)
            thread.start()
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertTrue(probe.reader())
            self.assertEqual(json.loads(out.getvalue()), value)
            thread.join(3)

    def test_real_stdio_framing_with_fictional_transport(self):
        # Exercise the actual streaming Python source using a synthetic Linux
        # response in a child pipe. The SSH client is never started.
        popen = subprocess.Popen

        def child(argv, **kwargs):
            self.assertEqual(argv[-2:], ["test.example", "python3 -I -u -"])
            self.assertIn("StrictHostKeyChecking=yes", argv)
            sample = summary((18, 0, 0, 0, 0, 0, 0), int(time.time()) // 5 * 5)
            code = (
                "import sys,json,time; source=sys.stdin.buffer.read(); compile(source,'guard','exec'); print(json.dumps("
                + repr(sample)
                + "),flush=True);time.sleep(5)"
            )
            return popen([sys.executable, "-I", "-c", code], **kwargs)

        with (
            patch.object(subprocess, "Popen", side_effect=child),
            closing(threats._stream("test.example", threading.Event())) as stream,
        ):
            self.assertEqual(next(stream)["buckets"][0][1], 18)
