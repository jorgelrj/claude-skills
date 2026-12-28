"""A fleet worker's status line chains the user's own status line behind the usage recorder.

Same isolation as test_fleet: TEMPO_CACHE and CLAUDE_CONFIG_DIR point at temp folders.
"""
import json
import shlex
import subprocess
import unittest

from tests import test_fleet
import state_seed  # noqa: E402


class Chain(test_fleet.Base):
    def _status_json(self):
        return json.dumps({"model": {"display_name": "Opus"}, "workspace": {"current_dir": "/w/repo"},
                           "rate_limits": {"five_hour": {"used_percentage": 42, "resets_at": 1900000000},
                                           "seven_day": {"used_percentage": 59, "resets_at": 1900500000}}})

    def _run_status_line(self, settings):
        return subprocess.run(settings["statusLine"]["command"], shell=True, input=self._status_json(),
                              capture_output=True, text=True, env={**self.env, "TEMPO_FLEET": "K-1"})

    def _worker_settings(self, rec):
        argv = test_fleet.tempo_fleet.worker_argv(rec, "m", headless=False)
        return json.loads(argv[argv.index("--settings") + 1])

    def test_a_worker_with_no_user_status_line_shows_the_tempo_line(self):
        import tempo_usage
        home = self.tmp / "claude-home"
        home.mkdir(exist_ok=True)
        (home / "settings.json").write_text("{}")
        settings = self._worker_settings(self.record(lane="S"))
        self.assertTrue(settings["statusLine"]["command"].endswith("tempo_usage.py record"))
        r = self._run_status_line(settings)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("TEMPO K-1  5h 42%"), r.stdout)
        self.assertEqual(tempo_usage.readings()["five_hour"]["used_pct"], 42.0)

    def test_chaining_off_gives_the_worker_the_tempo_line(self):
        home = self.tmp / "claude-home"
        home.mkdir(exist_ok=True)
        trace = home / "ran.txt"
        mine = home / "my-statusline.py"
        mine.write_text(f"open({str(trace)!r}, 'w').write('ran')\nprint('MINE')\n")
        (home / "settings.json").write_text(json.dumps(
            {"statusLine": {"type": "command", "command": shlex.join([test_fleet.PY, str(mine)])}}))
        rec = self.record(lane="S", fleet={**test_fleet.tempo_fleet.DEFAULTS, "chain_status_line": False})
        settings = self._worker_settings(rec)
        self.assertTrue(settings["statusLine"]["command"].endswith("tempo_usage.py record"))
        r = self._run_status_line(settings)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("TEMPO K-1  5h 42%"), r.stdout)
        self.assertFalse(trace.exists(), "the user's status line must not run")

    def test_a_failing_user_status_line_falls_back_to_the_tempo_line(self):
        import tempo_usage
        tu = tempo_usage
        home = self.tmp / "claude-home"
        home.mkdir(exist_ok=True)
        cmds = ["exit 3", "true", str(home / "no-such-statusline"),
                f"sleep {tu.CHAIN_TIMEOUT_S + 2}"]
        for cmd in cmds:
            (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": cmd}}))
            state_seed.drop_record("usage", cache=self.tmp / "cache")
            r = self._run_status_line(self._worker_settings(self.record(lane="S")))
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
            self.assertTrue(r.stdout.startswith("TEMPO K-1  5h 42%"), (cmd, r.stdout))
            self.assertEqual(tempo_usage.readings()["seven_day"]["used_pct"], 59.0, cmd)


    def test_a_chained_status_line_still_keeps_the_worker_cost(self):
        """#219 + #212: the cost is kept whether the user's line prints or falls back to the TEMPO line."""
        import tempo_usage
        home = self.tmp / "claude-home"
        home.mkdir(exist_ok=True)
        for i, cmd in enumerate(("cat >/dev/null; echo MINE", "exit 3")):
            (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": cmd}}))
            data = json.loads(self._status_json())
            data.update(session_id=f"s{i}", cost={"total_cost_usd": 1.25})
            r = subprocess.run(self._worker_settings(self.record(lane="S"))["statusLine"]["command"], shell=True,
                               input=json.dumps(data), capture_output=True, text=True,
                               env={**self.env, "TEMPO_FLEET": "K-1"})
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
            self.assertEqual(r.stdout.strip() == "MINE", i == 0, (cmd, r.stdout))
            self.assertEqual(tempo_usage.worker_usd("K-1"), round(1.25 * (i + 1), 2), cmd)

if __name__ == "__main__":
    unittest.main()
