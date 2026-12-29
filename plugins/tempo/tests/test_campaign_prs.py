"""Tests for tempo_campaign.py on a workspace node with several PRs (GitHub issue #237): its merge wait is read for a
node that still runs (RUNNING at CI-WAIT), a parked parent raises the merge need, and a PR with a blocker does not.
The fake fleet and helpers are test_campaign.py's."""
import unittest
from unittest import mock

import test_campaign as T

tc = T.tc
node, edge = T.node, T.edge

A1 = "https://github.com/o/r1/pull/5"
B2 = "https://github.com/o/r2/pull/8"
NEXT = "CI-WAIT: children watch their PRs (6.8.1)"


class Prs(T.Base):
    def prs(self, **second):
        return [{"url": A1, "state": "MERGED", "ci": "green"}, {"url": B2, "state": "OPEN", "ci": "green", **second}]

    def at_watch(self):
        """A (workspace) > B after-pr, A read at CI-WAIT with its first PR open and pending."""
        self.campaign(self.plan([node("A"), node("B")], [edge("A", "B")]), delivery="per-node")
        self.tick()
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": A1, "state": "OPEN", "ci": "pending"}],
                       task_state={"status": "RUNNING", "stage": "CI-WAIT",
                                   "next": "CI-WAIT: children watch their PRs (6.8.1)"})
        self.tick()

    def running(self, nxt, stage="CI-WAIT", **second):
        self.at_watch()
        self.fleet_set("A", status="RUNNING", pr_status=self.prs(**second),
                       task_state={"status": "RUNNING", "stage": stage, "next": nxt}, task_next=nxt)
        for _ in range(3):
            self.at(self.clock + 121)
            self.tick()

    def needs(self):
        return [(x["kind"], x["node"], x["pr"], [a["label"] for a in x["actions"]])
                for x in tc.status_body()["campaigns"][0]["needs_you"]]

    def parked(self, status, **second):
        self.at_watch()
        self.fleet_set("A", status=status, pr_status=self.prs(**second),
                       task_state={"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "/t/pr.md", "next": NEXT})
        for _ in range(2):
            self.at(self.clock + 121)
            self.tick()

    def test_every_pr_keeps_its_line_in_recorded_order_and_the_open_one_is_in_the_row(self):
        self.running(NEXT)
        body = tc.status_body("camp-1")["campaigns"][0]
        a = next(x for col in body["waves"] for x in col if x["id"] == "A")
        self.assertEqual([p["url"] for p in a["prs"]], [A1, B2])
        self.assertEqual(tc.pr_lines(a), [f"  PR: {A1}  state MERGED  ci green", f"  PR: {B2}  state OPEN  ci green"])
        self.assertIn(f"{B2}  ci green", tc.node_line(a))

    def test_the_row_shows_the_first_pr_when_none_is_open(self):
        x = {"id": "A", "status": "DONE", "weight": 1, "wave": 0, "key": "A", "reason": "", "usd": None,
             "prs": [{"url": A1, "state": "MERGED", "ci": "green"}, {"url": B2, "state": "MERGED", "ci": "green"}]}
        self.assertEqual(tc.node_line(x), f"  A  DONE  w1  wave 0  A  $-  {A1}  ci merged")

    def test_a_running_node_at_another_stage_is_not_read(self):
        self.at_watch()
        before = len([c for c in self.calls("status") if len(c) > 2])
        self.fleet_set("A", status="RUNNING", pr_status=self.prs(),
                       task_state={"status": "RUNNING", "stage": "BUILD", "next": NEXT})
        for _ in range(3):
            self.at(self.clock + 121)
            self.tick()
        self.assertEqual(self.needs(), [])
        self.assertEqual(self.rec()["nodes"]["A"]["stage"], "BUILD")
        self.assertEqual(len([c for c in self.calls("status") if len(c) > 2]), before)

    def done(self, **second):
        """A ended with its first PR merged and its second one open and green. B is `after-merge`, C `after-pr` it."""
        self.campaign(self.plan([node("A"), node("B"), node("C")], [edge("A", "B", "after-merge"), edge("A", "C")]),
                      delivery="per-node")
        self.tick()
        self.fleet_set("A", status="DONE", pr_status=self.prs(**second))
        self.tick()

    def test_a_done_node_releases_its_dependents_at_once_and_waits_on_your_merge(self):
        self.done()
        self.assertEqual(self.started(), ["A", "C"])
        self.assertEqual(self.needs(), [("merge", "A", B2, [])])

    def test_a_worker_that_still_watches_its_pr_holds_the_edge(self):
        self.at_watch()
        self.fleet_set("A", pr_status=self.prs(ci="green"))
        self.at(self.clock + 121)
        self.tick()
        self.assertEqual((self.started(), self.needs()), (["A"], []))

    def test_a_node_an_older_version_left_waiting_on_its_merge_gets_one_bare_resume(self):
        self.parked("WAITING")
        self.assertEqual([c[1:] for c in self.calls("resume")], [["A"]])
        self.assertEqual(self.rec()["state"], "RUNNING")
        self.at(self.clock + 7200)
        self.tick()
        self.assertEqual(len(self.calls("resume")), 1)

    def test_the_watcher_prints_the_merge_line_once_whatever_the_ticks_do(self):
        self.done()
        mem, seen = {}, []
        orig = tc.fleet_one

        def wrapped(key):  # a step lands between sync and the read
            seen.extend(tc.watch_step(mem, 0)[0])
            return orig(key)
        with mock.patch.object(tc, "fleet_one", wrapped):
            self.at(self.clock + 121)
            self.tick()
        seen.extend(tc.watch_step(mem, 0)[0])
        with mock.patch.object(tc, "fleet_one", lambda key: None):  # a tick whose read fails
            self.at(self.clock + 121)
            self.tick()
        seen.extend(tc.watch_step(mem, 0)[0])
        self.at(self.clock + 121)  # the read works again
        self.tick()
        seen.extend(tc.watch_step(mem, 0)[0])
        self.assertEqual(len([x for x in seen if x.startswith("NEEDS JORGE: camp-1 merge: A")]), 1, seen)


if __name__ == "__main__":
    unittest.main()
