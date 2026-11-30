"""Tests for the AFK check: the score, the log reader and the live table"""

import contextlib
import io
import json
import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from recon.exceptions import ReconError
from recon import afk, afk_actions, afk_kick, afk_monitor, settings

ROOT = Path(__file__).resolve().parent.parent


def _times(gap, count: int = 400, start: float = 1000.0) -> list[float]:
    out, now = [], start
    for _ in range(count):
        now += gap()
        out.append(now)
    return out


def _judge(times, moves=None, track_moves: bool = False) -> afk.Report:
    return afk.judge("P", times, moves or [], times[-1] + 0.5, afk.Limits(window=1e6), track_moves)


class TestScore(unittest.TestCase):
    def setUp(self) -> None:
        self.rng = random.Random(5)

    def test_a_bell_rung_on_the_dot_is_a_macro(self) -> None:
        report = _judge(_times(lambda: 1.0))
        self.assertEqual(report.verdict, afk.MACRO)
        self.assertEqual(report.score, 1.0)
        self.assertEqual(report.median_gap_ticks, 20)

    def test_timing_finer_than_a_tick_does_not_hide_a_macro(self) -> None:
        report = _judge(_times(lambda: 1.0 + self.rng.uniform(-0.02, 0.02)))
        self.assertEqual(report.verdict, afk.MACRO)

    def test_a_macro_with_a_few_ticks_of_jitter_is_at_least_suspicious(self) -> None:
        report = _judge(_times(lambda: self.rng.randint(18, 22) * afk.TICK_SECONDS))
        self.assertIn(report.verdict, (afk.SUSPICIOUS, afk.MACRO))

    def test_a_person_is_active(self) -> None:
        times = _times(lambda: self.rng.lognormvariate(-1.2, 0.9))
        moves = _times(lambda: self.rng.uniform(0.2, 1.0), 900)
        report = _judge(times, moves, track_moves=True)
        self.assertEqual(report.verdict, afk.ACTIVE)
        self.assertLess(report.score or 1, 0.3)

    def test_fast_clicking_by_hand_is_not_a_macro(self) -> None:
        times = _times(lambda: self.rng.uniform(0.05, 0.25), 900)
        self.assertNotEqual(_judge(times).verdict, afk.MACRO)

    def test_standing_still_pushes_the_score_up(self) -> None:
        times = _times(lambda: 1.0 + self.rng.uniform(-0.3, 0.3))
        still = _judge(times, [], track_moves=True)
        moving = _judge(times, _times(lambda: 0.5, 700), track_moves=True)
        self.assertGreater(still.score, moving.score)  # type: ignore[operator]

    def test_more_clicks_than_a_hand_can_make_are_flagged(self) -> None:
        # 150 clicks a second land several in each tick, and the server counts the tick once
        times = [1000.0 + i * (1 / 150) for i in range(150 * 90)]
        report = _judge(times)
        self.assertEqual(report.verdict, afk.MACRO)
        self.assertGreater(report.cps, 100)
        self.assertLess(report.active_ticks, len(times) / 3)
        self.assertGreaterEqual(report.fast_seconds, 30)
        self.assertTrue(any("seconds with 20 or more clicks" in reason for reason in report.reasons))

    def test_fifteen_clicks_a_second_by_hand_is_never_a_macro(self) -> None:
        rng = random.Random(5)
        times, now = [], 1000.0
        while now < 1000 + 600:
            now += rng.uniform(0.05, 0.08)
            times.append(now)
        report = _judge(times)
        self.assertEqual(report.fast_seconds, 0)
        self.assertNotEqual(report.verdict, afk.MACRO)

    def test_a_short_burst_of_fast_clicks_is_not_enough(self) -> None:
        times = [1000.0 + i * 1.0 for i in range(100)]
        times += [1100.0 + i * 0.04 for i in range(25 * 25)]  # 25 seconds at 25 clicks a second
        report = _judge(times)
        self.assertEqual(report.fast_seconds, 25)
        self.assertNotEqual(report.verdict, afk.MACRO)
        self.assertTrue(any("It takes 30" in reason for reason in report.reasons))

    def test_the_time_needed_is_a_setting(self) -> None:
        times = [1000.0 + i * 1.0 for i in range(100)]
        times += [1100.0 + i * 0.04 for i in range(25 * 25)]
        limits = afk.Limits(window=1e6, peak_seconds=20)
        self.assertEqual(afk.judge("P", times, [], times[-1] + 0.5, limits, False).verdict, afk.MACRO)
        limits = afk.Limits(window=1e6, peak_cps=30)
        self.assertEqual(afk.judge("P", times, [], times[-1] + 0.5, limits, False).fast_seconds, 0)

    def test_a_steady_pace_is_held_back_when_the_player_also_does_other_things(self) -> None:
        times = _times(lambda: 1.0, 120)
        macro = afk.judge("P", times, [], times[-1] + 0.5, afk.Limits(window=1e6), False)
        self.assertEqual(macro.verdict, afk.MACRO)
        varied = afk.judge("P", times, [], times[-1] + 0.5, afk.Limits(window=1e6), False, frozenset({"swing", "place", "hotbar", "chat"}))
        self.assertEqual(varied.verdict, afk.SUSPICIOUS)
        self.assertTrue(any("different kinds" in reason for reason in varied.reasons))
        off = afk.judge("P", times, [], times[-1] + 0.5, afk.Limits(window=1e6, varied_kinds=0), False, frozenset({"swing", "place", "hotbar", "chat"}))
        self.assertEqual(off.verdict, afk.MACRO)

    def test_a_steady_pace_is_held_back_when_the_player_looks_around(self) -> None:
        times = _times(lambda: 1.0, 120)
        moves = _times(lambda: 0.5, 240)
        report = afk.judge("P", times, moves, times[-1] + 0.5, afk.Limits(window=1e6), True)
        self.assertNotEqual(report.verdict, afk.MACRO)

    def test_very_fast_gaps_cannot_prove_a_machine(self) -> None:
        times = _times(lambda: 0.05, 2000)
        report = afk.judge("P", times, [], times[-1] + 0.5, afk.Limits(window=1e6, peak_cps=40), False)
        self.assertEqual(report.median_gap_ticks, 1)
        self.assertEqual(report.verdict, afk.SUSPICIOUS)

    def test_every_tick_for_half_a_minute_is_a_macro(self) -> None:
        times = _times(lambda: 0.05, 2000)
        report = _judge(times)
        self.assertEqual(report.verdict, afk.MACRO)

    def test_too_little_data_gives_no_verdict(self) -> None:
        report = _judge(_times(lambda: 1.0, 10))
        self.assertEqual(report.verdict, afk.TOO_LITTLE)
        self.assertIsNone(report.score)

    def test_a_player_without_clicks_is_idle(self) -> None:
        self.assertEqual(afk.judge("P", [], [], 5000.0).verdict, afk.IDLE)
        old = afk.judge("P", [1.0, 2.0], [], 5000.0)  # long before the window
        self.assertEqual(old.verdict, afk.IDLE)

    def test_the_score_stays_between_zero_and_one(self) -> None:
        for gap in (lambda: 1.0, lambda: self.rng.random() + 0.05, lambda: self.rng.randint(1, 3) * 0.05):
            with self.subTest():
                score = _judge(_times(gap, 1200)).score
                self.assertIsNotNone(score)
                self.assertTrue(0.0 <= score <= 1.0)  # type: ignore[operator]


class TestActions(unittest.TestCase):
    def test_every_name_and_alias_is_known_once(self) -> None:
        seen: dict[str, str] = {}
        for action in afk_actions.ACTIONS:
            for name in (action.kind, *action.aliases):
                self.assertNotIn(name, seen, f"{name} is used by {seen.get(name)} and {action.kind}")
                seen[name] = action.kind
                self.assertEqual(name, name.lower())
            self.assertIn(action.category, afk_actions.CATEGORIES)

    def test_names_are_matched_loosely(self) -> None:
        self.assertEqual(afk_actions.canonical("Right-Click"), "use_item")
        self.assertEqual(afk_actions.canonical("  BELL "), "bell")
        self.assertEqual(afk_actions.category("something_new"), afk_actions.CLICK)
        self.assertEqual(afk_actions.canonical("Something New"), "something new")

    def test_the_table_lists_everything(self) -> None:
        text = afk_actions.table()
        for action in afk_actions.ACTIONS:
            self.assertIn(action.kind, text)

    def test_passive_actions_do_not_count_and_talk_only_adds_variety(self) -> None:
        tracker = afk.Tracker()
        for i in range(30):
            tracker.add("A", 1000 + i, "keep_alive")
            tracker.add("B", 1000 + i, "chat")
            tracker.add("C", 1000 + i, "move")
        self.assertNotIn("A", tracker.clicks)
        self.assertEqual(len(tracker.clicks["B"]), 0)
        self.assertEqual(len(tracker.seen["B"]), 30)
        self.assertEqual(len(tracker.moves["C"]), 30)

    def test_ignored_players_are_left_out(self) -> None:
        tracker = afk.Tracker(ignore=["staffmember"])
        tracker.add("StaffMember", 1000, "swing")
        tracker.add("Other", 1000, "swing")
        self.assertEqual(list(tracker.clicks), ["Other"])

    def test_the_command_line_ignores_and_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "e.jsonl"
            log.write_text("\n".join(json.dumps({"t": 1000 + i, "player": "Admin", "kind": "bell"}) for i in range(120)) + "\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                afk_monitor.main([str(log), "--json", "--ignore", "admin", "--config", str(ROOT / "settings.ini")])
            self.assertEqual(json.loads(out.getvalue())["players"], [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(afk_monitor.main(["--actions"]), 0)
        self.assertIn("bell", out.getvalue())


def _burst(per_second: int, seconds: int, start: float = 1000.0) -> list[float]:
    return [start + i / per_second for i in range(per_second * seconds)]


class TestKick(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "kicks.jsonl"

    def _report(self, name: str = "Steve", certain: bool = True) -> afk.Report:
        return afk.Report(player=name, verdict=afk.MACRO, score=1.0, certain=certain, peak_cps=80, reasons=["test"])

    def _kicker(self, **kw) -> afk_kick.Kicker:
        return afk_kick.Kicker(afk.Limits(kick_after=60, **kw), self.log, live=True, password="pw")

    def test_only_a_speed_no_hand_makes_is_certain(self) -> None:
        for per_second, seconds, expected in ((80, 70, True), (40, 70, False), (80, 20, False), (70, 70, True), (69, 70, False)):
            times = _burst(per_second, seconds)
            report = afk.judge("P", times, [], times[-1] + 0.5, afk.Limits(window=1e6), False)
            with self.subTest(per_second=per_second, seconds=seconds):
                self.assertEqual(report.certain, expected)

    def test_the_limits_are_settings(self) -> None:
        times = _burst(40, 70)
        limits = afk.Limits(window=1e6, kick_cps=40, kick_seconds=50)
        self.assertTrue(afk.judge("P", times, [], times[-1] + 0.5, limits, False).certain)

    def test_a_dry_run_only_writes_the_log(self) -> None:
        kicker = afk_kick.Kicker(afk.Limits(kick_after=60), self.log, live=False)
        with mock.patch.object(afk_kick, "rcon_command") as rcon:
            done = kicker.consider([self._report()], {"Steve": 0.0}, 100.0)
        rcon.assert_not_called()
        self.assertEqual(done[0]["action"], "dry run: would kick")
        self.assertEqual(json.loads(self.log.read_text())["player"], "Steve")

    def test_a_live_kick_sends_one_command_and_waits_before_the_next(self) -> None:
        kicker = self._kicker()
        with mock.patch.object(afk_kick, "rcon_command", return_value="Kicked Steve") as rcon:
            kicker.consider([self._report()], {"Steve": 0.0}, 100.0)
            kicker.consider([self._report()], {"Steve": 0.0}, 130.0)
        rcon.assert_called_once_with("127.0.0.1", 25575, "pw", "kick Steve Kicked: automated clicking", 5.0)

    def test_nothing_happens_before_the_waiting_time_or_without_certainty(self) -> None:
        kicker = self._kicker()
        with mock.patch.object(afk_kick, "rcon_command") as rcon:
            self.assertEqual(kicker.consider([self._report()], {"Steve": 50.0}, 100.0), [])
            self.assertEqual(kicker.consider([self._report(certain=False)], {"Steve": 0.0}, 100.0), [])
            self.assertEqual(kicker.consider([self._report()], {}, 100.0), [])
        rcon.assert_not_called()
        self.assertFalse(self.log.exists())

    def test_names_that_are_not_plain_are_never_put_in_a_command(self) -> None:
        kicker = self._kicker()
        with mock.patch.object(afk_kick, "rcon_command") as rcon:
            for name in ("Steve; stop", "a b", "x" * 17, "..", "Steve\\n"):
                done = kicker.consider([self._report(name)], {name: 0.0}, 100.0)
                self.assertTrue(done[0]["action"].startswith("skipped"), name)
        rcon.assert_not_called()

    def test_the_kick_limit_per_minute_holds(self) -> None:
        kicker = self._kicker(kick_limit=3)
        names = [f"Bot{i}" for i in range(5)]
        with mock.patch.object(afk_kick, "rcon_command", return_value="ok") as rcon:
            done = kicker.consider([self._report(n) for n in names], {n: 0.0 for n in names}, 100.0)
        self.assertEqual(rcon.call_count, 3)
        self.assertEqual(sum(1 for item in done if item["action"].startswith("skipped")), 2)

    def test_a_failing_server_is_logged_not_raised(self) -> None:
        kicker = self._kicker()
        with mock.patch.object(afk_kick, "rcon_command", side_effect=ReconError("no route")):
            done = kicker.consider([self._report()], {"Steve": 0.0}, 100.0)
        self.assertTrue(done[0]["action"].startswith("failed"))

    def test_the_command_line_refuses_unsafe_use(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "e.jsonl"
            log.write_text("")
            cases = (["--kick", "dry-run"], ["--kick", "dry-run", "--follow", "--demo"], ["--kick", "dry-run", "--follow", "--json"], ["--kick", "live", "--follow"])
            for extra in cases:
                err = io.StringIO()
                with contextlib.redirect_stderr(err), mock.patch.dict("os.environ", {"MC_RCON_PASSWORD": ""}):
                    code = afk_monitor.main([str(log), *extra])
                with self.subTest(extra=extra):
                    self.assertEqual(code, 2)
                    self.assertIn("--kick", err.getvalue())

    def test_the_password_is_never_an_option(self) -> None:
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            afk_monitor.main(["--kick", "live", "--rcon-password", "x"])


class TestTracker(unittest.TestCase):
    def test_lines_are_read_and_bad_ones_counted(self) -> None:
        tracker = afk.Tracker()
        good = ['{"t": 1.5, "player": "Steve", "kind": "swing"}', '{"tick": 40, "player": "Alex_2"}', '{"t": 3, "player": "Steve", "kind": "look", "yaw": 5}']
        bad = ["not json", "[]", '{"t": 1}', '{"t": 1, "player": "has space"}', '{"t": "x", "player": "Steve"}', '{"t": -1, "player": "Steve"}', '{"t": true, "player": "Steve"}', '{"t": 1e999, "player": "Steve"}', '{"t": 1, "player": "Steve", "kind": 5}', "x" * 5000]
        for line in good:
            with self.subTest(line=line):
                self.assertTrue(tracker.add_line(line))
        for line in bad:
            with self.subTest(line=line[:30]):
                self.assertFalse(tracker.add_line(line))
        self.assertEqual(tracker.skipped, len(bad))
        self.assertEqual(sorted(tracker.clicks), ["Alex_2", "Steve"])
        self.assertTrue(tracker.any_moves)
        self.assertAlmostEqual(tracker.clicks["Alex_2"][0], 2.0)

    def test_the_number_of_players_is_capped(self) -> None:
        tracker = afk.Tracker()
        with mock.patch.object(afk, "MAX_PLAYERS", 2):
            for name in ("A", "B", "C"):
                tracker.add(name, 1.0)
        self.assertEqual(sorted(tracker.clicks), ["A", "B"])
        self.assertEqual(tracker.skipped, 1)

    def test_old_events_leave_the_window(self) -> None:
        tracker = afk.Tracker(afk.Limits(window=60.0))
        tracker.add("A", 1.0)
        tracker.add("A", 500.0)
        self.assertEqual(len(tracker.clicks["A"]), 2)
        tracker.reports()
        self.assertEqual(list(tracker.clicks["A"]), [500.0])

    def test_the_most_suspicious_player_comes_first(self) -> None:
        tracker = afk.Tracker()
        rng = random.Random(2)
        for t in _times(lambda: 1.0, 200):
            tracker.add("Bot", t)
        for t in _times(lambda: rng.lognormvariate(-1.2, 0.9), 200):
            tracker.add("Human", t)
        self.assertEqual([report.player for report in tracker.reports()], ["Bot", "Human"])


class TestLogReader(unittest.TestCase):
    def test_lines_are_read_once_and_a_half_line_waits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            path.write_text('{"t": 1, "player": "A"}\n{"t": 2, "pla', encoding="utf-8")
            tracker, reader = afk.Tracker(), afk_monitor.LogReader(path)
            self.assertEqual(reader.poll(tracker), 1)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('yer": "A"}\n')
            self.assertEqual(reader.poll(tracker), 1)
            self.assertEqual(reader.poll(tracker), 0)
            self.assertEqual(len(tracker.clicks["A"]), 2)
            path.write_text('{"t": 9, "player": "B"}\n', encoding="utf-8")  # shorter file: it was replaced
            self.assertEqual(reader.poll(tracker), 1)
            self.assertIn("B", tracker.clicks)

    def test_a_missing_file_is_not_an_error(self) -> None:
        self.assertEqual(afk_monitor.LogReader(Path("/no/such/events.jsonl")).poll(afk.Tracker()), 0)


class TestCommandLine(unittest.TestCase):
    def _log(self, folder: str) -> Path:
        path = Path(folder) / "events.jsonl"
        lines = [json.dumps({"t": 1000 + i, "player": "BellBot", "kind": "bell"}) for i in range(120)]
        lines += [json.dumps({"t": 1000 + i * 0.37 + (i % 7) * 0.2, "player": "Alex", "kind": "swing"}) for i in range(120)]
        lines.append("garbage")
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def test_json_report(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = afk_monitor.main([str(self._log(folder)), "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["skipped_lines"], 1)
        self.assertEqual(data["players"][0]["player"], "BellBot")
        self.assertEqual(data["players"][0]["verdict"], afk.MACRO)
        self.assertEqual(data["summary"]["players"], 2)

    def test_table_has_no_colors_when_piped(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                afk_monitor.main([str(self._log(folder)), "--player", "BellBot"])
        text = out.getvalue()
        self.assertIn("BellBot", text)
        self.assertNotIn("Alex", text)
        self.assertNotIn("\x1b[", text)

    def test_bad_input_is_refused(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(afk_monitor.main([]), 2)
            self.assertEqual(afk_monitor.main(["/no/such/file.jsonl"]), 2)
        for args in (["x", "--window", "0"], ["x", "--watch", "0.9", "--flag", "0.5"], ["x", "--min-events", "1"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                afk_monitor.main(args)

    def _run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        self.addCleanup(settings.reset)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = afk_monitor.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_the_window_comes_from_the_settings_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            log = self._log(folder)
            config = Path(folder) / "settings.ini"
            config.write_text("[afk]\nwindow = 100\n", encoding="utf-8")
            code, out, _ = self._run(str(log), "--json", "--config", str(config))
            self.assertEqual(code, 0)
            span = {p["player"]: p["span"] for p in json.loads(out)["players"]}["BellBot"]
            self.assertLessEqual(span, 100)
            self.assertGreater(span, 90)
            code, out, _ = self._run(str(log), "--json", "--config", str(config), "--window", "110")  # the option wins
            self.assertGreater({p["player"]: p["span"] for p in json.loads(out)["players"]}["BellBot"], 100)

    def test_a_bad_afk_setting_names_itself(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "settings.ini"
            config.write_text("[afk]\nwindow = 5\n", encoding="utf-8")
            code, _, err = self._run(str(self._log(folder)), "--config", str(config))
        self.assertEqual(code, 2)
        self.assertIn("[afk] window", err)

    def test_the_built_in_limits_match_the_settings_defaults(self) -> None:
        self.assertEqual(afk.Limits.from_settings(settings.defaults()), afk.Limits())

    def test_weights_that_are_all_zero_fall_back_to_the_defaults(self) -> None:
        report = afk.judge("P", _times(lambda: 1.0), [], 2000.0, afk.Limits(window=1e6, weights=(0, 0, 0, 0)), False)
        self.assertEqual(report.verdict, afk.MACRO)

    def test_demo_players_get_the_expected_verdicts(self) -> None:
        tracker = afk.Tracker()
        afk_monitor.DemoFeed(time.time() - 310, seed=3).pump(tracker, time.time())
        verdicts = {report.player: report.verdict for report in tracker.reports(time.time())}
        self.assertEqual(verdicts["Alex"], afk.ACTIVE)
        for bot in ("BellBot", "ClickBot", "LeverBot"):
            self.assertEqual(verdicts[bot], afk.MACRO)

    def test_follow_mode_prints_and_stops_on_interrupt(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = self._log(folder)
            proc = subprocess.Popen([sys.executable, "-m", "recon.afk_monitor", str(path), "--follow", "--interval", "0.2"], cwd=ROOT, env={"PYTHONPATH": str(ROOT / "source"), "PATH": ""}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(1.5)
            proc.terminate()
            out, _ = proc.communicate(timeout=10)
        self.assertIn("BellBot", out)
        self.assertIn("FLAGGED", out)


if __name__ == "__main__":
    unittest.main()
