"""Tests for the Bedrock ping, the legacy ping and the watch mode, using fake servers on 127.0.0.1"""

import contextlib
import io
import json
import socket
import struct
import threading
import unittest

from recon import cli
from recon.exceptions import ProtocolFramingError, ReconError
from recon.protocols import bedrock, legacy, watch

HOST = "127.0.0.1"
MAGIC = bytes.fromhex("00ffff00fefefefefdfdfdfd12345678")  # written out again here on purpose, not imported


def _pong(request: bytes, info: str, magic: bytes = MAGIC, echo: bytes | None = None, size: int | None = None) -> bytes:
    text = info.encode()
    return b"\x1c" + (request[1:9] if echo is None else echo) + struct.pack(">q", 42) + magic + struct.pack(">H", len(text) if size is None else size) + text


class _FakeBedrock:
    def __init__(self, make_reply):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((HOST, 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.make_reply = make_reply
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        try:
            while True:
                request, sender = self.sock.recvfrom(1024)
                if request[:1] == b"\x01" and request[9:25] == MAGIC:
                    self.sock.sendto(self.make_reply(request), sender)
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


def _one_shot_tcp(reply: bytes) -> tuple[socket.socket, int]:
    server = socket.socket()
    server.bind((HOST, 0))
    server.listen(1)
    server.settimeout(5)

    def serve() -> None:
        try:
            conn, _ = server.accept()
            with conn:
                conn.recv(16)
                conn.sendall(reply)
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


def _kick(text: str, announced: int | None = None) -> bytes:
    raw = text.encode("utf-16-be")
    return b"\xff" + struct.pack(">H", len(raw) // 2 if announced is None else announced) + raw


BEDROCK_INFO = "MCPE;Dedicated Server;712;1.21.50;3;10;1234567890;Bedrock level;Survival;1;19132;19133;"


class TestBedrock(unittest.TestCase):
    def test_a_normal_reply_is_read(self) -> None:
        fake = _FakeBedrock(lambda request: _pong(request, BEDROCK_INFO))
        self.addCleanup(fake.close)
        result = bedrock.bedrock_ping(HOST, fake.port, timeout=3)
        self.assertEqual(result["edition"], "MCPE")
        self.assertEqual(result["motd"], "Dedicated Server")
        self.assertEqual(result["protocol"], 712)
        self.assertEqual(result["version"], "1.21.50")
        self.assertEqual(result["players"], {"online": 3, "max": 10})
        self.assertEqual(result["level_name"], "Bedrock level")
        self.assertEqual((result["gamemode"], result["gamemode_id"]), ("Survival", 1))
        self.assertEqual((result["port_v4"], result["port_v6"]), (19132, 19133))
        self.assertEqual(result["server_guid"], 42)
        self.assertGreaterEqual(result["latency_ms"], 0)

    def test_odd_fields_are_tolerated(self) -> None:
        result = bedrock.parse_pong(_pong(b"\x01" + struct.pack(">q", 7), "MCPE;m;x;v;many;lots"), 7)
        self.assertEqual((result["protocol"], result["players"]), (None, {"online": None, "max": None}))
        self.assertEqual(result["level_name"], "")

    def test_bad_replies_are_refused(self) -> None:
        request = b"\x01" + struct.pack(">q", 7)
        bad = {
            "wrong magic": _pong(request, BEDROCK_INFO, magic=b"\x00" * 16),
            "other ping": _pong(request, BEDROCK_INFO, echo=struct.pack(">q", 8)),
            "size too big": _pong(request, BEDROCK_INFO, size=5000),
            "too few fields": _pong(request, "MCPE;only"),
            "wrong id": b"\x1d" + _pong(request, BEDROCK_INFO)[1:],
            "short": b"\x1c\x00",
            "empty": b"",
        }
        for name, data in bad.items():
            with self.subTest(name=name), self.assertRaises(ProtocolFramingError):
                bedrock.parse_pong(data, 7)

    def test_a_silent_port_is_an_error(self) -> None:
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind((HOST, 0))
        self.addCleanup(silent.close)
        with self.assertRaises(ReconError):
            bedrock.bedrock_ping(HOST, silent.getsockname()[1], timeout=0.3)


class TestLegacy(unittest.TestCase):
    def test_the_1_4_layout(self) -> None:
        server, port = _one_shot_tcp(_kick("§1\x0051\x001.4.2\x00A Minecraft Server\x002\x0020"))
        self.addCleanup(server.close)
        result = legacy.legacy_ping(HOST, port, timeout=3)
        self.assertEqual((result["format"], result["protocol"], result["version"]), ("1.4-1.6", 51, "1.4.2"))
        self.assertEqual((result["motd"], result["online"], result["max"]), ("A Minecraft Server", 2, 20))

    def test_the_beta_layout(self) -> None:
        server, port = _one_shot_tcp(_kick("An old server§5§20"))
        self.addCleanup(server.close)
        result = legacy.legacy_ping(HOST, port, timeout=3)
        self.assertEqual((result["format"], result["motd"], result["online"], result["max"]), ("b1.8-1.3", "An old server", 5, 20))

    def test_bad_replies_are_refused(self) -> None:
        cases = {"not a kick": b"\x00\x00\x01\x00A", "too much text": _kick("x", announced=60000), "unknown layout": _kick("nothing useful here"), "cut off": _kick("§1\x0051\x001.4", announced=40)[:20]}
        for name, reply in cases.items():
            server, port = _one_shot_tcp(reply)
            self.addCleanup(server.close)
            with self.subTest(name=name), self.assertRaises(ReconError):
                legacy.legacy_ping(HOST, port, timeout=1)

    def test_short_layout_is_refused(self) -> None:
        with self.assertRaises(ProtocolFramingError):
            legacy.parse_kick("§1\x0051\x001.4")


def _sample(ok: bool = True, latency: float | None = 20.0, online: int | None = 5, version: str = "Paper 1.21.1", motd: str = "Hello") -> dict:
    return {"time": 0.0, "ok": ok, "latency_ms": latency if ok else None, "online": online if ok else None, "max": 40 if ok else None, "version": version if ok else None, "motd": motd if ok else None, "error": None if ok else "down"}


class TestWatch(unittest.TestCase):
    def test_summary_numbers(self) -> None:
        samples = [_sample(latency=10.0, online=2), _sample(latency=30.0, online=4), _sample(ok=False), _sample(ok=False), _sample(latency=20.0, online=6, version="Paper 1.21.4", motd="New"), _sample(latency=100.0, online=8, version="Paper 1.21.4", motd="New")]
        summary = watch.summarize_samples(samples, every=5.0)
        self.assertEqual((summary["samples"], summary["answered"], summary["lost"]), (6, 4, 2))
        self.assertEqual(summary["uptime_percent"], 66.7)
        self.assertEqual((summary["longest_outage_samples"], summary["longest_outage_seconds"]), (2, 10.0))
        self.assertEqual(summary["latency_ms"]["min"], 10.0)
        self.assertEqual(summary["latency_ms"]["max"], 100.0)
        self.assertEqual(summary["latency_ms"]["avg"], 40.0)
        self.assertEqual(summary["latency_ms"]["median"], 20.0)
        self.assertEqual(summary["latency_ms"]["p95"], 100.0)
        self.assertEqual(summary["latency_ms"]["jitter"], round((20 + 10 + 80) / 3, 2))
        self.assertEqual(summary["players"], {"min": 2, "avg": 5.0, "max": 8, "seen_max_slots": 40})
        self.assertEqual((summary["version_changes"], summary["motd_changes"]), (1, 1))
        self.assertEqual(summary["versions_seen"], ["Paper 1.21.1", "Paper 1.21.4"])

    def test_nothing_answered(self) -> None:
        summary = watch.summarize_samples([_sample(ok=False)] * 3, every=1.0)
        self.assertEqual(summary["uptime_percent"], 0.0)
        self.assertNotIn("latency_ms", summary)
        self.assertEqual(summary["longest_outage_samples"], 3)
        self.assertEqual(watch.summarize_samples([])["uptime_percent"], None)

    def test_a_hostile_status_reply_is_flattened(self) -> None:
        for status in ({"version": [], "players": "x", "description": 5}, {"version": {"name": 5}, "players": {"online": True}}, {}):
            with self.subTest(status=status):
                from unittest import mock

                with mock.patch.object(watch, "mc_status_ping", return_value=status):
                    sample = watch.sample_server(HOST, 25565, 1)
                self.assertTrue(sample["ok"])
                self.assertIsNone(sample["online"])

    def test_watching_a_fake_server(self) -> None:
        server, port = _status_server({"version": {"name": "Paper 1.21.1", "protocol": 767}, "players": {"max": 40, "online": 7}, "description": {"text": "Hi"}})
        self.addCleanup(server.close)
        seen: list[dict] = []
        result = watch.watch_server(HOST, port, count=3, every=0.05, timeout=3, on_sample=seen.append)
        self.assertEqual((result["samples"], result["answered"], len(seen)), (3, 3, 3))
        self.assertEqual(result["players"]["max"], 7)
        self.assertEqual(result["motds_seen"], ["Hi"])

    def test_a_dead_server_is_logged_not_raised(self) -> None:
        closed = socket.socket()
        closed.bind((HOST, 0))
        port = closed.getsockname()[1]
        closed.close()
        result = watch.watch_server(HOST, port, count=2, every=0.05, timeout=0.5)
        self.assertEqual((result["answered"], result["lost"]), (0, 2))
        self.assertIsNotNone(result["log"][0]["error"])


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _read_varint(conn: socket.socket) -> int:
    value = shift = 0
    while True:
        byte = conn.recv(1)[0]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
        shift += 7


def _status_server(status: dict) -> tuple[socket.socket, int]:
    server = socket.socket()
    server.bind((HOST, 0))
    server.listen(5)
    server.settimeout(10)

    def serve() -> None:
        try:
            while True:
                conn, _ = server.accept()
                with conn:
                    try:
                        for _ in range(2):
                            conn.recv(_read_varint(conn))
                        text = json.dumps(status).encode()
                        body = b"\x00" + _varint(len(text)) + text
                        conn.sendall(_varint(len(body)) + body)
                        payload = conn.recv(_read_varint(conn))
                        conn.sendall(_varint(len(payload)) + payload)
                        conn.shutdown(socket.SHUT_WR)
                        conn.settimeout(2)
                        while conn.recv(1024):
                            pass
                    except (OSError, IndexError):
                        pass
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


class TestCommandLine(unittest.TestCase):
    def _run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(args))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    def test_bedrock_mode(self) -> None:
        fake = _FakeBedrock(lambda request: _pong(request, BEDROCK_INFO))
        self.addCleanup(fake.close)
        code, out, _ = self._run("--mode", "bedrock", "--host", HOST, "--port", str(fake.port), "--quiet", "--timeout", "3")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["version"], "1.21.50")

    def test_bedrock_uses_its_own_default_port(self) -> None:
        seen: list[int] = []

        def fake_ping(host: str, port: int, timeout: float) -> dict:
            seen.append(port)
            return {}

        from unittest import mock

        with mock.patch.object(cli, "bedrock_ping", fake_ping):
            self._run("--mode", "bedrock", "--host", HOST, "--quiet")
            self._run("--mode", "bedrock", "--host", HOST, "--port", "25565", "--quiet")
        self.assertEqual(seen, [19132, 25565])

    def test_legacy_mode(self) -> None:
        server, port = _one_shot_tcp(_kick("§1\x00127\x001.21.1\x00Modern\x001\x0010"))
        self.addCleanup(server.close)
        code, out, _ = self._run("--mode", "legacy", "--host", HOST, "--port", str(port), "--quiet", "--timeout", "3")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["version"], "1.21.1")

    def test_watch_mode(self) -> None:
        server, port = _status_server({"version": {"name": "Paper 1.21.1", "protocol": 767}, "players": {"max": 40, "online": 7}, "description": {"text": "Hi"}})
        self.addCleanup(server.close)
        code, out, err = self._run("--mode", "watch", "--host", HOST, "--port", str(port), "--count", "2", "--every", "1", "--timeout", "3")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["answered"], 2)
        self.assertIn("online 7/40", err)

    def test_watch_never_pings_faster_than_once_a_second(self) -> None:
        code, _, err = self._run("--mode", "watch", "--host", HOST, "--every", "0.1", "--quiet")
        self.assertEqual(code, 2)
        self.assertIn("at least 1 second", err)


if __name__ == "__main__":
    unittest.main()
