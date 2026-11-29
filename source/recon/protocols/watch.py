"""Pings a server again and again and sums up how it behaved (README section 5.5)"""

import math
import time
from collections.abc import Callable
from typing import Any
from recon.exceptions import ReconError
from recon.protocols.ping import mc_status_ping
from recon.utils.text import component_to_text, strip_codes

MAX_TEXT = 200


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def sample_server(host: str, port: int, timeout: float) -> dict:
    """One status ping as a flat record, a failure is a record too"""
    record: dict[str, Any] = {"time": round(time.time(), 3), "ok": False, "latency_ms": None, "online": None, "max": None, "version": None, "motd": None, "error": None}
    try:
        status = mc_status_ping(host, port, timeout=timeout)
    except ReconError as exc:
        record["error"] = str(exc)[:MAX_TEXT]
        return record
    version = status.get("version")
    players = status.get("players")
    description = status.get("description")
    record["ok"] = True
    record["latency_ms"] = status.get("latency_ms") if isinstance(status.get("latency_ms"), (int, float)) else None
    if isinstance(players, dict):
        record["online"], record["max"] = _number(players.get("online")), _number(players.get("max"))
    if isinstance(version, dict) and isinstance(version.get("name"), str):
        record["version"] = version["name"][:MAX_TEXT]
    text = strip_codes(component_to_text(description)) if isinstance(description, (dict, list)) else strip_codes(description) if isinstance(description, str) else ""
    record["motd"] = text.strip()[:MAX_TEXT]
    return record


def _percentile(sorted_values: list[float], share: float) -> float:
    return sorted_values[max(0, math.ceil(share * len(sorted_values)) - 1)]


def summarize_samples(samples: list[dict], every: float = 0.0) -> dict:
    """Uptime, delay and player numbers over a run of samples, and what changed on the way"""
    good = [s for s in samples if s["ok"]]
    summary: dict[str, Any] = {"samples": len(samples), "answered": len(good), "lost": len(samples) - len(good)}
    summary["uptime_percent"] = round(100.0 * len(good) / len(samples), 1) if samples else None
    longest = run = 0
    for sample in samples:
        run = 0 if sample["ok"] else run + 1
        longest = max(longest, run)
    summary["longest_outage_samples"] = longest
    summary["longest_outage_seconds"] = round(longest * every, 1) if every else None
    delays = [float(s["latency_ms"]) for s in good if s["latency_ms"] is not None]
    if delays:
        ordered = sorted(delays)
        jumps = [abs(b - a) for a, b in zip(delays, delays[1:], strict=False)]
        summary["latency_ms"] = {"min": ordered[0], "avg": round(sum(delays) / len(delays), 2), "median": _percentile(ordered, 0.5), "p95": _percentile(ordered, 0.95), "max": ordered[-1], "jitter": round(sum(jumps) / len(jumps), 2) if jumps else 0.0}
    counts = [s["online"] for s in good if s["online"] is not None]
    if counts:
        summary["players"] = {"min": min(counts), "avg": round(sum(counts) / len(counts), 2), "max": max(counts), "seen_max_slots": max((s["max"] for s in good if s["max"] is not None), default=None)}
    for key in ("version", "motd"):
        seen: list[str] = []
        for sample in good:
            if sample[key] is not None and (not seen or seen[-1] != sample[key]):
                seen.append(sample[key])
        summary[f"{key}_changes"] = max(len(seen) - 1, 0)
        summary[f"{key}s_seen"] = list(dict.fromkeys(seen))[:10]
    return summary


def watch_server(host: str, port: int = 25565, count: int = 10, every: float = 5.0, timeout: float = 5.0, on_sample: Callable[[dict], None] | None = None) -> dict:
    """Takes `count` samples `every` seconds apart. Ctrl+C stops early and the samples so far are still summed up"""
    samples: list[dict] = []
    try:
        for number in range(count):
            started = time.monotonic()
            sample = sample_server(host, port, timeout)
            samples.append(sample)
            if on_sample:
                on_sample(sample)
            if number + 1 < count:
                time.sleep(max(0.0, every - (time.monotonic() - started)))
    except KeyboardInterrupt:
        pass
    return {"target": {"host": host, "port": port}, "every_seconds": every, **summarize_samples(samples, every), "log": samples}
