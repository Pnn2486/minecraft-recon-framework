"""Tells a player who is really playing from one who is only clicking by machine, README section 5.4"""

import json
import math
import re
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from typing import Any

TICK_SECONDS = 0.05  # the server only reacts once per tick, so timing finer than this carries no information
MOVES = frozenset({"move", "look", "rotate"})  # every other kind of event counts as a click, a bell ring, a lever pull and so on
NAME = re.compile(r"^[A-Za-z0-9_.\\-]{1,32}$")
MAX_LINE = 4096
MAX_PLAYERS = 5000
MAX_EVENTS = 40000  # per player, so a flood in the log cannot eat the memory
INTERVAL_BINS = 32
DEFAULT_WEIGHTS = (0.30, 0.30, 0.20, 0.20)
IDLE, ACTIVE, SUSPICIOUS, MACRO, TOO_LITTLE = "idle", "active", "suspicious", "likely macro", "not enough data"


@dataclass(frozen=True)
class Limits:
    """Every number the verdict depends on. They are starting points, change them to fit your server"""

    window: float = 300.0  # seconds of history that are judged, 5 minutes
    min_events: int = 20  # active ticks needed before a verdict means anything
    min_span: float = 60.0  # seconds the activity must cover
    watch: float = 0.65  # score from which a player is called suspicious
    flag: float = 0.85  # score from which a player is called a likely macro
    cv_ref: float = 0.35  # spread of the gaps (std / mean) at which the gaps look human
    lock_floor: float = 0.4  # share of near-identical gaps that a human reaches by chance
    still_ref: float = 30.0  # look and move events per minute at which a player looks like they play
    hard_cps: float = 30.0  # clicks per second that nobody keeps up by hand
    weights: tuple[float, float, float, float] = DEFAULT_WEIGHTS  # gaps, locked gaps, entropy, standing still

    @classmethod
    def from_settings(cls, values: dict) -> "Limits":
        """The limits from the [afk] section of the settings (the values the settings module gives back)"""
        section = values["afk"]
        return cls(
            window=float(section["window"]),
            min_events=int(section["min_events"]),
            min_span=float(section["min_span"]),
            watch=float(section["watch"]),
            flag=float(section["flag"]),
            cv_ref=float(section["cv_ref"]),
            lock_floor=float(section["lock_floor"]),
            still_ref=float(section["still_ref"]),
            hard_cps=float(section["hard_cps"]),
            weights=(float(section["weight_gaps"]), float(section["weight_locked"]), float(section["weight_entropy"]), float(section["weight_still"])),
        )


@dataclass
class Report:
    player: str
    verdict: str
    score: float | None
    events: int = 0
    active_ticks: int = 0
    span: float = 0.0
    cps: float = 0.0
    median_gap_ticks: int | None = None
    gap_cv: float | None = None
    locked_share: float | None = None
    entropy_bits: float | None = None
    moves_per_minute: float | None = None
    parts: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


DEFAULTS = Limits()


def to_tick(seconds: float) -> int:
    return round(seconds / TICK_SECONDS)


def entropy_bits(values: list[int]) -> float:
    counts = Counter(min(value, INTERVAL_BINS) for value in values)
    total = len(values)
    return max(0.0, -sum(count / total * math.log2(count / total) for count in counts.values()))


def judge(player: str, clicks: list[float], moves: list[float], now: float, cfg: Limits = DEFAULTS, track_moves: bool = True) -> Report:
    """The verdict for one player from the times (in seconds) of their clicks and moves inside the window"""
    start = now - cfg.window
    clicks = [t for t in clicks if t >= start]
    moves = [t for t in moves if t >= start]
    report = Report(player, TOO_LITTLE, None, events=len(clicks))
    if not clicks:
        report.verdict = IDLE
        report.reasons.append("no clicks in the window")
        return report
    ticks = sorted({to_tick(t) for t in clicks})  # clicks inside one tick count once, the server cannot tell them apart
    report.active_ticks = len(ticks)
    report.span = round(clicks[-1] - clicks[0], 1)
    report.cps = round(len(clicks) / max(report.span, 1.0), 2)
    gaps = [b - a for a, b in zip(ticks, ticks[1:], strict=False)]
    if len(gaps) < cfg.min_events or report.span < cfg.min_span:
        report.reasons.append(f"needs at least {cfg.min_events} active ticks over {cfg.min_span:.0f} s")
        return report

    ordered = sorted(gaps)
    median = ordered[len(ordered) // 2]
    mean = sum(gaps) / len(gaps)
    cv = math.sqrt(sum((g - mean) ** 2 for g in gaps) / len(gaps)) / mean
    tolerance = max(1, round(0.1 * median))
    locked = sum(1 for g in gaps if abs(g - median) <= tolerance) / len(gaps)
    bits = entropy_bits(gaps)
    parts = {
        "gaps": 1 - min(1.0, cv / cfg.cv_ref),
        "locked": max(0.0, (locked - cfg.lock_floor) / (1 - cfg.lock_floor)),
        "entropy": 1 - min(1.0, bits / math.log2(INTERVAL_BINS)),
    }
    weights = list(cfg.weights if sum(cfg.weights) > 0 else DEFAULT_WEIGHTS)
    if track_moves:
        per_minute = len(moves) / (cfg.window / 60 if now - clicks[0] >= cfg.window else max((now - clicks[0]) / 60, 1 / 60))
        parts["still"] = 1 - min(1.0, per_minute / cfg.still_ref)
        report.moves_per_minute = round(per_minute, 1)
    else:
        weights = weights[:3]
    score = sum(w * p for w, p in zip(weights, parts.values(), strict=False)) / sum(weights)

    report.median_gap_ticks, report.gap_cv, report.locked_share, report.entropy_bits = median, round(cv, 3), round(locked, 3), round(bits, 2)
    report.parts = {key: round(value, 3) for key, value in parts.items()}
    if report.cps > cfg.hard_cps:
        score = max(score, cfg.flag)
        report.reasons.append(f"{report.cps:.0f} clicks per second is more than a hand can keep up")
    if cv < 0.1:
        report.reasons.append(f"the gaps between clicks barely change (spread {cv:.2f})")
    if locked > 0.9:
        report.reasons.append(f"{locked:.0%} of the gaps are within {tolerance} tick of {median} ticks")
    if track_moves and parts["still"] > 0.9:
        report.reasons.append("the player does not look around or move")
    report.score = round(score, 3)
    report.verdict = MACRO if score >= cfg.flag else SUSPICIOUS if score >= cfg.watch else ACTIVE
    return report


class Tracker:
    """Keeps the recent events of every player and judges them on request"""

    def __init__(self, cfg: Limits = DEFAULTS) -> None:
        self.cfg = cfg
        self.clicks: dict[str, deque[float]] = {}
        self.moves: dict[str, deque[float]] = {}
        self.latest = 0.0
        self.skipped = 0
        self.any_moves = False

    def add(self, player: str, seconds: float, kind: str = "action") -> None:
        table = self.moves if kind in MOVES else self.clicks
        if kind in MOVES:
            self.any_moves = True
        if player not in self.clicks and len(self.clicks) >= MAX_PLAYERS:
            self.skipped += 1
            return
        self.clicks.setdefault(player, deque(maxlen=MAX_EVENTS))
        self.moves.setdefault(player, deque(maxlen=MAX_EVENTS))
        table[player].append(seconds)
        self.latest = max(self.latest, seconds)

    def add_line(self, line: str) -> bool:
        """Reads one JSON line such as {"t": 1700000000.5, "player": "Steve", "kind": "swing"}, says whether it was usable"""
        try:
            if len(line) > MAX_LINE:
                raise ValueError("line too long")
            data = json.loads(line)
            player = data["player"]
            seconds = data["t"] if "t" in data else data["tick"] * TICK_SECONDS
            kind = data.get("kind", "action")
            if not isinstance(player, str) or not NAME.match(player) or not isinstance(kind, str) or len(kind) > 32:
                raise ValueError("bad field")
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
                raise ValueError("bad time")
        except (ValueError, KeyError, TypeError, AttributeError):
            self.skipped += 1
            return False
        self.add(player, float(seconds), kind.lower())
        return True

    def reports(self, now: float | None = None) -> list[Report]:
        """One report per player, the most suspicious first"""
        now = self.latest if now is None else max(now, self.latest)
        start = now - self.cfg.window
        for table in (self.clicks, self.moves):
            for times in table.values():
                while times and times[0] < start:
                    times.popleft()
        out = [judge(name, list(self.clicks[name]), list(self.moves.get(name, ())), now, self.cfg, self.any_moves) for name in self.clicks]
        return sorted(out, key=lambda r: (-(r.score if r.score is not None else -1), r.player.lower()))


def summary(reports: list[Report]) -> dict[str, Any]:
    counts = Counter(report.verdict for report in reports)
    return {"players": len(reports), **{verdict: counts.get(verdict, 0) for verdict in (MACRO, SUSPICIOUS, ACTIVE, TOO_LITTLE, IDLE)}}
