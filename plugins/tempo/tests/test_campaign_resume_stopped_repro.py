"""`resume ID` revives a STOPPED campaign in its own record (#300).

Run: python3 -m unittest discover -s <plugin>/tests -v
Uses the fake fleet and the temp folders of test_campaign.py; no worker, session or real fleet supervisor starts.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign as base  # noqa: E402  (the module, so its tests are not collected here again)


class ResumeAStoppedCampaign(base.Base):
    def test_resume_continues_a_stopped_campaign_in_the_same_record(self):
        self.campaign(self.plan([base.node(x) for x in "ABC"], [base.edge("A", "B"), base.edge("B", "C")]))
        self.tick()
        self.fleet_set("A", status="DONE", runs=[{"usd": 2.5}])
        self.tick()
        self.fleet_set("B", runs=[{"usd": 1.5}])
        self.tick()
        self.run_main("stop", "camp-1")
        old = self.rec()
        self.assertEqual((old["state"], [self.st(x) for x in "ABC"]), ("STOPPED", ["DONE", "ABORTED", "PENDING"]))
        self.assertEqual(base.tc.total_usd(old), 4.0)
        self.at(self.clock + 600)

        out = self.run_main("resume", "camp-1")  # today: exit 1, "camp-1 is STOPPED; ..."
        self.assertIn("CAMPAIGN: camp-1 RUNNING", out)
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.tick()
        self.assertEqual([c[1] for c in self.calls("resume")], ["B"])  # the stopped task goes on in its own worker
        self.tick()
        self.assertEqual([self.st(x) for x in "ABC"], ["DONE", "RUNNING", "PENDING"])
        self.fleet_set("B", status="DONE")
        self.tick()
        self.assertEqual(self.started(), ["A", "B", "C"])  # A and B were started once; C starts now
        self.assertEqual((self.rec()["started"], base.tc.total_usd(self.rec())), (old["started"], 4.0))


if __name__ == "__main__":
    unittest.main()
