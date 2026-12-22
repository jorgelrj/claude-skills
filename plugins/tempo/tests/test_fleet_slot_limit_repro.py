"""Reproduction of GitHub issue #309: another project's fleet workers take the slots of this repo's own cap
(`limits.max_parallel_tasks`), so a campaign, or a queued fleet worker, waits although its repo runs fewer workers than
its cap.

It runs on the fake fleet of test_campaign.py and records in a temp registry: no real session, terminal or fleet is
touched. The tests assert what starts, not how the slots are counted or how the wait is worded.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign as C  # noqa: E402  (the module, not its classes: unittest would run those here too)
import tempo_fleet  # noqa: E402

node = C.node


class OtherProjectsSlots(C.Base):
    def setUp(self):
        super().setUp()
        self.other = self.tmp / "other-project"
        subprocess.run(["git", "init", "-q", str(self.other)], check=True)

    def of(self, repo):
        """The fields a fleet record names its repo with."""
        return {"repo": str(repo), "cwd": str(repo), "repo_id": tempo_fleet.repo_id(repo)}

    def test_a_campaign_fills_its_own_cap_beside_another_projects_workers(self):
        self.cap = 3
        for k in ("OTHER-1", "OTHER-2", "OTHER-3", "OTHER-4"):  # the other project's cap is 5
            self.fleet_set(k, **self.of(self.other))
        self.campaign(self.plan([node(x, lane="S") for x in "ABCD"]), max_weight=10)
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"],
                         "started nodes; D's wait: " + str(self.rec()["nodes"]["D"]["reason"]))
        for k in "ABC":
            self.fleet_set(k, **self.of(self.repo))
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"], "D started past its repo's own cap")

    def test_a_queued_worker_takes_a_slot_beside_another_projects_workers(self):
        def save(key, repo, status, cap):
            rec = {"key": key, **self.of(repo), "status": status, "cap": cap, "created": time.time(), "runs": [],
                   "fleet": dict(tempo_fleet.DEFAULTS), "backend": "hc", "after": []}
            tempo_fleet._save(rec)
            return rec

        self.assertTrue(tempo_fleet.home().resolve().is_relative_to(self.tmp))  # never the real registry
        for i in range(4):
            save(f"OTHER-{i + 1}", self.other, "RUNNING", 5)
        mine = save("MINE-1", self.repo, "QUEUED", 3)
        with mock.patch.object(tempo_fleet, "sup_alive", lambda r: True):  # each worker is supervised
            self.assertIsNone(tempo_fleet.slot_wait(mine), "no worker of this repo runs, and its cap is 3")
            for i in range(3):
                save(f"MINE-{i + 2}", self.repo, "RUNNING", 3)
            self.assertIsNotNone(tempo_fleet.slot_wait(mine), "a 4th worker of this repo went past its cap of 3")


if __name__ == "__main__":
    unittest.main()
