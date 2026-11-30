"""Live table of who is really playing and who is only clicking by machine, README section 5.4"""

import argparse
import json
import math
import os
import random
import sys
import time
from dataclasses import replace
from pathlib import Path
from recon import afk, afk_actions, settings
from recon.afk_kick import Kicker
from recon.afk import Limits, Report, Tracker

VERSION_TEXT = "recon-afk 1.0"
READ_CHUNK = 8 * 1024 * 1024
FRESH = 120.0  # a log whose newest event is this recent is read against the wall clock, so silent players go idle
COLORS = {afk.MACRO: "31", afk.SUSPICIOUS: "33", afk.ACTIVE: "32", afk.TOO_LITTLE: "90", afk.IDLE: "90"}


class LogReader:

    def __init__(self, path: Path) -> None:
        self.path = path
        self.position = 0
        self.partial = ""

    def poll(self, tracker: Tracker, final: bool = False) -> int:
        """Adds the new lines to the tracker and gives how many were usable. `final` also reads a last line that has no line break"""
        try:
            size = self.path.stat().st_size
            if size < self.position:  # the file was cut or replaced, start again
                self.position, self.partial = 0, ""
            with open(self.path, "rb") as handle:
                handle.seek(self.position)
                chunk = handle.read(READ_CHUNK)
        except OSError:
            return 0
        self.position += len(chunk)
        lines = (self.partial + chunk.decode("utf-8", "replace")).split("\n")
        self.partial = lines.pop()  # the last piece may still be half written
        if final and self.partial.strip():
            lines.append(self.partial)
            self.partial = ""
        return sum(1 for line in lines if line.strip() and tracker.add_line(line))


class DemoFeed:

    def __init__(self, now: float, seed: int | None = None) -> None:
        self.rng = random.Random(seed)
        self.next = {name: now for name in ("Alex", "BellBot", "ClickBot", "SmartMacro", "LeverBot")}
        self.look = now

    def pump(self, tracker: Tracker, until: float) -> None:
        rng = self.rng
        while self.next["Alex"] < until:
            self.next["Alex"] += rng.lognormvariate(-0.9, 0.8)
            tracker.add("Alex", self.next["Alex"], rng.choice(["swing", "swing", "use"]))
        while self.look < until:
            self.look += rng.uniform(0.2, 1.2)
            tracker.add("Alex", self.look, "look")
        while self.next["BellBot"] < until:
            self.next["BellBot"] += 12 * afk.TICK_SECONDS
            tracker.add("BellBot", self.next["BellBot"], "bell")
        while self.next["ClickBot"] < until:
            self.next["ClickBot"] += afk.TICK_SECONDS
            for _ in range(2):
                tracker.add("ClickBot", self.next["ClickBot"], "swing")
        while self.next["SmartMacro"] < until:
            self.next["SmartMacro"] += rng.randint(18, 22) * afk.TICK_SECONDS
            tracker.add("SmartMacro", self.next["SmartMacro"], "use")
        while self.next["LeverBot"] < until:
            self.next["LeverBot"] += (30 + rng.choice([-1, 0, 0, 1])) * afk.TICK_SECONDS
            tracker.add("LeverBot", self.next["LeverBot"], "lever")


def current_time(tracker: Tracker) -> float | None:
    return time.time() if abs(time.time() - tracker.latest) < FRESH else None


def bar(score: float | None, width: int = 10) -> str:
    filled = 0 if score is None else round(max(0.0, min(1.0, score)) * width)
    return "#" * filled + "." * (width - filled)


def duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def render(reports: list[Report], tracker: Tracker, flagged: dict[str, float] | None, now: float, color: bool, width: int = 100) -> str:
    totals = afk.summary(reports)
    head = f"recon-afk  window {tracker.cfg.window:.0f} s   players {totals['players']}   likely macro {totals[afk.MACRO]}   suspicious {totals[afk.SUSPICIOUS]}   active {totals[afk.ACTIVE]}   skipped lines {tracker.skipped}"
    columns = f"{'PLAYER':<16} {'VERDICT':<16} {'SCORE':<16} {'PEAK':>6} {'GAP':>5} {'LOCK':>5} {'MOVE/MIN':>8}" + (f" {'FLAGGED':>8}" if flagged is not None else "") + "  WHY"
    lines = [head, "", columns]
    for report in reports:
        score = "-" if report.score is None else f"{math.floor(report.score * 100) / 100:.2f} {bar(report.score)}"  # cut, not rounded, so 0.849 does not look like the 0.85 limit
        gap = "-" if report.median_gap_ticks is None else f"{report.median_gap_ticks}t"
        lock = "-" if report.locked_share is None else f"{report.locked_share:.0%}"
        move = "-" if report.moves_per_minute is None else f"{report.moves_per_minute:g}"
        row = f"{report.player:<16} {report.verdict:<16} {score:<16} {report.peak_cps:>6d} {gap:>5} {lock:>5} {move:>8}"
        if flagged is not None:
            row += f" {duration(now - flagged[report.player]) if report.player in flagged else '-':>8}"
        row += "  " + (report.reasons[0] if report.reasons else "")
        row = row[:width]
        lines.append(f"\x1b[{COLORS[report.verdict]}m{row}\x1b[0m" if color else row)
    if not reports:
        lines.append("(no events yet)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="recon-afk", description="Shows which players only click by machine (AFK bots, bell ringers) from a log of their actions, one JSON object per line.")
    parser.add_argument("--version", action="version", version=VERSION_TEXT)
    parser.add_argument("log", nargs="?", type=Path, help='JSON lines file, for example {"t": 1700000000.5, "player": "Steve", "kind": "swing"}. "t" is in seconds, or use "tick" instead')
    parser.add_argument("--config", default=None, metavar="FILE", help="Settings file to use, its [afk] section holds the limits (default: settings.ini in this folder or the project folder)")
    parser.add_argument("--demo", action="store_true", help="Show invented players instead of reading a file")
    parser.add_argument("--follow", "-f", action="store_true", help="Keep reading and refresh the table until Ctrl+C")
    parser.add_argument("--interval", type=float, default=1.0, help="Seconds between refreshes with --follow (default: 1)")
    parser.add_argument("--json", action="store_true", help="Print one JSON report and exit")
    parser.add_argument("--player", default=None, help="Show only this player")
    parser.add_argument("--window", type=float, default=None, help="Seconds of history to judge (default: window in settings.ini, 300)")
    parser.add_argument("--min-events", type=int, default=None, help="Active ticks needed for a verdict (default: min_events in settings.ini, 20)")
    parser.add_argument("--watch", type=float, default=None, help="Score from which a player is suspicious (default: watch in settings.ini, 0.65)")
    parser.add_argument("--flag", type=float, default=None, help="Score from which a player is a likely macro (default: flag in settings.ini, 0.85)")
    parser.add_argument("--ignore", action="append", default=[], metavar="NAME", help="Leave this player out, for example a staff member. Repeat the option for more names")
    parser.add_argument("--actions", action="store_true", help="Print the kinds of actions that are known, what each one is, and exit")
    parser.add_argument("--kick", choices=["dry-run", "live"], default=None, help="Kick players who are certainly using a machine (70 or more clicks a second for 30 seconds, see README 5.4). dry-run only writes what it would do, live sends the kick through RCON. Needs --follow. Off by default")
    parser.add_argument("--kick-log", type=Path, default=Path("afk-kicks.jsonl"), help="File that every kick or dry run is written to (default: afk-kicks.jsonl)")
    parser.add_argument("--rcon-host", default="127.0.0.1", help="RCON host for --kick live (default: 127.0.0.1). The RCON password is read from MC_RCON_PASSWORD")
    parser.add_argument("--rcon-port", type=int, default=None, help="RCON port for --kick live (default: rcon_port in settings.ini, 25575)")
    parser.add_argument("--no-color", action="store_true", help="No colors")
    return parser


def _limits(args: argparse.Namespace) -> Limits:
    """The settings file gives the limits, an option on the command line wins over it"""
    base = Limits.from_settings(settings.current())
    window = base.window if args.window is None else args.window
    min_span = base.min_span if args.window is None else min(base.min_span, window / 2)
    limits = replace(
        base,
        window=window,
        min_span=min_span,
        min_events=base.min_events if args.min_events is None else args.min_events,
        watch=base.watch if args.watch is None else args.watch,
        flag=base.flag if args.flag is None else args.flag,
    )
    if limits.window <= 0 or limits.min_events < 2 or args.interval <= 0 or not 0 < limits.watch <= limits.flag <= 1 or sum(limits.weights) <= 0:
        raise SystemExit("recon-afk: window and interval must be positive, min_events at least 2, 0 < watch <= flag <= 1, and the weights must not all be 0")
    return limits


def _load_settings(argv: list[str] | None) -> None:
    early = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    early.add_argument("--config", default=None)
    explicit = early.parse_known_args(argv)[0].config
    if explicit or not settings.configured():
        settings.use_file(explicit)


def main(argv: list[str] | None = None) -> int:
    try:
        _load_settings(argv)
    except settings.SettingsError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 2
    args = build_parser().parse_args(argv)
    if args.actions:
        print(afk_actions.table())
        return 0
    cfg = _limits(args)
    kicker = None
    if args.kick:
        password = os.environ.get("MC_RCON_PASSWORD", "")
        if not args.follow or args.demo or args.json:
            print("recon-afk: --kick only works with --follow on a real log, because it has to watch the log as it grows", file=sys.stderr)
            return 2
        if args.kick == "live" and not password:
            print("recon-afk: --kick live needs the RCON password in MC_RCON_PASSWORD", file=sys.stderr)
            return 2
        port = args.rcon_port if args.rcon_port is not None else settings.get("defaults", "rcon_port")
        kicker = Kicker(cfg, args.kick_log, args.kick == "live", args.rcon_host, port, password)
    if not args.demo and args.log is None:
        print("recon-afk: give a log file, or use --demo to see invented players", file=sys.stderr)
        return 2
    if not args.demo and not args.follow and not args.log.is_file():
        print(f"recon-afk: cannot read {args.log}", file=sys.stderr)
        return 2
    if os.name == "nt":
        os.system("")  # lets the Windows console understand colors and clearing
    tracker = Tracker(cfg, args.ignore)
    reader = None if args.demo else LogReader(args.log)
    feed = None
    if args.demo:
        feed = DemoFeed(time.time() - cfg.window - 10)
        feed.pump(tracker, time.time())
    tty = sys.stdout.isatty()
    color = tty and not args.no_color and "NO_COLOR" not in os.environ
    live = args.follow or args.demo
    flagged: dict[str, float] | None = {} if live and not args.json else None

    def snapshot() -> tuple[list[Report], float]:
        now = current_time(tracker) if live else None
        found = tracker.reports(now)
        if args.player:
            found = [report for report in found if report.player == args.player]
        moment = tracker.latest if now is None else now
        if flagged is not None:
            for report in found:
                if report.verdict == afk.MACRO:
                    flagged.setdefault(report.player, moment)
                else:
                    flagged.pop(report.player, None)
        return found, moment

    if reader:
        reader.poll(tracker, final=not live)
    if args.json or not live:
        found, _ = snapshot()
        if args.json:
            print(json.dumps({"summary": afk.summary(found), "skipped_lines": tracker.skipped, "players": [report.as_dict() for report in found]}, indent=2))
        else:
            print(render(found, tracker, None, tracker.latest, color))
        return 0
    actions: list[dict] = []
    try:
        while True:
            if reader:
                reader.poll(tracker)
            if feed:
                feed.pump(tracker, time.time())
            found, moment = snapshot()
            text = render(found, tracker, flagged, moment, color)
            if kicker and flagged is not None:
                if current_time(tracker) is not None:
                    actions.extend(kicker.consider(found, flagged, moment))
                    del actions[:-5]
                text += f"\n\nkick mode: {args.kick}" + "".join(f"\n  {item['player']}: {item['action']}" for item in actions)
            print(("\x1b[H\x1b[2J" if tty else "\n") + text, flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
