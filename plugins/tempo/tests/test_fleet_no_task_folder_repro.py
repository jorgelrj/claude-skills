"""Reproduction of GitHub issue #281: a fleet worker that did its work without ever creating a task folder is shown as
STALLED once its session ends or idles, and as RUNNING again after a `resume`, though it sits idle at its prompt.

It runs on the fake terminal (`hc`) of test_fleet.py: no real session, terminal or fleet is touched.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet as F  # noqa: E402  (the module, not its classes: unittest would run those here too)

tempo_fleet = F.tempo_fleet

REASON = "run ended with no task folder"
DONE_SCREEN = "The work is finished and the pull request is open.\n> "


class NoTaskFolder(F.Base):
    def worker(self, **terminal):
        """K-1 was launched two hours ago, took turns and left no task folder; `terminal` is how its session is now."""
        t0 = time.time() - 7200
        term = {"address": "t1", "labels": {"tempo-fleet": "K-1", "tempo-fleet-run": "run1"}, "state": "live",
                "status": "idle", "turn": 1, "screen": DONE_SCREEN, **terminal}
        (self.fake / "hc.json").write_text(json.dumps({"next": 2, "sent": [], "terms": {"t1": term}}))
        self.record(terminal="t1", created=t0, launched=t0,
                    runs=[{"start": t0, "backend": "hc", "terminal": "t1", "session_id": "sid", "turns": 1}])

    def look(self):
        """One supervisor step; the record after it."""
        tempo_fleet.tick(tempo_fleet.load("K-1"))
        return tempo_fleet.load("K-1")

    def assert_failed(self, rec):
        self.assertFalse(list(self.repo.glob(".tempo/*/state.json")))
        self.assertEqual(rec["status"], "FAILED", f"reason: {rec['reason']}")
        self.assertIn(REASON, rec["reason"])

    def resume_idle_worker(self):
        """The quiet worker is resumed bare: "continue" is typed into its live session."""
        self.worker()
        self.look()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(tempo_fleet, "ensure_supervisor"):
            tempo_fleet.main(["resume", "K-1"])
        self.assertEqual(self.hc()["sent"], [["t1", "continue"]])

    def test_a_session_that_ends_with_no_task_folder_is_failed(self):
        self.worker(state="exited", status="done")
        self.assert_failed(self.look())

    def test_a_session_that_idles_with_no_task_folder_is_failed(self):
        self.worker()
        self.assert_failed(self.look())

    def test_a_resumed_worker_that_answers_and_idles_again_is_not_running(self):
        self.resume_idle_worker()
        self.assertEqual(self.look()["status"], "RUNNING")  # its turn on "continue" is seen at work
        self.set_hc("t1", status="idle", turn=2)  # it said there is nothing to continue
        self.assertNotEqual(self.look()["status"], "RUNNING", "the session sits idle at its prompt")

    def test_a_resumed_worker_never_seen_at_work_is_not_running(self):
        self.resume_idle_worker()
        self.set_hc("t1", status="idle", turn=2)  # its turn began and ended between two looks
        self.assertNotEqual(self.look()["status"], "RUNNING", "the session sits idle at its prompt")


if __name__ == "__main__":
    unittest.main()
