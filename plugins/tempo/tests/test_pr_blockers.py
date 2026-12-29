"""#239, #221: a PR with a conflict, a BEHIND base or a standing changes request raises no merge need. The watch's
verdicts, the fleet's PR lines and the campaign's needs.

Run: python3 -m unittest discover -s <plugin>/tests -p test_pr_blockers.py -v
"""
import json
import sys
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
import test_campaign  # noqa: E402  (the module, not its classes: unittest would run them here too)
import test_ci  # noqa: E402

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

    def test_a_conflict_with_a_red_check_still_ends_conflict(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "CONFLICTING", "mergeStateStatus": "BLOCKED"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "fail"}]); self.put("checks.exit", "1")
        self.assertEqual(self.ci("watch", "--poll", "0.1", "--max", "0.3"), f"CONFLICT: {test_ci.PR['url']}\n")

    def test_snapshot_carries_mergeable(self):
        self.put("pr.json", {**test_ci.PR, "mergeable": "CONFLICTING", "mergeStateStatus": "UNKNOWN"})
        self.put("checks.json", [{"name": "ci-gate", "bucket": "pass"}])
        out = self.ci("snapshot")
        self.assertIn("merge UNKNOWN conflicting", out)


class Fleet(unittest.TestCase):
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
        self.assertIn(f"NEEDS JORGE: camp-1 merge: A {self.U}", out)

    def test_a_standing_changes_request_raises_no_merge_need(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertIn(f"  PR: {self.U}  state OPEN  ci green · review changes-requested", out)
        self.assertFalse([x for x in out if "merge:" in x], out)

    def test_a_standing_changes_request_raises_a_need_that_names_it_once(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "review": "changes-requested"}])
        self.assertIn(f"NEEDS JORGE: camp-1 blocked-pr: A {self.U} review changes-requested", out)

    def test_a_conflict_raises_a_need_that_names_it(self):
        out = self.merge_lines([{"url": self.U, "state": "OPEN", "ci": "green", "merge": "conflicts"}])
        self.assertIn(f"NEEDS SESSION: camp-1 blocked-pr: A {self.U} conflicts", out)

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


if __name__ == "__main__":
    unittest.main()
