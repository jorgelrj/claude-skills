"""Tests for tempo_flow_review.py, the stage rules of REVIEW and QA: made-up states and facts, no store.

Run: python3 plugins/tempo/tests/run_tests.py test_flow_review
"""
import copy
import datetime as dt
import json
import os
import re
import shlex
import sys
import time
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
sys.path.insert(0, str(PLUGIN / "tests"))
import tempo_flow_build as fb  # noqa: E402
import state_seed  # noqa: E402
import tempo_facts  # noqa: E402
import tempo_flow_review as fr  # noqa: E402
import tempo_say  # noqa: E402
import tempo_state  # noqa: E402
import test_facts  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
BASE, HEAD, PREV = "0" * 40, "f" * 40, "e" * 40
H7 = HEAD[:7]


def state(stage="REVIEW", n=1, qa=0, judged=(), **more):
    return {"task": "T-001", "flow": "FEATURE", "lane": "L", "mode": "FULL", "stage": stage, "status": "RUNNING",
            "base_commit": BASE, "base_branch": "develop", "task_branch": "feat/x", "next": None, "agents": {},
            "flow_rules": 3, "work_orders": {},
            "counters": {"review": n, "review_limit": 3, "review_extensions": 1, "qa": qa, "qa_limit": 3},
            "judgements": {code: {"choice": choice, "why": "because", "at": ""} for code, choice in judged}, **more}


def held(st):
    st["counters"]["review_held"] = True
    return st


def review(**more):
    return {"depth": "DEEP", "lenses": {"full": ["correctness", "security", "spec"], "narrow": ["correctness"]},
            "sensitive": {"full": "", "narrow": ""}, "diff_lines": 500, "prev_head": "", "fix_lines": 0, "raw": {},
            "check": {"open": 0, "unread": []}, "unreviewed": [], **more}


def raws(n, *lenses, tag="r"):
    return {f"{x}-{tag}{n}.md": 3 for x in lenses}


ALL = ("correctness", "security", "spec")


def found(n=1, blocking=0, high=0, introduced=0, reading=0, rulings=(), result=None):
    return {"round": n, "file": f"findings-r{n}.md", "head": PREV,
            "result": result or ("FAIL" if blocking else "PASS"), "blocking": blocking, "high": high,
            "introduced": introduced, "reading": reading,
            "set_aside": [{"line": f"SET ASIDE (SPEC): item {i}", "ruling": r} for i, r in enumerate(rulings)]}


def report(m=1, result="PASS", failed=(), blocked=(), holds=True, notes=(), position=-1, written=0,
           accepted=False):
    return {"accepted": accepted, "file": f"qa-r{m}.md", "at": 1.0, "position": position, "written": written, "round": m, "head": HEAD, "result": result, "failed": list(failed),
            "blocked": [{"tag": t, "kind": k} for t, k in blocked], "notes": list(notes), "holds": holds}


def facts(**over):
    base = {"dir": DIR, "label": "T-001", "scripts": SCRIPTS, "skill": SKILL, "held": {}, "ready": [],
            "files": frozenset(("task.md", "spec.md")), "runs": [],
            "orders": {"WO-01": {"depends": [], "files": ["src/a.py"], "costly": False}}, "log": [], "judged": {},
            "decided": {}, "integration": {}, "repro": {},
            "git": {"task_head": HEAD, "orders": {}},
            "names": {"repo": "/repo", "base_branch": "develop", "task_branch": "feat/x", "worktree_root": "/wt",
                      "cfg": "python3 /plug/config.py"},
            "limits": {"order_check": False, "narrow_fix_lines": 50, "qa_rounds": 3, "review_rounds": 3},
            "ship": {"docs_update": False, "docs_local": False, "docs_home": ""},
            "review": review(), "extra": {"round": 0, "raw": {}, "file": "", "head": "", "high": 0, "open": 0, "high_files": []},
            "bumps": {"review": {"count": 1, "refused": 0, "position": 5}, "ci": {}},
            "findings": {}, "qa": {}, "criteria": {"live": 1, "none": 0}, "docs_checks": {}}
    base.update(over)
    return base


def log(stage, artifact, result, to, position):
    return {"stage": stage, "artifact": artifact, "result": result, "to": to, "position": position}


def ans(position, by="jorge"):
    return {"position": position, "by": by}


def run(output, position, end=None, label="qa"):
    return {"label": label, "output": f"{DIR}/{output}", "position": position, "end": end}


def agent(label, output):
    return {"label": label, "output": f"{DIR}/{output}", "prompt": ""}


class Base(unittest.TestCase):
    def ask(self, st, fx, table=None):
        answer = (table or fr.STAGES)[st["stage"]](st, fx)
        if answer:
            for line in [*answer[1], answer[2], answer[3]]:
                self.assertIsNone(re.search(r"SKILL\.md[^,`]*§", line), line)
                self.assertNotRegex(line, r"(?<![\w.])rm -|git [^`]*branch -[dD]")
                self.assertEqual(line.count("`") % 2, 0, line)
                for chunk in line.split("`")[1::2]:  # what is between backticks is a whole command
                    self.assertRegex(shlex.split(chunk)[0], r"^(python3|git|mkdir|mv)$", line)
        return answer

    def step(self, st, fx, action):
        answer = self.ask(st, fx)
        self.assertEqual(answer[0], action, answer)
        self.assertEqual(self.ask(st, fx), answer)  # asked again: the same
        return " ".join([*answer[1], answer[2]])

    def other(self, st, fx, action):
        answer = self.ask(st, fx)
        self.assertNotEqual(answer[0], action, answer)


class Review(Base):
    def test_count_round(self):
        text = self.step(state(n=0), facts(bumps={"review": {}, "ci": {}}), "RUN count-round")
        self.assertIn(f"tempo_state.py bump {DIR} review", text)
        # the counted round is open: not counted again
        self.other(state(), facts(), "RUN count-round")
        # a held count and a logged round owe the bump again
        self.step(held(state()), facts(), "RUN count-round")
        self.step(state(), facts(), "AGENT reviewers")  # the hold taken
        self.step(state(), facts(findings=found(), log=[log("REVIEW", "findings-r1.md", "PASS", "QA", 9)]),
                  "RUN count-round")

    def test_loop_limit(self):
        st = held(state(n=4))
        fx = facts(bumps={"review": {"count": 4, "refused": 1, "position": 5}, "ci": {}}, findings=found(3))
        self.step(st, fx, "ASK loop-limit")
        fx["decided"] = {"LOOP-LIMIT": ans(3)}  # an older answer is not of this round
        self.step(st, fx, "ASK loop-limit")
        fx["decided"] = {"LOOP-LIMIT": ans(8)}
        text = self.step(st, fx, "JUDGE loop-limit")
        self.assertIn("loop-limit:r4 '<round|ship|plan>'".replace("'", ""), text)
        for choice, action in (("round", "RUN count-round"), ("plan", "RUN review-fail")):
            st2 = held(state(n=4, judged=[("loop-limit:r4", choice)]))
            self.step(st2, {**fx, "judged": {"loop-limit:r4": 9}}, action)
        # after the re-spec was logged, the held round is taken
        st2 = held(state(n=4, judged=[("loop-limit:r4", "plan")]))
        self.step(st2, {**fx, "judged": {"loop-limit:r4": 9},
                        "log": [log("REVIEW", "findings-r3.md", "FAIL", "BUILD", 10)]}, "RUN count-round")

    def test_round_kind(self):
        st = state(n=2)
        fx = facts(review=review(prev_head=PREV, fix_lines=10), findings=found(1),
                   log=[log("REVIEW", "findings-r1.md", "FAIL", "BUILD", 2)],
                   runs=[run("spec.md", 3, 4, "architect")])
        text = self.step(st, fx, "JUDGE round-kind")
        self.assertIn("round-kind:2", text)
        # with no amendment it is NARROW: one reviewer for one CORRECTNESS finding
        text = self.step(st, {**fx, "runs": []}, "AGENT reviewers")
        self.assertIn("kind=NARROW", text)
        self.assertEqual(text.count("--role reviewer"), 1)
        # a long fix, or a FIX-CHAIN re-spec, is FULL
        for change in ({"review": review(prev_head=PREV, fix_lines=51)},):
            text = self.step(st, {**fx, "runs": [], **change}, "AGENT reviewers")
            self.assertIn("kind=FULL", text)
        text = self.step(state(n=2, judged=[("fix-chain:r1", "plan")]), {**fx, "judged": {"fix-chain:r1": 1}},
                         "AGENT reviewers")
        self.assertIn("kind=FULL", text)
        self.assertEqual(text.count("--role reviewer"), 3)

    def test_reviewers_per_lane_and_slice(self):
        for lane, lenses in (("S", ["correctness"]), ("M", ["correctness", "spec"]), ("L", list(ALL))):
            fx = facts(review=review(lenses={"full": lenses, "narrow": ["correctness"]}))
            text = self.step(state(lane=lane), fx, "AGENT reviewers")
            self.assertEqual(text.count("--role reviewer"), len(lenses))
            self.assertIn("diff --shortstat", text)
            self.assertIn("tempo_sensitive.py", text)
            self.assertIn("references/review.md, 3.10.4", text)
            for lens in lenses:
                self.assertIn(f"reviewer-{lens}-r1=<id>", text)
        st = state(parent=".tempo/T-000")
        text = self.step(st, facts(review=review(depth="SLICE", lenses={"full": ["correctness"], "narrow": []})),
                         "AGENT reviewers")
        self.assertNotIn("tempo_sensitive.py", text)
        self.assertIn("--field depth=SLICE", text)

    def test_a_round_after_the_pr_names_its_findings_file(self):
        self.assertNotIn("findings-ext", self.step(state(), facts(), "AGENT reviewers"))
        fx = facts(files=frozenset(("task.md", "spec.md", "findings-ext-1.md")))
        self.assertIn("3.10.7", self.step(state(), fx, "AGENT reviewers"))

    def test_reviewers_for_the_lost_lens_only(self):
        fx = facts(review=review(raw=raws(1, "correctness")))
        st = state(agents={"a1": agent("reviewer-spec-r1", "review/spec-r1.md")})
        text = self.step(state(), fx, "AGENT reviewers")
        self.assertEqual(text.count("--role reviewer"), 2)
        answer = self.ask(st, fx, fr.BESIDE)
        self.assertEqual(answer[0], "AGENT reviewers")
        self.assertEqual(" ".join(answer[1]).count("--role reviewer"), 1)

    def test_high_check_and_merge(self):
        fx = facts(review=review(raw=raws(1, *ALL), check={"open": 1, "unread": []}))
        text = self.step(state(), fx, "AGENT high-check")  # a session killed after CHECK: gets it
        self.assertIn("review/check-r1.md", text)
        for check in ({"open": 0, "unread": []}, {"open": 1, "unread": ["spec-r1.md"]}):
            text = self.step(state(), facts(review=review(raw=raws(1, *ALL), check=check)), "RUN merge-findings")
            self.assertIn(f"tempo_findings.py merge {DIR} --round r1 --head {HEAD}", text)
            self.assertIn("INCOMPLETE:", text)
        self.step(state(), facts(review=review(raw=raws(1, "correctness", "spec"))), "AGENT reviewers")


class Routing(Base):
    def test_set_aside_first(self):
        fx = facts(findings=found(blocking=1, rulings=("",)))
        text = self.step(state(), fx, "JUDGE set-aside")
        self.assertIn("findings-r1.md", text)
        text = self.step(state(), facts(findings=found(blocking=1, rulings=("KEEP",))), "RUN review-fail")
        self.assertIn(f"log {DIR} REVIEW findings-r1.md FAIL --to BUILD", text)

    def test_pass_and_undo(self):
        text = self.step(state(), facts(findings=found(rulings=("KEEP",))), "RUN review-pass")
        self.assertIn("REVIEW findings-r1.md PASS --to QA", text)
        text = self.step(state(), facts(findings=found(rulings=("UNDO, keep the flag",))), "RUN review-fail")
        self.assertIn("FAIL --to BUILD", text)

    def test_a_refused_pass_has_a_way_to_the_next_round(self):
        answer = self.ask(state(), facts(findings=found()))
        text = " ".join(answer[1])
        self.assertIn(f"log {DIR} REVIEW findings-r1.md PASS`", text)  # without --to
        self.assertIn(f"judge {DIR} round-kind:2 <full>", text)  # a missing lens needs a FULL round
        logged = [log("REVIEW", "findings-r1.md", "PASS", None, 9)]
        self.step(state(), facts(findings=found(), log=logged), "RUN count-round")

    def test_slice_ends(self):
        st = state(parent=".tempo/T-000")
        fx = facts(findings=found(), review=review(depth="SLICE"))
        text = self.step(st, fx, "RUN review-pass")
        self.assertIn("--stage DONE", text)
        self.assertNotIn("--to QA", text)

    def test_reading(self):
        st, fx = state(), facts(findings=found(blocking=1, reading=1))
        self.step(st, fx, "ASK reading")
        fx["decided"] = {"OUT-OF-ORDER-DECISION": ans(8)}
        self.step(st, fx, "JUDGE reading")
        self.step(state(judged=[("reading:r1", "plan")]), {**fx, "judged": {"reading:r1": 9}}, "RUN review-fail")
        text = self.step(state(judged=[("reading:r1", "keep")]), {**fx, "judged": {"reading:r1": 9}},
                         "RUN review-pass")
        self.assertIn("findings-r1.md FAIL --to QA", text)
        fx["findings"] = found(blocking=2, reading=1)  # another finding still blocks
        self.step(state(judged=[("reading:r1", "keep")]), {**fx, "judged": {"reading:r1": 9}}, "RUN review-fail")

    def test_fix_chain(self):
        st, fx = state(n=2), facts(findings=found(2, blocking=1, introduced=1),
                                   bumps={"review": {"count": 2, "refused": 0, "position": 5}, "ci": {}})
        self.step(st, fx, "ASK fix-chain")
        fx["decided"] = {"FIX-CHAIN": ans(3)}
        self.step(st, fx, "ASK fix-chain")
        fx["decided"] = {"FIX-CHAIN": ans(8)}
        self.step(st, fx, "JUDGE fix-chain")
        for choice in ("plan", "cut"):
            text = self.step(state(n=2, judged=[("fix-chain:r2", choice)]), {**fx, "judged": {"fix-chain:r2": 9}},
                             "RUN review-fail")
            self.assertIn("area", text)
        # ship is the Hard stop: never back to BUILD
        ship = state(n=2, judged=[("fix-chain:r2", "ship")])
        done = [("fix-chain:r2", "ship"), ("known-risks:r2", "recorded")]
        answer = self.step(ship, {**fx, "judged": {"fix-chain:r2": 9}}, "RUN known-risks")
        self.assertNotIn("--to BUILD", answer)
        text = self.step(state(n=2, judged=done), {**fx, "judged": {"fix-chain:r2": 9}}, "RUN review-pass")
        self.assertIn("findings-r2.md FAIL --to QA", text)
        self.assertNotIn("--to BUILD", text)

    def test_hard_stop_by_a_refused_bump(self):
        st = state(n=4)
        fx = facts(bumps={"review": {"count": 4, "refused": 2, "position": 20}, "ci": {}},
                   findings=found(4, blocking=1), log=[log("REVIEW", "findings-r4.md", "FAIL", "QA", 9)])
        self.other(st, fx, "RUN count-round")
        self.step(st, fx, "RUN known-risks")
        self.step(state(n=4, judged=[("known-risks:r4", "recorded")]), fx, "RUN review-pass")
        # a limit set since reopens review
        st["counters"]["review_limit"] = 5
        self.step(st, fx, "RUN count-round")

    def test_loop_limit_ship(self):
        st = held(state(n=4, judged=[("loop-limit:r4", "ship")]))
        fx = facts(bumps={"review": {"count": 4, "refused": 1, "position": 5}, "ci": {}}, findings=found(3),
                   judged={"loop-limit:r4": 9}, decided={"LOOP-LIMIT": ans(8)})
        text = self.step(st, fx, "RUN review-pass")
        self.assertIn("--review-hold off", text)
        self.assertIn("findings-r3.md FAIL --to QA", text)

    def test_a_round_after_loop_limit_ship_and_gate_pr(self):
        bumps = {"review": {"count": 4, "refused": 1, "position": 5}, "ci": {}}
        base = {"bumps": bumps, "findings": found(3), "decided": {"LOOP-LIMIT": ans(8)},
                "judged": {"loop-limit:r4": 9}}
        ship = [("loop-limit:r4", "ship")]
        self.step(held(state(n=4, judged=ship)), facts(**base), "RUN review-pass")  # no log to BUILD: the Hard stop
        qa_st = held(state("QA", n=4, judged=[*ship, (f"audit:{H7}", "high"), ("gate-pr:r4", "round")]))
        fx = facts(**{**base, "qa": report(), "decided": {"LOOP-LIMIT": ans(8), "GATE-PR": ans(40)},
                      "judged": {"loop-limit:r4": 9, f"audit:{H7}": 30, "gate-pr:r4": 41}})
        self.step(qa_st, fx, "RUN gate-round")
        reopened = facts(**base, log=[log("REVIEW", "findings-r3.md", "FAIL", "BUILD", 45)])
        for st in (held(state(n=4, judged=ship)), state(n=4, judged=ship)):
            self.step(st, reopened, "RUN count-round")
        counted = {**reopened, "findings": found(4, blocking=1),
                   "bumps": {"review": {"count": 4, "refused": 0, "position": 50}, "ci": {}}}
        self.step(state(n=4, judged=ship), counted, "RUN review-fail")

    def test_the_round_after_a_high_of_the_extra_round_is_full(self):
        st = state(n=2)
        fx = facts(review=review(prev_head=PREV, fix_lines=1), findings=found(1),
                   files=frozenset(("task.md", "spec.md", "findings-qa-0.md")),
                   log=[log("REVIEW", "findings-qa-0.md", "FAIL", "BUILD", 9)])
        text = self.step(st, fx, "AGENT reviewers")
        self.assertIn("kind=FULL", text)
        self.assertEqual(text.count(f"--input {DIR}/findings-qa-0.md"), 3)
        fx["log"] = [log("REVIEW", "findings-qa-0.md", "FAIL", "BUILD", 9),
                     log("REVIEW", "findings-r1.md", "FAIL", "BUILD", 12)]
        text = self.step(st, fx, "AGENT reviewers")
        self.assertIn("kind=NARROW", text)
        self.assertNotIn("findings-qa-0.md", text)

    def test_extra_round_after_the_last_fix(self):
        st = state(n=4)
        fx = facts(bumps={"review": {"count": 4, "refused": 2, "position": 20}, "ci": {}}, findings=found(4, blocking=1),
                   log=[log("REVIEW", "findings-r4.md", "FAIL", "BUILD", 9)],
                   review=review(unreviewed=["src/a.py"]))
        text = self.step(st, fx, "AGENT extra-review")
        self.assertIn("review/correctness-qa0.md", text)
        self.assertEqual(text.count("--role reviewer"), 1)
        fx["extra"] = {**fx["extra"], "raw": raws(0, "correctness", tag="qa"), "open": 1}
        self.assertIn("review/check-qa0.md", self.step(st, fx, "AGENT high-check"))
        fx["extra"]["open"] = 0
        text = self.step(st, fx, "RUN merge-extra")
        self.assertIn(f"--round qa0 --prev-head {PREV} --head {HEAD} --fixes findings-r4.md", text)

    def test_extra_round_again_after_a_qa_fail(self):
        st = state(n=4, qa=1)
        fx = facts(bumps={"review": {"count": 4, "refused": 2, "position": 20}, "ci": {}}, findings=found(4),
                   log=[log("REVIEW", "findings-r4.md", "FAIL", "QA", 9), log("QA", "qa-r1.md", "FAIL", "BUILD", 30)],
                   review=review(unreviewed=["src/b.py"], sensitive={"full": "DELETE src/b.py", "narrow": ""}),
                   extra={"round": 1, "raw": {}, "file": "findings-qa-0.md", "head": PREV, "high": 0, "open": 0,
                          "high_files": []},
                   qa={**report(1, "FAIL", ["AC-1"]), "head": "d" * 40})
        text = self.step(st, fx, "AGENT extra-review")
        self.assertIn("review/correctness-qa1.md", text)
        self.assertIn("review/security-qa1.md", text)
        fx["extra"]["raw"] = raws(1, "correctness", "security", tag="qa")
        text = self.step(st, fx, "RUN merge-extra")
        self.assertIn(f"--round qa1 --prev-head {'d' * 40}", text)
        self.assertNotIn("--fixes", text)
        # merged: its findings are known risks, once per file
        fx.update(review=review(), extra={"round": 2, "raw": {}, "file": "findings-qa-1.md", "head": HEAD, "high": 1,
                                          "open": 0, "high_files": ["findings-qa-1.md"]})
        text = self.step(st, fx, "RUN known-risks")
        self.assertIn("known-risks:qa1", text)
        self.assertIn("ASK gate-pr", text)
        self.step(state(n=4, qa=1, judged=[("known-risks:qa1", "recorded")]), fx, "RUN review-pass")


class FastLane(Base):
    def fast(self, **more):
        return state(lane="S", fast=True, **more)

    def test_one_reviewer(self):
        fx = facts(review=review(depth="QUICK", lenses={"full": ["correctness"], "narrow": ["correctness"]},
                                 diff_lines=20))
        text = self.step(self.fast(), fx, "AGENT reviewers")
        self.assertEqual(text.count("--role reviewer"), 1)
        self.assertIn("model: sonnet", text)

    def test_to_lane_m(self):
        for st, fx in ((self.fast(), facts(findings=found(blocking=1, high=1))),
                       (self.fast(n=2), facts(findings=found(2, blocking=1)))):
            text = self.step(st, fx, "RUN to-lane-m")
            self.assertIn("--lane M --fast off", text)
        self.step(self.fast(), facts(findings=found(blocking=1)), "RUN review-fail")  # one fix first
        self.step(self.fast(keep_lane=True), facts(findings=found(blocking=1, high=1)), "RUN review-fail")

    def test_qa_runs_the_script_with_no_docs_delivery(self):
        fx = facts(ship={"docs_update": True, "docs_local": False, "docs_home": "docs"})
        text = self.step(self.fast(stage="QA"), fx, "RUN criteria")
        self.assertIn("tempo_criteria.py", text)
        fx["qa"] = report()
        self.step(self.fast(stage="QA"), fx, "RUN audit")
        st = self.fast(stage="QA", judged=[(f"audit:{H7}", "pass")])
        self.step(st, {**fx, "judged": {f"audit:{H7}": 3}}, "RUN qa-pass")


class Qa(Base):
    def qa(self, **more):
        return state("QA", **more)

    def test_a_sensitive_script_report_owes_the_qa_agent(self):
        for full in ("MIGRATION db/1.sql", "ACCESS a.py, DELETE b.py", "unknown (git)"):
            fx = facts(criteria={"live": 0, "none": 1}, qa=report(), review=review(sensitive={"full": full, "narrow": ""}),
                       files=frozenset(("task.md", "spec.md", "qa-r1.md")))
            text = self.step(self.qa(), fx, "AGENT qa")  # also after a session killed before the call
            self.assertIn(f"--input {DIR}/qa-r1.md", text)
            self.assertIn("qa=<id>", text)
            fx["runs"] = [run("qa-r1.md", 10, 12)]  # a run that ended and wrote nothing: still owed
            self.step(self.qa(), fx, "AGENT qa")
            fx["qa"]["position"] = 12  # it wrote the report: the audit goes on
            self.step(self.qa(), fx, "RUN audit")
        fx = facts(qa=report(), review=review(sensitive={"full": "ACCESS delete.py", "narrow": ""}))
        self.step(self.qa(), fx, "RUN audit")

    def test_criteria_script_then_one_agent(self):
        text = self.step(self.qa(), facts(criteria={"live": 1, "none": 1}), "RUN criteria")
        self.assertIn("--out qa-r1.md", text)
        self.assertIn("SENSITIVE: DELETE", text)
        text = self.step(self.qa(), facts(), "AGENT qa")
        self.assertEqual(text.count("--role qa"), 1)
        self.assertNotIn("retest", text)  # a first QA, whatever was voided
        self.assertIn("references/qa.md, 3.11", text)
        fx = facts(log=[log("QA", "qa-r1.md", "FAIL", "BUILD", 2)])
        self.assertIn("retest tags", self.step(self.qa(qa=1), fx, "AGENT qa"))

    def test_a_report_of_another_head_or_round_does_not_count(self):
        self.step(self.qa(), facts(qa=report(holds=False)), "AGENT qa")
        self.step(self.qa(qa=1), facts(qa=report(1)), "AGENT qa")

    def test_a_pass_logged_without_the_next_stage_goes_on(self):
        # #431: the PASS counts its round, and the stage stays at QA
        logged = [log("QA", "qa-r1.md", "PASS", None, 20)]
        st = self.qa(qa=1)
        self.step(st, facts(qa=report(), log=logged), "RUN audit")
        self.step(st, facts(qa=report(), log=logged, criteria={"live": 1, "none": 1}), "RUN audit")
        code = f"audit:{H7}"
        fx = facts(qa=report(), log=logged, judged={code: 30})
        text = self.step(self.qa(qa=1, judged=[(code, "pass")]), fx, "RUN qa-pass")
        self.assertIn(f"log {DIR} QA qa-r1.md PASS --to SHIP", text)
        # a new round all the same: the head moved, the task came back to QA later, or the round failed
        self.assertIn("qa-r2.md", self.step(st, facts(qa=report(holds=False), log=logged), "AGENT qa"))
        back = [*logged, log("REVIEW", "findings-r2.md", "PASS", "QA", 25)]
        self.assertIn("qa-r2.md", self.step(st, facts(qa=report(), log=back), "AGENT qa"))
        failed = facts(qa=report(result="FAIL", failed=["AC-1"]), log=[log("QA", "qa-r1.md", "FAIL", None, 20)])
        self.assertIn("qa-r2.md", self.step(st, failed, "AGENT qa"))

    def test_fail(self):
        text = self.step(self.qa(), facts(qa=report(result="FAIL", failed=["AC-1"])), "RUN qa-fail")
        self.assertIn(f"log {DIR} QA qa-r1.md FAIL --to BUILD", text)
        self.step(self.qa(), facts(qa=report(result="FAIL")), "RUN qa-fail")  # the integrate's run

    def test_left_is_the_qa_agents(self):
        fx = facts(qa=report(result="FAIL", blocked=[("AC-2", "LEFT"), ("DW-1", "ENVIRONMENT")]))
        text = self.step(self.qa(), fx, "AGENT qa")
        self.assertIn("AC-2", text)

    def test_blocked_and_its_way_out(self):
        for kind in ("ENVIRONMENT", "FLAKY", "MOCKED", "MISSING-SOURCE"):
            fx = facts(qa=report(result="FAIL", blocked=[("AC-2", kind)], position=12), runs=[run("qa-r1.md", 10, 12)])
            self.step(self.qa(), fx, "ASK missing-source")
            fx["decided"] = {"MISSING-SOURCE": ans(11)}
            self.step(self.qa(), fx, "ASK missing-source")
            fx["decided"] = {"MISSING-SOURCE": ans(20)}
            self.assertIn("AC-2", self.step(self.qa(), fx, "AGENT qa"))
            fx["runs"].append(run("qa-r1.md", 21, 22))  # a run that died without writing: QA again
            self.step(self.qa(), fx, "AGENT qa")
            fx["qa"]["position"] = 22  # it wrote a BLOCKED report: asked again
            self.step(self.qa(), fx, "ASK missing-source")

    def test_known_limit(self):
        fx = facts(qa=report(result="FAIL", blocked=[("AC-2", "KNOWN-LIMIT")], position=12),
                   runs=[run("qa-r1.md", 10, 12)])
        self.step(self.qa(), fx, "AGENT known-limit")
        fx["runs"].append(run("spec.md", 13, 14, "architect"))
        self.step(self.qa(), fx, "AGENT qa")
        fx["runs"].append(run("qa-r1.md", 15, 16))  # a run that died without writing: QA again
        self.step(self.qa(), fx, "AGENT qa")
        fx["qa"]["position"] = 16  # it wrote a BLOCKED report: the architect again
        self.step(self.qa(), fx, "AGENT known-limit")

    def test_a_script_report_is_compared_where_it_was_written(self):
        fx = facts(qa=report(result="FAIL", blocked=[("AC-2", "ENVIRONMENT")], written=7),
                   decided={"MISSING-SOURCE": ans(5)})
        self.step(self.qa(), fx, "ASK missing-source")
        fx["decided"] = {"MISSING-SOURCE": ans(9)}
        self.step(self.qa(), fx, "AGENT qa")
        fx["qa"]["written"] = 12  # written again after the answer: asked again
        self.step(self.qa(), fx, "ASK missing-source")
        fx["qa"]["written"] = None
        self.assertIn("qa.written", self.ask(self.qa(), fx)[3])
        fx["qa"]["position"] = None
        self.assertIn("qa.position", self.ask(self.qa(), fx)[3])

    def test_a_drop_settles_only_the_report_it_judged(self):
        st = self.qa(qa=2, judged=[("loop-limit:qa3", "drop")])
        for position, written, over in ((-1, 40, {}), (40, 0, {"runs": [run("qa-r3.md", 39, 40)]})):
            fx = facts(qa=report(3, "FAIL", ["AC-2"], position=position, written=written),
                       decided={"LOOP-LIMIT": ans(30)}, judged={"loop-limit:qa3": 31},
                       log=[log("REVIEW", "findings-r1.md", "PASS", "QA", 9)], **over)
            self.step(st, fx, "ASK loop-limit")  # the report is newer than the drop
        fx = facts(qa=report(3, "FAIL", ["AC-1"], written=20), decided={"LOOP-LIMIT": ans(30)},
                   judged={"loop-limit:qa3": 31})
        self.step(st, fx, "RUN drop-criterion")
        st = self.qa(qa=2, judged=[("loop-limit:qa3", "round")])
        self.step(st, fx, "RUN qa-fail")
        fx["qa"] = report(3, "FAIL", ["AC-2"], written=40)
        self.step(st, fx, "ASK loop-limit")

    def test_loop_limit(self):
        st = self.qa(qa=2)
        fx = facts(qa=report(3, "FAIL", ["AC-1"], position=12), runs=[run("qa-r3.md", 10, 12)])
        self.step(st, fx, "ASK loop-limit")
        fx["decided"] = {"LOOP-LIMIT": ans(20)}
        self.step(st, fx, "JUDGE loop-limit")
        for choice, action in (("round", "RUN qa-fail"), ("drop", "RUN drop-criterion")):
            st2 = self.qa(qa=2, judged=[("loop-limit:qa3", choice)])
            text = self.step(st2, {**fx, "judged": {"loop-limit:qa3": 21}}, action)
        self.assertIn("void/", text)
        self.step(self.qa(qa=1), facts(qa=report(2, "FAIL", ["AC-1"])), "RUN qa-fail")


class AfterQa(Base):
    DOCS = {"docs_update": True, "docs_local": False, "docs_home": "docs"}

    def passed(self, judged=(), **over):
        names = dict(judged)
        st = state("QA", judged=list(names.items()))
        fx = facts(qa=report(), judged={code: 30 for code in names}, **over)
        return st, fx

    def test_audit_then_pass(self):
        st, fx = self.passed()
        text = self.step(st, fx, "RUN audit")
        self.assertIn(f"tempo_state.py reviews {DIR} --head {HEAD} --record", text)
        self.assertIn(f"tempo_audit.py {DIR} --head {HEAD} --base {BASE}", text)
        self.assertIn("--docs-update off", text)
        self.assertNotIn("--order-check", text)
        self.assertNotIn("--docs-local", text)
        st, fx = self.passed([(f"audit:{H7}", "pass")])
        self.assertIn("qa-r1.md PASS --to SHIP", self.step(st, fx, "RUN qa-pass"))
        st, fx = self.passed([(f"audit:{H7}", "fix")])
        self.step(st, fx, "RUN audit")

    def test_audit_flags(self):
        st, fx = self.passed(ship={"docs_update": True, "docs_local": True, "docs_home": "/h"},
                             limits={"order_check": True, "narrow_fix_lines": 50})
        st["judgements"][f"docs-status:r1.1@{H7}"] = {"choice": "none"}
        text = self.step(st, fx, "RUN audit")
        self.assertIn("--order-check", text)
        self.assertIn("--docs-local", text)
        self.assertNotIn("--docs-update off", text)

    def test_ask_gate_and_audit(self):
        st, fx = self.passed([(f"audit:{H7}", "stop")])
        text = self.step(st, fx, "ASK audit")
        self.assertIn("AUDIT answered ->", text)
        self.step(st, {**fx, "decided": {"AUDIT": ans(40)}}, "RUN audit")
        st, fx = self.passed([(f"audit:{H7}", "high")], findings=found())
        self.step(st, fx, "ASK gate-pr")
        fx["decided"] = {"GATE-PR": ans(40)}
        self.step(st, fx, "JUDGE gate-pr")
        for choice, action in (("ship", "RUN audit"), ("round", "RUN gate-round"), ("stop", "RUN gate-stop")):
            st2, fx2 = self.passed([(f"audit:{H7}", "high"), ("gate-pr:r1", choice)], findings=found(),
                                   decided={"GATE-PR": ans(40)})
            fx2["judged"]["gate-pr:r1"] = 41
            text = self.step(st2, fx2, action)
            if choice == "round":
                self.assertIn("--review-limit 3", text)
                self.assertIn("findings-r1.md FAIL --to BUILD", text)

    def test_the_gate_round_logs_the_file_that_holds_the_high(self):
        st, fx = self.passed([(f"audit:{H7}", "high"), ("gate-pr:r1", "round")], findings=found(),
                             decided={"GATE-PR": ans(40)})
        fx["judged"]["gate-pr:r1"] = 41
        fx["extra"] = {**fx["extra"], "high_files": ["findings-qa-0.md", "findings-qa-1.md"]}
        text = self.step(st, fx, "RUN gate-round")
        self.assertIn("REVIEW findings-qa-1.md FAIL --to BUILD", text)
        fx["extra"]["high_files"] = []
        self.assertIn("REVIEW findings-r1.md FAIL --to BUILD", self.step(st, fx, "RUN gate-round"))
        fx["extra"]["high_files"] = None
        self.assertEqual(self.ask(st, fx)[0], "READ unplaced")
        t = fb.Task(st, {**fx, "extra": {**fx["extra"], "high_files": []}})
        self.assertEqual(fr.gate_round(t)[0], "RUN gate-round")

    def test_docs_status_starts_qa_beside_it(self):
        fx = facts(ship=self.DOCS)
        text = self.step(state("QA"), fx, "RUN docs-status")
        self.assertIn("tempo_docs.py status", text)
        self.assertIn("--role qa", text)
        self.assertIn(f"docs-status:r1.1@{H7}", text)
        # with a report that holds, no QA is started
        text = self.step(state("QA"), {**fx, "qa": report()}, "RUN docs-status")
        self.assertNotIn("--role qa", text)

    def test_delivery_no_second_qa_and_no_third_delivery(self):
        judged = [(f"docs-status:r1.1@{H7}", "owed"), (f"audit:{H7}", "pass")]
        st, fx = self.passed(judged, ship=self.DOCS)
        text = self.step(st, fx, "AGENT docs-check")
        self.assertIn("review/docs-delivery-1-<k>.md", text)
        fx["docs_checks"] = {"docs-delivery-1-1.md": False}
        text = self.step(st, fx, "RUN docs-deliver")
        self.assertIn("docs-deliver:r1.1", text)
        self.assertIn("review/docs-delivery-1-1.md", text)
        # the delivery made a commit: the report holds, one more status, no QA
        new = "a" * 40
        judged.append(("docs-deliver:r1.1", "ok"))
        st, fx = self.passed(judged, ship=self.DOCS, git={"task_head": new, "orders": {}},
                             docs_checks={"docs-delivery-1-1.md": True})
        text = self.step(st, fx, "RUN docs-status")
        self.assertIn(f"docs-status:r1.2@{new[:7]}", text)
        self.assertNotIn("--role qa", text)
        judged.append((f"docs-status:r1.2@{new[:7]}", "owed"))
        st, fx = self.passed(judged, ship=self.DOCS, git={"task_head": new, "orders": {}},
                             docs_checks={"docs-delivery-1-1.md": True})
        self.assertIn("review/docs-delivery-2-<k>.md", self.step(st, fx, "AGENT docs-check"))
        judged.append(("docs-deliver:r1.2", "ok"))
        st, fx = self.passed(judged, ship=self.DOCS, git={"task_head": "b" * 40, "orders": {}},
                             docs_checks={"docs-delivery-2-1.md": False})
        self.step(st, fx, "RUN qa-pass")

    def test_an_older_check_file_does_not_block_the_new_check(self):
        code = f"docs-status:r2.1@{H7}"
        old = [run("review/docs-delivery-1-1.md", 10, 12, "reviewer-docs-1-1")]
        fx = facts(ship=self.DOCS, docs_checks={"docs-delivery-1-1.md": False}, runs=old, judged={code: 30},
                   log=[log("QA", "qa-r1.md", "FAIL", "BUILD", 15)])
        st = state("QA", qa=1, judged=[(code, "owed")])
        text = self.step(st, fx, "AGENT qa")
        self.assertIn("review/docs-delivery-2-<k>.md", text)
        self.assertIn("docs-delivery-1-1.md", text)  # the older file is named, to be set aside
        self.assertIn(f"void/{H7}", text)
        self.assertIn(f"judge {DIR} {code} <none>", text)
        # after the PASS the new check comes before the delivery
        st = state("QA", qa=1, judged=[(code, "owed"), (f"audit:{H7}", "pass")])
        fx.update(qa=report(2), judged={code: 30, f"audit:{H7}": 40}, runs=[*old, run("qa-r2.md", 32, 35)])
        self.step(st, fx, "AGENT docs-check")
        fx["runs"].append(run("review/docs-delivery-2-1.md", 41, 42, "reviewer-docs-2-1"))
        fx["docs_checks"]["docs-delivery-2-1.md"] = False
        self.step(st, fx, "RUN docs-deliver")

    def test_fallback_and_notes(self):
        judged = [(f"docs-status:r1.1@{H7}", "none"), (f"audit:{H7}", "pass")]
        st, fx = self.passed(judged, ship=self.DOCS)
        fx["qa"] = report(notes=["README names a removed flag"])
        self.step(st, fx, "AGENT docs-fix")
        for choice in ("done", "left"):
            st2, fx2 = self.passed([*judged, ("docs-fix:r1", choice)], ship=self.DOCS)
            fx2["qa"] = fx["qa"]
            self.step(st2, fx2, "RUN qa-pass")
        st, fx = self.passed([*judged, ("docs-deliver:r1.1", "fallback"), (f"docs-status:r1.2@{H7}", "none")],
                             ship=self.DOCS)
        self.step(st, fx, "AGENT docs-fix")


class Void(Base):
    RUNNING = {"q1": agent("qa", "qa-r1.md"), "d1": agent("reviewer-docs-1-1", "review/docs-delivery-1-1.md")}

    def test_stop_qa(self):
        for stage in ("REVIEW", "QA"):
            for f in (found(blocking=1), found(rulings=("UNDO, x",))):
                st = state(stage, agents=self.RUNNING)
                answer = self.ask(st, facts(findings=f), fr.BESIDE)
                self.assertEqual(answer[0], "RUN stop-qa")
                text = " ".join([*answer[1], answer[2]])
                for part in ("q1", "d1", f"{DIR}/void/{H7}", "teardown --task", "--services-only",
                             "/wt/T-001-qa"):
                    self.assertIn(part, text)

    def test_not_past_the_hard_stop(self):
        st = state("QA", n=4, agents=self.RUNNING)
        fx = facts(findings=found(4, blocking=1),
                   bumps={"review": {"count": 4, "refused": 2, "position": 20}, "ci": {}})
        answer = self.ask(st, fx, fr.BESIDE)
        self.assertNotEqual(answer and answer[0], "RUN stop-qa")

    def test_beside_the_qa_agent(self):
        st = state("QA", agents={"q1": agent("qa", "qa-r1.md")})
        fx = facts(ship=AfterQa.DOCS)
        self.assertEqual(self.ask(st, fx, fr.BESIDE)[0], "RUN docs-status")
        st = state("QA", agents=st["agents"], judged=[(f"docs-status:r1.1@{H7}", "owed")])
        self.assertEqual(self.ask(st, fx, fr.BESIDE)[0], "AGENT docs-check")
        self.assertIsNone(self.ask(state("QA", agents=self.RUNNING), facts(), fr.BESIDE))


class Undone(Base):
    """A ruling that became UNDO, or a blocking finding, sends a task at QA back to BUILD (3.11)."""

    UNDO = staticmethod(lambda: found(rulings=("UNDO, fix x",)))

    def back(self, st, fx):
        text = self.step(st, fx, "RUN review-fail")
        self.assertIn("REVIEW findings-r1.md FAIL --to BUILD", text)
        self.assertEqual(self.ask(st, fx), self.ask(st, fx))

    def test_whatever_the_report_and_the_audit_say(self):
        passed_to_qa = [log("REVIEW", "findings-r1.md", "PASS", "QA", 7)]
        self.back(state("QA"), facts(findings=self.UNDO(), log=passed_to_qa))
        self.back(state("QA"), facts(findings=self.UNDO(), qa=report(), log=passed_to_qa))
        self.back(state("QA", judged=[(f"audit:{H7}", "pass")]),
                  facts(findings=self.UNDO(), qa=report(), judged={f"audit:{H7}": 3}))
        self.back(state("QA"), facts(findings=found(blocking=1), criteria={"live": 0, "none": 1}))

    def test_the_answer_once_the_voided_agents_are_gone(self):
        st = state("QA", agents=Void.RUNNING)
        fx = facts(findings=self.UNDO())
        self.assertEqual(self.ask(st, fx, fr.BESIDE)[0], "RUN stop-qa")
        self.back(state("QA"), fx)

    def test_reading_kept_goes_on_until_an_undo(self):
        judged = [("reading:r1", "keep")]
        fx = facts(findings=found(blocking=1, reading=1), judged={"reading:r1": 3},
                   log=[log("REVIEW", "findings-r1.md", "FAIL", "QA", 7)])
        self.step(state("QA", judged=judged), fx, "AGENT qa")
        fx["findings"] = found(blocking=1, reading=1, rulings=("UNDO, x",))
        self.back(state("QA", judged=judged), fx)

    def test_the_hard_stop_goes_on(self):
        fx = facts(findings=found(4, blocking=1),
                   bumps={"review": {"count": 4, "refused": 2, "position": 20}, "ci": {}})
        self.step(state("QA", n=4), fx, "AGENT qa")
        # an older TEMPO's: logged FAIL to QA, with no reading judged
        older = facts(findings=found(blocking=1), log=[log("REVIEW", "findings-r1.md", "FAIL", "QA", 7)])
        self.step(state("QA"), older, "AGENT qa")
        st = state("QA", agents=Void.RUNNING)
        self.assertNotEqual((self.ask(st, older, fr.BESIDE) or ("",))[0], "RUN stop-qa")

    def test_clean_findings_start_as_before(self):
        self.step(state("QA"), facts(findings=found(rulings=("KEEP",))), "AGENT qa")
        self.step(state("QA"), facts(findings=found(), criteria={"live": 0, "none": 1}), "RUN criteria")
        self.step(state(), facts(findings=self.UNDO()), "RUN review-fail")


class Accepted(Base):
    """A report whose check 3 Jorge accepted at the head's tree counts as PASS (spec 4.4)."""

    def road(self, qa_report, qa=0, **over):
        st = state("QA", qa=qa)
        fx = facts(qa=qa_report, **over)
        text = self.step(st, fx, "RUN audit")
        self.assertIn(f"--head {HEAD}", text)
        st = state("QA", qa=qa, judged=[(f"audit:{H7}", "pass")])
        text = self.step(st, {**fx, "judged": {f"audit:{H7}": 30}}, "RUN qa-pass")
        self.assertIn(f"{qa_report['file']} {qa_report['result']} --to SHIP", text)

    def test_every_report_that_is_accepted(self):
        blocked = [("AC-2", "ENVIRONMENT")]
        other = "d" * 40
        cases = [report(result="FAIL", failed=["AC-1"], accepted=True),
                 report(result="FAIL", blocked=blocked, accepted=True, position=12),
                 report(result="FAIL", blocked=[("AC-2", "LEFT")], accepted=True),
                 {**report(accepted=True, holds=False), "head": other}]
        for qa_report in cases:
            with self.subTest(qa_report["result"], blocked=qa_report["blocked"]):
                self.road(qa_report)
        self.road(report(3, "FAIL", ["AC-1"], accepted=True), qa=2)  # at the limit too
        self.road(report(result="FAIL", blocked=blocked, accepted=True, position=12), runs=[run("qa-r1.md", 10, 12)],
                  decided={"MISSING-SOURCE": ans(20)})

    def test_with_no_accept_as_before(self):
        for qa_report, action in ((report(result="FAIL", failed=["AC-1"]), "RUN qa-fail"),
                                  (report(result="FAIL", blocked=[("AC-2", "ENVIRONMENT")]), "ASK missing-source"),
                                  (report(result="FAIL", blocked=[("AC-2", "LEFT")]), "AGENT qa"),
                                  (report(holds=False), "AGENT qa")):
            self.step(state("QA"), facts(qa=qa_report), action)
        self.assertEqual(self.ask(state("QA"), facts(qa={**report(), "accepted": None}))[0], "READ unplaced")

    def test_a_finding_still_comes_first_and_no_report_is_qa(self):
        for findings in (found(blocking=1), found(rulings=("UNDO, x",))):
            self.step(state("QA"), facts(qa=report(accepted=True), findings=findings), "RUN review-fail")
        self.step(state("QA"), facts(), "AGENT qa")  # an accept with no report

    def test_no_sensitive_call_for_an_accepted_report(self):
        fx = facts(qa=report(accepted=True), review=review(sensitive={"full": "DELETE a.py", "narrow": ""}))
        self.step(state("QA"), fx, "RUN audit")


class Gate(Base):
    """The round Jorge gives at GATE-PR (spec 8)."""

    def at(self, judged=(), **over):
        st = state("QA", judged=[(f"audit:{H7}", "high"), *judged])
        fx = facts(qa=report(), findings=found(), judged={f"audit:{H7}": 30, **{code: 41 for code, _ in judged}})
        fx.update(over)
        return st, fx

    def test_asked_answered_and_ruled(self):
        st, fx = self.at()
        self.step(st, fx, "ASK gate-pr")
        self.step(st, fx, "ASK gate-pr")  # no answer, or a killed session
        st, fx = self.at(decided={"GATE-PR": ans(40)})
        self.step(st, fx, "JUDGE gate-pr")
        st, fx = self.at([("gate-pr:r1", "ship")], decided={"GATE-PR": ans(50)})  # a ruling older than the answer
        self.step(st, fx, "JUDGE gate-pr")
        for choice, action in (("ship", "RUN audit"), ("stop", "RUN gate-stop"), ("round", "RUN gate-round")):
            st, fx = self.at([("gate-pr:r1", choice)], decided={"GATE-PR": ans(40)})
            self.step(st, fx, action)

    def test_the_limit_never_goes_down_and_the_log_names_the_file(self):
        for count, limit in ((1, 3), (4, 5)):
            st = state("QA", n=count, judged=[(f"audit:{H7}", "high"), (f"gate-pr:r{count}", "round")])
            fx = facts(qa=report(), findings=found(count), decided={"GATE-PR": ans(40)},
                       judged={f"audit:{H7}": 30, f"gate-pr:r{count}": 41})
            text = self.step(st, fx, "RUN gate-round")
            self.assertIn(f"--review-limit {limit}", text)
            self.assertIn(f"findings-r{count}.md FAIL --to BUILD", text)
        # killed between the limit and the log: the same step again
        st = state("QA", judged=[(f"audit:{H7}", "high"), ("gate-pr:r1", "round")])
        st["counters"]["review_limit"] = 3
        _, fx = self.at([("gate-pr:r1", "round")], decided={"GATE-PR": ans(40)})
        fx["extra"] = {**fx["extra"], "high_files": ["findings-qa-0.md", "findings-ci-1-review.md"]}
        self.assertIn("findings-ci-1-review.md FAIL --to BUILD", self.step(st, fx, "RUN gate-round"))
        fx["extra"]["high_files"] = None
        self.assertIn("extra.high_files", self.ask(st, fx)[3])

    def test_sent_back_from_the_hard_stop_it_is_not_the_hard_stop(self):
        def bumps(refused):
            return {"review": {"count": 4, "refused": refused, "position": 20}, "ci": {}}

        sent = [log("REVIEW", "findings-r4.md", "FAIL", "BUILD", 45)]
        for st, refused in ((state(n=4), 2), (state(n=4, judged=[("fix-chain:r4", "ship")]), 0)):
            with self.subTest(refused=refused):
                fx = {"findings": found(4, blocking=1), "bumps": bumps(refused), "judged": {"fix-chain:r4": 9}}
                self.other(st, facts(**fx), "RUN count-round")  # the Hard stop
                st["counters"]["review_limit"] = 5  # what gate_round set
                self.step(st, facts(**fx, log=sent), "RUN count-round")

    def test_sent_back_from_ci_wait(self):
        st = state("CI-WAIT", judged=[(f"ship-audit:{H7}", "high"), ("gate-pr:r1", "round")])
        fx = facts(findings=found(), extra={**facts()["extra"], "high_files": ["findings-ci-1-review.md"]},
                   ci={"open": {"number": 1, "position": 30}, "files": []})
        answer = fr.gate_round(fb.Task(st, fx))
        self.assertIn(f"log {DIR} REVIEW findings-ci-1-review.md FAIL --to BUILD", answer[2])

    def test_the_round_after_a_ci_review_file_was_logged_is_full(self):
        name = "findings-ci-1-review.md"
        fx = facts(review=review(prev_head=PREV, fix_lines=1), findings=found(1),
                   files=frozenset(("task.md", "spec.md", name)), log=[log("REVIEW", name, "FAIL", "BUILD", 9)])
        text = self.step(state(n=2), fx, "AGENT reviewers")
        self.assertIn("kind=FULL", text)
        self.assertEqual(text.count(f"--input {DIR}/{name}"), 3)


class Gathered(test_facts.Base):
    """The writer of a QA report, with the facts that tempo_facts.gather reads (spec 8, QA round M)."""

    git = test_facts.Later.git
    commit = test_facts.Later.commit

    def setUp(self):
        super().setUp()
        self.docs = {"update": False, "home_local": False, "home": "", "home_abs": ""}
        self.config.update({"limits": {"order_check": False, "narrow_fix_lines": 50},
                            "git": {"worktree_root": ".tempo/worktrees"}, "pr": {}, "distill": {}})
        self.git("init", "-q", "-b", "main")
        self.base = self.commit({"app.py": "x = 1\n"})
        self.git("checkout", "-q", "-b", "feat/x")
        self.head = self.commit({"app.py": "import os\nos.remove('x')\n"})
        self.now = int(time.time())

    def cfg(self, repo, *args):
        return json.dumps(self.docs) if args[0] == "docs" else super().cfg(repo, *args)

    def event(self, ago, **fields):
        at = dt.datetime.fromtimestamp(self.now - ago, dt.timezone.utc).isoformat(timespec="seconds")
        return {**fields, "at": at}

    def agent(self, ago, action):
        return self.event(ago, ev="agent", action=action, id="q", label="qa", output="qa-r3.md")

    def answer(self, d, events, result, line, written):
        path = self.write(d, "qa-r3.md", f"# QA\n\n## 1 Scope\n- Branch: feat/x at {self.head}\n\n## 3 Criteria "
                          f"results\n- AC-2: {line}. Method: TEST (guard). Observed: x.\n\n## 6 Result\n{result}\n")
        os.utime(path, (self.now - written, self.now - written))
        stored = tempo_state.read_stored(d)
        facts_ = tempo_facts.gather(stored, d)
        facts_.update(dir=d.as_posix(), label=d.name, scripts=SCRIPTS, skill=SKILL, held={}, ready=[])
        return fr.STAGES["QA"](stored, facts_)

    def round_3(self, events, **extra):
        counters = {"review": 1, "review_limit": 3, "review_extensions": 1, "qa": 2, "qa_limit": 3}
        d = self.task(stage="QA", events=events, base_commit=self.base, flow_rules=3, lane="M", **extra)
        stored = tempo_state.read_stored(d)
        return state_seed.seed_task(self.root, "T-001", {**stored, "counters": {**stored["counters"], **counters}})

    def test_a_script_fail_after_a_drop_is_asked_about(self):
        events = [self.agent(900, "start"), self.agent(800, "done"),
                  self.event(700, ev="wait", file="esc-1.md"), self.event(600, ev="wait", clear=True),
                  self.event(500, ev="judge", code="loop-limit:qa3", choice="drop"),
                  self.event(400, ev="run", label="criteria", id="r", dir="/nowhere")]
        d = self.round_3(events, judgements={"loop-limit:qa3": {"choice": "drop"}})
        self.write(d, "esc-1.md", "# E\n\n## 2 Kind\nLOOP-LIMIT\n\n## 6 Answer\ndrop AC-1\n")
        got = self.answer(d, events, "FAIL", "FAIL", 300)
        self.assertEqual(got[0], "ASK loop-limit", got)

    def test_a_script_pass_after_a_stopped_agent_still_owes_the_sensitive_call(self):
        events = [self.agent(900, "start"), self.agent(800, "done"),
                  self.event(400, ev="run", label="criteria", id="r", dir="/nowhere")]
        d = self.round_3(events)
        got = self.answer(d, events, "PASS", "PASS", 300)
        self.assertEqual(got[0], "AGENT qa", got)


class Shape(Base):
    def test_a_second_run_gives_the_same_answer_and_changes_nothing(self):
        for st, fx in ((state(), facts()), (state("QA"), facts()),
                       (state(), facts(findings=found(blocking=1, rulings=("",))))):
            before = copy.deepcopy((st, fx))
            self.assertEqual(self.ask(st, fx), self.ask(st, fx))
            self.assertEqual((st, fx), before)

    def test_a_later_counted_round_ends_the_hard_stop(self):
        fx = facts(bumps={"review": {"count": 5, "refused": 0, "position": 40}, "ci": {}})
        self.step(state(n=5), fx, "AGENT reviewers")

    def test_every_needed_fact_unknown_is_unplaced(self):
        for stage, names in fr.NEEDS.items():
            for name in names:
                answer = self.ask(state(stage), facts(**{name: None}))
                self.assertEqual(answer[0], "READ unplaced", (stage, name))
                self.assertIsNone(self.ask(state(stage), facts(**{name: None}), fr.BESIDE))

    def test_a_value_inside_a_fact_unknown_is_unplaced(self):
        for st, fx in ((state(), facts(review=review(raw=None))),
                       (state("QA"), facts(criteria={"live": None, "none": None})),
                       (state("QA"), facts(qa=report(holds=None)))):
            self.assertEqual(self.ask(st, fx)[0], "READ unplaced")

    def test_ledger(self):
        self.assertEqual(set(fr.STAGES), {"REVIEW", "QA"})
        self.assertEqual(set(fr.BESIDE), {"REVIEW", "QA"})
        self.assertTrue(fr.RULES)
        for number, rule in fr.RULES.items():
            self.assertIn(rule.kind, ("CHECK", "PRINT", "JUDGE"), number)
            module, function = rule.where.split(".")
            self.assertEqual(module, "tempo_flow_review")
            self.assertTrue(callable(getattr(fr, function)), rule.where)
        self.assertFalse(set(fr.RULES) & set(fb.RULES))

    def test_the_audit_is_shared(self):
        t = fb.Task(state("SHIP"), facts(qa=report()))
        self.assertIn(f"ship-audit:{H7}", " ".join([*fr.audit(t, "ship-audit")[1], fr.audit(t, "ship-audit")[2]]))
        self.assertIsNone(fr.ask_audit(t, "ship-audit"))
        t = fb.Task(state("SHIP", judged=[(f"ship-audit:{H7}", "stop")]),
                    facts(qa=report(), judged={f"ship-audit:{H7}": 3}))
        self.assertIsNone(fr.audit(t, "ship-audit"))
        self.assertEqual(fr.ask_audit(t, "ship-audit")[0], "ASK audit")

    def test_judge_choices_are_known(self):
        for code in ("loop-limit", "fix-chain", "reading", "gate-pr", "docs-fix", "audit"):
            self.assertIn(code, tempo_say.JUDGES)


if __name__ == "__main__":
    unittest.main()
