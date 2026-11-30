"""Optional kick of players that are certainly using a machine, README section 5.4. Off unless --kick is given"""

import json
import re
import time
from collections import deque
from pathlib import Path

from .afk import Limits, Report
from .exceptions import ReconError
from .protocols.rcon import rcon_command

KICKABLE_NAME = re.compile(r"^[A-Za-z0-9_]{1,16}$")
REASON = "Kicked: automated clicking"
COOLDOWN = 600.0  # seconds before the same player can be kicked again


class Kicker:
    def __init__(self, cfg: Limits, log: Path, live: bool = False, host: str = "127.0.0.1", port: int = 25575, password: str = "", timeout: float = 5.0) -> None:
        self.cfg, self.log, self.live = cfg, log, live
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self.recent: deque[float] = deque()
        self.last: dict[str, float] = {}

    def consider(self, reports: list[Report], flagged: dict[str, float], now: float) -> list[dict]:
        """Kicks (or, in a dry run, only notes) every player who has been certain for long enough. Returns what was done"""
        done = []
        while self.recent and now - self.recent[0] >= 60:
            self.recent.popleft()
        for report in reports:
            if not report.certain or report.player not in flagged or now - flagged[report.player] < self.cfg.kick_after:
                continue
            if now - self.last.get(report.player, -COOLDOWN) < COOLDOWN:
                continue
            outcome = self._decide(report)
            if outcome is None:
                if len(self.recent) >= self.cfg.kick_limit:
                    outcome = "skipped: kick limit for this minute reached"
                else:
                    self.recent.append(now)
                    outcome = self._kick(report.player)
            self.last[report.player] = now
            entry = {"time": round(time.time(), 1), "player": report.player, "action": outcome, "score": report.score, "peak_cps": report.peak_cps, "reasons": report.reasons}
            self._write(entry)
            done.append(entry)
        return done

    def _decide(self, report: Report) -> str | None:
        if not KICKABLE_NAME.match(report.player):
            return "skipped: the name is not one a kick command can safely take"
        return None

    def _kick(self, player: str) -> str:
        if not self.live:
            return "dry run: would kick"
        try:
            reply = rcon_command(self.host, self.port, self.password, f"kick {player} {REASON}", self.timeout)
        except (ReconError, OSError) as exc:
            return f"failed: {exc}"
        return f"kicked: {reply.strip()[:100]}"

    def _write(self, entry: dict) -> None:
        try:
            with self.log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except OSError:
            pass
