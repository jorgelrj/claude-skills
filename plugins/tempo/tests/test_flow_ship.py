"""Tests for tempo_flow_ship.py, the stage rules of SHIP and CI-WAIT: made-up states and facts, no store.

Run: python3 plugins/tempo/tests/run_tests.py test_flow_ship
"""
import os
import re
import shlex
import subprocess
import sys
import tempfile
import json
import types
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_ci  # noqa: E402
import tempo_fleet  # noqa: E402
import tempo_flow_ship as fs  # noqa: E402
import tempo_say  # noqa: E402
import tempo_state  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
BASE, HEAD, OLD = "0" * 40, "f" * 40, "e" * 40
H7, O7 = HEAD[:7], OLD[:7]
URL, URL2 = "https://github.com/o/r/pull/7", "https://github.com/o/lib/pull/9"

# every answer that any test asks for, walked at the end of a test by Base.ask
PUSH = re.compile(r"git [^`]*\bpush\b[^`]*")


def state(stage="SHIP", judged=(), **more):
    """`judged`: (code, choice[, position]) of each judgement."""
    return {"task": "T-001", "flow": "FEATURE", "lane": "L", "mode": "FULL", "stage": stage, "status": "RUNNING",
            "base_commit": BASE, "base_branch": "develop", "task_branch": "feat/x", "next": None, "agents": {},
            "flow_rules": 3, "work_orders": {}, "pr": None, "followups": [], "title": "add x",
            "counters": {"review": 1, "review_limit": 3, "qa": 1, "ci": 0},
            "judgements": {x[0]: {"choice": x[1], "why": "w", "at": ""} for x in judged}, **more}


def ship(**more):
    return {"tool": "gh", "draft": False, "qa_comment": True, "fold_fixes": False, "docs_update": False,
            "docs_local": False, "docs_home": "", "delete_merged": True, "suggest_after": 5, "pr_base": "develop",
            "wo_pattern": "{branch}-wo-*", "repro_pattern": "tempo/{name}-repro", "ticket": "", **more}


def qa(**more):
    return {"file": "qa-r1.md", "at": 100.0, "round": 1, "head": HEAD, "result": "PASS", "failed": [], "blocked": [],
            "notes": [], "holds": True, "accepted": False, **more}


def facts(judged=(), **over):
    judged = judged or ()
    positions = {x[0]: (x[2] if len(x) > 2 else 10 + i) for i, x in enumerate(judged)}
    base = {"dir": DIR, "label": "T-001", "scripts": SCRIPTS, "skill": SKILL, "held": {}, "ready": [],
            "files": frozenset(("task.md", "spec.md")), "runs": [], "orders": {}, "log": [], "judged": positions,
            "decided": {}, "integration": {}, "repro": {},
            "git": {"task_head": HEAD, "orders": {}},
            "names": {"repo": "/repo", "base_branch": "develop", "task_branch": "feat/x", "worktree_root": "/wt",
                      "cfg": "python3 /plug/config.py"},
            "limits": {"order_check": False, "ci_rounds": 3},
            "ship": ship(), "findings": {}, "qa": qa(), "docs_checks": {}, "pr_md": {"at": 200.0, "high_open": 0},
            "prs": [], "subjects": False, "parent_watch": "", "bumps": {"review": {}, "ci": {}},
            "ci": {"open": {}, "files": []}, "extra": {"high_files": []}}
    base.update(over)
    opened = base["ci"] and base["ci"].get("open")
    if opened and "seen" not in opened:
        base["ci"] = {**base["ci"], "open": {**opened, "seen": seen(judged, opened["position"], base["decided"])}}
    return base


def seen(judged, position, decided=None):
    """What tempo_facts gives for a round whose `bump` is at `position`: the judgements and the CI-STUCK answer before
    it."""
    verdicts, pushed, since = {}, "", -1
    before = sorted((x[2] if len(x) > 2 else 10 + i, x[0], x[1]) for i, x in enumerate(judged))
    for at, code, choice in before:
        if at >= position:
            continue
        name, _, subject = code.partition(":")
        if name == "ci-verdict":
            number, _, head = subject.partition("@")
            verdicts[int(number)] = {"head": head, "verdict": choice, "position": at}
        elif name == "pushed":
            pushed = subject
        elif name == "ci-round":
            since = max(since, at)
    stuck = (decided or {}).get("CI-STUCK")
    if stuck and stuck["position"] < position:
        since = max(since, stuck["position"])
    return {"verdicts": verdicts, "pushed": pushed, "since": since}


def prs(*entries):
    return [{"number": n, "url": u, "state": s} for n, u, s in entries]


ONE = prs((7, URL, "OPEN"))


def log(stage, artifact, position, result="PASS", to=None):
    return {"stage": stage, "artifact": artifact, "result": result, "to": to, "position": position}


class Base(unittest.TestCase):
    def ask(self, judged=(), stage="SHIP", st=None, **over):
        st = {**state(stage, judged), **(st or {})}
        fx = facts(judged, **over)
        answer = fs.STAGES[stage](st, fx)
        for line in [*answer[1], answer[2], answer[3]]:
            self.assertEqual(line.count("`") % 2, 0, line)
            self.assertNotRegex(line, r"worktree remove|branch -[dD]\b|push [^`]*--delete|SKILL\.md[^,`]*§", line)
            for chunk in line.split("`")[1::2]:
                words = shlex.split(chunk)
                self.assertIn(words[0], ("python3", "git", "gh", "mkdir", "mv", "printenv"), line)
                if words[0] == "git" and "push" in words:
                    self.assertRegex(" ".join(words[words.index("push") + 1:]),
                                     r"^(-u|--force-with-lease=feat/x:([0-9a-f]{7}|<headRefOid>)) origin feat/x$", line)
        return answer

    def step(self, action, judged=(), **more):
        answer = self.ask(judged, **more)
        self.assertEqual(answer[0], action, answer)
        return " ".join([*answer[1], answer[2]])


PUSHED = ("pushed:" + H7, "yes", 20)
AUDITED = ("ship-audit:" + H7, "pass", 21)
COMMENTED = (f"qa-comment:r1@{H7}", "posted", 23)
AFTER = ("after-pr:" + H7, "done", 24)
OPENED = [log("SHIP", "pr.md", 22)]
STORED = {"pr": URL}
NONE = ship(tool="none")


class Ship(Base):
    def test_card_news(self):
        keyed = ship(ticket="ABC-1")
        text = self.step("RUN card-news", ship=keyed)
        self.assertIn("ticket-news ABC-1 --repo /repo --task " + DIR, text)
        self.assertIn("card-news:r1", text)
        self.step("RUN push", [("card-news:r1", "none")], ship=keyed)
        # no ticket, and a workspace child: the card is not read
        self.step("RUN push")
        self.step("RUN push", ship=keyed, st={"parent": "/repo/.tempo/T-000"})
        # once per QA round
        self.step("RUN card-news", [("card-news:r1", "none")], ship=keyed, qa=qa(round=2))

    def test_card_stop(self):
        keyed, stop = ship(ticket="ABC-1"), [("card-news:r1", "stop", 30)]
        text = self.step("ASK card-news", stop, ship=keyed)
        self.assertIn("Critical: SCOPE", text)
        self.assertIn("SHIP: card check answered ->", text)
        self.step("ASK card-news", stop, ship=keyed, decided={"ASK": {"position": 29, "by": "jorge"}})
        text = self.step("RUN card-answer", stop, ship=keyed, decided={"ASK": {"position": 31, "by": "jorge"}})
        self.assertIn("--ack", text)
        self.assertIn("card-news:r1 handled", text)
        self.assertIn("--stage TRIAGE", text)
        self.step("RUN push", [("card-news:r1", "handled")], ship=keyed)

    def test_docs_check(self):
        on = ship(docs_update=True)
        text = self.step("RUN docs-check", ship=on, docs_checks={"docs-delivery-1-1.md": False})
        self.assertIn("docs-status:ship@" + H7, text)
        self.step("RUN push", ship=on, docs_checks={"docs-delivery-1-1.md": True})
        self.step("RUN push", docs_checks={"docs-delivery-1-1.md": False})
        self.step("RUN push", ship=on, st={"fast": True}, docs_checks={"docs-delivery-1-1.md": False})

    def test_a_delivery_or_fold_commit_leads_to_one_docs_check(self):
        on, moved = ship(docs_update=True), [(f"docs-status:r1.1@{O7}", "owed", 5)]
        text = self.step("RUN docs-check", moved, ship=on)
        self.assertIn(f"git -C /repo log --format='%h %s' {O7}..{H7}", text)
        self.assertIn("record none", text)
        self.step("RUN push", [*moved, (f"docs-status:ship@{H7}", "none", 8)], ship=on)
        self.step("RUN docs-check", [*moved, (f"docs-status:ship@{H7}", "owed", 8)], ship=on)
        # the newest status is of this head: nothing moved
        self.step("RUN push", [(f"docs-status:r1.1@{H7}", "none", 5)], ship=on)

    def test_qa_again_when_code_moved_after_qa(self):
        text = self.step("RUN qa-again", qa=qa(holds=False))
        self.assertIn("--stage QA", text)
        self.other = self.step("RUN push", qa=qa(holds=False), decided={"AUDIT": {"position": 3, "by": "jorge"}})

    def test_repro_guard(self):
        bug = {"st": {"flow": "BUG"}, "repro": {"file": "t.py", "name": "n", "source": "a", "blob": "b"}}
        text = self.step("RUN repro-guard", **bug)
        self.assertIn("tempo_repro.py check", text)
        self.assertIn("repro-guard:" + H7, text)
        self.step("RUN repro-guard", [("repro-guard:" + H7, "fail")], **bug)
        self.step("RUN push", [("repro-guard:" + H7, "pass")], **bug)
        # before pr.md and before the push
        self.step("RUN repro-guard", pr_md={}, **bug)

    def test_pr_md(self):
        self.step("RUN pr-md", pr_md={})
        self.step("RUN push")
        # older than the QA report: written again, and only once
        self.step("RUN pr-md", pr_md={"at": 50.0, "high_open": 0})
        self.step("RUN push", pr_md={"at": 101.0, "high_open": 0})
        self.step("RUN pr-md", pr_md={}, subjects=True, ship=ship(fold_fixes=True))

    def test_gate_pr(self):
        high = {"pr_md": {"at": 200.0, "high_open": 1}}
        self.step("ASK gate-pr", **high)
        answered = {"decided": {"GATE-PR": {"position": 40, "by": "jorge"}}, **high}
        self.step("JUDGE gate-pr", **answered)
        self.step("RUN push", [("gate-pr:r1", "ship", 41)], **answered)
        text = self.step("RUN gate-round", [("gate-pr:r1", "round", 41)], findings={"file": "findings-r1.md"},
                         **answered)
        self.assertIn("--review-limit 3", text)  # a limit above the count is not lowered
        self.step("RUN gate-stop", [("gate-pr:r1", "stop", 41)], **answered)

    def test_fold(self):
        on = {"ship": ship(fold_fixes=True), "subjects": True}
        text = self.step("RUN fold", **on)
        self.assertIn("tempo_branches.py fold", text)
        self.assertIn(f"fold:{H7} done", text)
        self.assertIn(f"fold:{H7} skipped", text)
        self.step("RUN push", [("fold:" + H7, "skipped")], **on)
        self.step("RUN push", ship=ship(fold_fixes=True), subjects=False)
        self.step("RUN push", subjects=True)
        # nothing is folded once something was pushed
        self.step("RUN push", [("pushed:" + O7, "yes", 3)], **on)
        self.step("RUN audit", st=STORED, prs=ONE, **on)

    def test_first_push(self):
        text = self.step("RUN push")
        answer = self.ask()
        push = [i for i, x in enumerate(answer[1]) if "push -u origin feat/x" in x]
        self.assertEqual(push, [len(answer[1]) - 1], answer[1])
        self.assertLess(text.index("outward text"), text.index("gh pr list"))
        self.assertLess(text.index("gh pr list"), text.index("push -u"))
        self.assertIn(f"pushed:{H7} yes", answer[2])
        self.assertIn("record nothing", answer[2])
        self.assertNotIn("force", text)
        keyed = self.step("RUN push", [("card-news:r1", "none")], ship=ship(ticket="ABC-1"),
                          st={"below": [{"head": "a"}], "task_branch": "feat/x"})
        self.assertLess(keyed.index("tempo_base.py below"), keyed.index("dupes --ticket ABC-1"))
        self.assertLess(keyed.index("dupes --ticket ABC-1"), keyed.index("push -u"))

    def test_push_of_a_tempo_branch_renames_it_first(self):
        names = facts()["names"]
        answer = fs.STAGES["SHIP"](state(task_branch="tempo/x"), facts(names={**names, "task_branch": "tempo/x"}))
        self.assertIn("branch -m", " ".join(answer[1]))

    def test_re_ship_with_an_open_pr(self):
        # the audit of the head comes first, then the lease push
        self.step("RUN audit", st=STORED, prs=ONE)
        self.step("ASK audit", [("ship-audit:" + H7, "stop")], st=STORED, prs=ONE)
        text = self.step("RUN push", [("ship-audit:" + H7, "pass")], st=STORED, prs=ONE)
        self.assertIn("--force-with-lease=feat/x:", text)
        self.assertNotIn("push -u", text)
        self.assertNotIn("gh pr create", text)
        text = self.step("RUN open-pr", [("ship-audit:" + H7, "pass", 5), PUSHED], st=STORED, prs=ONE)
        self.assertIn("gh pr edit 7", text)
        self.assertIn(f"--pr {URL}", text)
        self.assertNotIn("gh pr create", text)

    def test_audit(self):
        text = self.step("RUN audit", [PUSHED])
        self.assertIn("ship-audit:" + H7, text)
        self.assertIn("tempo_audit.py", text)
        # the audit of QA never counts: pr.md did not exist then
        self.step("RUN audit", [("audit:" + H7, "pass", 4), PUSHED])
        self.step("RUN audit", [("audit:" + H7, "pass", 4), ("ship-audit:" + O7, "pass", 5), PUSHED])
        self.step("ASK audit", [PUSHED, ("ship-audit:" + H7, "stop", 21)])
        self.step("ASK gate-pr", [PUSHED, ("ship-audit:" + H7, "high", 21)])
        self.step("RUN audit", [PUSHED, ("ship-audit:" + H7, "fix", 21)])

    def test_open_pr(self):
        text = self.step("RUN open-pr", [PUSHED, AUDITED])
        self.assertIn(f"gh pr create --base develop --head feat/x", text)
        self.assertIn("--body-file", text)
        self.assertIn("set " + DIR + " --pr <url>", text)
        self.assertNotIn("--draft", text)
        self.assertIn("--draft", self.step("RUN open-pr", [PUSHED, AUDITED], st={"draft": True}))
        self.assertIn("--base main", self.step("RUN open-pr", [PUSHED, AUDITED], st={"pr_base": "main"}))
        # no PR before an audit of the pushed head that passed or was accepted
        for choice in ("fix", "high", "stop"):
            self.assertNotIn("gh pr create", self.ask([PUSHED, ("ship-audit:" + H7, choice, 21)])[1])
            self.assertNotEqual(self.ask([PUSHED, ("ship-audit:" + H7, choice, 21)])[0], "RUN open-pr")
        self.step("RUN open-pr", [PUSHED, ("ship-audit:" + H7, "accepted", 21)])

    def test_qa_comment(self):
        done = {"st": STORED, "prs": ONE, "log": OPENED}
        text = self.step("RUN qa-comment", [PUSHED, AUDITED], **done)
        self.assertLess(text.index("tempo_evidence.py render"), text.index("tempo_evidence.py post"))
        self.assertIn(f"qa-comment:r1@{H7}", text)
        off = self.step("RUN qa-comment", [PUSHED, AUDITED], ship=ship(qa_comment=False), **done)
        self.assertNotIn("tempo_evidence.py post", off)
        self.assertIn(f"qa-comment:r1@{H7} off", off)
        card = self.step("RUN qa-comment", [PUSHED, AUDITED, ("card-news:r1", "none")], ship=ship(ticket="ABC-1"),
                         **done)
        self.assertIn("ticket-comment ABC-1", card)
        self.step("RUN after-pr", [PUSHED, AUDITED, COMMENTED], **done)

    def test_after_pr(self):
        done = {"st": {"pr": URL, "below": [{"head": "a"}]}, "prs": ONE, "log": OPENED,
                "ship": ship(ticket="ABC-1")}
        judged = [PUSHED, AUDITED, COMMENTED, ("card-news:r1", "none", 2)]
        text = self.step("RUN after-pr", judged, **done)
        for part in ("tempo_base.py link", "ledger", "sync pr", "tempo_ci.py approvals --base develop",
                     f"after-pr:{H7} done"):
            self.assertIn(part, text)
        self.step("RUN ci-wait", [*judged, AFTER], **done)

    def test_ci_wait(self):
        done = {"st": STORED, "prs": ONE, "log": OPENED}
        judged = [PUSHED, AUDITED, COMMENTED, AFTER]
        text = self.step("RUN ci-wait", judged, **done)
        self.assertIn("--stage CI-WAIT --ci-limit 3 --next 'CI-WAIT: watch PR 7'", text)
        self.assertIn("teardown --task " + DIR + " --services-only", text)
        child = self.step("RUN ci-wait", judged, st={"pr": URL, "parent": "/repo/.tempo/T-000"}, prs=ONE, log=OPENED)
        self.assertIn("--next 'Workspace 6.8 starts the watch'", child)
        # nothing to watch
        self.step("RUN finish", judged, limits={"order_check": False, "ci_rounds": 0}, **done)

    def test_slice_parent_ships_like_any_task(self):
        self.step("RUN push", split=["/repo/.tempo/T-001-s1"])

    def test_pr_tool_none(self):
        seen = [self.ask(ship=NONE, pr_md={})]
        judged = []
        for _ in range(6):
            answer = self.ask(judged, ship=NONE)
            seen.append(answer)
            if answer[0] == "RUN push":
                self.assertIn(f"pushed:{H7} local", answer[2])
                judged.append(("pushed:" + H7, "local", 20))
            elif answer[0] == "RUN audit":
                judged.append(AUDITED)
            else:
                break
        self.assertEqual([x[0] for x in seen], ["RUN pr-md", "RUN push", "RUN audit", "RUN finish"])
        for answer in seen:
            text = " ".join([*answer[1], answer[2]])
            self.assertNotRegex(text, r"git push|git -C \S+ push|gh pr (create|edit|comment)|sync pr|evidence\.py post")
        self.assertIn("exact commands", " ".join(seen[1][1]))
        self.assertIn("tempo_evidence.py render", " ".join(seen[-1][1]))

    def test_never_finish_before_the_pr_is_watched(self):
        judged = []
        for more in ({}, {"subjects": True}):
            self.assertNotEqual(self.ask(judged, **more)[0], "RUN finish")
        for judged in ([PUSHED], [PUSHED, AUDITED], [PUSHED, AUDITED, COMMENTED]):
            answer = self.ask(judged, st=STORED, prs=ONE)
            self.assertNotRegex(" ".join(answer[1]), r"teardown --task \S+`|tempo_branches\.py finish")

    def test_killed_after_the_push_the_pr_and_the_comment(self):
        # after the push, before THEN: the push step again, and gh pr list decides
        first = self.ask()
        self.assertEqual(self.ask(), first)
        self.assertIn("gh pr list", " ".join(first[1]))
        # after gh pr create, before set --pr: the step looks before it creates
        text = self.step("RUN open-pr", [PUSHED, AUDITED])
        self.assertLess(text.index("gh pr list"), text.index("gh pr create"))
        # after the comment, before its judgement: posted once per round and head
        self.assertIn("posts once", self.step("RUN qa-comment", [PUSHED, AUDITED], st=STORED, prs=ONE, log=OPENED))

    def test_unknown_facts(self):
        for name in fs.NEEDS["SHIP"]:
            answer = fs.STAGES["SHIP"](state(), {**facts(), name: None})
            self.assertEqual(answer[0], "READ unplaced", name)
        for key in ("tool", "docs_update", "fold_fixes"):
            self.assertEqual(self.ask(ship=ship(**{key: None}))[0], "READ unplaced", key)

    # ---- review round 1 ----

    def test_a_check_file_that_fell_back_does_not_hold_ship(self):
        on = {"ship": ship(docs_update=True), "docs_checks": {"docs-delivery-1-1.md": False}}
        wrote = {"runs": [{"label": "reviewer-docs-1-1", "output": f"{DIR}/review/docs-delivery-1-1.md",
                           "position": 3, "end": 4}]}
        fell = [("docs-deliver:r1.1", "fallback", 5), ("docs-deliver:r1.2", "fallback", 6)]
        # the fix of the doc settles the file
        self.step("RUN push", [*fell, ("docs-fix:r1", "done", 7)], **on, **wrote)
        self.assertIn("docs-delivery-1-1.md", self.step("RUN docs-check", fell, **on, **wrote))
        # once: after `none` the next step comes
        self.step("RUN push", [*fell, (f"docs-status:ship@{H7}", "none", 8)], **on, **wrote)
        # on a later head the file stays settled: only the moved head asks, and `none` ends it
        later = [*fell, (f"docs-status:ship@{O7}", "none", 8)]
        self.assertNotIn("docs-delivery-1-1.md", self.step("RUN docs-check", later, **on, **wrote))
        self.step("RUN push", [*later, (f"docs-status:ship@{H7}", "none", 9)], **on, **wrote)
        self.step("RUN docs-check", [*fell, (f"docs-status:ship@{H7}", "owed", 8)], **on, **wrote)
        left = [*fell, ("docs-fix:r1", "left", 7)]
        self.step("RUN docs-check", left, **on, **wrote)
        self.step("RUN push", [*left, (f"docs-status:ship@{H7}", "none", 8)], **on, **wrote)
        # a file that a later run wrote again is open
        again = {"runs": [*wrote["runs"], {**wrote["runs"][0], "position": 30, "end": 31}]}
        text = self.step("RUN docs-check", [*fell, ("docs-fix:r1", "done", 7)], **on, **again)
        self.assertIn("docs-delivery-1-1.md", text)
        # a file with no run is settled by any `none`
        self.step("RUN push", [(f"docs-status:ship@{H7}", "none", 1)], **on)

    def test_the_lease_holds_the_head_tempo_pushed(self):
        done = {"st": STORED, "prs": ONE}
        judged = [("pushed:" + O7, "yes", 3), ("ship-audit:" + H7, "pass", 5)]
        text = self.step("RUN push", judged, **done)
        self.assertIn(f"--force-with-lease=feat/x:{O7}", text)
        self.assertNotIn("<pushed head>", text)
        self.assertIn("gh pr view 7 --json headRefOid", text)
        self.assertIn("merge-base --is-ancestor '<headRefOid>' feat/x", text)
        self.assertIn("CI-STUCK", text)
        older = self.step("RUN push", [("ship-audit:" + H7, "pass", 5)], **done)
        self.assertIn("--force-with-lease=feat/x:<headRefOid>", older)
        self.assertIn("before a rebase", older)
        self.assertIn("CI-STUCK", older)

    def test_a_workspace_child_opens_a_draft(self):
        child = {"parent": "/repo/.tempo/T-000"}
        text = self.step("RUN open-pr", [PUSHED, AUDITED], st=child)
        self.assertIn("--draft", text)
        self.assertIn("workspaces.md, 6.6.7", text)
        edit = self.step("RUN open-pr", [PUSHED, AUDITED], st={**child, "pr": URL}, prs=ONE)
        self.assertIn("workspaces.md, 6.6.7", edit)
        self.assertNotIn("6.6.7", self.step("RUN open-pr", [PUSHED, AUDITED]))

    def test_the_approvals_of_a_stacked_pr(self):
        judged = [PUSHED, AUDITED, COMMENTED]
        done = {"prs": ONE, "log": OPENED}
        stacked = {"pr": URL, "pr_base": "feat/below", "below": [{"head": "a"}]}
        self.assertIn("approvals --base develop", self.step("RUN after-pr", judged, st=stacked, **done))
        own = {"pr": URL, "pr_base": "release"}
        self.assertIn("approvals --base release", self.step("RUN after-pr", judged, st=own, **done))

    def test_the_gate_round_logs_the_file_that_holds_the_high(self):
        answered = {"decided": {"GATE-PR": {"position": 40, "by": "jorge"}},
                    "pr_md": {"at": 200.0, "high_open": 1}, "findings": {"file": "findings-r1.md"}}
        text = self.step("RUN gate-round", [("gate-pr:r1", "round", 41)],
                         extra={"high_files": ["findings-qa-0.md"]}, **answered)
        self.assertIn("log " + DIR + " REVIEW findings-qa-0.md FAIL --to BUILD", text)

    def test_the_order_of_the_steps_with_every_check(self):
        on = {"ship": ship(ticket="ABC-1", fold_fixes=True, docs_update=True), "subjects": True}
        bug = {"flow": "BUG"}
        repro = {"file": "t.py", "name": "n", "source": "a", "blob": "b"}
        judged, seen, stored = [], [], {}
        written, applied, logged = {}, False, []
        for i in range(20):
            answer = self.ask(judged, st={**bug, **stored}, repro=repro, pr_md=written,
                              docs_checks={"docs-delivery-1-1.md": applied}, log=logged,
                              prs=ONE if stored else [], **on)
            step = answer[0].split()[1]
            seen.append(step)
            at = 20 + i
            if step == "card-news":
                judged.append(("card-news:r1", "none", at))
            elif step == "docs-check":
                applied = True
            elif step == "repro-guard":
                judged.append(("repro-guard:" + H7, "pass", at))
            elif step == "pr-md":
                written = {"at": 200.0, "high_open": 0}
            elif step == "fold":
                judged.append(("fold:" + H7, "skipped", at))
            elif step == "push":
                judged.append(("pushed:" + H7, "yes", at))
            elif step == "audit":
                judged.append(("ship-audit:" + H7, "pass", at))
            elif step == "open-pr":
                stored, logged = {"pr": URL}, [log("SHIP", "pr.md", at)]
            elif step == "qa-comment":
                judged.append((f"qa-comment:r1@{H7}", "posted", at))
            elif step == "after-pr":
                judged.append(("after-pr:" + H7, "done", at))
            else:
                break
        self.assertEqual(seen, ["card-news", "docs-check", "repro-guard", "pr-md", "fold", "push", "audit", "open-pr",
                                "qa-comment", "after-pr", "ci-wait"])

    def test_the_first_push_has_no_lease(self):
        text = self.step("RUN push")
        for part in ("force", "merge-base", "headRefOid}"):
            self.assertNotIn(part, text)
        self.assertIn("push -u origin feat/x", text)


R = ("ci-round:1", "done", 60)


def verdict(choice, at=50, number=7, head=H7):
    return (f"ci-verdict:{number}@{head}", choice, at)


class Lease(Base):
    """The printed lines of the lease push against a real remote."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b.c", "GIT_COMMITTER_NAME": "a",
                    "GIT_COMMITTER_EMAIL": "a@b.c"}
        self.git(self.tmp, "init", "-q", "--bare", "origin.git")
        self.mine, self.mate = self.tmp / "mine", self.tmp / "mate"
        self.git(self.tmp, "clone", "-q", "origin.git", "mine")
        self.git(self.mine, "checkout", "-q", "-b", "feat/x")
        self.first = self.commit(self.mine, "one")
        self.git(self.mine, "push", "-q", "-u", "origin", "feat/x")
        self.git(self.tmp, "clone", "-q", "-b", "feat/x", "origin.git", "mate")

    def git(self, cwd, *words, check=True):
        r = subprocess.run(["git", *words], cwd=cwd, env=self.env, capture_output=True, text=True)
        if check:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def commit(self, repo, name):
        (repo / name).write_text(name)
        self.git(repo, "add", name)
        self.git(repo, "commit", "-q", "-m", name)
        return self.git(repo, "rev-parse", "HEAD").stdout.strip()

    def remote(self):
        return self.git(self.tmp / "origin.git", "rev-parse", "feat/x").stdout.strip()

    def printed(self, pushed, head_ref, word):
        """The command holding `word` that the step prints for the clone, `head_ref` for <headRefOid>."""
        names = {**facts()["names"], "repo": str(self.mine)}
        judged = [("ship-audit:" + self.head[:7], "pass", 5)]
        if pushed:
            judged.append(("pushed:" + pushed[:7], "yes", 3))
        fx = facts(judged, names=names, git={"task_head": self.head, "orders": {}}, prs=ONE, qa=qa(head=self.head))
        answer = fs.STAGES["SHIP"](state(judged=judged, **STORED), fx)
        self.assertEqual(answer[0], "RUN push", answer)
        chunk = next(c for line in answer[1] for c in line.split("`")[1::2] if word in shlex.split(c))
        return [head_ref if x == "<headRefOid>" else x.replace("<headRefOid>", head_ref) for x in shlex.split(chunk)]

    def run_printed(self, words):
        return subprocess.run(words, env=self.env, capture_output=True, text=True)

    def test_somebody_elses_commit_stays(self):
        theirs = self.commit(self.mate, "theirs")
        self.git(self.mate, "push", "-q")
        self.head = self.commit(self.mine, "fix")
        self.assertNotEqual(self.run_printed(self.printed(self.first, theirs, "push")).returncode, 0)
        self.assertEqual(self.remote(), theirs)
        self.git(self.mine, "fetch", "-q")
        ancestor = self.printed(self.first, theirs, "--is-ancestor")
        self.assertNotEqual(self.run_printed(ancestor).returncode, 0)

    def test_the_short_head_goes_through(self):
        self.head = self.commit(self.mine, "fix")
        push = self.printed(self.first, self.first, "push")
        self.assertIn(f"--force-with-lease=feat/x:{self.first[:7]}", push)
        self.assertEqual(self.run_printed(push).returncode, 0)
        self.assertEqual(self.remote(), self.head)

    def test_a_push_that_was_never_recorded(self):
        self.head = self.commit(self.mine, "fix")
        self.git(self.mine, "push", "-q")
        self.assertEqual(self.run_printed(self.printed(self.first, self.head, "--is-ancestor")).returncode, 0)
        words = self.printed(None, self.head, "push")
        self.assertEqual(self.run_printed(words).returncode, 0)
        self.assertEqual(self.remote(), self.head)


class CiWait(Base):
    def wait(self, action, judged=(), **more):
        more.setdefault("prs", ONE)
        more["st"] = {**STORED, **more.get("st", {})}
        more.setdefault("qa", {})
        return self.step(action, judged, stage="CI-WAIT", **more)

    def round(self, action, judged=(), files=(), n=1, **more):
        return self.wait(action, judged, ci={"open": {"number": n, "position": 55}, "files": list(files)}, **more)

    def test_watch(self):
        text = self.wait("RUN watch")
        self.assertIn("--next 'CI-WAIT: watch PR 7'", text)
        self.assertIn(f"tempo_ci.py watch --task {DIR}", text)
        self.assertIn("detach", text)
        self.assertIn(f"ci-verdict:7@{H7}", text)

    def test_parent(self):
        child = {"st": {"parent": "/repo/.tempo/T-000"}}
        self.assertNotIn("tempo_ci.py", self.wait("WAIT parent", **child))
        self.wait("RUN watch", parent_watch="started", **child)

    def test_green_finishes(self):
        text = self.wait("RUN finish", [verdict("green")])
        self.assertIn("--stage DONE", text)
        text = self.wait("RUN finish", [verdict("green")], st={"below": [{"head": "a"}]})
        self.assertIn("tempo_base.py below", text)

    def test_merged_closed_stuck_error(self):
        text = self.wait("RUN land", [verdict("merged")])
        self.assertLess(text.index("teardown"), text.index("tempo_land.py run"))
        for choice in ("closed", "stuck", "error"):
            text = self.wait("ASK ci-stuck", [verdict(choice)])
            self.assertIn("--next 'CI-WAIT: watch PR 7'", text)
            self.wait("RUN watch", [verdict(choice)], decided={"CI-STUCK": {"position": 51, "by": "jorge"}})

    def test_red_review_conflict_open_a_round(self):
        for choice in ("red", "review"):
            text = self.wait("RUN ci-round", [verdict(choice)])
            self.assertIn("bump " + DIR + " ci --next 'CI round {n}: collect the evidence'", text)
            self.assertIn(f"pushed:{H7} yes", text)
        text = self.wait("RUN ci-round", [verdict("conflict")])
        self.assertLess(text.index("'CI-WAIT: updating PR 7'"), text.index(" ci`"))
        self.assertNotIn("pushed:", self.wait("RUN ci-round", [PUSHED, verdict("red")]))

    def test_a_closed_round_takes_the_verdict(self):
        self.wait("RUN watch", [verdict("red", 50), R])
        self.wait("RUN watch", [verdict("red", 50), ("ci-round:1", "rerun", 60)])

    def test_a_verdict_of_an_older_pushed_head(self):
        self.wait("RUN watch", [("pushed:" + O7, "yes", 3), PUSHED, verdict("green", head=O7)])
        self.wait("RUN finish", [("pushed:" + O7, "yes", 3), verdict("green", head=O7)])

    def test_two_prs(self):
        two = prs((7, URL, "OPEN"), (9, URL2, "OPEN"))
        text = self.wait("RUN watch", [verdict("green")], prs=two)
        self.assertIn(f"--pr {URL2}", text)
        self.assertNotIn(f"--pr {URL}", text)
        self.assertIn(f"ci-verdict:9@{H7}", text)
        # the second PR uses its own newest verdict, whatever its head
        self.wait("RUN finish", [verdict("green"), verdict("red", 30, 9, "aaaaaaa"),
                                 verdict("green", 52, 9, "bbbbbbb")], prs=two)
        self.wait("RUN ci-round", [verdict("green"), verdict("green", 30, 9, "aaaaaaa"),
                                   verdict("red", 52, 9, "bbbbbbb")], prs=two)
        self.wait("RUN finish", [verdict("green")], prs=prs((7, URL, "OPEN"), (9, URL2, "MERGED")))

    def test_refused_bump(self):
        refused = {"bumps": {"review": {}, "ci": {"count": 4, "refused": 1, "position": 55}}}
        self.wait("ASK ci-stuck", [verdict("red")], **refused)
        self.round("ASK ci-stuck", [verdict("red")], **refused)
        answered = {"decided": {"CI-STUCK": {"position": 56, "by": "jorge"}}, **refused}
        self.wait("RUN watch", [verdict("red")], **answered)
        self.round("RUN ci-round", [verdict("red")], **answered)

    def test_round_steps_by_its_files(self):
        judged = [PUSHED, verdict("red")]
        text = self.round("RUN ci-round", judged)
        self.assertIn(f"tempo_ci.py collect --task {DIR} --out {DIR}/ci/round-1.md", text)
        self.assertIn("CI round 1: ", text)
        self.assertIn("ci-round:1", text)
        text = self.round("RUN ci-round", judged, ["ci/round-1.md"])
        self.assertIn("findings-ci-1.md", text)
        self.assertIn("2.7.4", text)
        text = self.round("RUN ci-round", judged, ["ci/round-1.md", "findings-ci-1.md"])
        self.assertIn("2.7.5", text)
        self.assertNotIn("--force-with-lease", text)

    def test_round_of_a_conflict(self):
        judged = [PUSHED, verdict("conflict")]
        text = self.round("RUN ci-round", judged)
        self.assertIn("2.5", text)
        self.assertIn(f"tempo_integrate.py {DIR} --kind REBASE --onto origin/develop --cfg", text)
        self.assertIn("--worktree /wt/T-001-int --task-branch feat/x --base " + BASE, text)
        self.assertNotIn("collect", text)
        # rebased, and QA does not hold for the new head yet: no second rebase, no push
        text = self.round("RUN ci-round", [("pushed:" + O7, "yes", 20), verdict("conflict", head=O7)],
                          qa=qa(holds=False))
        self.assertIn("2.5.4", text)
        self.assertNotIn("REBASE", text)
        self.assertNotIn("--force-with-lease", text)

    def test_round_push_goes_through_the_audit(self):
        judged = [("pushed:" + O7, "yes", 20), verdict("red", head=O7)]
        files = ["ci/round-1.md", "findings-ci-1.md"]
        # code QA never saw: no push yet
        self.round("RUN ci-round", judged, files, qa=qa(holds=False))
        text = self.round("RUN audit", judged, files, qa=qa())
        self.assertIn("ship-audit:" + H7, text)
        text = self.round("ASK audit", [*judged, ("ship-audit:" + H7, "stop", 58)], files, qa=qa())
        self.assertIn("CI round 1: AUDIT answered ->", text)
        text = self.round("RUN stop-file", [*judged, ("ship-audit:" + H7, "stop", 58)], files, qa=qa(),
                          st={"autopilot": True})
        self.assertIn("CI round 1: AUDIT answered ->", text)
        text = self.round("RUN ci-round", [*judged, ("ship-audit:" + H7, "pass", 58)], files, qa=qa())
        self.assertIn("--force-with-lease=feat/x:", text)
        self.assertIn(f"pushed:{H7} yes", text)
        bug = self.round("RUN repro-guard", judged, files, qa=qa(), st={"flow": "BUG"},
                         repro={"file": "t.py", "name": "n", "source": "a", "blob": "b"})
        self.assertNotIn("--force-with-lease", bug)

    def test_round_closes_after_its_push(self):
        judged = [verdict("red", head=O7), ("pushed:" + H7, "yes", 59)]
        text = self.round("RUN ci-round", judged, ["findings-ci-1.md"])
        self.assertIn("log " + DIR + " CI-WAIT findings-ci-1.md PASS", text)
        self.assertIn("ci-round:1", text)
        self.assertNotIn("--force-with-lease", text)

    def test_the_round_is_that_of_the_pr_it_opened_for(self):
        two = prs((7, URL, "OPEN"), (9, URL2, "OPEN"))
        files, judged = ["ci/round-1.md", "findings-ci-1.md"], [("pushed:" + O7, "yes", 20)]
        later = verdict("green", 51, 9, "bbbbbbb")
        seven = [*judged, verdict("red", head=O7), later]
        self.round("RUN audit", seven, files, qa=qa(), prs=two)
        text = self.round("RUN ci-round", [*seven, ("ship-audit:" + H7, "pass", 58)], files, qa=qa(), prs=two)
        self.assertIn("--force-with-lease=feat/x:", text)
        self.assertNotIn("another repo", text)
        text = self.round("RUN ci-round", [*judged, verdict("conflict", head=O7), later], prs=two)
        self.assertIn("2.5", text)
        self.assertNotIn("another repo", text)
        other = [*judged, verdict("green", head=O7), verdict("red", 51, 9, "bbbbbbb")]
        self.assertIn("PR 9 is in another repo", self.round("RUN ci-round", other, prs=two))
        # a `red` from before the last closed round does not count
        old = [*judged, verdict("red", 30, 7, O7), ("ci-round:1", "done", 40), verdict("red", 51, 9, "bbbbbbb")]
        self.assertIn("PR 9 is in another repo", self.round("RUN ci-round", old, n=2, prs=two))

    def test_a_failed_qa_in_a_round_is_fixed_not_pushed(self):
        files = ["ci/round-1.md", "findings-ci-1.md"]
        failed = qa(file="qa-r2.md", round=2, result="FAIL", failed=["AC-1"])
        for choice in ("red", "review", "conflict"):
            judged = [("pushed:" + O7, "yes", 20), verdict(choice, head=O7)]
            answer = self.ask(judged, stage="CI-WAIT", st=STORED, prs=ONE, qa=failed,
                              ci={"open": {"number": 1, "position": 55}, "files": files})
            text = " ".join([*answer[1], answer[2]])
            self.assertEqual(answer[0], "RUN ci-round", text)
            for part in ("AC-1", "findings-ci-1.md", "2.7.5", f"log {DIR} CI-WAIT qa-r2.md FAIL"):
                self.assertIn(part, text)
            self.assertNotRegex(text, r"force-with-lease|tempo_audit\.py|ship-audit|REBASE")
        judged = [("pushed:" + O7, "yes", 20), verdict("red", head=O7)]
        written = self.round("RUN ci-round", judged, ["ci/round-1.md"], qa=failed)
        self.assertIn("findings template", written)
        logged = self.round("RUN ci-round", judged, files, qa=failed, log=[log("CI-WAIT", "qa-r2.md", 57, "FAIL")])
        self.assertNotIn("tempo_state.py log", logged)
        blocked = qa(result="FAIL", blocked=[{"tag": "AC-2", "kind": "ENVIRONMENT"}])
        text = self.round("RUN ci-round", judged, files, qa=blocked)
        self.assertIn("qa.md, 3.11 Kinds of not-PASS", text)
        self.assertIn("AC-2", text)
        self.assertNotRegex(text, r"force-with-lease|tempo_audit\.py")
        # the fix's new commit: the report no longer holds, and nothing is pushed or audited
        for report in (failed, blocked):
            text = self.round("RUN ci-round", judged, files, qa={**report, "holds": False})
            self.assertNotRegex(text, r"force-with-lease|tempo_audit\.py")
        self.round("RUN audit", judged, files, qa=qa(file="qa-r3.md", round=3))

    def test_a_round_closes_after_its_push(self):
        judged = [verdict("red", head=O7), ("pushed:" + H7, "yes", 59)]
        text = self.round("RUN ci-round", judged, ["findings-ci-1.md"], qa=qa())
        self.assertNotIn("force-with-lease", text)
        self.assertIn("ci-round:1", text)

    def test_qa_comment_after_a_push(self):
        text = self.wait("RUN qa-comment", [PUSHED], qa=qa())
        self.assertIn("tempo_evidence.py post", text)
        self.wait("RUN watch", [PUSHED, COMMENTED], qa=qa())
        # after the comment was recorded for an older head, the new one is owed
        self.wait("RUN qa-comment", [PUSHED, (f"qa-comment:r1@{O7}", "posted", 3)], qa=qa())

    def test_an_older_task_with_no_judgement(self):
        self.wait("RUN qa-comment", qa=qa())
        self.wait("RUN watch")

    def test_no_pr_is_unplaced(self):
        self.wait("READ unplaced", prs=[])

    def test_unknown_facts(self):
        for name in fs.NEEDS["CI-WAIT"]:
            answer = fs.STAGES["CI-WAIT"](state("CI-WAIT"), {**facts(), name: None})
            self.assertEqual(answer[0], "READ unplaced", name)


TWO = prs((7, URL, "OPEN"), (9, URL2, "OPEN"))
SAME = [("pushed:" + H7, "yes", 20)]       # the head is the pushed one: the round changed nothing
CHANGED = [("pushed:" + O7, "yes", 20)]    # a fix or a rebase is on the branch
FILES = ["ci/round-1.md", "findings-ci-1.md"]
CHOICES = ("red", "review", "conflict")
FAILED = {"result": "FAIL", "failed": ["AC-1"]}
BLOCKED = {"result": "FAIL", "blocked": [{"tag": "AC-2", "kind": "ENVIRONMENT"}]}
UNPROVEN = r"force-with-lease|tempo_audit\.py|ship-audit"


class Round(Base):
    """The entity CI round N (spec §8): each of its lines has a test here or in the class named beside it."""

    wait = CiWait.wait
    round = CiWait.round

    def heads(self, choice, head=SAME):
        return [*head, verdict(choice, head=head[0][0].partition(":")[2])]

    def say(self, judged, files=(), **more):
        more.setdefault("prs", ONE)
        more["st"] = {**STORED, **more.get("st", {})}
        more.setdefault("qa", {})
        answer = self.ask(judged, stage="CI-WAIT", ci={"open": {"number": 1, "position": 55}, "files": list(files)},
                          **more)
        return answer[0], " ".join([*answer[1], answer[2]])

    def test_nothing_changed_never_reads_the_report(self):
        for choice in CHOICES:
            for report in (FAILED, BLOCKED, {}):
                for accepted in (False, True):
                    code, text = self.say(self.heads(choice), qa=qa(accepted=accepted, **report))
                    self.assertEqual(code, "RUN ci-round", text)
                    self.assertNotRegex(text, UNPROVEN)
                    self.assertIn("REBASE" if choice == "conflict" else "tempo_ci.py collect", text)
                    self.assertNotIn("AC-", text)

    def test_nothing_changed_goes_by_the_files(self):
        for files, part in ((["ci/round-1.md"], "2.7.4"), (FILES, "2.7.5")):
            code, text = self.say(self.heads("red"), files, qa=qa(**FAILED))
            self.assertIn(part, text)

    def test_a_changed_head_with_an_accepted_report_is_proven(self):
        for choice in CHOICES:
            for report in (FAILED, BLOCKED, {}):
                accepted = qa(accepted=True, **report)
                judged = self.heads(choice, CHANGED)
                code, text = self.say(judged, FILES, qa=accepted)
                self.assertEqual(code, "RUN audit", text)
                code, text = self.say([*judged, ("ship-audit:" + H7, "pass", 58)], FILES, qa=accepted)
                self.assertIn(f"--force-with-lease=feat/x:{O7}", text)
        # whatever the report says, its head included
        code, _ = self.say(self.heads("red", CHANGED), FILES, qa=qa(accepted=True, holds=False))
        self.assertEqual(code, "RUN audit")

    def test_a_changed_head_that_passes_is_proven(self):
        for choice in CHOICES:
            code, text = self.say(self.heads(choice, CHANGED), FILES, qa=qa())
            self.assertEqual(code, "RUN audit", text)

    def test_a_changed_head_that_fails_or_is_blocked(self):
        for choice in CHOICES:
            for report, part in ((FAILED, "AC-1"), (BLOCKED, "3.11 Kinds of not-PASS")):
                code, text = self.say(self.heads(choice, CHANGED), FILES, qa=qa(**report))
                self.assertEqual(code, "RUN ci-round", text)
                self.assertIn(part, text)
                self.assertNotRegex(text, UNPROVEN + "|REBASE")
        code, text = self.say(self.heads("red", CHANGED), FILES, qa=qa(**BLOCKED))
        self.assertIn("accept of check 3", text)

    def test_a_changed_head_with_no_report_that_holds(self):
        for report in ({}, qa(holds=False), qa(holds=False, **FAILED)):
            code, text = self.say(self.heads("red", CHANGED), FILES, qa=report)
            self.assertIn("2.7.5", text)
            self.assertNotRegex(text, UNPROVEN)
            code, text = self.say(self.heads("conflict", CHANGED), FILES, qa=report)
            self.assertIn("2.5.4", text)
            self.assertNotRegex(text, UNPROVEN + "|REBASE")

    def same(self, judged, round_judged, number, at=None, **over):
        """The step that opens the round and the round name PR `number`."""
        opening = self.ask(judged, stage="CI-WAIT", st=STORED, qa={}, prs=over.get("before", TWO),
                           decided=over.get("decided", {}))
        self.assertEqual(opening[0], "RUN ci-round", opening)
        self.assertIn(f"PR {number} said", opening[3])
        answer = self.ask(round_judged or judged, stage="CI-WAIT", st=STORED, qa={}, prs=over.get("prs", TWO),
                          decided=over.get("decided", {}),
                          ci={"open": {"number": 1, "position": at or 55}, "files": []})
        text = " ".join([*answer[1], answer[2]])
        self.assertEqual("PR 9 is in another repo" in text, number == 9, text)
        self.assertEqual("--pr " + (URL2 if number == 9 else URL) in text, "collect" in text, text)
        return text

    def test_a_verdict_before_a_ci_stuck_answer_counts_for_neither(self):
        answered = {"CI-STUCK": {"position": 53, "by": "jorge"}}
        for choice in ("red", "conflict"):
            judged = [*SAME, verdict(choice), verdict("red", 54, 9, "bbbbbbb")]
            text = self.same(judged, None, 9, decided=answered)
            self.assertNotIn("REBASE", text)

    def test_an_answer_inside_the_round_changes_nothing(self):
        judged = [*SAME, verdict("red"), verdict("red", 51, 9, "bbbbbbb")]
        later = {"CI-STUCK": {"position": 60, "by": "jorge"}}
        code, text = self.say(judged, prs=TWO, decided=later)
        self.assertIn("tempo_ci.py collect", text)
        self.assertNotIn("another repo", text)
        code, text = self.say([*judged, verdict("green", 61)], prs=TWO)
        self.assertNotIn("another repo", text)

    def test_both_red_takes_the_first_of_the_list(self):
        judged = [*SAME, verdict("red"), verdict("red", 51, 9, "bbbbbbb")]
        self.same(judged, None, 7)
        # and the other is watched again once the round is closed
        answer = self.ask([*judged, ("ci-round:1", "done", 60)], stage="CI-WAIT", st=STORED, qa={}, prs=TWO)
        self.assertEqual(answer[0], "RUN watch")
        self.assertIn(URL2, " ".join(answer[1]))

    def test_one_verdict_asks_wherever_the_pr_is(self):
        judged = [*SAME, verdict("green"), verdict("red", 51, 9, "bbbbbbb")]
        self.same(judged, None, 9)
        other = prs((9, URL2, "OPEN"), (7, URL, "OPEN"))
        self.same(judged, None, 9, before=other, prs=other)

    def test_the_own_pr_at_an_older_pushed_head_does_not_count(self):
        judged = [*SAME, verdict("red", head=O7), verdict("red", 51, 9, "bbbbbbb")]
        self.same(judged, None, 9)

    def test_a_pr_that_merged_meanwhile_keeps_the_round(self):
        judged = [*SAME, verdict("green"), verdict("red", 51, 9, "bbbbbbb")]
        self.same(judged, [*judged, verdict("merged", 60, 9, "bbbbbbb")], 9, prs=prs((7, URL, "OPEN"),
                                                                                  (9, URL2, "MERGED")))

    def test_another_repo_reads_no_report_and_rebases_nothing_here(self):
        for choice in CHOICES:
            judged = [*CHANGED, verdict("green", head=O7), verdict(choice, 51, 9, "bbbbbbb")]
            code, text = self.say(judged, FILES, prs=TWO, qa=qa(**FAILED))
            self.assertEqual(code, "RUN ci-round", text)
            self.assertIn("PR 9 is in another repo", text)
            self.assertNotRegex(text, UNPROVEN + "|AC-1|tempo_integrate")

    def test_unknown_seen(self):
        answer = self.ask(SAME, stage="CI-WAIT", st=STORED, prs=ONE,
                          ci={"open": {"number": 1, "position": 55, "seen": None}, "files": []})
        self.assertEqual(answer[0], "READ unplaced")
        self.assertIn("seen", answer[3])

    def test_collect_and_ack_name_the_round_pr(self):
        own = [*SAME, verdict("red")]
        other = [*SAME, verdict("green"), verdict("red", 51, 9, "bbbbbbb")]
        for judged, url in ((own, URL), (other, URL2)):
            self.assertIn(f"--out {DIR}/ci/round-1.md --pr {url}", self.say(judged, prs=TWO)[1])
            closed = [*judged, ("pushed:" + H7, "yes", 59)]
            self.assertIn(f"--pr {url}", self.say(closed, FILES, prs=TWO)[1])
        self.assertNotIn("--pr", self.say(own)[1])
        self.assertNotIn("--pr", self.say([*own, ("pushed:" + H7, "yes", 59)], FILES)[1])

    def test_the_printed_collect_and_ack_reach_the_round_pr(self):
        open_ = {"prs": [{"url": u, "checkout": ".", "files": "f"} for u in (URL, URL2)], "config": []}
        found = types.SimpleNamespace(returncode=0, stdout=json.dumps(open_), stderr="")
        for judged, url in (([*SAME, verdict("red")], URL),
                            ([*SAME, verdict("green"), verdict("red", 51, 9, "bbbbbbb")], URL2)):
            closed = [*judged, ("pushed:" + H7, "yes", 59)]
            for command, (state_, files) in (("collect", (judged, [])), ("ack", (closed, FILES))):
                text = self.say(state_, files, prs=TWO)[1]
                words = next(shlex.split(c) for c in text.split("`")[1::2] if f"tempo_ci.py {command} " in c)
                words = [x.replace("<UNTIL>", "2030-01-01T00:00:00Z") for x in words[2:]]
                got = []

                def stop(a):
                    got.append(tempo_ci.task_pr(a.task, a.pr)[0])
                    raise ValueError("stop here")

                with mock.patch.object(tempo_ci, "task_state", lambda *a: found), \
                        mock.patch.object(tempo_ci, "fill_from_task", stop), mock.patch("builtins.print"):
                    tempo_ci.main(words)
                self.assertEqual(got, [url], words)

    # ---- the audit of the round's push ----

    def test_a_gate_round_from_a_ci_round_logs_its_review_file(self):
        judged = [*CHANGED, verdict("red", head=O7), ("ship-audit:" + H7, "high", 58)]
        answered = {"decided": {"GATE-PR": {"position": 60, "by": "jorge"}},
                    "extra": {"high_files": ["findings-ci-1-review.md"]}, "findings": {"file": "findings-r1.md"}}
        code, text = self.say([*judged, ("gate-pr:r1", "round", 61)], FILES, qa=qa(), **answered)
        self.assertEqual(code, "RUN gate-round", text)
        self.assertIn("REVIEW findings-ci-1-review.md FAIL --to BUILD", text)
        # back at CI-WAIT after the lease push of SHIP the round is closed
        code, text = self.say([*judged, ("pushed:" + H7, "yes", 70)], [*FILES, "findings-ci-1-review.md"])
        self.assertIn("close it", self.ask([*judged, ("pushed:" + H7, "yes", 70)], stage="CI-WAIT", st=STORED, prs=ONE,
                                           ci={"open": {"number": 1, "position": 55}, "files": FILES})[1][0])
        # pr.md at SHIP does the same with that file
        answered["pr_md"] = {"at": 200.0, "high_open": 1}
        answer = self.ask([("gate-pr:r1", "round", 61)], **answered)
        self.assertIn("findings-ci-1-review.md", answer[2])

    def test_a_high_or_a_stop_of_the_round_audit(self):
        judged = self.heads("red", CHANGED)
        code, text = self.say([*judged, ("ship-audit:" + H7, "high", 58)], FILES, qa=qa())
        self.assertEqual(code, "ASK gate-pr", text)
        code, text = self.say([*judged, ("ship-audit:" + H7, "stop", 58)], FILES, qa=qa())
        self.assertEqual(code, "ASK audit", text)
        code, text = self.say([*judged, ("ship-audit:" + H7, "stop", 58)], FILES, qa=qa(),
                              decided={"AUDIT": {"position": 60, "by": "jorge"}})
        self.assertEqual(code, "RUN audit", text)

    def test_a_refused_bump_inside_the_round(self):
        refused = {"bumps": {"review": {}, "ci": {"count": 4, "refused": 1, "position": 57}}}
        judged = self.heads("red")
        self.assertEqual(self.say(judged, FILES, **refused)[0], "ASK ci-stuck")
        code, text = self.say(judged, FILES, decided={"CI-STUCK": {"position": 58, "by": "jorge"}}, **refused)
        self.assertEqual(code, "RUN ci-round", text)
        self.assertIn("ci-round:1", text)

    def test_closed_watches_each_open_pr(self):
        judged = [*SAME, verdict("red"), verdict("green", 51, 9, "bbbbbbb"), ("ci-round:1", "rerun", 60)]
        answer = self.ask(judged, stage="CI-WAIT", st=STORED, qa={}, prs=TWO)
        text = " ".join(answer[1])
        self.assertEqual(answer[0], "RUN watch")
        self.assertIn(f"--pr {URL}", text)
        self.assertIn(f"--pr {URL2}", text)

    # ---- regression ----

    def states(self):
        for choice in CHOICES:
            for head in (SAME, CHANGED):
                for files in ([], ["ci/round-1.md"], FILES):
                    for report in ({}, qa(), qa(holds=False), qa(**FAILED), qa(**BLOCKED),
                                   qa(accepted=True, **FAILED)):
                        yield self.heads(choice, head), files, head is CHANGED and bool(report) and (
                            report["accepted"] or (report["holds"] and report["result"] == "PASS")), report

    def test_a_second_ask_gives_the_same_answer_and_no_unproven_head_is_pushed(self):
        for judged, files, proven, report in self.states():
            first = self.say(judged, files, qa=report)
            self.assertEqual(self.say(judged, files, qa=report), first)
            if not proven:
                self.assertNotRegex(first[1], UNPROVEN)
            else:
                self.assertEqual(first[0], "RUN audit")

    def test_the_lease_is_unchanged(self):
        judged = [*self.heads("red", CHANGED), ("ship-audit:" + H7, "pass", 58)]
        text = self.say(judged, FILES, qa=qa())[1]
        self.assertIn(f"git -C /repo push --force-with-lease=feat/x:{O7} origin feat/x", text)
        self.assertIn("merge-base --is-ancestor '<headRefOid>' feat/x", text)


class End(Base):
    DONE = [PUSHED, AUDITED, COMMENTED, AFTER]

    def finish(self, **more):
        more.setdefault("limits", {"order_check": False, "ci_rounds": 0})
        more["st"] = {**STORED, **more.get("st", {})}
        more.setdefault("prs", ONE)
        more.setdefault("log", OPENED)
        judged = [*self.DONE, *more.pop("judged", [])]
        answer = self.ask(judged, **more)
        self.assertEqual(answer[0], "RUN finish", answer)
        return " ".join([*answer[1], answer[2]])

    def test_order(self):
        text = self.finish(ship=ship(docs_update=True))
        order = ["tempo_procs.py teardown --task " + DIR, "tempo_branches.py finish --repo /repo",
                 f"set {DIR} --pr {URL} --stage DONE", "tempo_distill.py due --repo /repo --threshold 5",
                 "already stale", "this run never merges"]
        self.assertEqual(sorted(order, key=text.index), order)
        self.assertIn("--worktree-root /wt", text)
        self.assertIn("--wo-pattern '{branch}-wo-*'", text)
        self.assertIn("--repro-pattern 'tempo/{name}-repro'", text)
        for flag in ("--from", "--worktrees-only", "--leave-open", "tracker"):
            self.assertNotIn(flag, text)

    def test_flags(self):
        self.assertIn(f"--from {O7}", self.finish(judged=[("fold:" + O7, "done", 3)]))
        self.assertNotIn("--from", self.finish(judged=[("fold:" + O7, "skipped", 3)]))
        self.assertIn("--worktrees-only", self.finish(ship=ship(delete_merged=False)))
        self.assertIn("--leave-open", self.finish(st={"followups": [{"id": "F-1", "status": "OPEN"}]}))
        child = self.finish(st={"parent": "/repo/.tempo/T-000"})
        self.assertIn("tracker /repo/.tempo/T-000", child)
        self.assertNotIn("distill.py due", child)

    def test_no_pr(self):
        text = self.finish(ship=NONE, st={"pr": None}, prs=[])
        self.assertIn(f"set {DIR} --stage DONE", text)


class Strings(Base):
    """What other scripts read from the Next action."""

    def lines(self):
        out = []
        ci = {"open": {"number": 2, "position": 55}, "files": []}
        common = {"stage": "CI-WAIT", "st": STORED, "prs": ONE, "qa": {}}
        for judged, more in (([], {}), ([verdict("conflict")], {}), ([verdict("red")], {}),
                             ([verdict("red")], {"ci": ci}), ([verdict("conflict")], {"ci": ci})):
            out += self.ask(judged, **{**common, **more})[1]
        done = {"st": STORED, "prs": ONE, "log": OPENED}
        judged = [PUSHED, AUDITED, COMMENTED, AFTER]
        out += self.ask(judged, **done)[1]
        out += self.ask(judged, st={"pr": URL, "parent": "/repo/.tempo/T-000"}, prs=ONE, log=OPENED)[1]
        found = []
        for line in out:
            for chunk in line.split("`")[1::2]:
                words = shlex.split(chunk)
                if "--next" in words:
                    found.append(words[words.index("--next") + 1])
        return found

    def test_the_strings_match_their_readers(self):
        lines = self.lines()
        self.assertTrue([x for x in lines if tempo_fleet.WATCH_NEXT_RE.search(x) and x.endswith("watch PR 7")])
        self.assertTrue([x for x in lines if tempo_state.CI_WAIT_PARKS_RE.search(x) and x.startswith("CI round 2: ")])
        self.assertIn("CI round {n}: collect the evidence", lines)
        self.assertIn("CI-WAIT: updating PR 7", lines)
        self.assertIn("Workspace 6.8 starts the watch", lines)
        self.assertIsNone(tempo_state.CI_WAIT_PARKS_RE.search("CI-WAIT: updating PR 7"))  # pause refuses it


class Shape(unittest.TestCase):
    def test_contract(self):
        for table in (fs.STAGES, fs.BESIDE, fs.NEEDS):
            self.assertEqual(sorted(table), ["CI-WAIT", "SHIP"])
        for stage, run in fs.BESIDE.items():
            self.assertIsNone(run(state(stage), facts()))

    def test_rules(self):
        for number, rule in fs.RULES.items():
            self.assertIn(rule.kind, ("CHECK", "PRINT", "JUDGE"), number)
            module, _, function = rule.where.partition(".")
            self.assertEqual(module, "tempo_flow_ship", number)
            self.assertTrue(callable(getattr(fs, function)), number)
            self.assertIsInstance(rule, tempo_say.Rule)


if __name__ == "__main__":
    unittest.main()
