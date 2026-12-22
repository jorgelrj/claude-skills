"""#239, #221: a PR with a conflict, a BEHIND base or a standing changes request is never read as green and waiting on
a merge. The watch's verdicts, the orchestrator's routing text, the fleet's wait reason and the campaign's merge need.

Run: python3 -m unittest discover -s <plugin>/tests -p test_pr_blockers.py -v
"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SCRIPTS = HERE.parents[0] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tempo_ci  # noqa: E402
import tempo_campaign as tc  # noqa: E402
import tempo_fleet  # noqa: E402
import tempo_notify  # noqa: E402
import test_campaign  # noqa: E402  (the module, not its classes: unittest would run them here too)
import test_ci  # noqa: E402
import test_fleet  # noqa: E402  (the module, as above)

SKILL = (HERE.parent / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")


def step_text(number):
    """The text of SKILL.md 3.12.1 step `number` (a bullet `   - 2.3 ...`), up to the next bullet of the same depth."""
    m = re.search(rf"^   - {re.escape(number)} .*$", SKILL, re.M)
    return m.group(0) if m else ""


class Watch(test_ci.StubBase):
    def setUp(self):
        super().setUp()
        self.put("view.strict", "")
        for f in ("reviews.json", "review-comments.json", "issue-comments.json"):
            self.put(f, [])

    def test_a_behind_pr_with_a_red_check_ends_red(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.3"), "RED: ci-gate\n")

    def test_a_behind_pr_with_a_check_pending_does_not_end_behind(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pending"}]); self.put("checks.exit", "8")
        out = self.ci("watch", "--poll", "0.1", "--max", "0.3")
        self.assertEqual(out, "TIMEOUT: pending ci-gate\n")

    def test_a_behind_pr_with_no_check_reported_does_not_end_behind(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND"})
        self.put("checks.json", [])
        self.assertFalse(self.ci("watch", "--poll", "0.1", "--max", "0.3").startswith("BEHIND"))

    def test_a_green_behind_pr_ends_behind_with_its_url(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "MERGEABLE", "mergeStateStatus": "BEHIND"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.3"), f"BEHIND: {test_ci.PR['url']}\n")

    def test_a_conflict_with_a_red_check_still_ends_conflict(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "CONFLICTING", "mergeStateStatus": "BLOCKED"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.3"), f"CONFLICT: {test_ci.PR['url']}\n")

    def test_snapshot_carries_mergeable(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "CONFLICTING", "mergeStateStatus": "UNKNOWN"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        out = self.ci("snapshot")
        self.assertIn("merge UNKNOWN conflicting", out)


class Skill(unittest.TestCase):
    def test_step_2_5_runs_an_update_on_behind_as_on_conflict(self):
        t = step_text("2.5")
        self.assertIn("`CONFLICT:` or `BEHIND:`", t)
        self.assertIn("UPDATE", t)

    def test_step_2_3_parks_a_standing_changes_request_apart_from_green(self):
        t = step_text("2.3.1")
        self.assertIn("TIMEOUT: changes-requested", t)
        self.assertIn('--next "CI-WAIT: changes requested by <login>, waiting on their re-review"', t)
        self.assertIn("<state> wait <dir> pr.md --kind external", t)
        self.assertIn("not on a merge", t)
        self.assertNotIn("changes still requested by", SKILL)

    def test_step_2_3_and_2_3_1_set_the_next_line_before_they_wait(self):
        # the notifier starts at `wait` and reads `next` at once: a `set` after it alerts with the previous park's line
        for number in ("2.3", "2.3.1"):
            t = step_text(number)
            self.assertIn("<state> set <dir> --next", t, number)
            self.assertIn("<state> wait <dir> pr.md", t, number)
            self.assertLess(t.index("<state> set <dir> --next"), t.index("<state> wait <dir> pr.md"), number)

    def test_step_3_updates_on_behind_too(self):
        self.assertIn("when the watcher says CONFLICT or BEHIND", SKILL)


class Fleet(unittest.TestCase):
    REC = {"key": "K-1", "backend": "hc", "fleet": {}}

    def st(self, nxt):
        return {"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md", "pr": "https://x/pull/7", "next": nxt}

    def test_a_changes_request_wait_names_the_review_not_a_merge(self):
        t = tempo_fleet.wait_text(self.REC, self.st("CI-WAIT: changes requested by reviewer, waiting on their re-review"))
        self.assertIn("re-review", t)
        self.assertIn("reviewer", t)
        self.assertNotIn("a merge or an approval", t)

    def test_a_green_wait_still_says_merge_or_approval(self):
        t = tempo_fleet.wait_text(self.REC, self.st("CI-WAIT: green, waiting on merge"))
        self.assertIn("a merge or an approval", t)

    def test_pr_lines_without_blockers_keep_the_old_format(self):
        self.assertEqual(tempo_fleet.pr_lines([{"url": "u", "state": "OPEN", "ci": "green"}]), ["  PR: u  state OPEN  ci green"])

    def test_pr_lines_add_each_blocker_in_order(self):
        x = {"url": "u", "state": "OPEN", "ci": "green", "merge": "behind", "review": "review-required"}
        self.assertEqual(tempo_fleet.pr_lines([x]), ["  PR: u  state OPEN  ci green · behind · review review-required"])


class Campaign(test_campaign.Base):
    def campaign(self, plan, **settings):  # these are about merge needs, which per-node delivery raises
        return super().campaign(plan, delivery="per-node", **settings)

    U = "https://github.com/o/r/pull/4"

    def step(self, mem):
        return tc.watch_step(mem, 0)[0]

    def merge_lines(self, prs, **fields):
        self.campaign(self.plan([test_campaign.node("A"), test_campaign.node("B")],
                                [test_campaign.edge("A", "B", "after-merge")]))
        self.tick()
        self.fleet_set("A", status="DONE", pr_status=prs, **fields)
        self.tick()
        return self.step({})

    def test_a_green_done_node_still_raises_the_merge_need(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green"}])
        self.assertIn(f"NEEDS YOU: camp-1 merge: A {self.U}", out)

    def test_a_standing_changes_request_raises_no_merge_need(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertIn(f"  PR: {self.U}  state OPEN  ci green · review changes-requested", out)
        self.assertFalse([x for x in out if "merge:" in x], out)

    def test_a_standing_changes_request_raises_a_need_that_names_it_once(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertIn(f"NEEDS YOU: camp-1 blocked-pr: A {self.U} review changes-requested", out)

    def test_a_conflict_raises_a_need_that_names_it(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "merge": "conflicts"}])
        self.assertIn(f"NEEDS YOU: camp-1 blocked-pr: A {self.U} conflicts", out)

    def test_the_blocked_pr_need_is_not_repeated(self):
        self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "merge": "behind"}])
        mem = {}
        first = self.step(mem)
        self.assertTrue([x for x in first if "blocked-pr:" in x], first)
        self.assertFalse([x for x in self.step(mem) if "blocked-pr:" in x])

    def test_a_conflict_raises_no_merge_need(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "merge": "conflicts"}])
        self.assertIn(f"  PR: {self.U}  state OPEN  ci green · conflicts", out)
        self.assertFalse([x for x in out if "merge:" in x], out)

    def test_a_behind_base_raises_no_merge_need(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "merge": "behind"}])
        self.assertIn(f"  PR: {self.U}  state OPEN  ci green · behind", out)
        self.assertFalse([x for x in out if "merge:" in x], out)

    def test_a_task_parked_at_ci_wait_on_a_changes_request_raises_no_merge_need(self):
        self.campaign(self.plan([test_campaign.node("A")]))
        self.tick()
        self.fleet_set("A", status="CI-WAIT", pr_status=[{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}],
                       task_state={"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md",
                                   "next": "CI-WAIT: changes requested by reviewer, waiting on their re-review"})
        self.tick()
        out = self.step({})
        self.assertFalse([x for x in out if "merge:" in x], out)

    def test_question_of_reads_a_changes_request_wait_as_review_not_merge(self):
        j = {"task_state": {"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md",
                            "next": "CI-WAIT: changes requested by reviewer, waiting on their re-review"}}
        self.assertEqual(tc.question_of(j, "CI-WAIT"), ("review", None))
        j["task_state"]["next"] = "CI-WAIT: green, waiting on merge"
        self.assertEqual(tc.question_of(j, "CI-WAIT"), ("merge", None))


REREVIEW = "CI-WAIT: changes requested by reviewer, waiting on their re-review"
PR12 = "https://github.com/o/r/pull/12"


class Notify(unittest.TestCase):
    """AC-8: the alert of a wait parked on a changes request names the re-review, never a merge."""

    def wait(self, nxt):
        d = Path(tempfile.mkdtemp(prefix="tempo-pr-blockers-"))
        self.addCleanup(__import__("shutil").rmtree, d, True)
        (d / "pr.md").write_text("# PR\n")
        st = {"task": "T-x", "stage": "CI-WAIT", "status": "WAITING-ON-JORGE", "waiting": "pr.md", "wait_kind": "external",
              "next": nxt, "prs": [{"url": PR12, "main": True}]}
        return d, st

    def test_a_re_review_wait_is_titled_and_worded_without_merge_on_every_channel(self):
        d, st = self.wait(REREVIEW)
        for channel in ("pushover", "slack", "desktop"):
            for age in (None, 240):
                title, text = tempo_notify.alert_text(d, st, "external", channel, age=age)
                self.assertTrue(title.startswith("TEMPO T-x: waits on a re-review"), title)
                self.assertEqual(title.endswith(")"), age is not None, title)
                self.assertIn(REREVIEW, text)
                self.assertIn(PR12, text)
                self.assertNotIn("merge", (title + text).lower(), (channel, age))

    def test_a_merge_wait_keeps_its_title_and_body(self):
        d, st = self.wait("CI-WAIT: green, waiting on merge")
        title, text = tempo_notify.alert_text(d, st, "external", "pushover")
        self.assertEqual(title, "TEMPO T-x: waits on a merge or someone else")
        self.assertIn(PR12, text)
        self.assertNotIn("changes requested", text)

    def test_review_wait_needs_the_pr_wait_at_ci_wait(self):
        d, st = self.wait(REREVIEW)
        self.assertTrue(tempo_notify.review_wait(st))
        self.assertFalse(tempo_notify.review_wait({**st, "stage": "SHIP"}))
        self.assertFalse(tempo_notify.review_wait({**st, "waiting": "esc-1.md"}))


class Look(unittest.TestCase):
    """AC-9 (a): the fleet's PR look falls back to the reviews when reviewDecision is empty."""
    U = "https://github.com/o/r/pull/4"

    def look(self, **view):
        calls = []
        full = {"state": "OPEN", "url": self.U, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "isDraft": False,
                "headRefOid": "a", "baseRefName": "main", **view}

        def gh_run(cwd, *args, timeout=120):
            calls.append(args)
            if args[:2] == ("pr", "view"):
                want = args[args.index("--json") + 1].split(",")
                return 0, json.dumps({k: v for k, v in full.items() if k in want}), ""
            return 0, json.dumps([{"name": "ci-gate", "bucket": "pass"}]), ""

        with mock.patch.object(tempo_ci, "gh_run", gh_run), mock.patch.object(tempo_fleet.tempo_os.shutil, "which", return_value="/bin/gh"):
            out = tempo_fleet.pr_look(self.U)
        self.assertEqual(len([c for c in calls if c[:2] == ("pr", "view")]), 1)
        return out

    @staticmethod
    def rev(state, at, who="reviewer"):
        return {"author": {"login": who}, "state": state, "submittedAt": at}

    def test_a_standing_request_sets_the_word_when_the_decision_is_empty(self):
        out = self.look(reviewDecision="", reviews=[self.rev("CHANGES_REQUESTED", "2026-12-15T10:00:00Z")])
        self.assertEqual(out.get("review"), "changes-requested")

    def test_a_later_approval_or_dismissal_leaves_no_word(self):
        for state in ("APPROVED", "DISMISSED"):
            with self.subTest(state):
                out = self.look(reviewDecision="", reviews=[self.rev("CHANGES_REQUESTED", "2026-12-15T10:00:00Z"),
                                                            self.rev(state, "2026-12-15T11:00:00Z")])
                self.assertNotIn("review", out)

    def test_another_authors_request_still_stands_after_one_approves(self):
        out = self.look(reviewDecision="", reviews=[self.rev("CHANGES_REQUESTED", "2026-12-15T10:00:00Z", "a"),
                                                    self.rev("APPROVED", "2026-12-15T11:00:00Z", "b")])
        self.assertEqual(out.get("review"), "changes-requested")

    def test_a_set_decision_wins(self):
        out = self.look(reviewDecision="APPROVED", reviews=[self.rev("CHANGES_REQUESTED", "2026-12-15T10:00:00Z")])
        self.assertEqual(out.get("review"), "approved")

    def test_comments_alone_set_no_word(self):
        self.assertNotIn("review", self.look(reviewDecision="", reviews=[self.rev("COMMENTED", "2026-12-15T10:00:00Z")]))

    def test_the_watch_does_not_ask_for_reviews(self):
        asked = []

        def gh_run(cwd, *args, timeout=120):
            asked.append(args)
            return 0, "{}", ""

        with mock.patch.object(tempo_ci, "gh_run", gh_run):
            tempo_ci.pr_view(None, 7)
            tempo_ci.pr_view(None, 7, reviews=True)
        self.assertNotIn("reviews", asked[0][asked[0].index("--json") + 1].split(","))
        self.assertIn("reviews", asked[1][asked[1].index("--json") + 1].split(","))


class ParkBanner(test_fleet.Base):
    """AC-8: the fleet banner and reason of a headless worker's CI-WAIT park."""

    def park(self, nxt):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", nxt)
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        rec = self.record(backend="headless", status="RUNNING", task="T-001", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        sent = []
        # the notifier's `event` is what builds the banner: record the title it is given (None: its own `TEMPO fleet <KEY>`)
        with mock.patch.object(tempo_notify, "event", lambda r, status, text, title=None: sent.append((title, text))):
            tempo_fleet.park_at_merge(rec, json.loads((d / "state.json").read_text()))
        return sent, tempo_fleet.load("K-1")["reason"]

    def test_a_re_review_park_is_titled_and_worded_without_merge_in_banner_and_reason(self):
        sent, reason = self.park(REREVIEW)
        self.assertEqual(len(sent), 1, sent)
        title, text = sent[0]
        self.assertEqual(title, "TEMPO T-001: waits on a re-review")
        for t in (title, text, reason):
            self.assertNotIn("merge", t.lower())
        for t in (text, reason):
            self.assertIn("re-review", t)

    def test_a_merge_park_keeps_its_banner_title_and_a_merge_or_an_approval(self):
        sent, reason = self.park("CI-WAIT: green, waiting on merge")
        self.assertIsNone(sent[0][0])  # no title: the notifier's own `TEMPO fleet <KEY>`
        self.assertIn("a merge or an approval", sent[0][1])
        self.assertIn("a merge or an approval", reason)

    def test_event_uses_a_given_title_and_otherwise_its_own(self):
        rec = {"key": "K-1", "cwd": str(self.repo), "fleet": {"notify": True}}
        titles = []
        with mock.patch.object(tempo_notify, "_off", lambda: False), \
                mock.patch.object(tempo_notify.channels, "active", lambda n: ["desktop"]), \
                mock.patch.object(tempo_notify, "base_msg", lambda n, ch, title, text, quiet: (title, text)), \
                mock.patch.object(tempo_notify.channels, "send", lambda ch, n, msg: titles.append(msg[0])):
            tempo_notify.event(rec, "CI-WAIT", "x")
            tempo_notify.event(rec, "CI-WAIT", "x", title="TEMPO T-1: waits on a re-review")
        self.assertEqual(titles, ["TEMPO fleet K-1", "TEMPO T-1: waits on a re-review"])


class CiStep(test_fleet.Base):
    """AC-9 (b): a headless worker parked on a re-review wakes when the request ended (TIMEOUT: green)."""

    def park(self, nxt):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next", nxt)
        (d / "pr.md").write_text("# PR\n")
        self.state("wait", d, "pr.md")
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d), runs=[{"start": 1, "end": 2}])
        return rec, json.loads((d / "state.json").read_text())

    def step(self, nxt, line):
        rec, st = self.park(nxt)
        fake = self.tmp / "fake_ci.py"
        fake.write_text(f"print({line!r})\n")
        woken = []
        with mock.patch.object(tempo_fleet, "CI_PY", fake), \
                mock.patch.object(tempo_fleet, "wake", lambda r, words=None, only_from=None: woken.append(words)):
            tempo_fleet.ci_step(rec, st)
        return woken

    def test_a_green_timeout_wakes_a_worker_parked_on_a_re_review(self):
        woken = self.step(REREVIEW, "TIMEOUT: green (every check passed; the PR is not merged yet)")
        self.assertEqual(len(woken), 1, woken)
        self.assertTrue(woken[0].startswith("ci-verdict:"), woken)

    def test_a_standing_request_wakes_nothing(self):
        self.assertEqual(self.step(REREVIEW, "TIMEOUT: changes-requested by reviewer (before 2026-12-15T10:08:00Z); green (every check passed)"), [])

    def test_a_pending_timeout_wakes_nothing(self):
        self.assertEqual(self.step(REREVIEW, "TIMEOUT: pending ci-gate"), [])

    def test_a_green_timeout_of_a_merge_wait_is_still_no_news(self):
        self.assertEqual(self.step("CI-WAIT: green, waiting on merge", "TIMEOUT: green (every check passed)"), [])


class NeedsOfAReview(test_campaign.Base):
    def campaign(self, plan, **settings):  # these are about merge needs, which per-node delivery raises
        return super().campaign(plan, delivery="per-node", **settings)

    """AC-9 (c): the campaign's needs of a node parked on a re-review."""
    U = "https://github.com/o/r/pull/4"

    def lines(self, prs, status="WAITING", edge=False):
        nodes, edges = [test_campaign.node("A")], []
        if edge:
            nodes.append(test_campaign.node("B")); edges.append(test_campaign.edge("A", "B", "after-merge"))
        self.campaign(self.plan(nodes, edges))
        self.tick()
        self.fleet_set("A", status=status, pr_status=prs,
                       task_state={"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md", "next": REREVIEW},
                       waiting_line=None)
        self.tick()
        return tc.watch_step({}, 0)[0]

    def test_a_standing_request_gives_a_blocked_pr_need_and_no_merge_need(self):
        out = self.lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertIn(f"NEEDS YOU: camp-1 blocked-pr: A {self.U} review changes-requested", out)
        self.assertFalse([x for x in out if " merge:" in x], out)

    def test_an_ended_request_gives_the_merge_need(self):
        out = self.lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "approved"}])
        self.assertTrue([x for x in out if x.startswith("NEEDS YOU: camp-1 merge:") and "A" in x], out)
        self.assertFalse([x for x in out if "blocked-pr" in x], out)

    def dependent(self, prs):
        """B (listed first) waits after-merge on A, a WAITING review node: the edge branch writes A's merge need first."""
        self.campaign(self.plan([test_campaign.node("B"), test_campaign.node("A")], [test_campaign.edge("A", "B", "after-merge")]))
        self.tick()
        self.fleet_set("A", status="WAITING", pr_status=prs, waiting_line=None,
                       task_state={"status": "WAITING-ON-JORGE", "stage": "CI-WAIT", "waiting": "pr.md", "next": REREVIEW})
        self.tick()
        # the watcher's digest names only the node and the PR, so read the need's own text
        return [(nd["kind"], nd["node"], nd["text"]) for nd in tc.campaign_body(tc.load("camp-1"), tc.now())["needs_you"]]

    def test_an_ended_request_gives_the_merge_need_of_the_dependent_too(self):
        needs = self.dependent([{"url": self.U, "state": "OPEN", "ci": "green"}])
        self.assertIn(("merge", "A", f"B waits for your merge of A's PR {self.U}"), needs)

    def test_a_standing_request_gives_the_dependent_no_waits_for_your_merge_need(self):
        needs = self.dependent([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertEqual([k for k, _, _ in needs], ["blocked-pr"], needs)
        self.assertFalse([t for _, _, t in needs if "waits for your merge" in t], needs)

    def assert_unread(self, prs):
        out = self.lines(prs)
        self.assertIn("NEEDS YOU: camp-1 blocked-pr: A waits on a re-review; its PR status could not be read", out)
        self.assertFalse([x for x in out if " merge:" in x], out)

    def test_no_pr_status_gives_a_could_not_be_read_need(self):
        self.assert_unread([])

    def test_an_unread_pr_state_gives_a_could_not_be_read_need(self):
        self.assert_unread([{"url": self.U, "state": "?", "ci": "?"}])


if __name__ == "__main__":
    unittest.main()
