"""Tests for tempo_say.py, the helpers the engine's stage rules share, and tempo_facts.py, which gathers what they
read and writes nothing.

Run: python3 plugins/tempo/tests/run_tests.py test_facts
"""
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
        "log", "holds", "fix_round", "limits", "git", "integration", "integrate_run", "sync_due", "names", "judged"}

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
                                            "orders": {"WO-01": {"small": True, "what": ["a test fails"]}}})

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
                         {"source": "REOPEN", "file": "", "position": 1, "orders": None})


class Config(Base):
    def test_the_config_gives_the_limits_at_the_late_stages_only(self):
        got = self.gather(self.task())
        self.assertEqual(got["limits"], {"max_parallel_builders": 2, "order_check": False})
        self.assertEqual(got["names"]["worktree_root"], ".tempo/worktrees")
        self.assertEqual((got["names"]["repo"], got["names"]["base_branch"], got["names"]["task_branch"]),
                         (self.repo.as_posix(), "main", "feat/x"))
        self.assertIn("tempo_config.py", got["names"]["cfg"])
        self.calls.clear()
        got = self.gather(self.task(stage="REVIEW", tid="T-002"))
        self.assertEqual(self.calls, [])
        self.assertEqual(got["limits"], {"max_parallel_builders": None, "order_check": None})
        self.assertIsNone(got["names"]["worktree_root"])

    def test_a_config_that_cannot_be_read(self):
        self.config, self.due = None, None
        got = self.gather(self.task(stage="SPEC"))
        self.assertEqual(got["limits"], {"max_parallel_builders": None, "order_check": None})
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
