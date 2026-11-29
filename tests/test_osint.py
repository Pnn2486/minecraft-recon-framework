"""Tests for the osint mode: the DNS client, the status fingerprint and the whole report, using fake servers on 127.0.0.1"""

import base64
import contextlib
import io
import json
import socket
import struct
import threading
import unittest
from unittest import mock

from recon import cli
from recon.exceptions import ProtocolFramingError, ReconError
from recon.protocols import osint
from recon.utils import dns

HOST = "127.0.0.1"


# --- Independent wire helpers (deliberately not imported from `recon`) -------------


def _name(text: str) -> bytes:
    out = b""
    for label in text.rstrip(".").split("."):
        out += bytes([len(label)]) + label.encode()
    return out + b"\x00"


def _srv_reply(query: bytes, records: list[tuple[int, int, int, str]], code: int = 0, truncated: bool = False) -> bytes:
    flags = 0x8180 | code | (0x0200 if truncated else 0)
    question = query[12:]
    out = query[:2] + struct.pack(">HHHHH", flags, 1, len(records), 0, 0) + question
    for priority, weight, port, target in records:
        rdata = struct.pack(">HHH", priority, weight, port) + _name(target)
        out += b"\xc0\x0c" + struct.pack(">HHIH", 33, 1, 60, len(rdata)) + rdata  # \xc0\x0c points back at the question name
    return out


class _FakeDNS:
    """Answers every question over UDP with whatever `answer(query)` returns"""

    def __init__(self, answer):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((HOST, 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.answer = answer
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            while True:
                query, sender = self.sock.recvfrom(512)
                self.sock.sendto(self.answer(query), sender)
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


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
    server.listen(2)
    server.settimeout(10)

    def serve() -> None:
        try:
            while True:
                conn, _ = server.accept()
                with conn:
                    try:
                        for _ in range(2):  # the handshake, then the status request
                            size = _read_varint(conn)
                            conn.recv(size)
                        text = json.dumps(status).encode()
                        body = b"\x00" + _varint(len(text)) + text
                        conn.sendall(_varint(len(body)) + body)
                        size = _read_varint(conn)
                        payload = conn.recv(size)
                        conn.sendall(_varint(len(payload)) + payload)
                    except (OSError, IndexError):
                        pass
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


STATUS = {
    "version": {"name": "Paper 1.21.1", "protocol": 767},
    "players": {"max": 40, "online": 7, "sample": [{"name": "Steve", "id": "x"}]},
    "description": {"text": "A friendly server"},
    "enforcesSecureChat": False,
}


class TestDNS(unittest.TestCase):
    def test_srv_records_come_back_best_first(self) -> None:
        fake = _FakeDNS(lambda q: _srv_reply(q, [(10, 5, 25566, "b.example.com"), (5, 1, 25565, "a.example.com")]))
        self.addCleanup(fake.close)
        records = dns.lookup_srv("_minecraft._tcp.example.com", HOST, timeout=3, port=fake.port)
        self.assertEqual(records[0], {"priority": 5, "weight": 1, "port": 25565, "target": "a.example.com"})
        self.assertEqual(len(records), 2)

    def test_unknown_name_gives_no_records(self) -> None:
        fake = _FakeDNS(lambda q: _srv_reply(q, [], code=3))
        self.addCleanup(fake.close)
        self.assertEqual(dns.lookup_srv("_minecraft._tcp.nope.example", HOST, timeout=3, port=fake.port), [])

    def test_a_name_that_points_in_circles_is_refused(self) -> None:
        def loop(query: bytes) -> bytes:
            return query[:2] + struct.pack(">HHHHH", 0x8180, 0, 1, 0, 0) + b"\xc0\x0c" + b"\x00" * 10

        fake = _FakeDNS(loop)
        self.addCleanup(fake.close)
        with self.assertRaises(ReconError):
            dns.lookup_srv("_minecraft._tcp.example.com", HOST, timeout=3, port=fake.port)

    def test_cut_off_replies_are_refused(self) -> None:
        query = dns.build_query("_minecraft._tcp.example.com", 7)
        good = _srv_reply(query, [(0, 0, 25565, "a.example.com")])
        for cut in range(0, len(good) - 1, 3):
            with self.subTest(cut=cut):
                try:
                    dns.parse_srv_reply(good[:cut], 7)
                except ReconError:
                    pass

    def test_a_cut_off_udp_reply_is_asked_again_over_tcp(self) -> None:
        records = [(0, 0, 25565, "a.example.com")]
        fake = _FakeDNS(lambda q: _srv_reply(q, [], truncated=True))
        self.addCleanup(fake.close)
        tcp = socket.socket()
        tcp.bind((HOST, fake.port))
        tcp.listen(1)
        tcp.settimeout(5)
        self.addCleanup(tcp.close)

        def serve() -> None:
            conn, _ = tcp.accept()
            with conn:
                size = struct.unpack(">H", conn.recv(2))[0]
                reply = _srv_reply(conn.recv(size), records)
                conn.sendall(struct.pack(">H", len(reply)) + reply)

        threading.Thread(target=serve, daemon=True).start()
        found = dns.lookup_srv("_minecraft._tcp.example.com", HOST, timeout=3, port=fake.port)
        self.assertEqual(found[0]["target"], "a.example.com")

    def test_system_name_servers_are_read(self) -> None:
        text = "# comment\nnameserver 192.0.2.1\nsearch example.com\nnameserver fe80::1%eth0\n"
        with mock.patch("builtins.open", mock.mock_open(read_data=text)):
            self.assertEqual(dns.system_servers(), ["192.0.2.1", "fe80::1"])
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertEqual(dns.system_servers(), [])

    def test_a_reply_for_another_question_is_refused(self) -> None:
        query = dns.build_query("_minecraft._tcp.example.com", 7)
        with self.assertRaises(ProtocolFramingError):
            dns.parse_srv_reply(_srv_reply(query, []), 8)

    def test_bad_names_are_refused(self) -> None:
        for name in ("a" * 64 + ".example.com", "a..example.com", ""):
            with self.subTest(name=name), self.assertRaises(ReconError):
                dns.encode_name(name)


class TestFingerprint(unittest.TestCase):
    def test_address_scopes(self) -> None:
        cases = {"127.0.0.1": "loopback", "10.1.2.3": "private", "192.168.0.9": "private", "169.254.1.1": "link-local", "100.64.1.1": "shared (carrier-grade NAT)", "8.8.8.8": "public", "::1": "loopback"}
        for address, scope in cases.items():
            with self.subTest(address=address):
                self.assertEqual(osint.address_scope(address), scope)

    def test_software_guesses(self) -> None:
        cases = {"Paper 1.21.1": "Paper", "Velocity 1.7.2-1.21.1": "Velocity", "BungeeCord 1.8.x-1.21.x": "BungeeCord", "Purpur 1.20.4": "Purpur", "1.21.1": "Vanilla or unnamed"}
        for text, name in cases.items():
            with self.subTest(text=text):
                self.assertEqual(osint.software_guess(text, {})["name"], name)
        self.assertEqual(osint.software_guess("1.20.1", {"forgeData": {}})["name"], "Forge or NeoForge")
        self.assertIsNone(osint.software_guess("My Own Thing", {})["name"])

    def test_favicon_is_fingerprinted(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 20
        info = osint.favicon_info({"favicon": "data:image/png;base64," + base64.b64encode(png).decode()})
        self.assertEqual(info["bytes"], len(png))
        self.assertTrue(info["is_png"])
        self.assertEqual(len(info["sha256"]), 64)
        self.assertIn("error", osint.favicon_info({"favicon": "data:image/png;base64,not base64!"}))
        self.assertIsNone(osint.favicon_info({}))

    def test_mod_lists(self) -> None:
        new = osint.mod_info({"forgeData": {"mods": [{"modId": "jei"}, {"modId": "create"}]}})
        self.assertEqual(new, {"source": "forgeData", "count": 2, "names": ["create", "jei"]})
        old = osint.mod_info({"modinfo": {"modList": [{"modid": "FML"}]}})
        self.assertEqual(old["names"], ["FML"])
        self.assertIsNone(osint.mod_info({}))

    def test_a_hostile_status_reply_does_not_crash(self) -> None:
        hostile = [{"version": []}, {"version": {"name": 5, "protocol": "x"}}, {"players": "many"}, {"description": [1, {"text": None}]}, {"favicon": 7}, {"forgeData": {"mods": [1, None]}}, {"players": {"sample": 5, "online": True}}]
        for status in hostile:
            with self.subTest(status=status):
                self.assertIsInstance(osint.summarize_status(status), dict)

    def test_summary_fields(self) -> None:
        summary = osint.summarize_status(STATUS)
        self.assertEqual(summary["version_name"], "Paper 1.21.1")
        self.assertEqual(summary["software"]["name"], "Paper")
        self.assertEqual(summary["players"], {"online": 7, "max": 40, "sample_size": 1})
        self.assertEqual(summary["motd"], "A friendly server")
        self.assertFalse(summary["secure_chat"]["enforced"])


class TestReport(unittest.TestCase):
    def test_report_for_an_address(self) -> None:
        server, port = _status_server(STATUS)
        self.addCleanup(server.close)
        report = osint.osint_report(HOST, port, timeout=3)
        self.assertNotIn("srv", report["dns"])  # an address has no SRV record
        self.assertEqual(report["dns"]["addresses"][0]["scope"], "loopback")
        self.assertEqual(report["connected_to"], f"{HOST}:{port}")
        self.assertEqual(report["server"]["software"]["name"], "Paper")
        self.assertIsNotNone(report["server"]["latency_ms"])

    def test_report_follows_an_srv_record(self) -> None:
        server, port = _status_server(STATUS)
        self.addCleanup(server.close)
        fake = _FakeDNS(lambda q: _srv_reply(q, [(0, 0, port, "localhost.")]))
        self.addCleanup(fake.close)
        real = dns.lookup_srv
        with mock.patch.object(dns, "lookup_srv", lambda name, server_address, timeout: real(name, HOST, timeout, fake.port)):
            report = osint.osint_report("play.example.invalid", 25565, timeout=3)
        self.assertEqual(report["dns"]["srv"][0]["port"], port)
        self.assertEqual(report["connected_to"], f"localhost:{port}")
        self.assertEqual(report["server"]["software"]["name"], "Paper")
        self.assertIn("error", report["dns"])  # the original name itself does not exist

    def test_report_keeps_the_dns_part_when_the_server_is_down(self) -> None:
        closed = socket.socket()
        closed.bind((HOST, 0))
        port = closed.getsockname()[1]
        closed.close()
        report = osint.osint_report(HOST, port, timeout=1)
        self.assertIn("error", report["server"])
        self.assertTrue(report["dns"]["addresses"])

    def test_cli_prints_the_report(self) -> None:
        server, port = _status_server(STATUS)
        self.addCleanup(server.close)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--mode", "osint", "--host", HOST, "--port", str(port), "--quiet", "--timeout", "3"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["server"]["version_name"], "Paper 1.21.1")


if __name__ == "__main__":
    unittest.main()
