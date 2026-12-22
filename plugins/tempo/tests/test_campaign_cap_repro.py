"""Reproduction of GitHub issue #254: a campaign goes over its fleet cap and max_weight when a node comes back from a
question or is resumed, and `resume` keeps the old cap.

It runs on the fake fleet of test_campaign.py: no real session, terminal or fleet is touched. The tests assert what the
campaign ends up with (workers, weight), not how admission keeps it there.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign as C  # noqa: E402  (the module, not its classes: unittest would run those here too)

tc, node = C.tc, C.node


class CampaignCap(C.Base):
    def ask(self, key):
        """The worker of `key` stops at a question, in the shapes fleet gives."""
        d = self.repo / ".tempo" / key
        self.fleet_set(key, status="WAITING", task_dir=str(d),
                       task_state={"status": "WAITING-ON-JORGE", "stage": "BUILD", "waiting": "esc-1.md"},
                       waiting_line=f"TEMPO WAITING: {key} BUILD {d / 'esc-1.md'}")

    def body(self, cid):
        return tc.status_body(cid)["campaigns"][0]

    def test_a_node_back_from_a_question_stays_within_the_cap_and_max_weight(self):
        for limit, cid, cap, lane, max_weight in (("max_weight", "camp-weight", 5, "M", 4),
                                                  ("fleet cap", "camp-slots", 2, "S", 10)):
            with self.subTest(limit):
                self.save_fleet({"records": {}})
                self.cap = cap
                self.campaign(self.plan([node(x, lane=lane) for x in "ABC"], cid=cid), max_weight=max_weight)
                self.tick(cid)
                self.tick(cid)
                self.assertEqual([self.st(x, cid) for x in "ABC"], ["RUNNING", "RUNNING", "READY"])  # full
                self.ask("A")
                self.tick(cid)
                n = self.rec(cid)["nodes"]["A"]
                self.assertEqual((n["status"], n["wait_kind"]), ("WAITING", "question"))
                self.run_main("answer", cid, "A", "--", "go", "on")
                self.tick(cid)
                self.tick(cid)
                self.assertEqual(self.st("A", cid), "RUNNING")  # the answer brought it back
                b = self.body(cid)
                line = self.run_main("status", cid).splitlines()[0]
                if limit == "max_weight":
                    self.assertLessEqual(b["weight"]["used"], max_weight, f"over max_weight: {line}")
                else:
                    self.assertLessEqual(b["fleet"]["busy"], cap, f"over the fleet cap: {line}")

    def test_a_node_resumed_through_the_campaign_waits_for_a_free_slot(self):
        self.cap = 2
        self.campaign(self.plan([node(x, lane="S") for x in "ABC"]), retries=0, max_weight=10)
        self.tick()
        self.fleet_set("A", status="ABORTED", reason="stopped")
        self.tick()
        self.tick()
        self.assertEqual([self.st(x) for x in "ABC"], ["ABORTED", "RUNNING", "RUNNING"])  # full without A
        self.run_main("resume", "camp-1", "A", "--", "go", "on")
        self.tick()
        self.tick()
        self.assertLessEqual(self.body("camp-1")["fleet"]["busy"], 2, "the resume of A went over the fleet cap")
        self.fleet_set("B", status="DONE")
        self.tick()
        self.tick()
        self.assertEqual(self.st("A"), "RUNNING")  # B's slot is free: the queued resume runs

    def test_resume_reads_the_cap_from_the_config_again(self):
        self.cap = 3
        self.campaign(self.plan([node("A")]))
        self.run_main("pause", "camp-1")
        self.cap = 2  # limits.max_parallel_tasks, changed in the repo's config
        self.run_main("resume", "camp-1")
        self.assertEqual(self.rec()["cap"], 2, "resume kept the cap read at start")


if __name__ == "__main__":
    unittest.main()
