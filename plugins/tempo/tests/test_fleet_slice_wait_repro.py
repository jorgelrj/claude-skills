"""Reproduction of GitHub issue #251: a slice of a worker's split task stops on a question, and the fleet keeps the
worker RUNNING with the parent's next line. The watcher prints nothing, and `answer` finds no open question.

It runs on the fake terminal (`hc`) of test_fleet.py: no real session, terminal or fleet is touched.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet as F  # noqa: E402  (the module, not its classes: unittest would run those here too)

tempo_fleet = F.tempo_fleet


class SliceWait(F.Base):
    def test_a_slice_that_stops_for_you_is_the_workers_wait(self):
        parent = self.task("K-1")
        self.state("set", parent, "--stage", "SLICES", "--next", "Slices S-1 to S-3")
        piece = self.repo / ".tempo" / "T-001-s1"
        self.state("init", piece, "--task", "T-001-s1", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--parent", parent)
        self.state("child", parent, "S-1", "--folder", piece)
        self.state("set", piece, "--stage", "REVIEW", "--next", "x")
        (piece / "esc-3.md").write_text("# Escalation: REVIEW-LIMIT\n")
        self.state("wait", piece, "esc-3.md")
        (self.fake / "hc.json").write_text(F.json.dumps({"next": 2, "sent": [], "terms": {"t1": {
            "address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
            "status": "idle", "turn": 4, "screen": ""}}}))
        self.record(terminal="t1", task="T-001", task_dir=str(parent))
        line = f"TEMPO WAITING: T-001-s1 REVIEW {(piece / 'esc-3.md').as_posix()}"

        tempo_fleet.tick(tempo_fleet.load("K-1"))  # one supervisor step
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING", f"the slice's question is not the worker's: {tempo_fleet.line_of(rec)}")
        self.assertIn(line, self.fleet("status", "K-1"))
        self.assertIn(line, self.fleet("status", "--watch", "--max", "0.1").splitlines())

        with mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.cmd_answer(mock.Mock(key="K-1", text=["take", "b"]))
        self.assertEqual(self.hc()["sent"], [["t1", "/tempo:resume T-001 take b"]])
        rec = tempo_fleet.load("K-1")
        self.assertTrue(rec["answered"], "the answer is not recorded against the slice's question")
        tempo_fleet.tick(rec)  # the slice still shows the answered question: it is not asked again
        self.assertNotEqual(tempo_fleet.load("K-1")["status"], "WAITING")
        (self.fake / "hc.json").write_text(F.json.dumps({"next": 2, "sent": [], "terms": {}}))
        tempo_fleet.tick(tempo_fleet.load("K-1"))  # the session ended before it used the answer: the question again
        rec = tempo_fleet.load("K-1")
        self.assertEqual(rec["status"], "WAITING", rec["reason"])
        self.assertIn("the question is still open", rec["reason"])


if __name__ == "__main__":
    unittest.main()
