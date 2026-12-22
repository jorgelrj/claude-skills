"""At a usage-window LIMIT the campaign asks fleet to pause its running nodes (#258).

Run: python3 -m unittest discover -s <plugin>/tests -v
Uses the fake fleet and the temp folders of test_campaign.py; no worker, session or real fleet supervisor starts.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign as base  # noqa: E402  (the module, so its tests are not collected here again)


class LimitPausesRunningNodes(base.Base):
    def usage(self, five):
        import tempo_usage
        tempo_usage.store({"five_hour": {"used_pct": five, "resets_at": self.clock + 2 * 3600}}, self.clock,
                          "statusline")

    def test_a_usage_window_limit_pauses_the_running_nodes(self):
        self.usage(50)
        self.campaign(self.plan([base.node(x) for x in "ABC"]), max_weight=4)
        self.tick()
        self.assertEqual(self.started(), ["A", "B"])  # both run; C waits for weight
        self.usage(96)  # over campaign.usage_max_pct (95)
        self.tick()
        self.assertEqual((self.rec()["state"], self.rec()["limit"]["source"]), ("LIMIT", "usage"))
        self.assertEqual(self.started(), ["A", "B"])  # LIMIT starts nothing new
        self.assertEqual(self.calls("stop"), [])  # a pause never aborts the worker
        self.assertEqual(sorted({c[1] for c in self.calls("pause")}), ["A", "B"],
                         "at LIMIT the campaign did not ask fleet to pause its running nodes")


if __name__ == "__main__":
    unittest.main()
