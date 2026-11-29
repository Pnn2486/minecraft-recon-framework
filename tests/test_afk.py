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

from recon import afk, afk_monitor, settings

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
        self.assertTrue(any("more than a hand" in reason for reason in report.reasons))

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
