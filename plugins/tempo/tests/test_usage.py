"""Tests for tempo_usage.py: the per-worker cost its status line keeps.

Run: python3 -m unittest tests.test_usage
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_usage as tu  # noqa: E402


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-usage-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"TEMPO_CACHE": str(self.tmp / "cache"), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        # tempo_procs may be loaded by another test module: its cache then wins
        if "tempo_procs" in sys.modules:
            q = mock.patch.object(sys.modules["tempo_procs"], "HOME_CACHE", self.tmp / "cache")
            q.start()
            self.addCleanup(q.stop)

    def record(self, data, fleet="K-1"):
        env = {"TEMPO_FLEET": fleet} if fleet else {}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.StringIO(
                data if isinstance(data, str) else json.dumps(data))), contextlib.redirect_stdout(out):
            if not fleet:
                os.environ.pop("TEMPO_FLEET", None)
            code = tu.cmd_record()
        return code, out.getvalue().strip()

    def file(self, key="K-1"):
        return self.tmp / "cache" / "fleet" / "usd" / f"{key}.json"

    def test_keeps_each_sessions_cost(self):
        rl = {"five_hour": {"used_percentage": 42, "resets_at": 1765000000}}
        code, line = self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.5}, "rate_limits": rl})
        self.assertEqual((code, line.startswith("TEMPO K-1")), (0, True))
        self.assertIn("5h 42%", line)
        self.record({"session_id": "s2", "cost": {"total_cost_usd": 0.75}})
        self.assertEqual(json.loads(self.file().read_text()), {"sessions": {"s1": 0.5, "s2": 0.75}})
        self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.6}})  # the session's running total grows
        self.assertEqual(json.loads(self.file().read_text())["sessions"], {"s1": 0.6, "s2": 0.75})
        self.assertEqual(tu.worker_usd("K-1"), 1.35)
        self.assertEqual(tu.worker_usd_path("K-1"), self.file())
        self.assertIn("used_pct", json.dumps(json.loads(tu.usage_path().read_text())))  # rate limits stored too
        tu.forget_worker_usd("K-1")
        self.assertFalse(self.file().exists())
        self.assertIsNone(tu.worker_usd("K-1"))
        tu.forget_worker_usd("K-1")  # gone already: no error

    def test_ignores_a_missing_or_bad_cost(self):
        for data, fleet in (({"session_id": "s1", "cost": {"total_cost_usd": 0.5}}, None),  # no TEMPO_FLEET
                            ({"session_id": "s1"}, "K-1"),
                            ({"session_id": "s1", "cost": {"total_cost_usd": "x"}}, "K-1"),
                            ({"session_id": "s1", "cost": {"total_cost_usd": True}}, "K-1"),
                            ({"cost": {"total_cost_usd": 0.5}}, "K-1"),
                            ({"session_id": 7, "cost": {"total_cost_usd": 0.5}}, "K-1"),
                            ("not json", "K-1"), ([1], "K-1")):
            code, line = self.record(data, fleet)
            self.assertEqual(code, 0, data)
            self.assertTrue(line.startswith("TEMPO"), line)
            self.assertFalse(self.file().exists(), data)
        self.assertIsNone(tu.worker_usd("K-1"))
        self.file().parent.mkdir(parents=True)
        self.file().write_text("{broken")  # a corrupt file reads as no cost
        self.assertIsNone(tu.worker_usd("K-1"))

    def test_prints_the_line_when_the_write_fails(self):
        with mock.patch.object(tu.tempo_os, "replace", side_effect=OSError("denied")):
            code, line = self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.5}})
        self.assertEqual(code, 0)
        self.assertTrue(line.startswith("TEMPO K-1"), line)
        self.assertFalse(self.file().exists())


if __name__ == "__main__":
    unittest.main()
