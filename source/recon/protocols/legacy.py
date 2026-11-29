"""Server list ping for old servers, Minecraft Beta 1.8 up to 1.6 (README section 5.5)"""

import socket
import struct
import time
from recon.exceptions import ProtocolFramingError, ReconError
from recon.utils.varint import recv_exact

KICK_ID = 0xFF
MAX_UNITS = 512  # a real reply is far shorter, so a bigger announced size is not trusted
SECTION = "§"


def parse_kick(text: str) -> dict:
    """Reads the text of the kick packet an old server answers with, in either of its two layouts"""
    if text.startswith(SECTION + "1\x00"):  # 1.4 to 1.6
        parts = text.split("\x00")
        if len(parts) < 6:
            raise ProtocolFramingError("The legacy reply is too short")
        numbers = [int(part) if part.isdigit() else None for part in (parts[1], parts[4], parts[5])]
        return {"format": "1.4-1.6", "protocol": numbers[0], "version": parts[2][:200], "motd": parts[3][:200], "online": numbers[1], "max": numbers[2]}
    parts = text.split(SECTION)  # Beta 1.8 to 1.3: message, players, maximum
    if len(parts) < 3:
        raise ProtocolFramingError("The legacy reply has an unknown layout")
    online, maximum = parts[-2], parts[-1]
    return {"format": "b1.8-1.3", "protocol": None, "version": None, "motd": SECTION.join(parts[:-2])[:200], "online": int(online) if online.isdigit() else None, "max": int(maximum) if maximum.isdigit() else None}


def legacy_ping(host: str, port: int = 25565, timeout: float = 5.0) -> dict:
    """The pre-1.7 ping. Current servers still answer it too, with a made-up protocol number"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            started = time.perf_counter()
            sock.sendall(b"\xfe\x01")
            first = recv_exact(sock, 3)
            if first[0] != KICK_ID:
                raise ProtocolFramingError(f"Expected a kick packet (0xFF), received 0x{first[0]:02X}")
            (units,) = struct.unpack(">H", first[1:3])
            if units > MAX_UNITS:
                raise ProtocolFramingError("The legacy reply announces more text than a server can send")
            body = recv_exact(sock, units * 2)
            latency = round((time.perf_counter() - started) * 1000.0, 2)
    except OSError as exc:
        raise ReconError(f"Legacy ping failed on {host}:{port}: {exc}") from exc
    result = parse_kick(body.decode("utf-16-be", "replace"))
    result["latency_ms"] = latency
    return result
