"""Public information about a server: where its name points and what its status reply gives away"""

import base64
import binascii
import hashlib
import ipaddress
import socket
import threading
from typing import Any
from recon.exceptions import ReconError
from recon.protocols.ping import mc_status_ping
from recon.utils import dns
from recon.utils.text import component_to_text, strip_codes
from recon.utils.versions import version_range

PROXIES = {"velocity": "Velocity", "bungeecord": "BungeeCord", "waterfall": "Waterfall", "flamecord": "FlameCord", "travertine": "Travertine"}
SERVERS = {"paper": "Paper", "purpur": "Purpur", "folia": "Folia", "pufferfish": "Pufferfish", "spigot": "Spigot", "craftbukkit": "CraftBukkit", "bukkit": "Bukkit", "fabric": "Fabric", "neoforge": "NeoForge", "forge": "Forge", "sponge": "Sponge", "arclight": "Arclight", "mohist": "Mohist"}
MAX_TEXT = 200
MAX_MODS = 50


def _text(value: Any) -> str:
    return value[:MAX_TEXT] if isinstance(value, str) else ""


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def address_scope(address: str) -> str:
    """Says whether an address is on the internet or only inside a network"""
    ip = ipaddress.ip_address(address)
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link-local"
    if ip.is_multicast:
        return "multicast"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_private:
        return "private"
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return "shared (carrier-grade NAT)"
    return "public" if ip.is_global else "reserved"


def _reverse_name(address: str, timeout: float) -> str | None:
    found: list[str] = []

    def work() -> None:
        try:
            found.append(socket.gethostbyaddr(address)[0])
        except (OSError, UnicodeError):
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return found[0] if found else None


def resolve(host: str, port: int, timeout: float) -> list[dict]:
    """The addresses behind a name, each with its scope and reverse name"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise ReconError(f"Could not look up {host}: {exc}") from exc
    entries: list[dict] = []
    for _, _, _, _, sockaddr in infos:
        address = str(sockaddr[0]).split("%")[0]
        if any(entry["address"] == address for entry in entries):
            continue
        entries.append({
            "address": address,
            "family": "IPv6" if ":" in address else "IPv4",
            "scope": address_scope(address),
            "reverse_dns": _reverse_name(address, timeout),
        })
    return entries


def software_guess(version_name: str, status: dict) -> dict:
    """A guess at the server software from the version text and the extra fields, not a proof"""
    lowered = version_name.lower()
    for key, label in PROXIES.items():
        if key in lowered:
            return {"name": label, "kind": "proxy", "evidence": "version text"}
    if "forgeData" in status or "modinfo" in status:
        return {"name": "Forge or NeoForge", "kind": "modded server", "evidence": "mod list in the status reply"}
    for key, label in SERVERS.items():
        if key in lowered:
            return {"name": label, "kind": "server", "evidence": "version text"}
    if lowered and all(ch.isdigit() or ch == "." for ch in lowered):
        return {"name": "Vanilla or unnamed", "kind": "server", "evidence": "plain version number"}
    return {"name": None, "kind": "unknown", "evidence": "version text"}


def favicon_info(status: dict) -> dict | None:
    """Size and fingerprint of the server icon. Servers that share an icon often share an owner"""
    icon = status.get("favicon")
    if not isinstance(icon, str):
        return None
    _, _, payload = icon.partition("base64,")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return {"error": "not a valid image data link"}
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "is_png": raw.startswith(b"\x89PNG\r\n\x1a\n")}


def mod_info(status: dict) -> dict | None:
    names: list[str] = []
    loader = ""
    forge = status.get("forgeData")
    old = status.get("modinfo")
    if isinstance(forge, dict) and isinstance(forge.get("mods"), list):
        loader = "forgeData"
        names = [_text(mod.get("modId")) for mod in forge["mods"] if isinstance(mod, dict)]
    elif isinstance(old, dict) and isinstance(old.get("modList"), list):
        loader = "modinfo"
        names = [_text(mod.get("modid")) for mod in old["modList"] if isinstance(mod, dict)]
    elif isinstance(forge, dict) or isinstance(old, dict):
        loader = "forgeData" if isinstance(forge, dict) else "modinfo"
    if not loader:
        return None
    names = sorted({name for name in names if name})
    return {"source": loader, "count": len(names), "names": names[:MAX_MODS]}


def summarize_status(status: dict) -> dict:
    """What a status reply says about the server, cut down to safe types because the reply comes from the network"""
    version = status.get("version")
    version = version if isinstance(version, dict) else {}
    players = status.get("players")
    players = players if isinstance(players, dict) else {}
    description = status.get("description")
    motd = strip_codes(component_to_text(description)) if isinstance(description, (dict, list)) else strip_codes(_text(description))
    protocol = _number(version.get("protocol"))
    version_name = _text(version.get("name"))
    sample = players.get("sample")
    summary: dict[str, Any] = {
        "version_name": version_name,
        "protocol": protocol,
        "minecraft_versions": version_range(protocol) if protocol is not None else [],
        "software": software_guess(version_name, status),
        "players": {"online": _number(players.get("online")), "max": _number(players.get("max")), "sample_size": len(sample) if isinstance(sample, list) else 0},
        "motd": motd.strip()[:MAX_TEXT],
        "favicon": favicon_info(status),
        "mods": mod_info(status),
        "secure_chat": {"enforced": status.get("enforcesSecureChat"), "prevents_reports": status.get("preventsChatReports")},
        "latency_ms": status.get("latency_ms"),
    }
    return summary


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def osint_report(host: str, port: int = 25565, timeout: float = 5.0, dns_server: str | None = None) -> dict:
    """Gathers what is public about a server using only DNS lookups and one ordinary status ping"""
    report: dict[str, Any] = {"target": {"host": host, "port": port}, "dns": {}}
    found = report["dns"]
    connect_host, connect_port = host, port
    if not _is_ip(host):
        try:
            records = dns.lookup_srv(f"_minecraft._tcp.{host}", dns_server, timeout)
        except ReconError as exc:
            records = []
            found["srv_error"] = str(exc)
        found["srv"] = records
        if records:
            connect_host, connect_port = records[0]["target"].rstrip("."), records[0]["port"]
    try:
        found["addresses"] = resolve(host, port, timeout)
    except ReconError as exc:
        found["error"] = str(exc)
    if (connect_host, connect_port) != (host, port):
        try:
            found["srv_addresses"] = resolve(connect_host, connect_port, timeout)
        except ReconError as exc:
            found["srv_error"] = str(exc)
    report["connected_to"] = f"{connect_host}:{connect_port}"
    try:
        report["server"] = summarize_status(mc_status_ping(connect_host, connect_port, timeout=timeout))
    except ReconError as exc:
        report["server"] = {"error": str(exc)}
    return report
