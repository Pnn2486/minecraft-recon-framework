"""A small DNS client for SRV records, which the Python standard library cannot look up"""

import random
import socket
import struct
from recon.exceptions import ProtocolFramingError, ReconError

SRV = 33
FALLBACK_SERVERS = ("1.1.1.1", "9.9.9.9")  # used only when the system lists no name server
MAX_ANSWERS = 64
MAX_NAME_JUMPS = 16


def system_servers() -> list[str]:
    """Name servers from /etc/resolv.conf, empty on systems that have no such file"""
    try:
        with open("/etc/resolv.conf", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    servers = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            servers.append(parts[1].split("%")[0])
    return servers


def encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.rstrip(".").split("."):
        try:
            raw = label.encode("idna")
        except UnicodeError:
            raw = b""
        if not 0 < len(raw) < 64:
            raise ReconError(f"{name!r} is not a valid DNS name")
        out += bytes([len(raw)]) + raw
    return bytes(out) + b"\x00"


def build_query(name: str, query_id: int, record_type: int = SRV) -> bytes:
    return struct.pack(">HHHHHH", query_id, 0x0100, 1, 0, 0, 0) + encode_name(name) + struct.pack(">HH", record_type, 1)


def read_name(data: bytes, offset: int) -> tuple[str, int]:
    """Reads a name that may use compression pointers, gives (name, offset after it)"""
    labels: list[str] = []
    end = -1
    jumps = 0
    while True:
        if offset >= len(data):
            raise ProtocolFramingError("DNS name runs past the end of the reply")
        length = data[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                raise ProtocolFramingError("DNS name pointer is cut off")
            jumps += 1
            if jumps > MAX_NAME_JUMPS:
                raise ProtocolFramingError("DNS name points around in circles")
            if end < 0:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | data[offset + 1]
        elif length == 0:
            return ".".join(labels), (end if end >= 0 else offset + 1)
        elif length & 0xC0:
            raise ProtocolFramingError("DNS name uses an unknown label type")
        else:
            if offset + 1 + length > len(data):
                raise ProtocolFramingError("DNS label runs past the end of the reply")
            labels.append(data[offset + 1 : offset + 1 + length].decode("ascii", "replace"))
            offset += 1 + length


def parse_srv_reply(data: bytes, query_id: int) -> list[dict]:
    """The SRV records in a reply, best first. An unknown name gives an empty list"""
    if len(data) < 12:
        raise ProtocolFramingError("DNS reply is too short")
    reply_id, flags, questions, answers = struct.unpack(">HHHH", data[:8])
    if reply_id != query_id or not flags & 0x8000:
        raise ProtocolFramingError("DNS reply does not match the question")
    if flags & 0x0200:
        raise TruncatedReply()
    code = flags & 0x000F
    if code == 3:
        return []
    if code != 0:
        raise ReconError(f"The DNS server answered with error code {code}")
    offset = 12
    for _ in range(min(questions, 4)):
        _, offset = read_name(data, offset)
        offset += 4
    records = []
    for _ in range(min(answers, MAX_ANSWERS)):
        _, offset = read_name(data, offset)
        if offset + 10 > len(data):
            raise ProtocolFramingError("DNS answer is cut off")
        record_type, _, _, size = struct.unpack(">HHIH", data[offset : offset + 10])
        offset += 10
        if offset + size > len(data):
            raise ProtocolFramingError("DNS answer is cut off")
        if record_type == SRV and size >= 7:
            priority, weight, port = struct.unpack(">HHH", data[offset : offset + 6])
            target, _ = read_name(data, offset + 6)
            records.append({"priority": priority, "weight": weight, "port": port, "target": target})
        offset += size
    return sorted(records, key=lambda record: (record["priority"], -record["weight"]))


class TruncatedReply(ReconError):
    """The reply did not fit in one UDP packet, ask again over TCP"""


def _ask_udp(name: str, server: str, port: int, timeout: float) -> list[dict]:
    query_id = random.SystemRandom().randrange(65536)
    family, kind, proto, _, address = socket.getaddrinfo(server, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(timeout)
        sock.connect(address)  # a connected socket ignores replies from anyone else
        sock.send(build_query(name, query_id))
        return parse_srv_reply(sock.recv(4096), query_id)


def _ask_tcp(name: str, server: str, port: int, timeout: float) -> list[dict]:
    query_id = random.SystemRandom().randrange(65536)
    query = build_query(name, query_id)
    with socket.create_connection((server, port), timeout=timeout) as sock:
        sock.sendall(struct.pack(">H", len(query)) + query)
        size = struct.unpack(">H", _read_exact(sock, 2))[0]
        return parse_srv_reply(_read_exact(sock, size), query_id)


def _read_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ProtocolFramingError("The DNS server closed the connection")
        data += chunk
    return data


def lookup_srv(name: str, server: str | None = None, timeout: float = 3.0, port: int = 53) -> list[dict]:
    """SRV records for a name, from the given name server or the system's (a public one when there is none)"""
    servers = [server] if server else (system_servers() or list(FALLBACK_SERVERS))
    last_error: Exception | None = None
    for candidate in servers[:3]:
        try:
            try:
                return _ask_udp(name, candidate, port, timeout)
            except TruncatedReply:
                return _ask_tcp(name, candidate, port, timeout)
        except (OSError, ReconError) as exc:
            last_error = exc
    raise ReconError(f"No DNS server answered: {last_error}")
