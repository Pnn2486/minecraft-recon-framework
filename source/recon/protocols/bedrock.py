"""Bedrock Edition server info over UDP (the RakNet unconnected ping, README section 5.5)"""

import random
import socket
import struct
import time
from recon.exceptions import ProtocolFramingError, ReconError

RAKNET_MAGIC = bytes.fromhex("00ffff00fefefefefdfdfdfd12345678")
PING_ID = 0x01
PONG_ID = 0x1C
HEADER_SIZE = 1 + 8 + 8 + 16 + 2
MAX_TEXT = 200


def _int(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def parse_pong(data: bytes, sent_time: int) -> dict:
    """The fields of an unconnected pong. Anything that does not fit the format is refused"""
    if len(data) < HEADER_SIZE or data[0] != PONG_ID:
        raise ProtocolFramingError("The reply is not a Bedrock pong")
    echoed, guid = struct.unpack(">qq", data[1:17])
    if echoed != sent_time:
        raise ProtocolFramingError("The pong answers a different ping")
    if data[17:33] != RAKNET_MAGIC:
        raise ProtocolFramingError("The reply does not carry the RakNet magic bytes")
    (size,) = struct.unpack(">H", data[33:35])
    if HEADER_SIZE + size > len(data):
        raise ProtocolFramingError("The server info string runs past the end of the reply")
    raw = data[HEADER_SIZE : HEADER_SIZE + size].decode("utf-8", "replace")
    fields = raw.split(";")
    if len(fields) < 6 or not fields[0]:
        raise ProtocolFramingError("The server info string is too short")

    def field(index: int) -> str:
        return fields[index][:MAX_TEXT] if index < len(fields) else ""

    return {
        "edition": field(0),
        "motd": field(1),
        "protocol": _int(field(2)),
        "version": field(3),
        "players": {"online": _int(field(4)), "max": _int(field(5))},
        "server_guid": guid,
        "level_name": field(7),
        "gamemode": field(8),
        "gamemode_id": _int(field(9)),
        "port_v4": _int(field(10)),
        "port_v6": _int(field(11)),
        "raw": raw[:1000],
    }


def bedrock_ping(host: str, port: int = 19132, timeout: float = 5.0) -> dict:
    """Asks a Bedrock server who it is. Bedrock uses UDP, so the port is not the Java one"""
    try:
        family, kind, proto, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
        sent_time = int(time.time() * 1000)
        request = bytes([PING_ID]) + struct.pack(">q", sent_time) + RAKNET_MAGIC + struct.pack(">q", random.SystemRandom().getrandbits(63))
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(timeout)
            sock.connect(address)  # a connected socket ignores replies from anyone else
            started = time.perf_counter()
            sock.send(request)
            data = sock.recv(4096)
            latency = round((time.perf_counter() - started) * 1000.0, 2)
    except (OSError, UnicodeError) as exc:
        raise ReconError(f"Bedrock ping failed on {host}:{port}: {exc}") from exc
    result = parse_pong(data, sent_time)
    result["latency_ms"] = latency
    return result
