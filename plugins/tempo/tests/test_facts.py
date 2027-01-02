"""Tests for tempo_say.py, the helpers the engine's stage rules share, and tempo_facts.py, which gathers what they
read and writes nothing.

Run: python3 plugins/tempo/tests/run_tests.py test_facts
"""
import datetime as dt
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_facts  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_say  # noqa: E402
import tempo_state  # noqa: E402

KEYS = {"files", "card", "repro", "spec", "split", "orders", "reports", "precheck", "order_checks", "decided", "runs",
        "log", "holds", "fix_round", "limits", "git", "integration", "integrate_run", "sync_due", "names", "judged",
        "ship", "review", "extra", "bumps", "findings", "qa", "criteria", "docs_checks", "pr_md", "prs", "ci",
        "subjects", "parent_watch", "open_stop", "gates"}

CARD = """# Task Card: T-001
Lane: M · Issued by: orchestrator

## 3 Classification
- Type: BUG-FEEDBACK
- Size: M
- Critical: YES, with a reason

## 6 Questions for Jorge
- Q-1: which one? Options: (a) x (b) y. Recommended: a, because z.
"""

REPRO = """# Repro and Root Cause: T-001

## 2 Reproduction
- Result: REPRODUCED
- Test file: `tests/test_x.py`
- Test name: X.test_y
- Commit: 1234abc
- Test blob: 5678def
- Test source: NIL (not Python)

## 4 Root cause
- Why: a wrong index

## 6 Behaviour change
NIL
"""

SPEC = """# Spec: T-001

## 1 Assumptions and open decisions
- D-1: x? Options: (a) y (b) z. Recommended: a, because b. Critical: NO.
- D-2: q? Recommended: a. Critical: NO.

## 4 Design
- SIBLING: the other screen

## 8 State model
NIL: no retries
"""

WO1 = """# Work Order: T-001 / WO-01
Lane: M · Depends on: NIL · Worktree: TBD · Branch: TBD

## 2 Acceptance criteria
- Assumptions: D-1 COSTLY: DATA
- [AC-1] x

## 3 Scope
- IN: `src/a.py`, `tests/test_a.py`
- OUT: `src/b.py`
"""

WO2 = """# Work Order: T-001 / WO-02
Lane: M · Depends on: WO-01 (start), WO-03 (order) · Worktree: TBD · Branch: TBD

## 2 Acceptance criteria
- Assumptions: NIL

## 3 Scope
- IN: `src/b.py`
"""

REPORT = """# Work Report: T-001 / WO-01

## 1 Summary
- Result: BLOCKED

## 5 Deviations
- MECHANICAL §3: a helper
- CUT §2: part
- F-1: fixed in src/a.py:1, test NIL
"""

RAW = """# Raw Findings: T-001

## 2 Candidate findings
### C-1: HIGH · `a.py:1`
- Problem: x
### C-2: LOW · `a.py:2`
- Problem: y
### C-3: MEDIUM · `a.py:3`
- Problem: z
"""


def integration(result, head, returned="- NIL", line=""):
    run = f"- `true`: exit 0, run r1, TREE {head} clean AT /x\n" if head else ""
    branch = f"## 1 Branch\n- Head: {line}\n\n" if line else ""
    return f"# Integration Report: T-001\n\n{branch}## 4 Verification\n{run}\n## 5 Result\n{result}\n\n## 6 Returned to build\n{returned}\n"


FINDINGS = """# Findings: T-001 / R1

## 2 Confirmed findings
### F-1: MEDIUM · `src/a.py:3` · Lens: spec · Owner: WO-01
- Problem: a thing. NIL
- Fix kind: LOCAL
- Blocking: yes. Breaks: CODE. Can't wait: it is wrong
### F-2: HIGH · `src/b.py:3` · Lens: correctness · Owner: WO-02
- Problem: another. NIL
- Fix kind: LOCAL
- Blocking: yes. Breaks: CODE. Can't wait: it is wrong
### F-3: LOW · `src/c.py:3` · Lens: spec · Owner: WO-03
- Problem: a nit. NIL
- Fix kind: LOCAL
- Blocking: no. Breaks: NIL. Can't wait: NIL

## 5 Left open
- SET ASIDE (spec): "x": read as y. Ruling: KEEP
- SET ASIDE (spec): in `src/c.py`: read as z. Ruling: UNDO, do it the other way
"""


LIMITS = ("max_parallel_builders", "order_check", "review_rounds", "narrow_fix_lines", "qa_rounds", "ci_rounds")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = self.tmp / "cache"
        state_seed.use(self, self.cache)
        self.repo = self.tmp / "repo"
        self.root = self.repo / ".tempo"
        self.root.mkdir(parents=True)
        self.config = {"limits": {"max_parallel_builders": 2, "order_check": False},
                       "worktree": {"link": ["node_modules"], "copy": [".env"]},
                       "git": {"worktree_root": ".tempo/worktrees"}}
        self.due = "SYNC: OFF (x)"
        self.calls = []
        patch = mock.patch.object(tempo_procs, "cfg", self.cfg)
        patch.start()
        self.addCleanup(patch.stop)

    def cfg(self, repo, *args):
        self.calls.append(args[0])
        if args[0] == "resolve":
            if self.config is None:
                raise subprocess.CalledProcessError(1, "cfg")
            return json.dumps({"config": self.config})
        if self.due is None:
            raise subprocess.CalledProcessError(1, "cfg")
        return self.due

    def task(self, stage="BUILD", events=(), tid="T-001", **extra):
        state = {**tempo_state.new_state(tid, "FEATURE", "a change", "main", "abc1234", "feat/x"), "stage": stage,
                 **extra}
        return state_seed.seed_task(self.root, tid, state, events=events)

    def write(self, d, name, text):
        path = d / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def gather(self, d):
        return tempo_facts.gather(tempo_state.read_stored(d), d)


class Files(Base):
    def test_every_key_is_present_and_absent_things_have_their_own_value(self):
        got = self.gather(self.task())
        self.assertEqual(set(got), KEYS)
        for key in ("card", "repro", "spec", "orders", "reports", "precheck", "order_checks", "decided", "integration",
                    "integrate_run", "fix_round"):
            self.assertEqual(got[key], {}, key)
        for key in ("split", "runs", "log", "holds"):
            self.assertEqual(got[key], [], key)
        self.assertEqual(got["judged"], {})
        self.assertEqual((got["open_stop"], got["gates"]), ({}, {}))
        self.assertEqual(got["files"], frozenset({".task"}))

    def test_a_folder_that_is_not_there_holds_no_file(self):
        self.assertEqual(tempo_facts.gather({}, self.root / "T-404")["files"], frozenset())

    def test_each_artifact(self):
        d = self.task()
        for name, text in (("task.md", CARD), ("repro.md", REPRO), ("spec.md", SPEC), ("wo-01.md", WO1),
                           ("wo-02.md", WO2), ("report-01.md", REPORT), ("review/spec-precheck.md", RAW),
                           ("review/order-01.md", RAW)):
            self.write(d, name, text)
        got = self.gather(d)
        self.assertIn("review/order-01.md", got["files"])
        self.assertEqual(got["card"], {"type": "BUG", "feedback": True, "lane": "M", "critical": True,
                                       "questions": ["Q-1: which one? Options: (a) x (b) y. Recommended: a, because z."],
                                       "fast_author": True})
        self.assertEqual(got["repro"], {"result": "REPRODUCED", "behaviour_change": False, "root_cause": True,
                                        "commit": "1234abc", "file": "tests/test_x.py", "name": "X.test_y",
                                        "source": "", "blob": "5678def"})
        self.assertEqual(got["spec"], {"open_decisions": 2, "state_model": False, "sibling": True})
        self.assertEqual(got["orders"], {
            "WO-01": {"depends": [], "files": ["src/a.py", "tests/test_a.py"], "costly": True},
            "WO-02": {"depends": [("WO-01", "start"), ("WO-03", "order")], "files": ["src/b.py"], "costly": False}})
        self.assertEqual(got["reports"], {"WO-01": {"result": "BLOCKED", "deviations": [
            ("MECHANICAL", "§3: a helper"), ("CUT", "§2: part")]}})
        self.assertEqual(got["precheck"], {"blocking": 2})
        self.assertEqual(got["order_checks"], {"WO-01": {"blocking": 2}})

    def test_slices(self):
        d = self.task()
        one = self.root / "T-001-s1"
        self.write(one, "wo-01.md", WO2.replace("WO-03 (order)", "WO-03"))
        self.write(one, "report-01.md", REPORT)
        self.assertEqual(self.gather(d)["split"], [])  # no plan.md: nothing was split
        self.write(d, "plan.md", "# Plan\n")
        got = self.gather(d)
        self.assertEqual(got["split"], [one.as_posix()])
        self.assertEqual(got["orders"]["S-1/WO-01"]["depends"], [("S-1/WO-01", "start"), ("S-1/WO-03", "order")])
        self.assertIn("S-1/WO-01", got["reports"])

    def test_a_file_that_does_not_parse_is_unknown_for_its_key_only(self):
        d = self.task()
        for name in ("task.md", "repro.md", "spec.md", "wo-01.md", "report-01.md", "review/spec-precheck.md",
                     "review/order-01.md", "integration.md"):
            self.write(d, name, "# nothing of the template\n")
        got = self.gather(d)
        for key in ("card", "repro", "spec", "orders", "reports", "precheck", "order_checks", "integration"):
            self.assertIsNone(got[key], key)
        self.assertEqual(got["log"], [])
        (d / "task.md").write_bytes(b"\xff\xfe\x00")
        self.assertIsNone(self.gather(d)["card"])


class Events(Base):
    def test_log_holds_and_runs(self):
        d = self.task(events=[
            {"ev": "agent", "action": "start", "id": "a1", "label": "builder-01", "output": "report-01.md"},
            {"ev": "agent", "action": "start", "id": "a2", "label": "builder-02", "output": "report-02.md"},
            {"ev": "log", "stage": "BUILD", "artifact": "report-01.md", "result": "PASS", "closed": ["a1"]},
            {"ev": "bump", "counter": "review", "hold": True},
            {"ev": "bump", "counter": "review"}])
        got = self.gather(d)
        self.assertEqual(got["runs"], [
            {"label": "builder-01", "output": "report-01.md", "position": 0, "end": 2},
            {"label": "builder-02", "output": "report-02.md", "position": 1, "end": None}])
        self.assertEqual(got["log"], [{"stage": "BUILD", "artifact": "report-01.md", "result": "PASS", "to": None,
                                       "position": 2}])
        self.assertEqual(got["holds"], [3])

    def test_the_newest_answer_of_each_stop(self):
        d = self.task(events=[
            {"ev": "wait", "file": "task.md"}, {"ev": "wait", "clear": True},
            {"ev": "wait", "file": "esc-1.md"}, {"ev": "wait", "clear": True},
            {"ev": "decide", "kind": "gate-spec"}, {"ev": "wait", "file": "esc-2.md"},
            {"ev": "set", "explain": "off"}, {"ev": "decide", "accept_audit": "6", "hash": "abcdef1", "gate": "yes"}])
        self.write(d, "esc-1.md", "# E\n\n## 2 Kind\nNO-REPRO\n\n## 6 Answer\ngo\n")
        self.assertEqual(self.gather(d)["decided"], {
            "GATE-CLARIFY": {"position": 1, "by": "jorge"}, "NO-REPRO": {"position": 3, "by": "jorge"},
            "GATE-SPEC": {"position": 4, "by": "autopilot"}, "GATE-EXPLAIN": {"position": 6, "by": "jorge"},
            "AUDIT": {"position": 7, "by": "jorge"}})
        (d / "esc-1.md").unlink()
        self.assertIsNone(self.gather(d)["decided"])

    def test_a_cleared_pause_or_external_wait_answers_no_stop(self):
        for kind in ("pause", "external"):
            with self.subTest(kind):
                d = self.task(tid=f"T-{kind}", events=[
                    {"ev": "wait", "file": "spec.md", "kind": kind}, {"ev": "wait", "clear": True},
                    {"ev": "wait", "file": "task.md", "kind": kind}, {"ev": "wait", "file": "task.md"},
                    {"ev": "wait", "clear": True}])
                self.assertEqual(self.gather(d)["decided"], {})
        d = self.task(events=[{"ev": "wait", "file": "spec.md", "kind": "pause"}, {"ev": "wait", "clear": True},
                              {"ev": "wait", "file": "spec.md", "kind": "question"}, {"ev": "wait", "clear": True}])
        self.assertEqual(self.gather(d)["decided"], {"GATE-SPEC": {"position": 3, "by": "jorge"}})

    def test_events_that_cannot_be_read_are_unknown(self):
        d = self.task()
        with mock.patch.object(tempo_state, "stored_events", side_effect=tempo_state.StoreError("busy")):
            got = self.gather(d)
        for key in ("decided", "runs", "log", "holds", "fix_round", "integrate_run"):
            self.assertIsNone(got[key], key)
        self.assertEqual(got["card"], {})


class FixRound(Base):
    def entered(self, source, artifact, **extra):
        return self.task(events=[
            {"ev": "log", "stage": "HANDOFF", "artifact": "wo-01.md", "result": "PASS", "to": "BUILD",
             "state": "BUILD/RUNNING"},
            {"ev": "log", "stage": "BUILD", "artifact": "report-01.md", "result": "PASS", "to": "INTEGRATE",
             "state": "INTEGRATE/RUNNING"},
            {"ev": "log", "stage": source, "artifact": artifact, "result": "FAIL", "to": "BUILD",
             "state": "BUILD/RUNNING"},
            {"ev": "bump", "counter": "review", "hold": True, "state": "BUILD/RUNNING"}], **extra)

    def test_none_on_the_first_stay(self):
        d = self.task(events=[{"ev": "log", "stage": "HANDOFF", "artifact": "wo-01.md", "result": "PASS",
                               "to": "BUILD", "state": "BUILD/RUNNING"}])
        self.assertEqual(self.gather(d)["fix_round"], {})

    def test_from_the_integrate_it_reads_the_newest_report(self):
        d = self.entered("INTEGRATE", "integration.md")
        old = self.write(d, "integration.md", integration("FAIL", "a" * 40, "- WO-02: old"))
        os.utime(old, (1000, 1000))
        self.write(d, "integration-docs-1.md", integration("FAIL", "", "- WO-01: a test fails"))
        got = self.gather(d)
        self.assertIsInstance(got["integration"].pop("at"), float)
        self.assertEqual(got["integration"], {"file": "integration-docs-1.md", "result": "FAIL", "head": "",
                                              "returned": ["WO-01: a test fails"]})
        self.assertEqual(got["fix_round"], {"source": "INTEGRATE", "file": "integration-docs-1.md", "position": 2,
                                            "orders": {"WO-01": {"small": True, "what": ["a test fails"]}},
                                            "files": ["integration-docs-1.md"]})

    def test_an_integration_names_the_head_its_runs_were_on(self):
        d = self.task(stage="INTEGRATE")
        self.write(d, "integration.md", integration("PASS", "b" * 40))
        got = self.gather(d)["integration"]
        self.assertIsInstance(got.pop("at"), float)
        self.assertEqual(got, {"file": "integration.md", "result": "PASS",
                                                         "head": "b" * 40, "returned": []})

    def test_the_head_line_names_the_head_of_a_report_with_no_run(self):
        head = "c" * 40
        d = self.task(stage="INTEGRATE")
        self.write(d, "integration-docs-1.md", integration("PASS", "", line=head))
        self.assertEqual(self.gather(d)["integration"]["head"], head)

    def test_a_run_of_another_commit_leaves_the_head_unknown(self):
        d = self.task(stage="INTEGRATE")
        self.write(d, "integration.md", integration("PASS", "b" * 40, line="c" * 40))
        self.assertEqual(self.gather(d)["integration"]["head"], "")
        self.write(d, "integration.md", integration("PASS", "c" * 12, line="c" * 40))
        self.assertEqual(self.gather(d)["integration"]["head"], "c" * 40)

    def test_an_old_report_with_no_head_line_is_read_by_its_runs(self):
        d = self.task(stage="INTEGRATE")
        self.write(d, "integration.md", integration("PASS", "b" * 40))
        self.assertEqual(self.gather(d)["integration"]["head"], "b" * 40)
        self.write(d, "integration.md", integration("PASS", ""))
        self.assertEqual(self.gather(d)["integration"]["head"], "")

    def test_from_the_review(self):
        d = self.entered("REVIEW", "findings-r1.md")
        self.write(d, "findings-r1.md", FINDINGS)
        for n, name in ((1, "a"), (2, "b"), (3, "c")):
            self.write(d, f"wo-0{n}.md", WO1.replace("`src/a.py`, `tests/test_a.py`", f"`src/{name}.py`"))
        got = self.gather(d)["fix_round"]
        self.assertEqual(got["source"], "REVIEW")
        self.assertEqual({k: v["small"] for k, v in got["orders"].items()},
                         {"WO-01": True, "WO-02": False, "WO-03": True})
        self.assertIn("F-1", got["orders"]["WO-01"]["what"][0])
        self.assertIn("UNDO", got["orders"]["WO-03"]["what"][0])

    def test_from_qa(self):
        d = self.entered("QA", "qa-r1.md")
        self.write(d, "qa-r1.md", "# QA\n\n## 5 Failures returned to build\n- AC-1 to WO-02: a 500\n")
        self.assertEqual(self.gather(d)["fix_round"]["orders"], {"WO-02": {"small": False, "what": ["AC-1: a 500"]}})

    def test_orders_that_cannot_be_read_are_unknown(self):
        d = self.entered("QA", "qa-r1.md")
        got = self.gather(d)["fix_round"]
        self.assertEqual((got["source"], got["position"], got["orders"]), ("QA", 2, None))

    def test_a_reopened_task(self):
        d = self.task(events=[{"ev": "set", "stage": "DONE", "state": "DONE/DONE"},
                              {"ev": "set", "status": "RUNNING", "stage": "BUILD", "state": "BUILD/RUNNING"}])
        self.assertEqual(self.gather(d)["fix_round"],
                         {"source": "REOPEN", "file": "", "position": 1, "orders": None, "files": []})


class Config(Base):
    def test_the_config_gives_the_limits_at_the_late_stages_only(self):
        got = self.gather(self.task())
        self.assertEqual(got["limits"], {**dict.fromkeys(LIMITS), "max_parallel_builders": 2, "order_check": False})
        self.assertEqual(got["names"]["worktree_root"], ".tempo/worktrees")
        self.assertEqual((got["names"]["repo"], got["names"]["base_branch"], got["names"]["task_branch"]),
                         (self.repo.as_posix(), "main", "feat/x"))
        self.assertIn("tempo_config.py", got["names"]["cfg"])
        self.calls.clear()
        got = self.gather(self.task(stage="JOINT-QA", tid="T-002"))
        self.assertEqual(self.calls, [])
        self.assertEqual(got["limits"], dict.fromkeys(LIMITS))
        self.assertIsNone(got["names"]["worktree_root"])

    def test_a_config_that_cannot_be_read(self):
        self.config, self.due = None, None
        got = self.gather(self.task(stage="SPEC"))
        self.assertEqual(got["limits"], dict.fromkeys(LIMITS))
        self.assertIsNone(got["names"]["worktree_root"])
        self.assertIs(got["sync_due"], False)  # as the move to BUILD goes through today

    def test_the_sync_is_due_when_a_move_to_build_would_be_refused(self):
        d = self.task(stage="TRIAGE")
        self.due = "SYNC: DUE (x)"
        self.assertIs(self.gather(d)["sync_due"], True)
        self.assertEqual(self.calls, ["sync"])
        self.due = "SYNC: OFF (x)"
        self.assertIs(self.gather(d)["sync_due"], False)
        self.calls.clear()
        d = self.task(stage="TRIAGE", tid="T-002", synced={"start": {"at": "x"}})
        self.assertIs(self.gather(d)["sync_due"], False)
        self.assertEqual(self.calls, [])


class Git(Base):
    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def commit(self, files, message="c"):
        for name, text in files.items():
            self.write(self.repo, name, text)
            self.git("add", "-f", name)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.base = self.commit({"src/a.py": "1\n"})
        self.git("checkout", "-qb", "wo-1")
        self.head = self.commit({"src/a.py": "2\nsee WO-01 and T-001\n", "other.txt": "x\n", ".env": "x\n",
                                 "notes/esc-2.txt": "x\n"})
        self.git("checkout", "-q", "main")

    def built(self, **extra):
        d = self.task(base_commit=self.base, work_orders={"WO-01": {"branch": "wo-1"}, "WO-02": {"branch": "gone"}},
                      **extra)
        self.write(d, "wo-01.md", WO1)
        return d

    def test_an_order_and_a_task_branch_that_is_not_there(self):
        got = self.gather(self.built())["git"]
        self.assertEqual(got["task_head"], "")
        self.assertEqual(set(got["orders"]), {"WO-01"})
        order = got["orders"]["WO-01"]
        self.assertEqual((order["head"], order["start"], order["in_task"]), (self.head, self.base, False))
        self.assertEqual(order["outside"], ["notes/esc-2.txt", "other.txt"])
        self.assertEqual(order["keep_out"], [".env"])
        self.assertEqual(order["local_ids"], ["notes/esc-2.txt", "src/a.py:2: see WO-01 and T-001"])

    def test_an_order_in_the_task_branch(self):
        self.git("branch", "feat/x", "wo-1")
        got = self.gather(self.built())["git"]
        self.assertEqual(got["task_head"], self.head)
        self.assertIs(got["orders"]["WO-01"]["in_task"], True)

    def test_no_repo_is_unknown(self):
        shutil.rmtree(self.repo / ".git")
        self.assertIsNone(self.gather(self.built())["git"])

    def test_a_gather_changes_no_file_row_or_ref(self):
        d = self.built()
        self.write(d, "task.md", CARD)

        def seen():
            files = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.repo.rglob("*") if p.is_file()}
            with sqlite3.connect(self.cache / "tempo.db") as con:
                rows = list(con.iterdump())
            return files, rows, self.git("for-each-ref")

        before = seen()
        self.gather(d)
        self.assertEqual(seen(), before)


class IntegrateRun(Base):
    def run_of(self, rid, result=None, opts=None, label="integrate"):
        run = self.tmp / rid
        run.mkdir()
        if result:
            (run / "result.txt").write_text("x")
        if opts is not None:
            (run / "opts.json").write_text(json.dumps(opts))
        return {"ev": "run", "id": rid, "dir": str(run), "label": label}

    def test_the_newest_integrate_run_and_its_state(self):
        cases = (("ended", {"result": True}), ("running", {"opts": {"pid": os.getpid()}}),
                 ("running", {"opts": {}}), ("dead", {"opts": {"pid": 2 ** 22 + 5}}), ("dead", {}))
        for n, (status, how) in enumerate(cases):
            with self.subTest(status=status, how=how):
                d = self.task(stage="INTEGRATE", tid=f"T-{n}", events=[
                    self.run_of(f"old{n}", result=True), self.run_of(f"r{n}", **how),
                    self.run_of(f"other{n}", label="x")])
                self.assertEqual(self.gather(d)["integrate_run"],
                                 {"id": f"r{n}", "status": status, "position": 1, "started": None})


class Times(Base):
    def test_a_code_judged_twice_keeps_its_newest_position(self):
        d = self.task(events=[{"ev": "judge", "code": "scope:WO-01@abc1234", "choice": "fix"},
                              {"ev": "judge", "code": "integrate:abc1234", "choice": "agent"},
                              {"ev": "judge", "code": "scope:WO-01@abc1234", "choice": "pass"}])
        self.assertEqual(self.gather(d)["judged"], {"scope:WO-01@abc1234": 2, "integrate:abc1234": 1})

    def test_a_report_says_when_it_was_written(self):
        d = self.task(stage="INTEGRATE")
        report = self.write(d, "integration.md", "## 1 Branch\n\n## 5 Result\nPASS\n")
        os.utime(report, (1000, 1000))
        self.assertEqual(self.gather(d)["integration"]["at"], 1000.0)
        report.write_text("## 1 Branch\n\n## 5 Result\nFAIL\n", encoding="utf-8")
        self.assertGreater(self.gather(d)["integration"]["at"], 1000.0)

    def test_a_run_says_when_it_started_and_no_more_once_its_folder_is_gone(self):
        run = self.tmp / "r1"
        run.mkdir()
        (run / "opts.json").write_text(json.dumps({"pid": os.getpid(), "started": 1234.5}))
        d = self.task(stage="INTEGRATE", events=[{"ev": "run", "id": "r1", "dir": str(run), "label": "integrate"}])
        self.assertEqual(self.gather(d)["integrate_run"]["started"], 1234.5)
        shutil.rmtree(run)
        self.assertIsNone(self.gather(d)["integrate_run"]["started"])


RAW_HIGH = """# Raw Findings: T-001

## 1 Scope
- Kind: FULL

## 2 Candidate findings
### C-1: HIGH · `app.py:1`
- Problem: x
- Failure scenario: y
### C-2: HIGH · `app.py:2`
- Problem: z
- Failure scenario: w
"""

ROUND = """# Findings: T-001 / R{n}

## 1 Scope
- Round: {n} of 3. Kind: FULL
- Diff: {base}..{head}

## 2 Confirmed findings
### F-1: HIGH · `app.py:1` · Lens: spec · Owner: WO-01
- Problem: a thing. INTRODUCED BY r1 F-1
- Blocking: yes. Breaks: CODE. Can't wait: it is wrong
### F-2: MEDIUM · `app.py:2` · Lens: correctness · Owner: WO-01
- Problem: READING: the request says another thing. NIL
- Blocking: yes. Breaks: AC-1. Can't wait: it is wrong
### F-3: LOW · `app.py:3` · Lens: spec · Owner: WO-01
- Problem: a nit. NIL
- Blocking: no. Breaks: NIL. Can't wait: NIL

## 5 Left open
{left}

## 6 Result
- FAIL. It blocks.
- Introduced findings: 1. Areas: app.py
"""

QA_REPORT = """# QA Report: T-001 / R1

## 1 Scope
- Branch: feat/x at {head} (tree abc)

## 3 Criteria results
{lines}

## 6 Result
{result}

## 7 Docs
{docs}
"""


class Later(Base):
    """The facts of REVIEW, QA, SHIP and CI-WAIT."""

    def setUp(self):
        super().setUp()
        self.config.update({
            "limits": {"max_parallel_builders": 2, "order_check": True, "review_rounds": 3, "narrow_fix_lines": 40,
                       "qa_rounds": 4, "ci_rounds": 5},
            "pr": {"tool": "gh", "draft": True, "qa_comment": False, "base": "develop"},
            "git": {"worktree_root": ".tempo/worktrees", "fold_fixes": True, "base_branch": "main",
                    "delete_merged_local_branches": False, "work_order_branch": "tempo/{name}-wo-{nn}",
                    "repro_branch": "tempo/{name}-repro"},
            "distill": {"suggest_after": 7}})
        self.docs = {"update": True, "home_local": True, "home": ".tempo/docs", "home_abs": "/x/.tempo/docs"}
        self.git("init", "-q", "-b", "main")
        self.base = self.commit({"app.py": "x = 1\n"})
        self.git("checkout", "-q", "-b", "feat/x")
        self.head = self.commit({"app.py": "x = 2\n"})

    def cfg(self, repo, *args):
        if args[0] == "docs":
            if self.docs is None:
                raise subprocess.CalledProcessError(1, "cfg")
            return json.dumps(self.docs)
        return super().cfg(repo, *args)

    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def commit(self, files, message="c"):
        for name, text in files.items():
            self.write(self.repo, name, text)
            self.git("add", "-f", name)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def later(self, stage="REVIEW", events=(), tid="T-001", counters=None, **extra):
        d = self.task(stage=stage, events=events, tid=tid, base_commit=self.base, **extra)
        if counters:
            state = tempo_state.read_stored(d)
            state_seed.seed_task(self.root, tid, {**state, "counters": {**state["counters"], **counters}})
        return d

    def test_the_things_that_are_not_there_have_their_own_value(self):
        for n, stage in enumerate(("REVIEW", "QA", "SHIP", "CI-WAIT")):
            with self.subTest(stage):
                got = self.gather(self.later(stage, tid=f"T-00{n}"))
                self.assertEqual(set(got), KEYS)
                self.assertEqual((got["findings"], got["qa"], got["pr_md"], got["docs_checks"]), ({}, {}, {}, {}))
                self.assertEqual(got["criteria"], {"live": 0, "none": 0})
                self.assertEqual(got["prs"], [])
                self.assertEqual(got["bumps"], {"review": {}, "ci": {}})
                self.assertEqual(got["ci"], {"open": {}, "files": []})
                self.assertEqual((got["parent_watch"], got["subjects"]), ("", False))
                self.assertEqual(got["extra"], {"round": 0, "raw": {}, "file": "", "head": "", "high": 0, "open": 0,
                                               "high_files": []})

    def test_before_the_later_stages_nothing_later_is_read(self):
        got = self.gather(self.later("BUILD"))
        for key in ("review", "extra", "bumps", "findings", "qa", "criteria", "docs_checks", "pr_md", "prs", "ci",
                    "subjects", "parent_watch"):
            self.assertIsNone(got[key], key)
        self.assertEqual(set(got["ship"].values()), {None})

    def test_ship_and_limits_come_from_the_config(self):
        got = self.gather(self.later())
        self.assertEqual(got["ship"], {
            "tool": "gh", "draft": True, "qa_comment": False, "fold_fixes": True, "docs_update": True,
            "docs_local": True, "docs_home": "/x/.tempo/docs", "delete_merged": False, "suggest_after": 7,
            "pr_base": "develop", "wo_pattern": "tempo/{name}-wo-*", "repro_pattern": "tempo/{name}-repro",
            "ticket": ""})
        self.assertEqual(got["limits"], self.config["limits"])
        del self.config["pr"]["base"]
        self.docs = {"update": False, "home_local": False, "home": "docs"}
        got = self.gather(self.later(tid="T-002"))["ship"]
        self.assertEqual((got["pr_base"], got["docs_update"], got["docs_home"]), ("main", False, "docs"))
        self.config, self.docs = None, None
        got = self.gather(self.later(tid="T-003"))
        self.assertEqual({k: v for k, v in got["ship"].items() if v is not None}, {"ticket": ""})
        self.assertEqual(got["limits"], dict.fromkeys(LIMITS))

    def test_the_ticket_key(self):
        for tid, title, want in (("AV-12", "a change", "AV-12"), ("AV-12-2", "like AV-1", "AV-12"),
                                 ("T-001", "fix AV-7 and AV-8", "AV-7"), ("T-002", "see #31", "31"),
                                 ("T-003", "a change", "")):
            with self.subTest(tid):
                self.assertEqual(self.gather(self.later(tid=tid, title=title, task=tid))["ship"]["ticket"], want)

    def test_review_of_a_first_round(self):
        d = self.later(counters={"review": 1}, events=[
            {"ev": "agent", "action": "start", "id": "a1", "label": "reviewer-correctness-r1",
             "output": "review/correctness-r1.md"}])
        self.write(d, "review/correctness-r1.md", RAW_HIGH)
        self.write(d, "review/spec-r1.md", "# nothing\n")
        got = self.gather(d)["review"]
        self.assertEqual(got["depth"], "STANDARD")
        self.assertEqual(got["lenses"], {"full": ["correctness", "spec"], "narrow": ["correctness"]})
        self.assertEqual(got["sensitive"], {"full": "", "narrow": ""})
        self.assertEqual((got["diff_lines"], got["prev_head"], got["fix_lines"]), (2, "", 0))
        self.assertEqual(got["raw"], {"correctness-r1.md": 0, "spec-r1.md": None})
        self.assertEqual(got["check"], {"open": 2, "unread": ["spec-r1.md"]})
        self.assertEqual(got["unreviewed"], [])

    def test_the_high_check_with_part_of_the_verdicts_and_all_of_them(self):
        d = self.later(counters={"review": 1})
        self.write(d, "review/correctness-r1.md", RAW_HIGH)
        check = self.write(d, "review/check-r1.md", "- CORRECTNESS C-1: HOLDS: seen\n")
        self.assertEqual(self.gather(d)["review"]["check"], {"open": 1, "unread": []})
        check.write_text("- CORRECTNESS C-1: HOLDS: seen\n- CORRECTNESS C-2: FALSE POSITIVE: no\n")
        self.assertEqual(self.gather(d)["review"]["check"], {"open": 0, "unread": []})
        check.write_text("- CORRECTNESS C-1: HOLDS: seen\n- CORRECTNESS C-1: MEDIUM: no\n")
        self.assertIsNone(self.gather(d)["review"]["check"]["open"])

    def test_the_narrow_lenses_after_a_spec_finding_and_with_a_sensitive_fix(self):
        first = self.head
        self.head = self.commit({"app.py": "import os\nos.remove(path)\n"})
        d = self.later(counters={"review": 2}, flow_rules=3)
        self.write(d, "findings-r1.md", ROUND.format(n=1, base=self.base, head=first, left="- NIL"))
        got = self.gather(d)["review"]
        self.assertEqual((got["prev_head"], got["fix_lines"]), (first, 3))
        self.assertTrue(got["sensitive"]["narrow"].startswith("DELETE app.py"), got["sensitive"])
        self.assertEqual(got["lenses"]["narrow"], ["correctness", "security", "spec"])
        self.assertEqual(got["lenses"]["full"], ["correctness", "security", "spec"])
        self.assertEqual(got["unreviewed"], ["app.py"])

    def test_an_older_task_owes_no_security_for_its_diff(self):
        self.head = self.commit({"app.py": "import os\nos.remove(path)\n"})
        got = self.gather(self.later(flow_rules=1))["review"]
        self.assertEqual(got["sensitive"], {"full": "", "narrow": ""})

    def test_review_with_no_task_branch_is_unknown_where_git_is_needed(self):
        got = self.gather(self.later(task_branch="gone", flow_rules=3, counters={"review": 1}))
        for key in ("diff_lines", "unreviewed"):
            self.assertIsNone(got["review"][key], key)
        self.assertEqual(got["review"]["lenses"]["full"], None)
        self.assertIsNone(got["subjects"])

    def test_the_extra_round_before_and_after_its_merge(self):
        d = self.later(counters={"qa": 1}, flow_rules=3)
        self.write(d, "review/correctness-qa1.md", RAW_HIGH)
        self.assertEqual(self.gather(d)["extra"], {
            "round": 1, "raw": {"correctness-qa1.md": None}, "file": "", "head": "", "high": 0, "open": 2,
            "high_files": []})
        self.write(d, "findings-qa-1.md", ROUND.format(n=1, base=self.base, head=self.head, left="- NIL"))
        self.assertEqual(self.gather(d)["extra"], {
            "round": 2, "raw": {}, "file": "findings-qa-1.md", "head": self.head, "high": 1, "open": 0,
            "high_files": ["findings-qa-1.md"]})

    def test_findings_with_rulings_and_with_none(self):
        left = ('- F-3: LOW, not blocking: a nit\n- SET ASIDE (spec): "x": read as y. Ruling: KEEP\n'
                '- SET ASIDE (spec): "a": read as b. Ruling: UNDO, do it the other way\n- SET ASIDE (spec): "q"')
        d = self.later()
        self.write(d, "findings-r1.md", ROUND.format(n=1, base=self.base, head=self.head, left="- NIL"))
        self.write(d, "findings-r2.md", ROUND.format(n=2, base=self.base, head=self.head, left=left))
        got = self.gather(d)["findings"]
        self.assertEqual(got.pop("set_aside"), [
            {"line": 'SET ASIDE (spec): "x": read as y. Ruling: KEEP', "ruling": "KEEP"},
            {"line": 'SET ASIDE (spec): "a": read as b. Ruling: UNDO, do it the other way',
             "ruling": "UNDO, do it the other way"},
            {"line": 'SET ASIDE (spec): "q"', "ruling": ""}])
        self.assertEqual(got, {"round": 2, "file": "findings-r2.md", "head": self.head, "result": "FAIL",
                               "blocking": 2, "high": 1, "introduced": 1, "reading": 1})
        self.write(d, "findings-r2.md", "# nothing\n")
        self.assertIsNone(self.gather(d)["findings"])

    def test_a_qa_report_and_each_kind_of_blocked(self):
        tail = "Method: LIVE-CLI. Steps: s. Observed: {0}. Evidence: NIL. Supporting: NIL"
        rows = [("AC-1", "PASS", "ok"), ("AC-2", "FAIL", "wrong"),
                ("AC-3", "BLOCKED", "not checked by the script, FLAKY"), ("AC-4", "BLOCKED", "FLAKY: the order"),
                ("AC-5", "BLOCKED", "MOCKED: mail"), ("AC-6", "BLOCKED", "KNOWN-LIMIT phone"),
                ("AC-7", "BLOCKED", "MISSING-SOURCE frame"), ("AC-8", "BLOCKED", "no server")]
        lines = [f"- {t}: {r}. " + tail.format(o) for t, r, o in rows] + ["- DW-1: FAIL. By: AC-2. Observed: no"]
        d = self.later("QA")
        path = self.write(d, "qa-r1.md", QA_REPORT.format(head=self.head, lines="\n".join(lines), result="FAIL",
                                                          docs="- `README.md`: a command fails"))
        os.utime(path, (1000, 1000))
        got = self.gather(d)["qa"]
        self.assertEqual(got, {
            "file": "qa-r1.md", "at": 1000.0, "position": -1, "written": -1, "accepted": False, "round": 1, "head": self.head, "result": "FAIL",
            "failed": ["AC-2", "DW-1"],
            "blocked": [{"tag": f"AC-{n}", "kind": k} for n, k in enumerate(
                ("LEFT", "FLAKY", "MOCKED", "KNOWN-LIMIT", "MISSING-SOURCE", "ENVIRONMENT"), 3)],
            "notes": ["`README.md`: a command fails"], "holds": True})
        self.commit({"app.py": "x = 3\n"})
        self.assertIs(self.gather(d)["qa"]["holds"], False)  # a report of an older head
        self.git("branch", "-m", "gone")
        self.assertIsNone(self.gather(d)["qa"]["holds"])
        self.write(d, "qa-r1.md", "# nothing\n")
        self.assertIsNone(self.gather(d)["qa"])

    def test_the_position_of_the_run_that_wrote_the_qa_report(self):
        def start(aid, at, output="qa-r1.md"):
            return {"ev": "agent", "action": "start", "id": aid, "label": "qa", "output": output, **at}

        def at(seconds):
            return {"at": dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="seconds")}

        def done(aid):
            return {"ev": "agent", "action": "done", "id": aid}

        first = [start("a", at(900)), done("a")]
        other = start("o", at(950), "review/correctness-r1.md")
        cases = (("one run", [*first, other], 1000, 1),
                 ("a run that still goes", [start("a", at(900))], 1000, 0),
                 ("a later run, dropped, the report untouched", [*first, start("b", at(1100)), done("b")], 1000, 1),
                 ("a later run that wrote it again", [*first, start("b", at(1100)), done("b")], 1200, 3),
                 ("the script's report", [], 1000, -1),
                 ("a run that started after the write alone", [start("b", at(1100)), done("b")], 1000, -1),
                 ("a start with no readable time", [start("a", {"at": "soon"}), done("a")], 1000, None))
        for n, (name, events, written, position) in enumerate(cases):
            with self.subTest(name):
                d = self.later("QA", tid=f"T-00{n}", events=events)
                path = self.write(d, "qa-r1.md",
                                  QA_REPORT.format(head=self.head, lines="- NIL", result="PASS", docs="- NIL"))
                os.utime(path, (written, written))
                got = self.gather(d)["qa"]
                stored = len(tempo_state.stored_events(d)) - len(events)  # what the seed itself logged
                self.assertEqual(got["position"], position if position in (None, -1) else position + stored)

    def test_written_is_the_newest_event_at_or_before_the_report(self):
        def at(seconds):
            return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="seconds")

        def event(value):
            return {"ev": "log", "stage": "QA", "artifact": "x", "result": "FAIL", "to": None, "at": value}

        cases = (("between two events", [event(at(900)), event(at(1100))], 1000, 0),
                 ("after both", [event(at(900)), event(at(1100))], 1200, 1),
                 ("in the second of an event", [event(at(1000))], 1000.7, 0),
                 ("a time that cannot be read", [event("soon")], 1000, None))
        for n, (name, events, written, position) in enumerate(cases):
            with self.subTest(name):
                d = self.later("QA", tid=f"T-00{n}", events=events)
                stored = tempo_state.stored_events(d)
                first = len(stored) - len(events)
                path = self.write(d, "qa-r1.md",
                                  QA_REPORT.format(head=self.head, lines="- NIL", result="PASS", docs="- NIL"))
                os.utime(path, (written, written))
                with mock.patch.object(tempo_state, "stored_events", return_value=stored[first:]):
                    self.assertEqual(self.gather(d)["qa"]["written"], position)

    def test_introduced_counts_the_blocking_findings_the_fix_brought_in(self):
        def finding(n, severity, blocking, problem):
            return (f"### F-{n}: {severity} · `app.py:{n}` · Lens: spec · Owner: WO-01\n- Problem: {problem}\n"
                    f"- Blocking: {blocking}. Breaks: CODE. Can't wait: x\n")

        cases = (("an old blocker beside an introduced LOW",
                  [("MEDIUM", "yes", "old. NIL"), ("LOW", "no", "new. INTRODUCED BY r1 F-1")], 0),
                 ("an introduced blocker", [("MEDIUM", "yes", "new. INTRODUCED BY r1 F-1")], 1),
                 ("a repeat", [("HIGH", "yes", "again. REPEAT")], 0))
        for n, (name, found, introduced) in enumerate(cases):
            with self.subTest(name):
                d = self.later(tid=f"T-00{n}")
                body = "".join(finding(i, *f) for i, f in enumerate(found, 1))
                self.write(d, "findings-r1.md", f"# Findings\n\n## 1 Scope\n- Diff: {self.base}..{self.head}\n\n## 2 Confirmed findings\n{body}\n## 6 Result\n"
                                                "- FAIL\n- Introduced findings: 1. Areas: x\n")
                self.assertEqual(self.gather(d)["findings"]["introduced"], introduced)

    def extra_files(self, d, **files):
        """findings-r2.md at time 1000 and each findings-qa-<K>.md of `files`, {qaK: (time, severity, owner)}."""
        def body(severity, owner):
            return (f"# Findings\n\n## 2 Confirmed findings\n### F-1: {severity} · `app.py:1` · Lens: spec · Owner: "
                    f"{owner}\n- Problem: {severity} of {owner}. NIL\n- Fix kind: LOCAL\n"
                    "- Blocking: yes. Breaks: CODE. Can't wait: x\n\n## 5 Left open\n- NIL\n\n## 6 Result\n"
                    "- FAIL\n- Introduced findings: 0. Areas: NIL\n")

        os.utime(self.write(d, "findings-r2.md", body("MEDIUM", "WO-01")), (1000, 1000))
        for name, (time, severity, owner) in files.items():
            path = self.write(d, f"findings-qa-{name[2:]}.md", body(severity, owner))
            os.utime(path, (time, time))

    def test_the_extra_files_that_hold_a_high(self):
        d = self.later(flow_rules=3)
        self.extra_files(d, qa0=(900, "HIGH", "WO-01"), qa1=(1100, "HIGH", "WO-02"), qa2=(1200, "MEDIUM", "WO-03"),
                         qa10=(1300, "HIGH", "WO-01"))
        self.assertEqual(self.gather(d)["extra"]["high_files"], ["findings-qa-1.md", "findings-qa-10.md"])

    def findings_file(self, d, name, time, findings=(), aside="- NIL", fixes=""):
        """A findings file of file time `time`; `findings`: (severity, owner, problem)."""
        blocks = "".join(f"### F-{i}: {severity} · `app.py:{i}` · Lens: spec · Owner: {owner}\n- Problem: {problem}\n"
                         "- Fix kind: LOCAL\n- Blocking: yes. Breaks: CODE. Can't wait: x\n"
                         for i, (severity, owner, problem) in enumerate(findings, 1))
        path = self.write(d, name, f"# Findings\n\n## 1 Scope\n- Diff: {self.base}..{self.head}\n"
                          + (f"- Fixes: {fixes}\n" if fixes else "")
                          + f"\n## 2 Confirmed findings\n{blocks or '- NIL'}\n\n## 5 Left open\n{aside}\n\n"
                          "## 6 Result\n- FAIL\n- Introduced findings: 0. Areas: NIL\n")
        os.utime(path, (time, time))

    def test_a_high_of_a_ci_round_or_an_extra_round_is_handed_out(self):
        high, ci, qa = [("HIGH", "WO-01", "x")], "findings-ci-1-review.md", "findings-qa-0.md"
        cases = (("a CI round's review", {ci: (1100, high)}, {}, [ci]),
                 ("an Extra file", {qa: (1100, high)}, {}, [qa]),
                 ("both, the oldest first", {qa: (1200, high), ci: (1100, high)}, {}, [ci, qa]),
                 ("beside one of the round", {"findings-r1.md": (1000, high), ci: (1100, high)}, {}, [ci]),
                 ("fixed, as a later file says", {ci: (1100, high), qa: (1200, [])}, {qa: ci}, []),
                 ("seen by a later round", {ci: (1100, high), "findings-r2.md": (1200, [])}, {}, []),
                 ("none", {}, {}, []))
        for n, (name, files, fixes, listed) in enumerate(cases):
            with self.subTest(name):
                d = self.later(tid=f"T-00{n}", flow_rules=3)
                for file, (time, found) in {"findings-r1.md": (1000, []), **files}.items():
                    self.findings_file(d, file, time, found, fixes=fixes.get(file, ""))
                self.assertEqual(self.gather(d)["extra"]["high_files"], listed)

    def test_a_high_jorge_answered_and_one_of_a_slice(self):
        high = [("HIGH", "WO-01", "x")]
        d = self.later(flow_rules=3)
        self.findings_file(d, "findings-r1.md", 1000)
        self.findings_file(d, "findings-ci-1-review.md", 1100, high)
        self.write(d, "esc-1.md", "# E\n\n## 2 Kind\nGATE-PR\n\n## 6 Answer\na, open it\n")
        self.assertEqual(self.gather(d)["extra"]["high_files"], [])
        d = self.later(tid="T-002", flow_rules=3)
        self.findings_file(d, "findings-r1.md", 1000)
        slice_ = self.task(tid="T-002-s1", parent=str(d))
        self.findings_file(slice_, "findings-r1.md", 1000, high)
        self.assertIsNone(self.gather(d)["extra"]["high_files"])

    def build_after(self, logged, files, judged=(), tid="T-001", aside="- NIL"):
        """The orders of the Fix round after `logged` failed; `judged`: (code, choice) in the order they were recorded."""
        d = self.task(tid=tid, base_commit=self.base, flow_rules=3,
                      judgements={code: {"choice": choice} for code, choice in judged},
                      events=[*({"ev": "judge", "code": code, "choice": choice} for code, choice in judged),
                              {"ev": "log", "stage": "HANDOFF", "artifact": "wo-01.md", "result": "PASS",
                               "to": "BUILD", "state": "BUILD/RUNNING"},
                              {"ev": "log", "stage": "REVIEW", "artifact": "findings-r2.md", "result": "PASS",
                               "to": "QA", "state": "QA/RUNNING"},
                              {"ev": "log", "stage": "REVIEW", "artifact": logged, "result": "FAIL", "to": "BUILD",
                               "state": "BUILD/RUNNING"}])
        for name, (time, found) in files.items():
            self.findings_file(d, name, time, found, aside=aside if name == "findings-r2.md" else "- NIL")
        return self.gather(d)["fix_round"]

    def test_a_kept_reading_is_in_no_order(self):
        reading, other = ("MEDIUM", "WO-01", "READING: by name"), ("MEDIUM", "WO-02", "wrong")
        risk, ci = ("HIGH", "WO-03", "harm"), "findings-ci-1-review.md"
        keep = [("reading:r2", "keep")]
        both = {"findings-r2.md": (1000, [reading, other])}

        def orders(got):
            return sorted(got["orders"]) if got["orders"] is not None else None

        cases = (("beside another blocker", "findings-r2.md", both, keep, "- NIL", ["WO-02"]),
                 ("beside an UNDO", "findings-r2.md", {"findings-r2.md": (1000, [reading])}, keep,
                  "- SET ASIDE (spec): x. Ruling: UNDO, do y. Owner: WO-02", ["WO-02"]),
                 ("a file with nothing else to fix, beside one with work", ci,
                  {"findings-r2.md": (1000, [reading]), ci: (1100, [risk])}, keep, "- NIL", ["WO-03"]),
                 ("plan", "findings-r2.md", both, [("reading:r2", "plan")], "- NIL", ["WO-01", "WO-02"]),
                 ("no judgement", "findings-r2.md", both, [], "- NIL", ["WO-01", "WO-02"]))
        for n, (name, logged, files, judged, aside, expected) in enumerate(cases):
            with self.subTest(name):
                self.assertEqual(orders(self.build_after(logged, files, judged, f"T-00{n}", aside)), expected)
        high = {"findings-r2.md": (1000, [("HIGH", "WO-01", "READING: by name"), other])}
        round_ = ("gate-pr:r2", "round")
        for n, (judged, expected) in enumerate((([*keep, round_], ["WO-01", "WO-02"]), ([round_, *keep], ["WO-02"]),
                                                (keep, ["WO-02"])), 10):
            with self.subTest(judged=judged):
                self.assertEqual(orders(self.build_after("findings-r2.md", high, judged, f"T-0{n}")), expected)

    def test_the_fix_round_of_a_ci_round_s_high_reads_both_files(self):
        ci = "findings-ci-1-review.md"
        got = self.build_after(ci, {"findings-r2.md": (1000, [("MEDIUM", "WO-02", "x")]),
                                    ci: (1100, [("HIGH", "WO-01", "y")])})
        self.assertEqual((got["files"], sorted(got["orders"])), ([ci, "findings-r2.md"], ["WO-01", "WO-02"]))

    def test_the_fix_round_of_an_extra_round_reads_every_file_with_a_high(self):
        def whats(got):
            return {k: (v["small"], len(v["what"])) for k, v in got["orders"].items()}

        cases = (("a HIGH only in the extra file", {"qa0": (1100, "HIGH", "WO-02")}, "findings-qa-0.md",
                  ["findings-qa-0.md", "findings-r2.md"], {"WO-02": (False, 1), "WO-01": (True, 1)}),
                 ("one in each", {"qa0": (1100, "HIGH", "WO-01"), "qa1": (1200, "HIGH", "WO-02")}, "findings-qa-1.md",
                  ["findings-qa-1.md", "findings-qa-0.md", "findings-r2.md"],
                  {"WO-02": (False, 1), "WO-01": (False, 2)}),
                 ("an older K with the HIGH", {"qa0": (1100, "HIGH", "WO-02"), "qa1": (1200, "MEDIUM", "WO-03")},
                  "findings-qa-0.md", ["findings-qa-0.md", "findings-r2.md"],
                  {"WO-02": (False, 1), "WO-01": (True, 1)}),
                 ("no extra file", {}, "findings-r2.md", ["findings-r2.md"], {"WO-01": (True, 1)}))
        for n, (name, files, logged, read, orders) in enumerate(cases):
            with self.subTest(name):
                d = self.task(tid=f"T-00{n}", flow_rules=3, base_commit=self.base, events=[
                    {"ev": "log", "stage": "HANDOFF", "artifact": "wo-01.md", "result": "PASS", "to": "BUILD",
                     "state": "BUILD/RUNNING"},
                    {"ev": "log", "stage": "REVIEW", "artifact": "findings-r2.md", "result": "PASS", "to": "QA",
                     "state": "QA/RUNNING"},
                    {"ev": "log", "stage": "REVIEW", "artifact": logged, "result": "FAIL", "to": "BUILD",
                     "state": "BUILD/RUNNING"}])
                self.extra_files(d, **files)
                got = self.gather(d)["fix_round"]
                self.assertEqual((got["file"], got["files"], whats(got)), (logged, read, orders))

    def run_events(self, *steps):
        """(events, mtime of the report) of `steps`: (what, seconds)."""
        def at(seconds):
            return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="seconds")

        made = {"start": {"ev": "agent", "action": "start", "id": "q", "label": "qa", "output": "qa-r1.md"},
                "done": {"ev": "agent", "action": "done", "id": "q"},
                "criteria": {"ev": "run", "label": "criteria", "id": "r", "dir": "/nowhere"},
                "tests": {"ev": "run", "label": "tests", "id": "t", "dir": "/nowhere"}}
        return [{**made[what], "at": seconds if seconds == "soon" else at(seconds)} for what, seconds in steps]

    def test_the_writer_of_the_qa_report_is_the_script_after_a_criteria_run(self):
        # (name, steps, file time, position among the steps: -1 the script, None unknown)
        cases = (("the agent wrote, the script wrote anew", [("start", 600), ("done", 610), ("criteria", 700)], 710, -1),
                 ("the agent stopped, then the script", [("start", 600), ("done", 650), ("criteria", 700)], 710, -1),
                 ("the script, then the agent wrote over it",
                  [("criteria", 600), ("start", 700), ("done", 810)], 800, 2),
                 ("the script, then an agent that died",
                  [("criteria", 600), ("start", 700), ("done", 710)], 650, -1),
                 ("a criteria run later than the file", [("start", 600), ("done", 610), ("criteria", 900)], 700, 1),
                 ("a criteria run while the agent runs", [("start", 600), ("criteria", 700)], 800, 0),
                 ("a run of another label", [("start", 600), ("done", 610), ("tests", 700)], 800, 1),
                 ("a criteria run with no time that can be read",
                  [("start", 600), ("done", 610), ("criteria", "soon")], 800, None))
        for n, (name, steps, written, position) in enumerate(cases):
            with self.subTest(name):
                events = self.run_events(*steps)
                d = self.later("QA", tid=f"T-00{n}", events=events)
                path = self.write(d, "qa-r1.md",
                                  QA_REPORT.format(head=self.head, lines="- NIL", result="PASS", docs="- NIL"))
                os.utime(path, (written, written))
                first = len(tempo_state.stored_events(d)) - len(events)
                expected = position if position in (None, -1) else first + position
                self.assertEqual(self.gather(d)["qa"]["position"], expected)

    def test_qa_accepted_is_check_3_at_the_head_s_tree(self):
        tree = self.git("rev-parse", "feat/x^{tree}")
        other = self.git("rev-parse", "main^{tree}")

        def accept(of):
            return [{"check": "3", "hash": of}]

        parent = state_seed.seed_task(self.root, "T-900", {**tempo_state.new_state(
            "T-900", "WORKSPACE", "x", "main", "abc1234", ""), "audit_accepts": accept(tree)})
        cases = (("at this tree", {"audit_accepts": accept(tree[:12])}, True),
                 ("at another tree", {"audit_accepts": accept(other)}, False),
                 ("the workspace parent's", {"parent": str(parent)}, True),
                 ("another check", {"audit_accepts": [{"check": "6", "hash": tree}]}, False),
                 ("none", {}, False))
        for n, (name, extra, accepted) in enumerate(cases):
            with self.subTest(name):
                d = self.later("QA", tid=f"T-00{n}", **extra)
                self.write(d, "qa-r1.md", QA_REPORT.format(head=self.head, lines="- NIL", result="FAIL", docs="- NIL"))
                self.assertIs(self.gather(d)["qa"]["accepted"], accepted)
        self.git("branch", "-m", "gone")
        self.assertIsNone(self.gather(d)["qa"]["accepted"])

    def seen(self, *before, after=(), tid="T-001", esc="CI-STUCK"):
        def judge(code, choice):
            return {"ev": "judge", "code": code, "choice": choice}

        events = [judge(*x) if isinstance(x, tuple) else x for x in before]
        events.append({"ev": "bump", "counter": "ci", "count": 1, "refused": 0})
        events += [judge(*x) if isinstance(x, tuple) else x for x in after]
        d = self.later("CI-WAIT", tid=tid, events=events)
        if esc:
            self.write(d, "esc-1.md", f"# E\n\n## 2 Kind\n{esc}\n\n## 6 Answer\ngo\n")
        first = len(tempo_state.stored_events(d)) - len(events)
        return self.gather(d)["ci"], first

    def test_what_the_watch_had_said_when_the_ci_round_opened(self):
        stuck = [{"ev": "wait", "file": "esc-1.md"}, {"ev": "wait", "clear": True}]
        ci, first = self.seen(("ci-verdict:7@aaaaaaa", "red"), ("pushed:aaaaaaa", "yes"), *stuck,
                              ("ci-verdict:9@bbbbbbb", "conflict"),
                              after=[("ci-verdict:7@aaaaaaa", "green"), *stuck])
        self.assertEqual(ci["open"]["seen"], {
            "verdicts": {7: {"head": "aaaaaaa", "verdict": "red", "position": first},
                         9: {"head": "bbbbbbb", "verdict": "conflict", "position": first + 4}},
            "pushed": "aaaaaaa", "since": first + 3})
        # a round closed before counts, and no push
        ci, first = self.seen({"ev": "bump", "counter": "ci", "count": 1, "refused": 0}, ("ci-round:1", "done"),
                              tid="T-002", esc=None)
        self.assertEqual((ci["open"]["seen"]["since"], ci["open"]["seen"]["pushed"]), (first + 1, ""))
        ci, _ = self.seen(*stuck, tid="T-003", esc=None)  # the answer's file cannot be read
        self.assertIsNone(ci["open"]["seen"])
        self.assertEqual((ci["open"]["number"], ci["files"]), (1, []))

    def test_criteria_docs_checks_pr_md_and_prs(self):
        d = self.later("SHIP", flow_rules=3, prs=[{"number": 7, "url": "u", "state": "MERGED", "main": True}])
        self.write(d, "wo-01.md", "## 2 Criteria\n- [AC-1] a. Live: CLI x\n- [AC-2] b. Live: NONE (guard: x)\n")
        self.write(d, "review/docs-delivery-1-1.md", "x\n\nAPPLIED: staged\n")
        self.write(d, "review/docs-delivery-1-2.md", "x\n")
        self.write(d, "findings-r1.md", ROUND.format(n=1, base=self.base, head=self.head, left="- NIL"))
        os.utime(self.write(d, "pr.md", "## 5 Findings left open\n- NIL\n"), (2000, 2000))
        got = self.gather(d)
        self.assertEqual(got["criteria"], {"live": 1, "none": 1})
        self.assertEqual(got["docs_checks"], {"docs-delivery-1-1.md": True, "docs-delivery-1-2.md": False})
        self.assertEqual(got["pr_md"], {"at": 2000.0, "high_open": 1})
        self.assertEqual(got["prs"], [{"number": 7, "url": "u", "state": "MERGED"}])
        (d / "wo-01.md").write_bytes(b"\xff\xfe\x00")
        (d / "review" / "docs-delivery-1-2.md").write_bytes(b"\xff\xfe\x00")
        self.git("branch", "-m", "gone")
        got = self.gather(d)
        self.assertIsNone(got["criteria"])
        self.assertIsNone(got["docs_checks"])
        self.assertEqual(got["pr_md"], {"at": 2000.0, "high_open": None})

    def test_subjects(self):
        self.assertIs(self.gather(self.later("SHIP"))["subjects"], False)
        self.commit({"app.py": "x = 3\n"}, "fixup! c")
        self.assertIs(self.gather(self.later("SHIP"))["subjects"], True)

    def test_the_newest_bump_of_each_counter(self):
        for code in (0, 1, 2):
            with self.subTest(code):
                d = self.later(tid=f"T-{code}", events=[
                    {"ev": "bump", "counter": "review", "count": 1, "refused": 0},
                    {"ev": "bump", "counter": "ci", "count": 3, "refused": code},
                    {"ev": "bump", "counter": "review", "count": 2, "refused": code}])
                self.assertEqual(self.gather(d)["bumps"], {"review": {"count": 2, "refused": code, "position": 2},
                                                           "ci": {"count": 3, "refused": code, "position": 1}})

    def test_a_bump_of_an_older_tempo(self):
        events = [{"ev": "bump", "counter": "review"}, {"ev": "bump", "counter": "ci"}]
        d = self.later(events=events, counters={"review": 1, "ci": 1})
        self.assertEqual(self.gather(d)["bumps"], {"review": None, "ci": None})
        self.assertIsNone(self.gather(d)["ci"]["open"])
        d = self.later(tid="T-002", counters={"review": 1, "ci": 1},
                       events=[*events, {"ev": "log", "stage": "CI-WAIT", "artifact": "a", "result": "PASS"}])
        self.write(d, "findings-r1.md", "x\n")
        got = self.gather(d)
        self.assertEqual(got["bumps"], {"review": {"count": 1, "refused": 0, "position": 0},
                                        "ci": {"count": 1, "refused": 0, "position": 1}})
        self.assertEqual(got["ci"], {"open": {}, "files": []})

    def test_an_open_and_a_closed_ci_round(self):
        events = [{"ev": "bump", "counter": "ci", "count": 3, "refused": 1},
                  {"ev": "bump", "counter": "ci", "count": 1, "refused": 0},
                  {"ev": "bump", "counter": "ci", "count": 2, "refused": 0},
                  {"ev": "judge", "code": "ci-round:2", "choice": "done"}]
        d = self.later("CI-WAIT", events=events)
        for name in ("ci/round-1.md", "findings-ci-1.md", "findings-ci-1-review.md", "review/correctness-ci1.md",
                     "ci/round-2.md"):
            self.write(d, name, "x\n")
        self.assertEqual(self.gather(d)["ci"], {
            "open": {"number": 1, "position": 1, "seen": {"verdicts": {}, "pushed": "", "since": -1}},
            "files": ["ci/round-1.md", "findings-ci-1-review.md", "findings-ci-1.md", "review/correctness-ci1.md"]})
        d = self.later("CI-WAIT", tid="T-002", events=[*events, {"ev": "judge", "code": "ci-round:1", "choice": "stuck"}])
        self.assertEqual(self.gather(d)["ci"], {"open": {}, "files": []})

    def test_the_parent_s_watch(self):
        judged = {"children-watch": {"choice": "started"}}
        for tid, parent, want in (("T-010", {"flow_rules": 3, "judgements": judged}, "started"),
                                  ("T-011", {"flow_rules": 3}, ""),
                                  ("T-012", {"flow_rules": 2, "judgements": judged}, None)):
            with self.subTest(tid):
                par = self.task(tid=f"{tid}-parent", flow="WORKSPACE", **parent)
                d = self.later("CI-WAIT", tid=tid, parent=par.as_posix())
                self.assertEqual(self.gather(d)["parent_watch"], want)
        d = self.later("CI-WAIT", tid="T-013", parent=(self.root / "gone").as_posix())
        self.assertIsNone(self.gather(d)["parent_watch"])

    def test_events_that_cannot_be_read_are_unknown(self):
        d = self.later(counters={"review": 1})
        self.write(d, "review/correctness-r1.md", RAW_HIGH)
        with mock.patch.object(tempo_state, "stored_events", side_effect=tempo_state.StoreError("busy")):
            got = self.gather(d)
        self.assertIsNone(got["bumps"])
        self.assertIsNone(got["ci"])
        self.assertIsNone(got["review"]["raw"])

    def test_a_gather_at_a_later_stage_writes_nothing(self):
        d = self.later("SHIP", counters={"review": 1})
        self.write(d, "pr.md", "x\n")
        self.write(d, "qa-r1.md", QA_REPORT.format(head=self.head, lines="- NIL", result="PASS", docs="- NIL"))

        def seen():
            files = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.repo.rglob("*") if p.is_file()}
            with sqlite3.connect(self.cache / "tempo.db") as con:
                rows = list(con.iterdump())
            return files, rows, self.git("for-each-ref")

        before = seen()
        self.gather(d)
        self.assertEqual(seen(), before)


class Say(unittest.TestCase):
    FACTS = {"scripts": "/s p", "dir": "/r/.tempo/T-1", "skill": "/k"}

    def test_the_helpers(self):
        self.assertEqual(tempo_say.one(" a\n  b "), "a b")
        self.assertEqual(tempo_say.flat("a\nb"), "a b")
        self.assertEqual(tempo_say.script(self.FACTS, "x.py"), "python3 '/s p/x.py'")
        self.assertEqual(tempo_say.state_cmd(self.FACTS, "show", "d"), "python3 '/s p/tempo_state.py' show d")
        self.assertEqual(tempo_say.in_task(".tempo/T-1/a.md", "/r/.tempo/T-1"), "/r/.tempo/T-1/a.md")
        self.assertEqual(tempo_say.rules("CHECK", "w", [("1.1", "x")]), {"1.1": tempo_say.Rule("CHECK", "w", "x")})

    def test_unplaced_quotes_the_next_action_and_names_what_is_unknown(self):
        action, do, then, why = tempo_say.unplaced({"next": "3.8:\nbuild $(x)"}, self.FACTS, ["git", "orders"])
        self.assertEqual(action, "READ unplaced")
        self.assertIn('"3.8: build $(x)"', " ".join(do))
        self.assertIn("git, orders", why)
        self.assertNotIn("\n", "".join([*do, then, why]))

    def test_to_lane_m(self):
        action, do, then, why = tempo_say.to_lane_m({}, self.FACTS, ["not reproduced"])
        self.assertEqual(action, "RUN to-lane-m")
        self.assertEqual(shlex.split(do[0])[-5:], [self.FACTS["dir"], "--lane", "M", "--fast", "off"])
        self.assertIn("not reproduced", " ".join(do))


if __name__ == "__main__":
    unittest.main()
