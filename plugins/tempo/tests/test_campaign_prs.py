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
NEXT = "CI-WAIT 6.8.1: o/r2#8 green and approved, waiting on merge; o/r1#5 merged"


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

    def test_the_running_merge_wait_needs_no_resume(self):
        self.running(NEXT)
        self.assertEqual(self.needs(), [("merge", "A", B2, [])])
        self.assertIn("B", self.started())

    def test_a_next_line_that_is_not_a_merge_wait_raises_nothing_and_holds_the_edge(self):
        for nxt in ("CI round 2: collect the evidence", "CI-WAIT: read the PR reviews",
                    "CI-WAIT: changes requested by x, waiting on their re-review"):
            with self.subTest(nxt):
                self.setUp()
                self.running(nxt)
                self.assertEqual(self.needs(), [])
                self.assertNotIn("B", self.started())
                self.assertEqual(self.rec()["nodes"]["B"]["reason"],
                                 "after-pr A: back at work (RUNNING); its PR is read again at its next stop")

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

    def test_a_running_merge_wait_the_worker_left_is_dropped_at_the_next_tick(self):
        self.running(NEXT)
        self.assertEqual([n[0] for n in self.needs()], ["merge"])
        self.fleet_set("A", task_state={"status": "RUNNING", "stage": "CI-WAIT", "next": "CI round 3: fix"},
                       task_next="CI round 3: fix")  # no fleet move
        self.at(self.clock + 10)  # well inside pr_poll_seconds
        self.tick()
        self.assertEqual(self.needs(), [])
        self.assertEqual(self.rec()["nodes"]["A"]["wait_kind"], None)

    def test_a_running_merge_wait_needs_every_unmerged_pr_open_and_green(self):
        for ci in ("pending", "red"):
            with self.subTest(ci):
                self.setUp()
                self.running(NEXT, ci=ci)
                self.assertNotIn("merge", [n[0] for n in self.needs()])
                self.assertNotIn("B", self.started())

    def reads(self):
        return len([c for c in self.calls("status") if len(c) > 2])

    def test_a_running_node_is_read_at_most_every_pr_poll_seconds_and_keeps_its_wait(self):
        self.running(NEXT)
        read = self.reads()
        for dt in (10, 20):
            self.at(self.clock + dt)
            self.tick()
            self.assertEqual(self.reads(), read)
            self.assertEqual(self.rec()["nodes"]["A"]["wait_kind"], "merge")
            self.assertEqual([n[0] for n in self.needs()], ["merge"])
        self.at(self.clock + 121)
        self.tick()
        self.assertEqual(self.reads(), read + 1)

    def test_a_running_merge_wait_is_kept_through_sync_and_a_failed_read(self):
        self.running(NEXT)
        with mock.patch.object(tc, "fleet_one", lambda key: None):
            for _ in range(2):
                self.at(self.clock + 121)  # a read is due, and fails
                self.tick()
                self.assertEqual(self.rec()["nodes"]["A"]["wait_kind"], "merge")
                self.assertEqual([n[0] for n in self.needs()], ["merge"])

    def test_the_watcher_prints_the_merge_line_once_whatever_the_ticks_do(self):
        self.running(NEXT)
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
        self.assertEqual(len([x for x in seen if x.startswith("NEEDS YOU: camp-1 merge: A")]), 1, seen)

    def test_a_dependent_never_starts_on_a_merge_wait_the_worker_left(self):
        self.at_watch()
        self.fleet_set("A", status="RUNNING", pr_status=self.prs(),
                       task_state={"status": "RUNNING", "stage": "CI-WAIT", "next": "CI round 2: fix F-1"})
        self.at(self.clock + 30)
        self.tick()
        self.assertNotIn("B", self.started())

    def test_a_parked_parent_raises_the_merge_need_for_the_open_child_pr(self):
        for status, actions in (("CI-WAIT", []), ("WAITING", ["Resume"])):
            with self.subTest(status):
                self.setUp()
                self.parked(status)
                self.assertEqual(self.needs(), [("merge", "A", B2, actions)])
                tail = " (resume it once merged)" if actions else ""
                self.assertIn(f"NEEDS YOU: camp-1 merge: A {B2}{tail}", tc.watch_step({}, 0)[0])

    def test_a_running_pr_with_a_changes_request_raises_no_merge_need(self):
        for words in ({"review": "changes-requested"}, {"merge": "conflicts"}, {"merge": "behind"}):
            with self.subTest(words):
                self.setUp()
                self.running(NEXT, **words)
                kinds = [n[0] for n in self.needs()]
                self.assertNotIn("merge", kinds)
                self.assertEqual(kinds, ["blocked-pr"])


if __name__ == "__main__":
    unittest.main()
