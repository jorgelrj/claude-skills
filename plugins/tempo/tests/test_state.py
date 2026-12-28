"""Tests for tempo_state.py: the state lock, the QA counter, the SHIP entry, and a state.json from 0.21.0.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.
"""
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # notify_standin.py
import tempo_db  # noqa: E402
import tempo_os  # noqa: E402
from test_campaign import hand_session  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_owner  # noqa: E402
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

# A state.json as 0.21.0 left it: a finished M feature on autopilot, with the shape of a real one
# (same keys, entries and counters); the title, links, paths and decision texts are stand-ins.
OLD_STATE = {
    "version": 1, "task": "NOV-592", "flow": "FEATURE", "lane": "M", "mode": "FULL", "title": "Show the previous record",
    "started": "2026-11-10 08:53", "stage_since": "2026-11-10 09:36", "base_branch": "develop",
    "base_commit": "90366811bb731e5657b2d2e07a2194b8b0c392eb", "task_branch": "feature/NOV-592", "parent": None,
    "pr": "https://example.test/pull/342", "stage": "DONE", "status": "DONE",
    "log": [["2026-11-10 08:53", "2026-11-10 08:54", "TRIAGE", "task.md", "PASS"],
            ["2026-11-10 08:54", "2026-11-10 08:57", "EXPLORE", "context.md", "PASS"],
            ["2026-11-10 08:57", "2026-11-10 09:00", "SPEC", "spec.md", "PASS"],
            ["2026-11-10 09:00", "2026-11-10 09:02", "HANDOFF", "wo-01.md", "PASS"],
            ["2026-11-10 09:02", "2026-11-10 09:10", "BUILD", "report-02.md", "PASS"],
            ["2026-11-10 09:11", "2026-11-10 09:13", "INTEGRATE", "integration.md", "PASS"],
            ["2026-11-10 09:17", "2026-11-10 09:18", "INTEGRATE", "integration.md", "PASS"],
            ["2026-11-10 09:18", "2026-11-10 09:19", "REVIEW", "findings-r2.md", "PASS"],
            ["2026-11-10 09:19", "2026-11-10 09:21", "QA", "qa-r1.md", "PASS"],
            ["2026-11-10 09:21", "2026-11-10 09:35", "SHIP", "integration.md", "PASS"]],
    "counters": {"review": 2, "review_limit": 3, "review_extensions": 1, "qa": 0, "qa_limit": 3, "reissue": 0},
    "work_orders": {
        "WO-01": {"worktree": "/repo/.tempo/worktrees/NOV-592-wo-01", "branch": "tempo/NOV-592-wo-01", "status": "DONE",
                  "started": "2026-11-10 09:02", "finished": "2026-11-10 09:08"},
        "WO-02": {"status": "DONE", "started": "2026-11-10 09:02", "worktree": "/repo/.tempo/worktrees/NOV-592-wo-02",
                  "branch": "tempo/NOV-592-wo-02", "finished": "2026-11-10 09:10"}},
    "waiting": None, "next": "Draft PR open; one criterion needs manual QA", "agents": {}, "children": {},
    "autopilot": True,
    "decisions": [{"at": "2026-11-10 09:00", "kind": "GATE-SPEC", "question": "D-1: which way?", "choice": "(a)",
                   "why": "the other one changes a second screen", "from": "spec.md §1"}],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-state-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "0", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
                    "TEMPO_NOTIFY": "0"}  # `wait` starts no notifier here: no test sends a banner (tests below turn it on)
        self.d = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.use(self, self.tmp / "cache")

    def cmd(self, *args):
        return [sys.executable, str(SCRIPTS / "tempo_state.py"), args[0], str(self.d), *map(str, args[1:])]

    def state(self, *args, code=0):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        rc = 0
        subagents = self.env.get("TEMPO_SUBAGENTS") or str(
            Path(self.env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects")
        tempo_state.known_agent.__defaults__[0].clear()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(tempo_state.tempo_procs, "HOME_CACHE", Path(self.env["TEMPO_CACHE"])), \
                mock.patch.object(tempo_state, "SUBAGENTS", subagents), \
                contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            try:
                rc = tempo_state.main([args[0], str(self.d), *map(str, args[1:])])
                rc = 0 if rc is None else int(rc)
            except SystemExit as ex:
                if ex.code is None or ex.code == 0:
                    rc = 0
                elif isinstance(ex.code, int):
                    rc = ex.code
                else:
                    buf_err.write(str(ex.code) + "\n")
                    rc = 1
        self.assertEqual(rc, code, buf_out.getvalue() + buf_err.getvalue())
        return buf_out.getvalue()

    def init(self, *extra):
        self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "Title", "--base-branch", "main",
                   "--base-commit", "abc", *extra)

    def json(self):
        return tempo_state.read(self.d)

    def review_round(self):
        """A review round as 3.10 runs it: the bump, then its first reviewer starts. A round that never
        started is reused by the next plain bump (#101)."""
        out = self.state("bump", "review")
        n = self.json()["counters"]["review"]
        self.state("agent", "start", f"rev-{n}", "--label", f"reviewer-correctness-r{n}", "--output", f"review/correctness-r{n}.md")
        return out


class Lock(Base):
    def test_two_concurrent_wo_updates_both_persist(self):
        self.init()
        with tempo_db.open_backend(tempo_db.location()).write():
            procs = [subprocess.Popen(self.cmd("wo", wo, "--status", "BUILDING"), env=self.env, stdout=subprocess.DEVNULL)
                     for wo in ("WO-01", "WO-02")]
            self.addCleanup(lambda: [p.kill() for p in procs if p.poll() is None])
            time.sleep(1)
            self.assertEqual([p.poll() for p in procs], [None, None])  # both wait for the store's lock
            self.assertEqual(self.json()["work_orders"], {})
        self.assertEqual([p.wait(20) for p in procs], [0, 0])
        self.assertEqual(sorted(self.json()["work_orders"]), ["WO-01", "WO-02"])

        names = [f"WO-{n:02d}" for n in range(3, 13)]
        procs = [subprocess.Popen(self.cmd("wo", wo, "--status", "BUILDING"), env=self.env, stdout=subprocess.DEVNULL)
                 for wo in names]
        self.assertEqual([p.wait(30) for p in procs], [0] * len(names))
        self.assertEqual(sorted(self.json()["work_orders"]), ["WO-01", "WO-02", *names])
        events = tempo_state.events(self.d)
        self.assertEqual(sorted(e["wo"] for e in events if e["ev"] == "wo"), ["WO-01", "WO-02", *names])

    def test_the_lock_is_free_during_the_teardown(self):
        self.init()
        tempo_state.change_procs(self.d, lambda rows: rows.append({"label": "slow", "stop": "sleep 3"}))
        p = subprocess.Popen(self.cmd("set", "--status", "ABORTED"), env=self.env, stdout=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        for _ in range(100):  # the event is committed with the change
            if any(e["ev"] == "set" for e in tempo_state.events(self.d)):
                break
            time.sleep(0.1)
        time.sleep(0.5)
        with tempo_db.open_backend(tempo_db.location(), limit=1).write():  # raises when the command still holds it
            pass
        self.assertIsNone(p.poll())  # the stop command is still running
        self.assertEqual(p.wait(30), 0)

    def test_no_folder_and_the_dashboard_list(self):
        r = subprocess.run(self.cmd("show"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("is not a task", r.stderr)
        self.assertFalse(self.d.exists())
        self.init()
        self.state("set", "--lane", "M")
        self.assertEqual([p.name for p in self.d.iterdir()], [".task"])
        r = subprocess.run([sys.executable, "-c", "import sys, tempo_dash, pathlib; "
                            "print('\\n'.join(tempo_dash.files(pathlib.Path(sys.argv[1]))))", str(self.d)],
                           capture_output=True, text=True, env={**self.env, "PYTHONPATH": str(SCRIPTS)})
        self.assertEqual(r.stdout.split(), [], r.stderr)  # the state is in the store: no file of it is in the folder


class Counters(Base):
    def test_a_qa_report_raises_the_counter_and_prints_the_limit_line(self):
        self.init("--qa-limit", "2")
        state_seed.seed_task(self.d.parent, self.d.name, {**self.json(), "stage": "QA"})
        out = self.state("log", "QA", "qa-r1.md", "FAIL")
        self.assertEqual((self.json()["counters"]["qa"], out.count("\n")), (1, 1), out)
        out = self.state("log", "QA", "qa-r2.md", "FAIL")  # a FAIL at the limit: said, and still exit 0 (3.11)
        self.assertEqual(out.splitlines(), [f"STATE: {self.d.as_posix()}  STAGE: QA  STATUS: RUNNING",
                                            "LIMIT: qa rounds 2 of 2; raise LOOP-LIMIT"])
        out = self.state("log", "QA", ".tempo/T-001/qa-r3.md", "FAIL")
        self.assertEqual(out.splitlines()[1], "LIMIT: qa rounds 3 of 2; raise LOOP-LIMIT")
        self.assertEqual(self.json()["counters"]["qa"], 3)
        self.assertEqual(self.state("log", "QA", "qa-r3.md", "PASS").count("\n"), 1)  # a PASS never prints it
        self.state("log", "QA", "qa-joint-r9.md", "PASS")
        self.state("log", "REVIEW", "qa-r9.md", "PASS")
        self.state("log", "JOINT-QA", "qa-r9.md", "PASS")
        self.assertEqual(self.json()["counters"]["qa"], 3)
        self.state("set", "--stage", "CI-WAIT")
        self.assertEqual(self.state("log", "CI-WAIT", "qa-r4.md", "FAIL").count("\n"), 1)  # a CI round: ci_rounds bounds it
        self.assertEqual(self.json()["counters"]["qa"], 4)
        self.state("set", "--stage", "JOINT-QA")  # a workspace's joint rounds count under JOINT-QA (6.7)
        out = self.state("log", "JOINT-QA", "qa-joint-r5.md", "FAIL")
        self.assertEqual((self.json()["counters"]["qa"], out.splitlines()[1]), (5, "LIMIT: qa rounds 5 of 2; raise LOOP-LIMIT"))

        self.d = self.tmp / "repo" / ".tempo" / "T-002"  # `bump` keeps its own lines
        self.init("--qa-limit", "2")
        self.state("bump", "qa")
        self.state("bump", "qa")
        self.assertEqual(self.state("bump", "qa", code=2),
                         "HARD STOP: qa rounds 3 of 2 plus 0 extensions; ship open findings as known risks\n")
        self.review_round(), self.review_round(), self.review_round()
        self.assertEqual(self.state("bump", "review", code=1), "LIMIT: review rounds 4 of 3; raise LOOP-LIMIT\n")
        self.review_round()  # the extension round takes the held count
        self.assertIn("HARD STOP: review rounds 5 of 3 plus 1 extensions", self.state("bump", "review", code=2))

    def test_a_held_review_count_is_taken_once_by_the_next_round(self):
        self.init()
        self.state("bump", "review", "--hold")  # an integrate FAIL counts round 1 before its fix
        self.state("bump", "review", "--hold")  # a second FAIL counts round 2
        self.assertIn("Round counted, not yet reviewed", tempo_state.render(tempo_state.read(self.d)))
        self.assertEqual(self.review_round(), "HELD: review round 2 was counted already; review it\n")
        self.assertEqual(self.json()["counters"]["review"], 2)
        self.review_round()  # nothing held: round 3 counts
        self.assertIn("LIMIT: review rounds 4 of 3", self.state("bump", "review", code=1))
        self.assertIn("HELD: review round 4", self.review_round())  # Jorge chose the extension: no second bump
        self.assertIn("HARD STOP: review rounds 5 of 3", self.state("bump", "review", code=2))
        self.assertEqual(self.json()["counters"]["review"], 4)  # no round ran: the refused count is given back (#110)
        self.state("set", "--review-limit", "5")
        self.assertIn("STATE:", self.review_round())  # `review-limit 5` gives exactly round 5
        self.assertIn("LIMIT: review rounds 6 of 5", self.state("bump", "review", code=1))
        self.state("set", "--review-hold", "off")  # Jorge shipped at LOOP-LIMIT: the held round never runs
        self.assertIn("HARD STOP: review rounds 7 of 5", self.state("bump", "review", code=2))
        self.assertEqual(self.json()["counters"]["review"], 6)
        self.assertIn("HARD STOP: review rounds 7 of 5", self.state("bump", "review", "--hold", code=2))
        self.assertEqual(self.json()["counters"]["review"], 7)  # an integrate FAIL past it keeps its held count (3.9)
        self.state("bump", "qa", "--hold", code=1)

    def test_a_round_counted_but_never_started_is_reused(self):
        self.init()
        self.state("bump", "review")
        # The session died before the reviewers started: resume runs 3.10.1 again (#101).
        self.assertEqual(self.state("bump", "review"), "REUSED: review round 1 was counted and never started; review it\n")
        self.assertEqual(self.json()["counters"]["review"], 1)
        self.state("agent", "start", "r1", "--label", "reviewer-correctness-r1", "--output", "review/correctness-r1.md")
        self.assertIn("STATE:", self.state("bump", "review"))  # round 1 started: this is round 2
        self.assertEqual(self.json()["counters"]["review"], 2)
        self.state("log", "REVIEW", "findings-r2.md", "FAIL")  # a round logged without an agent start also started
        self.state("bump", "review")
        self.assertEqual(self.json()["counters"]["review"], 3)

        self.d = self.tmp / "repo" / ".tempo" / "T-002"  # a held count taken, then the same crash
        self.init()
        self.state("bump", "review", "--hold")
        self.assertIn("HELD: review round 1", self.state("bump", "review"))
        self.assertIn("REUSED: review round 1", self.state("bump", "review"))
        self.state("bump", "review", "--hold")  # an integrate FAIL counts a new round: nothing is reused
        self.assertIn("HELD: review round 2", self.state("bump", "review"))
        (self.d / "review").mkdir()
        (self.d / "review" / "spec-r2.md").write_text("x")  # a reviewer wrote its file before the crash
        self.assertIn("STATE:", self.state("bump", "review"))
        self.assertEqual(self.json()["counters"]["review"], 3)
        self.state("set", "--stage", "DONE")
        self.assertEqual(set(self.json()["counters"]), set(OLD_STATE["counters"]))

    @staticmethod
    def findings(*found, left=()):
        """A findings file with the given (severity, problem) §2 findings; `left` names the F-n left open in §5."""
        body = "\n".join(f"### F-{i}: {sev} · `app.py:1` · Lens: CORRECTNESS · Owner: WO-01\n- Problem: {problem}\n"
                         for i, (sev, problem) in enumerate(found, 1))
        return (f"# Findings: T-001 / R1\n\n## 2 Confirmed findings\n{body}\n## 5 Left open\n"
                + "".join(f"- {f}: a docs finding\n" for f in left) + "\n## 6 Result\n- FAIL\n")

    def test_a_round_failed_only_on_fix_introduced_findings_counts_and_is_reported_apart(self):
        self.init()  # #201: limit 3, one extension; round 3 fails only on what the round 2 fix introduced
        self.state("set", "--stage", "REVIEW")
        (self.d / "findings-r1.md").write_text(self.findings(("MEDIUM", "a design gap. NIL")))
        (self.d / "findings-r2.md").write_text(self.findings(("MEDIUM", "a missed check. NIL"), ("LOW", "INTRODUCED BY r1 F-1")))
        (self.d / "findings-r3.md").write_text(self.findings(("MEDIUM", "the r2 fix broke Save. INTRODUCED BY r2 F-1"),
                                                             ("LOW", "a docs list. NIL"), left=["F-2"]))
        for n in (1, 2, 3):
            self.review_round()
            self.state("log", "REVIEW", f"findings-r{n}.md", "FAIL")
        self.assertEqual(self.json()["counters"]["review_fix_only"], [3])  # r2's introduced finding is only LOW
        self.assertEqual(self.state("bump", "review", code=1),
                         "LIMIT: review rounds 4 of 3 (1 failed only on fix-introduced findings); raise LOOP-LIMIT\n")
        self.assertIn("- Review rounds: 4 of 3 (1 failed only on fix-introduced findings). Extensions: 1",
                      tempo_state.render(tempo_state.read(self.d)))
        self.review_round()  # the extension round still counts the fix-introduced round
        self.state("log", "REVIEW", "findings-r4.md", "PASS")
        self.assertEqual(self.json()["counters"]["review_fix_only"], [3])
        (self.d / "findings-r3.md").write_text(self.findings(("HIGH", "an original defect. NIL")))
        self.state("log", "REVIEW", "findings-r3.md", "FAIL")  # the round logged again after its findings changed
        self.assertNotIn("review_fix_only", self.json()["counters"])
        self.assertIn("- Review rounds: 4 of 3. Extensions: 1", tempo_state.render(tempo_state.read(self.d)))

    def test_log_sets_the_next_stage_and_step_in_the_same_write(self):
        self.init()
        self.state("set", "--stage", "REVIEW")
        self.state("log", "REVIEW", "findings-r1.md", "FAIL", "--to", "BUILD", "--next", "Fix WO-01 from findings-r1.md")
        st = self.json()
        self.assertEqual((st["stage"], st["next"], st["log"][-1][2:]),
                         ("BUILD", "Fix WO-01 from findings-r1.md", ["REVIEW", "findings-r1.md", "FAIL"]))
        events = tempo_state.events(self.d)
        self.assertEqual((events[-1]["ev"], events[-1]["state"]), ("log", "BUILD/RUNNING"))
        self.state("log", "BUILD", "report-01.md", "PASS")
        self.assertIsNone(self.json()["next"])  # without --next a log still clears it
        r = subprocess.run(self.cmd("log", "BUILD", "report-01.md", "PASS", "--to", "DONE"),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 2, r.stdout)  # DONE tears the task down: only `set` does that
        self.assertEqual(self.json()["stage"], "BUILD")


class Overlap(Base):
    """Review and QA beside the integrate's run (orchestrator 3.9.1)."""

    def write(self, name, text="x"):
        p = self.d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def report(self, head, name="integration.md"):
        self.write(name, f"## 4 Verification\n- `t`: exit 0, run 1, TREE {head} clean AT /x\n")

    def start(self, head="a" * 40):
        self.init()
        self.state("set", "--stage", "INTEGRATE")
        self.state("overlap", "--head", head)

    def round_ran(self):
        n = self.review_round() and self.json()["counters"]["review"]
        for name in (f"review/correctness-r{n}.md", f"findings-r{n}.md", "qa-r1.md"):
            self.write(name)

    def counters(self):
        c = self.json()["counters"]
        return c["review"], bool(c.get("review_held"))

    def test_nothing_moves_on_until_the_integrate_passed(self):
        self.start()
        self.round_ran()
        self.assertIn("Integrate running on " + "a" * 40, tempo_state.render(tempo_state.read(self.d)))
        for args in (("log", "REVIEW", "findings-r1.md", "PASS"), ("log", "QA", "qa-r1.md", "PASS"),
                     ("log", "INTEGRATE", "integration.md", "BLOCKED", "--to", "QA"), ("set", "--stage", "SHIP"),
                     ("set", "--status", "DONE"), ("bump", "review", "--hold"),
                     ("log", "INTEGRATE", "integration.md", "FAIL", "--to", "REVIEW")):
            r = subprocess.run(self.cmd(*args), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("tempo_state:", r.stderr, args)
        self.assertTrue((self.d / "findings-r1.md").exists())
        self.report("a" * 40)
        self.state("log", "INTEGRATE", "integration.md", "PASS", "--to", "REVIEW")
        self.assertNotIn("overlap", self.json())
        self.state("log", "REVIEW", "findings-r1.md", "PASS")
        self.assertEqual(self.counters(), (1, False))

    def test_a_red_integrate_voids_the_round_and_counts_only_itself(self):
        self.write("findings-r0.md")  # an earlier round's file and an order check are not this head's
        self.write("review/order-01.md")
        self.start()
        self.round_ran()
        out = self.state("log", "INTEGRATE", "integration.md", "FAIL", "--to", "BUILD")
        self.assertIn("VOID:", out)
        for name in ("review/correctness-r1.md", "findings-r1.md", "qa-r1.md"):
            self.assertFalse((self.d / name).exists(), name)
            self.assertTrue((self.d / "void" / ("a" * 12) / name).exists(), name)
        self.assertTrue((self.d / "findings-r0.md").exists() and (self.d / "review/order-01.md").exists())
        self.state("bump", "review", "--hold")
        self.assertEqual(self.counters(), (1, True))  # one FAIL, one round: the voided review cost none

        # the fix: the held count is taken by the next overlapped round, and a second FAIL still counts
        self.state("overlap", "--head", "b" * 40)
        self.round_ran()
        self.state("log", "INTEGRATE", "integration.md", "FAIL")
        self.state("bump", "review", "--hold")
        self.assertEqual(self.counters(), (2, True))
        self.state("overlap", "--head", "c" * 40)
        self.round_ran()
        self.report("c" * 40)
        self.state("log", "INTEGRATE", "integration.md", "PASS", "--to", "REVIEW")
        self.assertEqual(self.counters(), (2, False))

    def test_another_head_voids_the_open_one_and_the_same_head_keeps_it(self):
        self.start()
        self.round_ran()
        self.state("overlap", "--head", "a" * 40)
        self.assertTrue((self.d / "findings-r1.md").exists())
        self.assertIn("VOID:", self.state("overlap", "--head", "b" * 40))
        self.assertFalse((self.d / "findings-r1.md").exists())
        self.assertEqual(self.counters(), (0, False))
        self.assertIn("STATE:", self.review_round())  # counts afresh: nothing reused from the voided one
        self.assertEqual(self.counters(), (1, False))


    def refused(self, *args):
        r = subprocess.run(self.cmd(*args), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, (args, r.stdout, r.stderr))
        self.assertIn("tempo_state:", r.stderr, args)

    def test_an_ended_and_revived_task_keeps_the_open_integrate(self):
        for end in (("drop", "--why", "x"), ("set", "--status", "FAILED"), ("set", "--status", "ABORTED")):
            self.d = self.tmp / "repo" / ".tempo" / f"T-{end[-1]}"
            self.start()
            self.state(*end)
            self.state("set", "--status", "RUNNING")
            self.assertIn("overlap", self.json(), end)
            self.refused("set", "--stage", "SHIP")
            self.refused("log", "REVIEW", "findings-r1.md", "PASS")

    def test_only_a_report_of_the_open_head_passes_it(self):
        self.start()
        self.refused("log", "INTEGRATE", "integration.md", "PASS")  # no report
        self.report("b" * 40)  # an earlier round's
        self.refused("log", "INTEGRATE", "integration.md", "PASS")
        self.report("a" * 40, "integration-docs-1.md")
        self.refused("log", "INTEGRATE", "integration-docs-1.md", "PASS")
        self.write("integration.md", "## 4 Verification\n- NIL\n")  # names no head
        self.refused("log", "INTEGRATE", "integration.md", "PASS")
        self.assertIn("overlap", self.json())
        self.report("a" * 12)  # a short sha of the same head
        self.state("log", "INTEGRATE", "integration.md", "PASS")
        self.assertNotIn("overlap", self.json())

    def test_an_open_integrate_holds_back_a_build_and_a_pr(self):
        self.start()
        self.refused("set", "--stage", "BUILD")
        self.refused("log", "BUILD", "report-01.md", "PASS", "--to", "BUILD")
        self.refused("set", "--pr", "https://example.test/o/r/pull/1")
        self.assertNotIn("SHIP", tempo_state.render(tempo_state.read(self.d)))


class Critical(Base):
    def test_a_dropped_child_stays_listed_as_dropped(self):
        self.init()
        self.state("child", "api", "--folder", self.tmp / "api")
        self.state("child", "web", "--folder", self.tmp / "web")
        self.state("child", "api", "--drop")
        self.assertEqual({k: v.get("dropped", False) for k, v in self.json()["children"].items()}, {"api": True, "web": False})
        self.assertIn("| api | DROPPED |", (self.d / "tracker.md").read_text())
        self.assertRegex(tempo_state.render(tempo_state.read(self.d)), r"- api \| \S+ \| DROPPED \|")
        self.state("child", "api", "--folder", self.tmp / "api")  # registering it again keeps it dropped
        self.assertTrue(self.json()["children"]["api"]["dropped"])
        self.state("child", "db", "--drop")  # a dependent never registered
        self.assertIn("| db | DROPPED |", (self.d / "tracker.md").read_text())

    def test_decide_refuses_a_stopped_workspace_child(self):
        self.init()
        r = subprocess.run(self.cmd("decide", "CHILD-STOPPED", "--question", "q", "--choice", "c", "--why", "w"),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("does not accept CHILD-STOPPED", r.stderr)

    def test_decide_refuses_an_unreviewed_repro_test(self):
        self.init()
        r = subprocess.run(self.cmd("decide", "REPRO-TEST", "--question", "q", "--choice", "c", "--why", "w"),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("does not accept REPRO-TEST", r.stderr)

    def test_decide_refuses_a_failed_audit(self):
        self.init()
        r = subprocess.run(self.cmd("decide", "AUDIT", "--question", "q", "--choice", "c", "--why", "w"),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("does not accept AUDIT", r.stderr)

    def test_decide_takes_a_small_ask_only_from_its_section(self):
        self.init()
        def decide(*src):
            return subprocess.run(self.cmd("decide", "SMALL-ASK", "--question", "q", "--choice", "c", "--why", "w", *src),
                                  capture_output=True, text=True, env=self.env)
        for bad in ((), ("--from", "esc-1.md"), ("--from", "3.8")):
            r = decide(*bad)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("SMALL-ASK needs --from naming its section", r.stderr)
        self.assertEqual(decide("--from", "1.4").returncode, 0)
        self.assertEqual(decide("--from", "3.8 step 2").returncode, 0)
        self.assertIn("| SMALL-ASK | q | Chose: c | Why: w | From: 1.4", (self.d / "decisions.md").read_text())

    def test_decide_supersedes_a_decision_only_with_jorges_answer(self):
        self.init()
        self.state("decide", "LOOP-LIMIT", "--question", "Integrate red at the limit?", "--choice", "(a)", "--why", "w")
        r = subprocess.run(self.cmd("decide", "--supersede", "D-2", "--gate", "yes"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, "no decision D-2" in r.stderr), (1, True), r.stderr)
        r = subprocess.run(self.cmd("decide", "--supersede", "D-1"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, "needs --gate" in r.stderr), (1, True), r.stderr)
        r = subprocess.run(self.cmd("decide", "GATE-SPEC"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, "needs KIND, --question" in r.stderr), (1, True), r.stderr)
        self.state("decide", "--supersede", "D-1", "--gate", "(c) drop AC-3")
        text = (self.d / "decisions.md").read_text()
        self.assertRegex(text, r"- D-1 \| .* \| LOOP-LIMIT \| Integrate red at the limit\? \| Chose: \(a\) \| Why: w \| "
                               r"SUPERSEDED [^:]+:\d\d: Jorge answered: \(c\) drop AC-3\n")
        self.assertEqual(self.json()["decisions"][0]["superseded"]["gate"], "(c) drop AC-3")

    def test_decide_records_an_accepted_audit_mismatch_by_its_hash(self):
        self.init()
        for bad in (("--hash", "abc1234"), ("--gate", "(b)"), ("--hash", "HEAD", "--gate", "(b)")):
            r = subprocess.run(self.cmd("decide", "--accept-audit", "3", *bad), capture_output=True, text=True, env=self.env)
            self.assertEqual((r.returncode, "needs --hash" in r.stderr), (1, True), r.stderr)
        self.state("decide", "--accept-audit", "3", "--hash", "abc1234", "--gate", "(b) accepted: ship it")
        self.state("decide", "--accept-audit", "4", "--hash", "def5678", "--gate", "(b) accepted")
        text = (self.d / "decisions.md").read_text()
        self.assertIn("## 1 Decisions\n- NIL\n\n## 2 Accepted audit mismatches\n", text)
        self.assertRegex(text, r"- A-1 \| [^|]+ \| check 3 \| tree abc1234 \| Jorge answered: \(b\) accepted: ship it\n"
                               r"- A-2 \| [^|]+ \| check 4 \| blob def5678 \| Jorge answered: \(b\) accepted\n")

    def test_decide_refuses_the_stops_4_5_1_keeps_beyond_the_kinds(self):
        def decide(kind, q="q", c="c", w="w"):
            return subprocess.run(self.cmd("decide", kind, "--question", q, "--choice", c, "--why", w),
                                  capture_output=True, text=True, env=self.env)
        self.init("--qa-limit", "1")
        self.review_round(), self.review_round(), self.review_round()
        self.state("bump", "review", code=1)
        self.assertEqual(decide("LOOP-LIMIT").returncode, 0)  # review's LOOP-LIMIT: autopilot takes it
        self.assertIn("LIMIT: qa", self.state("log", "QA", "qa-r1.md", "FAIL"))
        r = decide("loop-limit", c="(a) one more QA round")
        self.assertEqual((r.returncode, "LOOP-LIMIT from QA" in r.stderr), (1, True), r.stderr)
        self.assertEqual(decide("FIX-CHAIN").returncode, 0)  # the first one
        self.assertIn("second FIX-CHAIN", decide("FIX-CHAIN").stderr)
        self.assertIn("NEEDS-JORGE", decide("GATE-CLARIFY", q="Which tier? NEEDS-JORGE").stderr)
        self.assertIn("without a recommendation", decide("GATE-SPEC", w=" ").stderr)
        self.assertEqual(len(self.json()["decisions"]), 2)

    def test_critical_on_or_off_past_triage_needs_the_gate(self):
        self.init()
        self.state("set", "--critical", "on")  # during TRIAGE: from the Task Card, no gate
        self.state("set", "--critical", "off")  # during TRIAGE off needs no gate either
        self.state("set", "--stage", "BUILD")
        r = subprocess.run(self.cmd("set", "--critical", "on"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("critical after triage needs Jorge's gate: pass --gate '<his answer>'", r.stderr)
        self.assertFalse(self.json().get("critical"))
        self.state("set", "--critical", "on", "--gate", "yes, run the web suite")
        st = self.json()
        self.assertTrue(st["critical"])
        self.assertEqual([(g["stage"], g["answer"]) for g in st["gates"]], [("BUILD", "yes, run the web suite")])
        ev = tempo_state.events(self.d)
        self.assertEqual(ev[-1]["gate"], "yes, run the web suite")
        self.assertIn("| BUILD | GATE critical on | Jorge: yes, run the web suite", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--critical", "on")  # already on: no change, no gate
        r = subprocess.run(self.cmd("set", "--critical", "off"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("critical after triage needs Jorge's gate", r.stderr)
        self.assertTrue(self.json()["critical"])
        self.state("set", "--critical", "off", "--gate", "no, drop it")
        st = self.json()
        self.assertFalse(st["critical"])
        self.assertEqual(st["gates"][-1]["gate"], "critical off")
        self.assertIn("| BUILD | GATE critical off | Jorge: no, drop it", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--stage", "TRIAGE")  # moving back does not reopen the ungated call
        r = subprocess.run(self.cmd("set", "--critical", "on"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)


class Watch(Base):
    def watch(self, out, idle, *extra, **kw):
        return subprocess.Popen(self.cmd("watch", "--file", out, "--idle", idle, "--poll", "0.2", *extra), stdout=subprocess.PIPE,
                                text=True, env=self.env, **kw)

    def test_done_when_the_agent_is_off_the_in_flight_list(self):
        self.init()
        out = self.tmp / "agent.output"
        out.write_text("x")
        self.state("agent", "start", "a1", "--label", "builder-WO-01", "--output", ".tempo/T-001/wo-01-report.md")
        p = self.watch(out, 30, "--agent", "a1")
        time.sleep(0.6)
        self.assertIsNone(p.poll())  # still in flight
        self.state("agent", "done", "a1")
        self.assertEqual(p.communicate(timeout=10)[0], f"DONE: {out}\n")

    def test_several_agents_in_one_watch(self):
        self.init()
        files = [self.tmp / f"{x}.output" for x in "ab"]
        for f, aid in zip(files, "ab"):
            f.write_text("x")
            self.state("agent", "start", aid, "--label", f"scout-{aid}", "--output", f".tempo/T-001/explore/{aid}.md")
        extra = ["--file", files[1], "--agent", "a", "--agent", "b"]
        p = self.watch(files[0], 30, *extra)
        time.sleep(0.6)
        self.state("agent", "done", "a")
        time.sleep(0.8)
        self.assertIsNone(p.poll())  # b still runs
        self.state("agent", "done", "b")
        self.assertEqual(p.communicate(timeout=10)[0], f"DONE: {files[0]}\nDONE: {files[1]}\n")
        self.state("agent", "start", "a", "--label", "scout-a", "--output", ".tempo/T-001/explore/a.md")
        out = self.watch(files[0], 1, *extra).communicate(timeout=10)[0]
        self.assertIn(f"STALL: {files[0]}", out)
        self.assertIn(f"UNWATCHED: {files[1]}", out)

    def test_several_agents_start_from_their_prompt_records(self):
        self.init()
        (self.d / "prompts").mkdir()
        for x in ("scout-A", "scout-B"):
            (self.d / "prompts" / f"{x}.json").write_text(json.dumps(
                {"label": x, "output": f"{self.d}/explore/{x[-1]}.md", "prompt": f"{self.d}/prompts/{x}.md"}))
        self.state("agent", "start", "scout-A=a1", "scout-B=b2")
        st = tempo_state.read(self.d)
        self.assertEqual({k: v["label"] for k, v in st["agents"].items()}, {"a1": "scout-A", "b2": "scout-B"})
        events = tempo_state.events(self.d)
        self.assertEqual([(e["id"], e["label"]) for e in events if e["ev"] == "agent"], [("a1", "scout-A"), ("b2", "scout-B")])
        self.state("agent", "done", "a1", "b2")
        self.assertEqual(tempo_state.read(self.d)["agents"], {})
        for bad in (["scout-C=c3"], ["c3", "d4", "--label", "x", "--output", "y.md"]):
            r = subprocess.run(self.cmd("agent", "start", *bad), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, r.stdout)

    def test_a_finished_order_takes_its_builder_off_the_list(self):
        self.init()
        self.state("agent", "start", "a1", "--label", "builder-WO-01", "--output", ".tempo/T-001/report-01.md")
        self.state("agent", "start", "a2", "--label", "builder-WO-02", "--output", ".tempo/T-001/report-02.md")
        self.state("wo", "WO-01", "--status", "DONE")
        self.assertEqual(list(tempo_state.read(self.d)["agents"]), ["a2"])

    def test_stall_gone_and_a_busy_file(self):
        self.init()
        out = self.tmp / "agent.output"
        out.write_text("x")
        p = self.watch(out, 1)
        self.assertRegex(p.communicate(timeout=10)[0], rf"^STALL: {re.escape(str(out))} unchanged for \d+s and no test run active\n$")
        p = self.watch(out, 30)
        time.sleep(0.5)
        out.unlink()
        self.assertEqual(p.communicate(timeout=10)[0], f"GONE: {out}\n")
        out.write_text("x")
        p = self.watch(out, 1.5)
        for _ in range(8):  # 3.2 s of an agent that keeps writing: never a stall
            time.sleep(0.4)
            out.write_text(out.read_text() + "x")
            self.assertIsNone(p.poll())
        self.assertIn("STALL:", p.communicate(timeout=10)[0])  # then it goes quiet

    def test_a_live_run_of_the_task_is_activity(self):
        self.init()
        out = self.tmp / "agent.output"
        out.write_text("x")
        run = self.tmp / "tempo-run-live"
        run.mkdir()
        (run / "opts.json").write_text(json.dumps({"log": str(run / "out.log"), "pid": os.getpid()}))
        tempo_state.add_event(self.d, ev="run", dir=str(run))
        p = self.watch(out, 1)
        time.sleep(2.5)
        self.assertIsNone(p.poll())  # the worker (this test) is alive and the run has no result
        (run / "result.txt").write_text("done")
        self.assertIn("STALL:", p.communicate(timeout=10)[0])


class Ship(Base):
    def test_pr_logs_ship_once(self):
        self.init()
        self.state("log", "QA", "qa-r1.md", "PASS")
        self.state("set", "--stage", "SHIP")
        since = "2026-11-11 10:00"
        state_seed.seed_task(self.d.parent, self.d.name, {**self.json(), "stage_since": since})
        self.state("set", "--pr", "https://example.test/pull/1", "--stage", "DONE", "--next", "Jorge merges")
        st = self.json()
        self.assertEqual([e[2:] for e in st["log"]], [["QA", "qa-r1.md", "PASS"], ["SHIP", "pr.md", "PASS"]])
        self.assertEqual(st["log"][-1][0], since)  # SHIP's own start, not the moment of DONE
        self.assertEqual((st["pr"], st["stage"], st["status"], st["next"]),
                         ("https://example.test/pull/1", "DONE", "DONE", "Jorge merges"))
        self.state("set", "--pr", "https://example.test/pull/2")
        self.assertEqual(len(self.json()["log"]), 2)
        self.assertIn("| SHIP | pr.md | PASS", tempo_state.render(tempo_state.read(self.d)))

    def test_pr_on_an_empty_log_and_after_a_logged_ship(self):
        self.init()
        self.state("set", "--pr", "https://example.test/pull/1")
        self.assertEqual([e[2] for e in self.json()["log"]], ["SHIP"])
        self.d = self.tmp / "repo" / ".tempo" / "T-002"
        self.init()
        self.state("log", "SHIP", "integration.md", "PASS")  # what a FOLD logs
        self.state("set", "--pr", "https://example.test/pull/1")
        self.assertEqual([e[2:4] for e in self.json()["log"]], [["SHIP", "integration.md"]])

    def test_done_clears_next(self):
        self.init()
        self.state("set", "--next", "Open the PR")
        self.state("set", "--status", "FAILED")
        self.assertEqual(self.json()["next"], "Open the PR")  # only DONE clears it
        self.state("set", "--stage", "DONE")
        self.assertIsNone(self.json()["next"])
        self.assertIn("## 7 Next action\n- NIL", tempo_state.render(tempo_state.read(self.d)))


    def test_an_ended_task_moves_stage_only_when_reopened(self):
        self.init()
        self.state("set", "--pr", "https://example.test/pull/1", "--stage", "DONE")
        r = subprocess.run(self.cmd("set", "--stage", "BUILD"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the task is DONE; reopen it with --status RUNNING --stage BUILD", r.stderr)
        self.assertEqual((self.json()["stage"], self.json()["status"]), ("DONE", "DONE"))
        self.state("set", "--status", "RUNNING", "--stage", "BUILD", "--next", "Fix the PR comments")
        st = self.json()
        self.assertEqual((st["stage"], st["status"], st["pr"]), ("BUILD", "RUNNING", "https://example.test/pull/1"))
        self.state("agent", "start", "a1", "--label", "builder", "--output", "report-01.md")
        self.state("set", "--next", "Integrate")
        self.assertIn("a1", self.json()["agents"])  # a reopened task keeps its agents in flight
        self.state("set", "--stage", "DONE")
        self.assertEqual(self.json()["status"], "DONE")


class OldState(Base):
    def test_ci_wait_stage_and_its_counter(self):
        self.init()
        self.assertNotIn("ci", self.json()["counters"])  # no --ci-limit: the state an older TEMPO writes
        self.assertNotIn("CI rounds", self.state("show"))
        self.assertNotIn("LIMIT", self.state("bump", "ci"))  # no limit set: counts, never stops
        self.state("set", "--ci-limit", "2", "--pr", "https://example.test/pull/1", "--stage", "CI-WAIT")
        self.assertEqual((self.json()["stage"], self.json()["status"]), ("CI-WAIT", "RUNNING"))
        self.assertIn("CI rounds: 1 of 2", self.state("show"))
        self.state("bump", "ci", "--next", "CI round {n}: collect the evidence")  # one write: no crash gap (#110)
        self.assertEqual((self.json()["counters"]["ci"], self.json()["next"]), (2, "CI round 2: collect the evidence"))
        self.assertEqual(self.state("bump", "ci", "--next", "CI round {n}: collect", code=1), "LIMIT: ci rounds 3 of 2; raise CI-STUCK\n")
        self.assertEqual(self.json()["next"], "CI round 2: collect the evidence")  # a refused round sets no next step
        self.assertEqual(self.json()["counters"]["ci"], 2)  # the refused round is not counted
        self.state("set", "--ci-limit", "3")
        self.assertNotIn("LIMIT", self.state("bump", "ci"))  # `ci-limit <old + 1>` gives one more round
        self.state("log", "CI-WAIT", "ci/round-3.md", "PASS")
        self.state("set", "--stage", "DONE")
        self.assertEqual(self.json()["status"], "DONE")

    def test_init_with_a_ci_limit(self):
        self.init("--ci-limit", "3")
        self.assertEqual((self.json()["counters"]["ci"], self.json()["counters"]["ci_limit"]), (0, 3))

    def test_a_0_21_0_state_accepts_every_old_command(self):
        self.d.mkdir(parents=True)
        state_seed.seed_task(self.d.parent, self.d.name, OLD_STATE)
        self.assertIn("# Task State: NOV-592", self.state("show"))
        shown = json.loads(self.state("show", "--json"))  # read as a one-entry list of PRs (#170): the old keys are all there, unchanged
        self.assertEqual({k: v for k, v in shown.items() if k not in ("prs", "followups")}, OLD_STATE)
        self.assertEqual([(e["url"], e["number"], e["base"]) for e in shown["prs"]], [(OLD_STATE["pr"], 342, "develop")])
        self.assertEqual(shown["followups"], [])
        self.state("set", "--status", "RUNNING", "--stage", "REVIEW", "--next", "Fix round", "--lane", "L",
                   "--title", "T", "--task-branch", "feature/NOV-592", "--base-commit", "abc", "--review-limit", "3",
                   "--review-extensions", "1", "--autopilot", "on", "--mode", "FULL")
        self.state("agent", "start", "a1", "--label", "builder-wo-01", "--output", "report-01.md")
        self.state("agent", "start", "a2", "--label", "verifier", "--output", "findings-r3.md")
        self.state("agent", "done", "a1")
        self.state("wo", "WO-01", "--status", "BUILDING")
        self.state("wo", "WO-01", "--status", "DONE")
        self.state("log", "BUILD", "report-01.md", "PASS")
        self.state("log", "REVIEW", "findings-r3.md", "PASS")
        self.state("bump", "reissue")
        self.state("bump", "qa")
        self.assertIn("LIMIT: review rounds 4 of 3", self.state("bump", "review", code=1))
        self.state("decide", "SCOPE", "--question", "q", "--choice", "c", "--why", "w", "--from", "spec.md")
        self.state("wait", "esc-1.md")
        self.state("wait", "--clear")
        self.state("child", "S-1", "--folder", self.tmp / "child")
        self.state("tracker")
        self.state("set", "--pr", "https://example.test/pull/343", "--stage", "DONE")
        st = self.json()
        # the schema is the one 0.21.0 wrote, plus the PR list (#170) and the wait's number (the fleet's re-asked gate)
        self.assertEqual(set(st) - {"prs", "followups", "wait_seq"}, set(OLD_STATE))
        self.assertEqual(set(st["counters"]), set(OLD_STATE["counters"]))
        self.assertEqual((st["status"], st["next"], st["agents"], st["counters"]["review"], st["counters"]["qa"]),
                         ("DONE", None, {}, 4, 1))
        self.assertEqual(st["log"][:10], OLD_STATE["log"])
        self.assertEqual([e[2:4] for e in st["log"][10:]],
                         [["BUILD", "report-01.md"], ["REVIEW", "findings-r3.md"], ["SHIP", "pr.md"]])
        self.assertEqual(len(st["work_orders"]["WO-01"]["runs"]), 1)
        self.assertEqual(len(st["decisions"]), 2)
        self.assertIn("| S-1 |", (self.d / "tracker.md").read_text())


class Waiting(Base):
    """#129: a question to Jorge starts with one fixed line, so a person or a watcher tells it from progress."""

    def test_wait_prints_the_marker_last_and_a_bare_wait_repeats_it(self):
        self.init()
        line = f"TEMPO WAITING: T-001 TRIAGE {self.d.as_posix()}/esc-1.md"
        out = self.state("wait", "esc-1.md").splitlines()
        self.assertEqual(out[-1], line)
        self.assertEqual((self.json()["status"], self.json()["waiting"]), ("WAITING-ON-JORGE", "esc-1.md"))
        events = tempo_state.events(self.d)
        self.assertEqual(self.state("wait"), line + "\n")  # the reminder changes nothing
        self.assertEqual(tempo_state.events(self.d), events)
        self.state("wait", "--clear")
        r = subprocess.run(self.cmd("wait"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("waits on nothing", r.stderr)
        self.state("wait", "esc-1.md")
        r = subprocess.run(self.cmd("wait", ""), capture_output=True, text=True, env=self.env)  # an empty $ESC
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("needs a file", r.stderr)

    def test_each_new_wait_is_numbered_and_a_repeated_wait_is_not(self):
        self.init()
        self.state("wait", "plan.md")
        self.assertEqual(self.json()["wait_seq"], 1)
        self.state("wait", "plan.md")  # the same open question, written again: the same number
        self.assertEqual(self.json()["wait_seq"], 1)
        self.state("wait", "--clear")
        self.state("wait", "plan.md")  # asked again after an answer: a new question for the fleet
        self.assertEqual(self.json()["wait_seq"], 2)
        self.state("wait", "esc-1.md")
        self.assertEqual(self.json()["wait_seq"], 3)

    def notifier_env(self, **extra):
        """The env of a `wait` that runs the notifier to its end, with a recording stub for the desktop banner."""
        import notify_standin
        subprocess.run(["git", "init", "-q", str(self.tmp / "repo")], check=True)
        bindir = self.tmp / "bin"
        notify_standin.write_stubs(str(bindir), str(self.tmp / "stubs.jsonl"))
        env = {**self.env, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "TEMPO_NOTIFY_SYNC": "1",
               "TEMPO_NOTIFY_FILE": str(self.tmp / "no-notify.yaml"), "TEMPO_PUSHOVER_API": "http://127.0.0.1:9",
               "TEMPO_SLACK_API": "http://127.0.0.1:9/api", **extra}  # a stray key in the env never reaches a real api
        del env["TEMPO_NOTIFY"]
        for k in ("TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN",
                  "TEMPO_SLACK_CHANNEL"):
            env.pop(k, None)
        return env

    def stub_calls(self):
        p = self.tmp / "stubs.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_a_new_wait_starts_the_notifier_and_records_waiting_since(self):
        self.init()
        env = self.notifier_env()
        (self.d / "esc-1.md").write_text("# Escalation: T-001 / ESC-1\n\n## 1 Question\nGo on?\n")
        started = time.time()
        r = subprocess.run(self.cmd("wait", "esc-1.md"), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[-1], f"TEMPO WAITING: T-001 TRIAGE {self.d.as_posix()}/esc-1.md")
        s = self.json()
        self.assertRegex(s["waiting_since"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(s["wait_kind"], "question")
        self.assertEqual([(v["step"], v["channel"], v["result"]) for v in s["notified_via"]], [("alert", "desktop", "ok")])
        (call,) = self.stub_calls()  # one banner, from the stub, with the title and the sound of the alert
        self.assertIn("TEMPO T-001: asks you", json.dumps(call))
        if sys.platform == "darwin":
            self.assertIn('sound name "Glass"', call["argv"][2])
        self.assertLess(time.time() - started, 120)

    def test_wait_returns_before_a_detached_notifier_ends(self):
        self.init()
        env = self.notifier_env()
        del env["TEMPO_NOTIFY_SYNC"]
        (self.d / "esc-1.md").write_text("# E\n\n## 1 Question\nQ?\n")
        started = time.time()
        r = subprocess.run(self.cmd("wait", "esc-1.md"), capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(time.time() - started, 5)  # it does not wait for the notifier (which runs `uv` for its settings)
        for _ in range(100):  # the detached alert ends by itself
            if self.stub_calls():
                break
            time.sleep(0.2)
        self.assertEqual(len(self.stub_calls()), 1)

    def test_a_spawn_that_fails_leaves_wait_unharmed(self):
        self.init()
        import tempo_state
        with mock.patch.object(tempo_state.tempo_os, "spawn", side_effect=OSError("no fork")):
            tempo_state.start_notifier(self.d, "alert", 1)  # an error starting the notifier is swallowed

    def test_a_repeated_wait_sends_nothing_and_clear_removes_the_wait_keys(self):
        self.init()
        env = self.notifier_env()
        (self.d / "esc-1.md").write_text("# E\n\n## 1 Question\nQ?\n")
        for args in (("wait", "esc-1.md"), ("wait", "esc-1.md"), ("wait",)):
            r = subprocess.run(self.cmd(*args), capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.stub_calls()), 1)  # the repeat and the bare wait sent nothing new
        before = self.json()
        self.assertEqual(len(before["notified_via"]), 1)
        r = subprocess.run(self.cmd("wait", "--clear"), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.json()
        for k in ("waiting_since", "wait_kind", "notified_via"):
            self.assertNotIn(k, after)
        self.assertEqual(after["wait_seq"], before["wait_seq"])
        self.assertEqual(len(self.stub_calls()), 1)  # a clear sends no banner either

    def test_wait_kind_flag_and_derivation(self):
        self.init()
        self.state("wait", "esc-1.md")
        self.assertEqual(self.json()["wait_kind"], "question")
        for kind in ("pause", "external", "question"):
            self.state("wait", "--clear")
            self.state("wait", "esc-1.md", "--kind", kind)
            self.assertEqual(self.json()["wait_kind"], kind)
        self.state("wait", "--clear")
        self.state("set", "--stage", "SHIP")
        self.state("set", "--pr", "https://github.com/o/r/pull/1", "--stage", "CI-WAIT")
        self.state("wait", "pr.md")
        self.assertEqual(self.json()["wait_kind"], "external")  # pr.md at CI-WAIT
        self.state("wait", "--clear")
        self.state("wait", "esc-2.md")
        self.assertEqual(self.json()["wait_kind"], "question")  # any other file at CI-WAIT
        self.state("wait", "--clear")
        self.state("wait", "pr.md", "--kind", "question")
        self.assertEqual(self.json()["wait_kind"], "question")
        r = subprocess.run(self.cmd("wait", "x.md", "--kind", "bogus"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 2)

    def test_the_test_clock_stamps_waiting_since(self):
        self.init()
        subprocess.run(self.cmd("wait", "esc-1.md"), capture_output=True, text=True, check=True,
                       env={**self.env, "TEMPO_NOTIFY_NOW": "2026-12-18 23:10"})
        self.assertEqual(self.json()["waiting_since"], "2026-12-18 23:10")

    def test_autopilot_never_accepts_an_ask(self):
        self.init("--autopilot")
        r = subprocess.run(self.cmd("decide", "ASK", "--question", "Another branch works the ticket. Go on?",
                                    "--choice", "(a) go on", "--why", "w"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not accept ASK", r.stderr)


class Notified(Base):
    """`notified`: the notifier's record of one send, kept only while the task waits on that wait."""

    def record(self, seq, step="alert", channel="pushover", result="ok"):
        return self.state("notified", "--seq", seq, "--step", step, "--channel", channel, "--result", result)

    def test_notified_records_only_the_current_wait(self):
        self.init()
        self.state("wait", "esc-1.md")
        self.assertEqual(self.record(1).strip(), "ok")
        self.assertEqual(self.record(1, "15", "slack", "failed: server error 500").strip(), "ok")
        via = self.json()["notified_via"]
        self.assertEqual([(v["seq"], v["step"], v["channel"], v["result"]) for v in via],
                         [(1, "alert", "pushover", "ok"), (1, "15", "slack", "failed: server error 500")])
        self.assertRegex(via[0]["at"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        events = tempo_state.events(self.d)
        notified = [e for e in events if e["ev"] == "notified"]
        self.assertEqual([(e["seq"], e["step"], e["channel"], e["result"]) for e in notified],
                         [(1, "alert", "pushover", "ok"), (1, "15", "slack", "failed: server error 500")])
        self.assertEqual(self.record(2).strip(), "stale")  # another seq: dropped
        self.state("wait", "--clear")
        self.assertEqual(self.record(1).strip(), "stale")  # the task no longer waits
        self.state("wait", "esc-2.md")  # seq 2: the record of seq 1 arrives late
        self.assertEqual(self.record(1).strip(), "stale")
        self.assertEqual(self.json().get("notified_via", []), [])
        self.assertEqual(len([e for e in tempo_state.events(self.d)
                              if e["ev"] == "notified"]), 2)

    def test_a_result_that_starts_with_a_dash_or_holds_a_colon_is_kept_whole(self):
        self.init()
        self.state("wait", "esc-1.md")
        self.record(1, "alert", "desktop", "skipped: no desktop notifier")
        self.assertEqual(self.json()["notified_via"][0]["result"], "skipped: no desktop notifier")


class Explain(Base):
    """--explain (orchestrator 1.0.4, 3.6.1): the state remembers it, and a FULL task cannot build before Jorge answers."""

    def test_pending_shows_and_blocks_the_build(self):
        self.init("--explain")
        self.assertTrue(self.json()["explain"])
        self.assertIn("Explain: PENDING", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--stage", "BUILD", code=1)
        self.state("log", "HANDOFF", "wo-01.md", "PASS", "--to", "BUILD", code=1)
        self.state("set", "--stage", "HANDOFF")  # HANDOFF is not a build stage: PLAN-ONLY reaches it before GATE-PLAN

    def test_answer_clears_it(self):
        self.init("--explain")
        self.state("wait", "explain.md")
        self.assertIn("explain.md", self.state("wait"))
        self.state("wait", "--clear")
        self.state("set", "--explain", "off")
        self.assertNotIn("Explain: PENDING", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--stage", "BUILD")

    def test_plan_build_clears_it_in_the_same_call(self):
        self.init("--explain", "--mode", "PLAN-ONLY")
        self.state("set", "--stage", "PLANNED")
        self.state("set", "--mode", "FULL", "--stage", "BUILD", code=1)
        self.state("set", "--mode", "FULL", "--stage", "BUILD", "--explain", "off")

    def test_split_plan_build_clears_it_in_the_same_call(self):
        self.init("--explain", "--mode", "PLAN-ONLY")
        self.state("set", "--stage", "PLANNED")
        self.state("set", "--mode", "FULL", "--stage", "SLICES", code=1)
        self.state("set", "--mode", "FULL", "--stage", "SLICES", "--explain", "off", "--next", "Slices S-1 to S-2")

    def test_workspace_remembers_it(self):
        self.state("init", "--task", "T-001", "--flow", "WORKSPACE", "--title", "T", "--base-branch", "main",
                   "--base-commit", "NIL", "--autopilot", "--explain")
        self.assertIn("Explain: PENDING", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--mode", "FULL", "--stage", "REPOS", code=1)
        self.state("set", "--mode", "FULL", "--stage", "REPOS", "--explain", "off")

    def test_without_the_flag_nothing_changes(self):
        self.init()
        self.assertNotIn("explain", self.json())
        self.state("set", "--stage", "BUILD")

    def test_autopilot_never_accepts_it(self):
        self.init("--autopilot", "--explain")
        r = subprocess.run(self.cmd("decide", "GATE-EXPLAIN", "--question", "Build it this way?", "--choice", "yes",
                                    "--why", "w", "--from", "explain.md"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not accept GATE-EXPLAIN", r.stderr)


class PauseRequests(Base):
    """#258: a fleet worker parks itself when its fleet record carries a pause."""

    KEY = "K-1"

    def setUp(self):
        super().setUp()
        self.env["TEMPO_FLEET"] = self.KEY
        self.repo = self.tmp / "repo"

    def fleet_rec(self, pause=True, **fields):
        rec = {"key": self.KEY, "status": "RUNNING", "cwd": str(self.repo), "moves": 0, **fields}
        if pause:
            rec["pause"] = pause if isinstance(pause, dict) else {"at": 100.5, "by": "you"}
        state_seed.seed_record("fleet", self.KEY, rec, cache=self.tmp / "cache")

    def record(self):
        return state_seed.read_record("fleet", self.KEY, cache=self.tmp / "cache")

    def pause(self, *extra, code=0):
        return self.state("pause", *extra, code=code)

    def test_every_step_command_prints_the_pause_line_last(self):
        self.fleet_rec(pause={"at": 1.0, "by": "campaign:camp-1"})
        out = self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                         "--base-commit", "abc")
        for args in (("log", "TRIAGE", "task.md", "PASS", "--next", "go"), ("set", "--lane", "M"),
                     ("agent", "start", "a1", "--label", "scout", "--output", "explore/x.md"), ("agent", "done", "a1"),
                     ("wo", "WO-01", "--status", "ISSUED"), ("bump", "review"), ("bump", "review"),
                     ("child", "api", "--drop"), None):
            if args:
                out = self.state(*args)
            last = out.strip().splitlines()[-1]
            self.assertTrue(last.startswith("PAUSE: "), (args, out))
            self.assertIn("campaign camp-1", last)
            self.assertIn(f"pause {self.d.as_posix()}", last)
        self.assertNotIn("PAUSE:", self.state("show"))

    def test_no_line_while_waiting_on_jorge_or_ended_and_wait_keeps_its_last_line(self):
        self.fleet_rec()
        self.init()
        out = self.state("wait", "esc-1.md")
        self.assertTrue(out.strip().splitlines()[-1].startswith("TEMPO WAITING:"), out)
        self.assertNotIn("PAUSE:", self.state("set", "--lane", "M"))
        self.state("wait", "--clear")
        self.assertNotIn("PAUSE:", self.state("set", "--status", "ABORTED"))

    def test_another_tasks_record_or_a_broken_one_is_no_pause(self):
        self.init()
        for rec in ({"task_dir": str(self.tmp / "other" / ".tempo" / "T-9")}, {"cwd": str(self.tmp / "elsewhere")}):
            self.fleet_rec(**rec)
            self.assertNotIn("PAUSE:", self.state("set", "--next", "go"), rec)
        self.fleet_rec(task_dir=str(self.d), cwd=str(self.tmp / "elsewhere"))
        self.assertIn("PAUSE:", self.state("set", "--next", "go"))
        self.fleet_rec(pause=False)
        self.assertNotIn("PAUSE:", self.state("set", "--next", "go"))
        state_seed.break_record("fleet", self.KEY, cache=self.tmp / "cache")
        self.assertNotIn("PAUSE:", self.state("set", "--next", "go"))
        state_seed.drop_record("fleet", self.KEY, cache=self.tmp / "cache")
        self.assertNotIn("PAUSE:", self.state("set", "--next", "go"))

    def refused(self, why):
        before = json.dumps(tempo_state.read(self.d))
        r = subprocess.run(self.cmd("pause"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(why, r.stderr)
        self.assertEqual(json.dumps(tempo_state.read(self.d)), before)

    def test_refused_with_an_agent_in_flight_or_no_next_action(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        self.state("agent", "start", "a1", "--label", "scout-CODE", "--output", "explore/x.md")
        self.refused("scout-CODE")
        self.state("agent", "done", "a1")
        self.state("log", "TRIAGE", "task.md", "PASS")  # log clears the next action
        self.refused("Next action")
        self.state("set", "--stage", "CI-WAIT", "--next", "CI-WAIT: watch PR 7")
        self.refused("watch")
        self.state("set", "--next", "go", "--status", "WAITING-ON-JORGE")
        self.refused("WAITING-ON-JORGE")

    def child(self, *args):
        d = self.tmp / "api" / ".tempo" / "T-001"
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), args[0], str(d), *map(str, args[1:])],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return d, r.stdout

    def test_a_workspace_childs_agent_or_missing_next_action_refuses_the_parents_pause(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        cd, out = self.child("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                             "--base-commit", "abc", "--parent", self.d)
        self.assertIn("PAUSE:", out)  # a child reads the record through its parent folder
        self.state("child", "api", "--folder", cd)
        self.child("set", "--next", "go")
        self.child("agent", "start", "b1", "--label", "builder-api", "--output", "report-01.md")
        self.refused("builder-api")
        self.child("agent", "done", "b1")
        self.child("log", "TRIAGE", "task.md", "PASS")
        self.refused("Next action")
        self.state("child", "api", "--drop")
        self.assertIn("PAUSED:", self.pause())

    def test_a_childs_pause_line_names_the_parent_and_the_child_does_not_park(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        cd, _ = self.child("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                           "--base-commit", "abc", "--parent", self.d)
        self.state("child", "api", "--folder", cd)
        _, out = self.child("set", "--next", "go on")
        last = out.strip().splitlines()[-1]
        self.assertTrue(last.startswith("PAUSE: "), out)
        self.assertIn(f"`pause {self.d.resolve().as_posix()}`", last)
        before = json.dumps(tempo_state.read(cd))
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "pause", str(cd)], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"`pause {self.d.resolve().as_posix()}`", r.stderr)
        self.assertNotIn("PAUSED:", r.stdout)
        self.assertEqual(json.dumps(tempo_state.read(cd)), before)
        self.assertIn("PAUSED:", self.pause())

    def folder(self, repo, *args, parent=None):
        """A task folder of its own under <tmp>/<repo>, registered as its parent's child."""
        d = self.tmp / repo / ".tempo" / "T-001"
        self.at(d, "init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                "--base-commit", "abc", "--parent", parent or self.d)
        self.at(parent or self.d, "child", repo, "--folder", d)
        if args:
            self.at(d, "set", *args)
        return d

    def at(self, d, *args, code=0):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), args[0], str(d), *map(str, args[1:])],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    WATCH = ("--stage", "CI-WAIT", "--next", "CI-WAIT: watch PR 8")

    def test_a_parent_parks_while_one_child_is_in_a_ci_round_and_another_watches(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--stage", "CI-WAIT", "--next", "CI-WAIT: children watch their PRs (6.8.1)")
        self.folder("api", "--stage", "CI-WAIT", "--next", "CI round 1: build the fix WO-09")
        self.folder("web", *self.WATCH)
        self.assertIn("PAUSED:", self.pause())

    def test_a_parent_whose_children_all_watch_keeps_the_watch(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--stage", "CI-WAIT", "--next", "CI-WAIT: children watch their PRs (6.8.1)")
        self.folder("api", *self.WATCH)
        self.folder("web", "--stage", "CI-WAIT", "--next", "Workspace 6.8: mark the PR ready")
        self.refused("keep the watch, do not park")

    def test_a_ci_update_recorded_as_the_next_action_parks(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--stage", "CI-WAIT", "--next", "CI-WAIT: watch PR 7")
        self.refused("keep the watch, do not park")
        self.state("set", "--next", "CI-WAIT: update PR 7")
        self.assertIn("PAUSED:", self.pause())

    def test_a_slice_of_a_workspace_child_keeps_the_top_task_from_parking_and_is_stopped_with_it(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        child = self.folder("api", "--next", "go")
        cut = self.folder("api-s1", parent=child)
        top = f"`pause {self.d.resolve().as_posix()}`"
        out = self.at(cut, "agent", "start", "b1", "--label", "builder-WO-01", "--output", "report-01.md")
        self.assertIn(top, out.strip().splitlines()[-1])
        self.assertIn(top, self.at(cut, "pause", code=1))
        self.refused("builder-WO-01")
        self.at(cut, "agent", "done", "b1")
        self.at(cut, "log", "TRIAGE", "task.md", "PASS")  # log clears the next action
        self.refused("Next action")
        self.at(cut, "set", "--next", "go")
        pid = self.service(cut)
        out = self.pause()
        self.assertIn("PAUSED:", out)
        end = time.time() + 10
        while tempo_os.alive(pid) and time.time() < end:
            time.sleep(0.1)
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass
        self.assertFalse(tempo_os.alive(pid), out)

    def service(self, d):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_procs.py"), "start", "--task", str(d), "--label", "svc",
                            "--", "sleep 60"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = tempo_state.procs(d)
        pid = (row if isinstance(row, list) else row["procs"])[0]["pid"]
        self.addCleanup(lambda: tempo_os.alive(pid) and tempo_os.kill(pid, force=True, group=True))
        return pid

    def test_pause_parks_stops_services_keeps_worktrees_and_renders(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "build the next part")
        cd, _ = self.child("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                           "--base-commit", "abc", "--parent", self.d)
        self.state("child", "api", "--folder", cd)
        self.child("set", "--next", "go")
        tree = self.tmp / "repo" / ".tempo" / "worktrees" / "kept-tree"
        tree.mkdir(parents=True)
        pids = [self.service(self.d), self.service(cd)]
        out = self.pause()
        self.assertTrue(out.strip().splitlines()[-1].startswith("PAUSED:"), out)
        for pid in pids:
            end = time.time() + 10
            while tempo_os.alive(pid) and time.time() < end:
                time.sleep(0.1)
                try:
                    os.waitpid(pid, os.WNOHANG)
                except OSError:
                    pass
            self.assertFalse(tempo_os.alive(pid), out)
        self.assertTrue(tree.is_dir())
        st = self.json()
        self.assertEqual((st["status"], st["paused"]["pause"], st["paused"]["by"]), ("RUNNING", 100.5, "you"))
        self.assertIn("Paused:", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--status", "ABORTED")
        self.assertNotIn("paused", self.json())

    def test_a_withdrawn_pause_says_go_on(self):
        self.fleet_rec(pause=False)
        self.init()
        self.state("set", "--next", "build the next part")
        out = self.pause()
        self.assertIn("withdrawn", out)
        self.assertIn("build the next part", out)
        self.assertNotIn("paused", self.json())

    def test_clear_takes_its_own_pause_and_leaves_a_newer_one(self):
        self.init()
        self.state("set", "--next", "go")
        self.assertEqual(self.pause("--clear").count("PAUSE:"), 0)  # nothing to clear
        for status, at, kept in (("RUNNING", 100.5, False), ("RUNNING", 200.0, True), ("PAUSED", 200.0, False)):
            self.fleet_rec()
            self.pause()
            self.fleet_rec(pause={"at": at, "by": "you"}, status=status)
            out = self.pause("--clear")
            self.assertNotIn("paused", self.json())
            self.assertEqual("pause" in self.record(), kept, (status, at))
            self.assertEqual("PAUSE:" in out, kept, out)

    def test_clear_by_hand_lifts_the_pause_and_an_answer_keeps_it(self):
        self.init()
        self.state("set", "--next", "go")
        for status, woke, at, kept in (("PAUSED", 100.5, 100.5, False), ("WAITING", None, 100.5, True),
                                       ("RUNNING", 100.5, 100.5, True), ("RELAUNCH", 100.5, 100.5, True),
                                       ("RUNNING", 7.0, 100.5, False), ("RUNNING", None, 200.0, True)):
            self.fleet_rec()
            self.pause()
            self.fleet_rec(pause={"at": at, "by": "you"}, status=status, woke_pause=woke)
            out = self.pause("--clear")
            self.assertNotIn("paused", self.json())
            self.assertEqual("pause" in self.record(), kept, (status, woke, at))
            self.assertEqual("PAUSE:" in out, kept, out)

    def test_parking_forgets_the_last_wake(self):
        self.fleet_rec(woke_pause=100.5)
        self.init()
        self.state("set", "--next", "go")
        self.pause()
        self.assertIsNone(self.record()["woke_pause"])

    PARKS = ("CI round 2: build the fix", "CI-WAIT: update PR 7", "CI-WAIT: read the PR reviews",
             "CI-WAIT: follow-up F-1", "CI-WAIT: AUDIT answered -> push")
    FINISH_FIRST = ("CI-WAIT: updating PR 7", "CI-WAIT: integrate the resolved paths of PR 7, then QA",
                    "CI-WAIT: post QA r2 on PR 7 (3.12.2), then watch", "CI round 2: push, then post QA r2 (3.12.2)")

    def test_at_ci_wait_a_task_parks_only_on_a_line_a_resume_continues(self):
        self.fleet_rec()
        self.init()
        for line in self.PARKS:
            self.state("set", "--stage", "CI-WAIT", "--next", line)
            self.assertIn("PAUSED:", self.pause(), line)
        for line in self.FINISH_FIRST:
            self.state("set", "--stage", "CI-WAIT", "--next", line)
            self.refused("finish that step first")
            self.refused(line)
        for line in self.PARKS + self.FINISH_FIRST:
            self.state("set", "--stage", "BUILD", "--next", line)
            self.assertIn("PAUSED:", self.pause(), line)

    def test_a_childs_line_at_ci_wait_is_judged_the_same_way(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        api = self.folder("api", "--stage", "CI-WAIT", "--next", "go")
        for line in self.PARKS:
            self.at(api, "set", "--next", line)
            self.assertIn("PAUSED:", self.pause(), line)
        for line in self.FINISH_FIRST:
            self.at(api, "set", "--next", line)
            self.refused("child api: ")
            self.refused("finish that step first")

    def test_an_update_in_progress_in_one_child_keeps_the_workspace_from_parking(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--stage", "CI-WAIT", "--next", "CI-WAIT: children watch their PRs (6.8.1)")
        api = self.folder("api", "--stage", "CI-WAIT", "--next", "CI-WAIT: updating PR 7")
        self.folder("web", "--stage", "CI-WAIT", "--next", "CI round 1: build the fix")
        self.refused("child api: ")
        self.at(api, "set", "--next", "CI-WAIT: update PR 7")
        self.assertIn("PAUSED:", self.pause())
        cut = self.folder("api-s1", "--stage", "CI-WAIT", "--next", "CI-WAIT: updating PR 8", parent=api)
        self.refused("child api/api-s1: ")
        self.at(cut, "set", "--next", "CI-WAIT: update PR 8")
        self.assertIn("PAUSED:", self.pause())

    def test_clear_without_a_mark_takes_a_message_off_and_lifts_nothing(self):
        self.init()
        self.state("set", "--next", "go")
        self.fleet_rec(wakes_due=1)
        out = self.pause("--clear")
        self.assertIn(f"tempo_fleet.py resume {self.KEY}", out)
        self.assertEqual((self.record().get("wakes_due"), "pause" in self.record()), (None, True))
        out = self.pause("--clear")  # by hand, never parked
        self.assertNotIn("tempo_fleet.py resume", out)
        self.assertTrue("pause" in self.record())

    def test_a_childs_clear_changes_nothing_on_the_record(self):
        self.fleet_rec(wakes_due=1)
        self.init()
        api = self.folder("api", "--next", "go")
        before = self.record()
        self.at(api, "pause", "--clear")
        self.assertEqual(self.record(), before)

    def test_a_count_too_high_keeps_the_pause_once(self):
        self.fleet_rec()
        self.init()
        self.state("set", "--next", "go")
        self.pause()
        self.fleet_rec(status="PAUSED", wakes_due=1)
        self.assertIn("PAUSE:", self.pause("--clear"))
        self.assertTrue("pause" in self.record())
        self.pause()
        self.fleet_rec(status="PAUSED")
        self.assertNotIn("PAUSE:", self.pause("--clear"))
        self.assertNotIn("pause", self.record())


class MachineCapFull(Base):
    """#309: a hand-started session is counted against the machine-wide cap, never blocked by it."""

    def test_claim_and_init_succeed_at_a_full_cap(self):
        cap = self.tmp / "machine.json"
        cap.write_text('{"max_sessions": 1}')
        self.env["TEMPO_MACHINE_FILE"] = str(cap)
        self.env.pop("TEMPO_FLEET", None)
        hand_session(self, self.tmp / "cache" / "sessions", "T-HAND")
        self.d.parent.mkdir(parents=True)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "claim", str(self.d.parent), "--id",
                            "AV-1"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.d = self.d.parent / "AV-1"
        self.init()
        self.assertIsNotNone(tempo_state.read(self.d))


class Claim(Base):
    """#131: a folder a stopped start claimed, with no state and no live session, does not block the ticket."""

    def claim(self, owner=None):
        env = {**self.env, **({"TEMPO_OWNER": str(owner)} if owner is not None else {})}
        return subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "claim", str(self.d.parent), "--id", "AV-1"],
                              capture_output=True, text=True, env=env)

    def left_claim(self, owner):
        f = state_seed.seed_claim(self.d.parent, "AV-1", owner)
        (f / "dupes-ok.txt").write_text("feat/AV-1-old\n")
        return f

    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
        return p.pid

    def run_claim(self, *args, owner=None, die_at=None):
        code = ("import os, sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state, tempo_db, tempo_procs\n"
                # the test itself may run under a Claude session, which would be the owner of every claim
                "tempo_procs.find_owner = lambda table=None, pid=None: int(os.environ['TEMPO_OWNER'])\n"
                "tempo_db._at = lambda point: os._exit(9) if point == sys.argv[2] else None\n"
                "sys.exit(tempo_state.main(['claim', *sys.argv[3:]]))\n")
        env = {**self.env, **({"TEMPO_OWNER": str(owner)} if owner is not None else {})}
        return subprocess.run([sys.executable, "-c", code, str(SCRIPTS), die_at or "", str(self.d.parent), *args],
                              capture_output=True, text=True, env=env)

    def markers(self):
        return {p.parent.name: p.read_text().strip() for p in self.d.parent.glob("*/.task")}

    def rows(self):
        with tempo_db.open_backend(tempo_db.location()).read() as db:
            return {r["uid"]: r for r in db.all("SELECT * FROM tasks WHERE replaced_at IS NULL")}

    def test_killed_at_each_step(self):
        """AC-52: the claim of a session that is gone, killed after its row, its folder or its Marker."""
        for n, point in enumerate(("claim-row", "claim-folder", "claim-marker"), 1):
            with self.subTest(point):
                gone = self.dead_pid()
                r = self.run_claim("--id", f"AV-{n}", owner=gone, die_at=point)
                self.assertEqual(r.returncode, 9, r.stdout + r.stderr)
                r = self.run_claim("--id", f"AV-{n}", owner=os.getpid())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"TASK: AV-{n}", r.stdout)
                before = {p.name for p in self.d.parent.iterdir()}
                r = self.run_claim(owner=gone, die_at=point)
                self.assertEqual(r.returncode, 9, r.stdout + r.stderr)
                r = self.run_claim(owner=os.getpid())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                free = re.search(r"TASK: (T-\d+)", r.stdout).group(1)
                self.assertNotIn(free, before)
                rows = self.rows()
                for label, uid in self.markers().items():
                    self.assertEqual(rows[uid]["label"], label)
                for label in (f"AV-{n}", free):  # the claims that ran to their end
                    self.assertTrue(rows[self.markers()[label]]["marked_at"], label)

    def test_a_folder_made_between_the_row_and_the_folder_is_passed_over(self):
        code = ("import sys, pathlib\nsys.path.insert(0, sys.argv[1])\nimport tempo_state, tempo_db\n"
                "root = pathlib.Path(sys.argv[2])\n"
                "def at(point):\n"
                "    if point == 'claim-row' and not (root / 'T-001').exists():\n"
                "        (root / 'T-001').mkdir()\n"
                "tempo_db._at = at\n"
                "print(tempo_state.claim(root)[0])\n")
        r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(self.d.parent)], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.stdout.strip(), "T-002", r.stderr)
        self.assertEqual([x["label"] for x in self.rows().values()], ["T-002"])

    def test_a_passed_over_number_gives_its_references_back(self):
        self.init()
        self.state("child", "S-1", "--folder", self.d.parent / "T-002")
        code = ("import sys, pathlib\nsys.path.insert(0, sys.argv[1])\nimport tempo_state, tempo_db\n"
                "root = pathlib.Path(sys.argv[2])\n"
                "tempo_db._at = lambda p: (root / 'T-002').mkdir() if p == 'claim-row' and not (root / 'T-002').exists() else None\n"
                "print(tempo_state.claim(root)[0])\n")
        r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(self.d.parent)], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.stdout.strip(), "T-003", r.stderr)
        with tempo_db.open_backend(tempo_db.location()).read() as db:
            value = db.one("SELECT value FROM task_items WHERE kind = 'children'")["value"]
        self.assertIn("$place", json.loads(value)["folder"])

    def test_a_parents_child_folder_follows_its_claim(self):
        self.init()
        child = self.d.parent / "T-002"
        self.state("child", "S-1", "--folder", child)
        r = self.run_claim()
        self.assertIn("TASK: T-002", r.stdout, r.stderr)
        uid = self.markers()["T-002"]
        with tempo_db.open_backend(tempo_db.location()).read() as db:
            value = db.one("SELECT value FROM task_items WHERE kind = 'children'")["value"]
        self.assertEqual(json.loads(value)["folder"], {"$task": uid})

    def test_a_deleted_folder_can_be_claimed_again(self):
        r = self.run_claim("--id", "T-001", owner=os.getpid())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.init()
        old = self.markers()["T-001"]
        shutil.rmtree(self.d)
        r = self.run_claim("--id", "T-001", owner=os.getpid())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(self.markers()["T-001"], old)
        self.assertIsNone(self.json())

    def test_a_claimed_folder_that_was_deleted_is_free_though_its_session_runs(self):
        r = self.run_claim("--id", "AV-1", owner=os.getpid())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        shutil.rmtree(self.d.parent / "AV-1")
        r = self.run_claim("--id", "AV-1", owner=os.getpid())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_folder_an_older_plugin_writes_in_is_no_leftover(self):
        f = self.left_claim(self.dead_pid())
        state_seed.mark_imported(self.tmp / "cache")
        (f / ".claim").write_text('{"owner": 1}')
        r = self.claim()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertTrue((f / ".claim").exists())

    def test_a_claim_whose_session_is_gone_is_taken_over(self):
        f = self.left_claim(self.dead_pid())
        r = self.claim()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("TASK: AV-1", r.stdout)
        self.assertEqual(sorted(p.name for p in f.iterdir()), [tempo_state.MARKER])  # the old start's files went with it
        self.assertEqual(sorted(p.name for p in self.d.parent.iterdir()), ["AV-1"])  # nothing left aside

    def test_a_takeover_removes_nothing_a_person_put_there(self):
        for case in ("made again", "a file of its own"):
            with self.subTest(case):
                f = state_seed.seed_claim(self.d.parent, "AV-1", self.dead_pid())
                if case == "made again":
                    shutil.rmtree(f)
                    f.mkdir()
                (f / "notes.md").write_text("mine\n")
                r = self.claim()
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertIn("EXISTS", r.stdout)
                self.assertEqual((f / "notes.md").read_text(), "mine\n")
                shutil.rmtree(f)

    def test_two_starts_on_one_orphan_take_it_once(self):
        self.left_claim(self.dead_pid())
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import tempo_state as t; real = t.orphaned\n"
                "def slow(f):\n    r = real(f); time.sleep(float(sys.argv[3])); return r\n"
                "t.orphaned = slow; print(t.claim(sys.argv[2], 'AV-1', owner=int(sys.argv[4]))[1])")
        runs = [subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS), str(self.d.parent), pause, owner],
                                 stdout=subprocess.PIPE, text=True, env=self.env)
                for pause, owner in (("0.5", str(os.getpid())), ("1.0", str(os.getpid())))]  # live owners, as real ones are
        took = sorted(r.communicate()[0].strip() for r in runs)
        self.assertEqual(took, ["False", "True"])
        self.assertEqual(sorted(p.name for p in self.d.parent.iterdir()), ["AV-1"])

    def test_a_live_unknown_or_started_claim_still_says_exists(self):
        for owner, state in ((os.getpid(), False), (0, False), (self.dead_pid(), True)):
            with self.subTest(owner=owner, state=state):
                f = self.left_claim(owner)
                if state:
                    state_seed.seed_task(f.parent, f.name, {})
                r = self.claim()
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertIn("EXISTS", r.stdout)
                self.assertTrue((f / "dupes-ok.txt").exists())
                shutil.rmtree(f)


class Show(Base):
    """AC-31: `show` is how a task is read, and no command writes a state file."""

    def test_no_command_writes_a_state_file(self):
        root = self.d.parent
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "claim", str(root)], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = f"STATE: {self.d.as_posix()}  STAGE: {{}}  STATUS: {{}}"
        out = self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "Title", "--base-branch", "main",
                         "--base-commit", "abc")
        self.assertEqual(out.splitlines()[0], line.format("TRIAGE", "RUNNING"))
        self.assertEqual(self.state("set", "--stage", "SPEC").splitlines()[0], line.format("SPEC", "RUNNING"))
        self.state("decide", "SCOPE", "--question", "q", "--choice", "c", "--why", "w")
        self.assertEqual(self.state("wait", "esc-1.md").splitlines()[0], line.format("SPEC", "WAITING-ON-JORGE"))
        self.state("wait", "--clear")
        for command in (("log", "SPEC", "spec.md", "PASS"), ("wo", "WO-01", "--status", "BUILDING"), ("tracker",)):
            self.assertNotRegex(self.state(*command), r"state\.(md|json)|events\.jsonl")
        shown = self.state("show")
        for section in ("1 Task", "2 Stage", "3 Stage log", "4 Loop counters", "5 Work orders",
                        "6 Waiting on Jorge", "7 Next action", "8 Agents in flight", "9 Child tasks"):
            self.assertIn(f"## {section}", shown)
        self.assertIn("Current: SPEC", shown)
        self.assertNotRegex(shown, r"state\.(md|json)")
        self.assertEqual(json.loads(self.state("show", "--json"))["stage"], "SPEC")
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), [".task", "decisions.md", "tracker.md"])
        for name in ("decisions.md", "tracker.md"):
            self.assertNotRegex((self.d / name).read_text(), r"state\.(md|json)")

    def test_a_folder_with_no_task_is_said_so(self):
        self.d.mkdir(parents=True)
        r = subprocess.run(self.cmd("show"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr.strip(), f"tempo_state: {self.d} is not a task")
        self.assertEqual(list(self.d.iterdir()), [])

    def test_a_wait_on_state_md_is_one_on_task_md(self):
        self.init()
        self.state("wait", "state.md")
        self.assertEqual(self.json()["waiting"], "task.md")

    def test_adopt_is_gone(self):
        self.d.mkdir(parents=True)
        r = subprocess.run(self.cmd("adopt"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


class InProcess(Base):
    """Commands of tempo_state.py in this process, so that a test can put something between two of their steps."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, {"TEMPO_NOTIFY": "0", "TEMPO_LOCK_DIR": str(self.tmp / "locks")}),
                  mock.patch.object(tempo_state.tempo_procs, "find_owner", lambda *a, **k: os.getpid())):
            p.start()
            self.addCleanup(p.stop)

    def main(self, *args):
        """(exit code or message, what it printed) of `<args[0]> <task> <args[1:]>`."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = tempo_state.main([args[0], str(self.d), *map(str, args[1:])])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def meanwhile(self, *command):
        """`command` runs once, between what the command under test reads first and its change."""
        real, ran = tempo_state._changed, []

        def changed(*a, **k):
            if not ran:
                ran.append(True)
                self.state(*command)
            return real(*a, **k)

        return mock.patch.object(tempo_state, "_changed", changed)

    def slow(self, result, *command):
        """A slow call that says `result`, and during its first run lets `command` through. Its calls are listed."""
        calls = []

        def call(*a, **k):
            calls.append(a)
            if len(calls) == 1:
                self.state(*command)
            return result

        return calls, call


class BusyAfterTheCommit(InProcess):
    """AC-4: a command that exits 5 as busy changed nothing, so nothing it needs is written after its commit."""

    @contextlib.contextmanager
    def busy_from(self, name, owner=tempo_state):
        """The store takes no write once `owner.name`, a step after the commit, is reached."""
        real, write, reached = getattr(owner, name), tempo_db.SqliteBackend.write, []

        def step(*a, **k):
            reached.append(True)
            return real(*a, **k)

        def taken(backend):
            if reached:
                raise tempo_state.StoreError("the TEMPO database is busy")
            return write(backend)

        with mock.patch.object(owner, name, step), mock.patch.object(tempo_db.SqliteBackend, "write", taken):
            yield

    def linked(self, folder):
        return [s["pid"] for s in tempo_state.sessions() if str(folder) in s["dirs"]]

    def test_a_claim_that_is_made_is_said(self):
        for n, args in enumerate((["--id", "AV-1"], []), 1):
            with self.subTest(args=args):
                out = io.StringIO()
                with self.busy_from("_write_marker"), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = tempo_state.main(["claim", str(self.d.parent), *args])
                self.assertEqual(code, 0, out.getvalue())
                folder = self.d.parent / re.search(r"TASK: (\S+)", out.getvalue()).group(1)
                self.assertEqual(self.linked(folder), [os.getpid()])

    def test_a_task_that_is_made_is_said(self):
        with self.busy_from("_write_marker"):
            code, out = self.main("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch",
                                  "main", "--base-commit", "abc")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.linked(self.d), [os.getpid()])


class Children(InProcess):
    def setUp(self):
        super().setUp()
        self.init()
        self.repo = self.tmp / "other"
        self.child = self.repo / ".tempo" / "T-002"
        state_seed.seed_task(self.child.parent, self.child.name, {"stage": "TRIAGE", "status": "RUNNING"})
        self.state("child", "S-1", "--folder", self.child)

    def test_a_newer_reading_of_a_child_is_never_overwritten(self):
        real, ran = tempo_state._changed, []

        def changed(*a, **k):  # between the first reads and the change: the child moves, another `tracker` sees it
            if not ran:
                ran.append(True)
                state_seed.set_status(self.child, "WAITING-ON-JORGE")
                self.state("tracker")
            return real(*a, **k)

        for command in (("tracker",), ("child", "S-1", "--folder", self.child)):
            with self.subTest(command[0]):
                ran.clear()
                state_seed.set_status(self.child, "RUNNING")
                with mock.patch.object(tempo_state, "_changed", changed):
                    code, out = self.main(*command)
                self.assertEqual(code, 0, out)
                if command[0] == "tracker":
                    self.assertEqual(self.json()["children"]["S-1"]["status"], "WAITING-ON-JORGE")
                    self.assertIn("| WAITING-ON-JORGE |", (self.d / "tracker.md").read_text())

    def test_a_child_whose_checkout_moved_keeps_what_the_parent_has_and_no_git_runs(self):
        self.state("tracker")
        state_seed.set_status(self.child, "WAITING-ON-JORGE")
        self.repo.rename(self.tmp / "moved")
        real, inside = tempo_state._changed, []

        def changed(*a, **k):
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("a subprocess in the change")):
                inside.append(True)
                return real(*a, **k)

        with mock.patch.object(tempo_state, "_changed", changed):
            code, out = self.main("tracker")
        self.assertEqual((code, inside), (0, [True]), out)
        self.assertEqual(self.json()["children"]["S-1"]["status"], "RUNNING")


class Meanwhile(InProcess):
    """What came in while a command read what it needs makes it read again (AC-3)."""

    def setUp(self):
        super().setUp()
        self.init()

    def test_prs_are_read_again(self):
        self.state("pr", "add", "https://github.com/o/r/pull/1")
        import tempo_ci
        calls, snapshot = self.slow({"prs": {}}, "wo", "WO-01", "--status", "BUILDING")
        with mock.patch.object(tempo_ci, "snapshot", snapshot):
            self.main("pr", "refresh")
        self.assertEqual(len(calls), 2)

    def test_the_audit_of_an_accept_is_read_again(self):
        audit = ("FAIL", [], ["a.py"], [], {"a.py": ("BOOKKEEPING", "why")})
        calls, review_audit = self.slow(audit, "wo", "WO-01", "--status", "BUILDING")
        with mock.patch.object(tempo_state, "review_audit", review_audit), \
                mock.patch.object(tempo_state, "autopilot_verdict", return_value="ACCEPTABLE"), \
                mock.patch.object(tempo_state, "git", return_value="a" * 40), \
                mock.patch.object(tempo_state, "order_check_on", return_value=False):
            code, out = self.main("decide", "SMALL-ASK", "--from", tempo_state.AUTO_ACCEPT_FROM, "--accept-audit", "6",
                                  "--hash", "a" * 40, "--question", "q", "--choice", "c", "--why", "w")
        self.assertEqual((code, len(calls)), (0, 2), out)

    def test_a_ticket_sync_that_came_due_is_asked(self):
        self.state("set", "--stage", "REVIEW")
        with mock.patch.object(tempo_state.tempo_procs, "cfg", return_value="SYNC: DUE start"), \
                self.meanwhile("set", "--stage", "HANDOFF"):
            code, out = self.main("set", "--stage", "BUILD")
        self.assertIn("the ticket sync `start` has not run", str(code))
        self.assertEqual(self.json()["stage"], "HANDOFF")

    def test_an_agent_started_meanwhile_stops_a_pause(self):
        import tempo_fleet
        self.state("set", "--next", "the next step")
        with mock.patch.object(tempo_state, "pause_request", return_value=("K-1", {"at": 1.0, "by": "you"}, {})), \
                self.meanwhile("agent", "start", "a1", "--label", "scout", "--output", "explore/a.md"):
            code, out = self.main("pause")
        self.assertEqual(code, 1, out)
        self.assertIn("agents still in flight: scout", out)
        self.assertNotIn("paused", self.json())

    def test_a_command_gives_up_after_the_last_try(self):
        with mock.patch.object(tempo_state, "_changed", side_effect=tempo_state.ChangedMeanwhile("x")) as changed:
            code, out = self.main("set", "--next", "never")
        self.assertEqual((code, changed.call_count), (5, tempo_state.TRIES))
        self.assertIn("the task changed each time this command read what it needs", out)


def _config_runs():
    """None when tempo_config.py can run here (as tempo_procs.cfg runs it), else why not."""
    if shutil.which("uv"):
        return None
    try:
        import jsonschema, yaml  # noqa: F401
    except ImportError as e:
        return f"the ticket sync tests did not run: uv is not installed and {e.name} cannot be imported"
    return None


NO_CONFIG = _config_runs()
CONFIG_SCRIPT = SCRIPTS.parents[1] / "config" / "scripts" / "tempo_config.py"
SYNC_CONFIG = """\
version: 1
task:
  trackers:
    - type: jira
      ticket_pattern: "\\\\b(POD-\\\\d+)\\\\b"
      sync: {assign: true, start: In Progress}
"""


@unittest.skipIf(NO_CONFIG, NO_CONFIG)
class TicketSync(Base):
    """#155: a FULL run went from init to triage without the ticket sync start, and nothing stopped it."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        (self.repo / ".tempo").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / ".tempo" / "config.yaml").write_text(SYNC_CONFIG)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.tmp / "claude")  # no atlassian-multi: the sync writes nowhere

    def init(self, *extra, title="POD-7: Tidy up"):
        self.state("init", "--task", "POD-7", "--flow", "FEATURE", "--title", title, "--base-branch", "main",
                   "--base-commit", "abc", *extra)

    def sync(self, *extra):
        how = ["uv", "run", "--quiet"] if shutil.which("uv") else [sys.executable]
        r = subprocess.run([*how, str(CONFIG_SCRIPT), "--repo", str(self.repo), "sync", "start", "--text",
                            self.json()["title"], *extra], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def refused(self, *args):
        r = subprocess.run(self.cmd(*args), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r.stderr

    def test_build_slices_and_repos_need_the_start_sync_recorded(self):
        self.init()
        for args in (("log", "HANDOFF", "wo-01.md", "PASS", "--to", "BUILD"), ("set", "--stage", "SLICES"),
                     ("set", "--stage", "REPOS")):
            with self.subTest(args=args):
                err = self.refused(*args)
                self.assertIn("the ticket sync `start` has not run for POD-7", err)
                self.assertIn(f"sync start --repo {self.repo.as_posix()} --text 'POD-7: Tidy up' --task", err)
        st = self.json()
        self.assertEqual((st["stage"], st["log"]), ("TRIAGE", []))  # a refused log writes nothing
        self.assertEqual(self.sync("--check"), "SYNC: DUE (jira POD-7: start)\n")
        self.assertNotIn("synced", self.json())  # --check records nothing
        out = self.sync("--task", str(self.d))
        self.assertIn("WARN: POD-7 not synced: atlassian-multi is not installed", out)  # it ran: a WARN never stops the task
        self.assertIn(f"RECORDED: start sync in {self.d.as_posix()}\n", out)
        self.assertIn("atlassian-multi is not installed", self.json()["synced"]["start"]["result"])
        self.assertIn("- Ticket sync: start at ", tempo_state.render(tempo_state.read(self.d)))
        self.state("log", "HANDOFF", "wo-01.md", "PASS", "--to", "BUILD")
        self.assertEqual(self.json()["stage"], "BUILD")

    def test_the_refusal_command_quotes_a_title_for_the_shell(self):
        # review of PR 160: only `"` was escaped, so a title with $(...) or a backtick ran in the pasted command
        title = 'POD-7: fix "$(touch pwned)" `id` it\'s $HOME'
        self.init(title=title)
        err = self.refused("set", "--stage", "SLICES")
        cmd = err.split("`<cfg> ", 1)[1].rsplit("` (orchestrator", 1)[0]
        args = shlex.split(cmd)
        self.assertEqual(args[args.index("--text") + 1], title)
        self.assertEqual(args[args.index("--task") + 1], self.d.as_posix())

    def test_a_planned_task_syncs_before_build(self):
        self.init("--mode", "PLAN-ONLY")
        self.state("log", "HANDOFF", "plan.md", "PASS", "--to", "PLANNED")  # plan-only never syncs
        self.assertIn("the ticket sync `start` has not run", self.refused("set", "--mode", "FULL", "--stage", "BUILD"))
        self.assertEqual(self.json()["mode"], "PLAN-ONLY")
        self.sync("--task", str(self.d))
        self.state("set", "--mode", "FULL", "--stage", "BUILD")

    def test_tasks_that_never_sync_are_not_stopped(self):
        cases = {"a child": dict(extra=("--parent", "/x/.tempo/POD-7"), title="POD-7: Tidy up"),
                 "no ticket in the request": dict(extra=(), title="Tidy up the scan")}
        for name, case in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.d, ignore_errors=True)
                self.init(*case["extra"], title=case["title"])
                self.state("log", "HANDOFF", "wo-01.md", "PASS", "--to", "BUILD")
        with self.subTest("no sync in the config"):
            shutil.rmtree(self.d)
            (self.repo / ".tempo" / "config.yaml").write_text("version: 1\n")
            self.init()
            self.state("set", "--stage", "SLICES")

    def test_a_task_back_from_done_or_a_later_stage_is_not_stopped(self):
        self.init()
        state_seed.seed_task(self.d.parent, self.d.name, {**self.json(), "stage": "REVIEW"})  # built before 1.9.1 existed
        self.state("set", "--stage", "BUILD")
        self.state("set", "--stage", "DONE")
        self.state("set", "--status", "RUNNING", "--stage", "BUILD")  # 3.10.7 reopens: a start sync would move the ticket back
        self.assertNotIn("synced", self.json())


class SeveralPrs(Base):
    """Issue 170: a task holds several PRs, in several repos, and the follow-ups that wait on one merging."""
    MAIN = "https://github.com/o/app/pull/7"
    LIB = "https://github.com/o/lib/pull/3"

    def test_set_pr_keeps_working_and_lists_the_main_pr(self):
        self.init()
        self.state("set", "--pr", self.MAIN)
        s = self.json()
        self.assertEqual(s["pr"], self.MAIN)
        self.assertEqual([(e["url"], e["repo"], e["number"], e["base"], e["state"]) for e in s["prs"]],
                         [(self.MAIN, "o/app", 7, "main", "OPEN")])
        self.assertIn(f"Pull request: {self.MAIN}", tempo_state.render(tempo_state.read(self.d)))
        self.state("set", "--pr", self.MAIN)  # again: no second entry
        self.assertEqual(len(self.json()["prs"]), 1)
        new = "https://github.com/o/app/pull/9"  # a renamed branch: the new PR replaces the main one
        self.state("set", "--pr", new)
        self.assertEqual([e["url"] for e in self.json()["prs"]], [new])

    def test_a_second_pr_in_another_repo_with_its_own_base_and_a_followup(self):
        self.init()
        self.state("set", "--pr", self.MAIN)
        self.state("pr", "add", self.LIB, "--base", "release", "--checkout", "/work/lib")
        self.state("pr", "add", "https://github.com/o/app/pull/8", "--depends-on", self.LIB)
        out = self.state("followup", "add", "--text", "move the lib pin to the merged commit", "--after", self.LIB)
        self.assertIn("F-1  STATUS: OPEN after " + self.LIB + " merges", out)
        s = self.json()
        self.assertEqual(s["pr"], self.MAIN)  # the single field every older consumer reads
        lib = s["prs"][1]
        self.assertEqual((lib["repo"], lib["number"], lib["base"], lib["checkout"], lib["key"]), ("o/lib", 3, "release", "/work/lib", "o-lib-3"))
        self.assertEqual(s["prs"][2]["depends_on"], [self.LIB])
        md = tempo_state.render(tempo_state.read(self.d))
        self.assertIn(f"Pull request (also): {self.LIB} | repo o/lib | base release | OPEN", md)
        self.assertIn(f"Follow-up F-1 [OPEN] after {self.LIB} merges: move the lib pin", md)
        listed = self.state("pr", "list")
        self.assertIn(f"PR: {self.LIB}  MAIN: no  REPO: o/lib  NUMBER: 3  BASE: release  CHECKOUT: /work/lib  KEY: o-lib-3  STATE: OPEN", listed)
        self.state("pr", "add", "https://github.com/o/app/pull/10", "--depends-on", "https://github.com/o/none/pull/1", code=1)

    @unittest.skipIf(os.name == "nt", "the gh stub is a script with a shebang")
    def test_refresh_records_what_github_says_and_keeps_a_pr_gh_did_not_answer_for(self):
        stub = self.tmp / "stub"
        (stub / "bin").mkdir(parents=True)
        (stub / "bin" / "gh").write_text(
            "#!/usr/bin/env python3\nimport os, sys, pathlib\nd, a = pathlib.Path(os.environ['STUB']), sys.argv[1:]\n"
            "open(d / 'calls.txt', 'a').write(' '.join(a) + '\\n')\n"
            "n = a[2].rsplit('/', 1)[-1]\n"
            "if a[:2] == ['pr', 'checks']: print('[]'); sys.exit(0)\n"
            "if (d / f'view-{n}.json').exists(): print((d / f'view-{n}.json').read_text()); sys.exit(0)\n"
            "sys.stderr.write('HTTP 502: bad gateway\\n'); sys.exit(1)\n")
        (stub / "bin" / "gh").chmod(0o755)
        self.env.update(STUB=str(stub), PATH=f"{stub / 'bin'}{os.pathsep}{os.environ['PATH']}")
        self.init()
        self.state("set", "--pr", self.MAIN)
        self.state("pr", "add", self.LIB, "--base", "release")
        self.state("followup", "add", "--text", "move the pin", "--after", self.LIB)
        self.state("pr", "add", "https://github.com/o/app/pull/8")
        self.state("pr", "closed", "https://github.com/o/app/pull/8")
        (stub / "view-3.json").write_text(json.dumps({"state": "MERGED", "url": self.LIB}))
        events = len(tempo_state.events(self.d))
        out = self.state("pr", "refresh")
        self.assertIn(f"UNVERIFIED: {self.MAIN}: gh pr view: HTTP 502: bad gateway", out)
        self.assertIn(f"REFRESH: {self.LIB} OPEN -> MERGED", out)
        self.assertIn("READY: F-1 after " + self.LIB + " merges: move the pin", out)
        self.assertEqual([e["state"] for e in self.json()["prs"]], ["OPEN", "MERGED", "CLOSED"])
        self.assertNotIn("pull/8", (stub / "calls.txt").read_text())  # a PR recorded closed is never asked about
        self.assertEqual(len(tempo_state.events(self.d)), events + 1)
        (stub / "view-7.json").write_text(json.dumps({"state": "OPEN", "url": self.MAIN}))
        before = json.dumps(tempo_state.read(self.d))
        self.assertIn(f"REFRESH: {self.MAIN} OPEN (unchanged)", self.state("pr", "refresh"))
        self.assertEqual(json.dumps(tempo_state.read(self.d)), before)  # nothing changed: nothing written

    def test_the_main_pr_is_flagged_so_the_order_of_set_and_add_never_matters(self):
        # issue 170 review: `pr add` on an empty list, then `set --pr`, renamed the extra PR into the main one
        self.init()
        self.state("pr", "add", self.LIB, "--base", "release")
        self.state("set", "--pr", self.MAIN)
        s = self.json()
        self.assertEqual(s["pr"], self.MAIN)
        self.assertEqual(sorted((e["url"], e["main"]) for e in s["prs"]), sorted([(self.MAIN, True), (self.LIB, False)]))
        self.assertEqual([e["base"] for e in s["prs"] if e["url"] == self.LIB], ["release"])
        self.assertIn(f"Pull request: {self.MAIN}", tempo_state.render(tempo_state.read(self.d)))
        self.assertIn(f"Pull request (also): {self.LIB}", tempo_state.render(tempo_state.read(self.d)))
        self.assertTrue(self.state("pr", "list").splitlines()[0].startswith(f"PR: {self.MAIN}  MAIN: yes"))
        self.state("set", "--pr", "7")  # a bare number or #7 names the same main PR: no rename, no second entry
        self.state("set", "--pr", "#7")
        s = self.json()
        self.assertEqual((s["pr"], len(s["prs"])), (self.MAIN, 2))
        # the other order, and an extra that becomes the main one
        self.state("set", "--pr", self.LIB)
        s = self.json()
        self.assertEqual((s["pr"], [e["url"] for e in s["prs"] if e["main"]]), (self.LIB, [self.LIB]))
        self.assertEqual(len(s["prs"]), 2)

    def test_a_pr_added_before_any_set_pr_still_counts_as_the_tasks_pr(self):
        self.init()
        self.state("pr", "add", self.LIB)
        self.assertIn(f"Pull request: {self.LIB}", tempo_state.render(tempo_state.read(self.d)))
        self.assertNotIn("Pull request (also)", tempo_state.render(tempo_state.read(self.d)))

    def test_a_followup_is_ready_once_its_pr_merged_and_blocks_done_until_then(self):
        self.init()
        self.state("set", "--pr", self.MAIN)
        self.state("pr", "add", self.LIB)
        self.state("followup", "add", "--text", "move the pin", "--after", self.LIB)
        self.assertNotIn("READY", self.state("followup", "list"))
        self.assertEqual(self.state("followup", "list", "--ready").strip(), "")
        self.state("pr", "merged", self.MAIN)  # the main PR merging does not free a follow-up that waits on the library's
        self.assertNotIn("READY", self.state("followup", "list"))
        r = subprocess.run(self.cmd("set", "--stage", "DONE"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("F-1", r.stderr)
        self.assertEqual(self.json()["status"], "RUNNING")
        out = self.state("pr", "merged", self.LIB)
        self.assertIn("READY: F-1 after " + self.LIB + " merges: move the pin", out)
        self.assertIn("READY", self.state("followup", "list", "--ready"))
        self.state("followup", "done", "F-1")
        self.state("set", "--stage", "DONE")
        self.assertEqual(self.json()["status"], "DONE")

    def test_done_with_a_followup_left_open_needs_leave_open_and_drop_needs_a_reason(self):
        self.init()
        self.state("set", "--pr", self.MAIN)
        self.state("followup", "add", "--text", "bump the pin")
        self.state("followup", "drop", "F-1", code=1)
        self.state("set", "--status", "DONE", code=1)
        self.state("set", "--stage", "DONE", "--leave-open")
        self.assertEqual(self.json()["followups"][0]["status"], "OPEN")  # the task ended with it named
        self.state("followup", "drop", "F-1", "--why", "Jorge moved the pin by hand")
        self.assertIn("(dropped: Jorge moved the pin by hand)", tempo_state.render(tempo_state.read(self.d)))

    def test_a_state_from_before_several_prs_reads_as_a_one_entry_list(self):
        self.d.mkdir(parents=True)
        state_seed.seed_task(self.d.parent, self.d.name, OLD_STATE)
        out = self.state("pr", "list")
        self.assertIn("PR: https://example.test/pull/342  MAIN: yes  REPO: NIL  NUMBER: 342  BASE: develop", out)
        self.assertEqual(self.state("followup", "list").strip(), "FOLLOWUP: NIL")
        self.state("pr", "add", "https://github.com/o/lib/pull/3")
        s = self.json()
        self.assertEqual(s["pr"], OLD_STATE["pr"])
        self.assertEqual(len(s["prs"]), 2)
        self.assertEqual(self.json()["stage"], "DONE")


class ReviewAudit(Base):
    """`reviews`, verifier AUDIT check 6: every lens the task owes ran, under an agent this machine knows, on the head."""

    FINDINGS = """# Findings: T-001 / R{n}
Inputs: review files · Issued by: {by}

## 1 Scope
- Round: {n} of 3. Kind: {kind}
- Lenses: {lenses}
- Diff: {base}..{head}
- Fix diff: NIL

## 2 Confirmed findings
{confirmed}

## 3 Dropped findings
- NIL

## 4 Sibling sweep
- NIL

## 5 Left open
- NIL

## 6 Result
- PASS
- Introduced findings: 0. Areas: NIL
"""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "app.py").write_text("x = 1\n")
        (self.repo / "other.py").write_text("y = 1\n")
        self.base = self.commit("base")
        (self.repo / "app.py").write_text("x = 2\n")
        self.head = self.commit("change")
        self.projects = self.tmp / "projects"
        (self.projects / "p" / "s" / "subagents").mkdir(parents=True)
        self.env["TEMPO_SUBAGENTS"] = str(self.projects)
        self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "Title", "--base-branch", "main",
                   "--base-commit", self.base)
        self.state("set", "--lane", "M")
        self.clock = 1_000_000_000

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.test", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg):
        self.git("add", "-A", "--", ":!.tempo")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def tick(self, path):
        self.clock += 10
        os.utime(path, (self.clock, self.clock))

    def reviewer(self, tag, lens, aid=None, known=True):
        aid = aid or f"a{lens}{tag}"
        (self.d / "review").mkdir(exist_ok=True)
        f = self.d / "review" / f"{lens}-{tag}.md"
        f.write_text(f"# Raw Findings: T-001 / {lens.upper()} / {tag}\n")
        self.tick(f)
        self.state("agent", "start", aid, "--label", f"reviewer-{lens}-{tag}", "--output", f".tempo/T-001/review/{lens}-{tag}.md")
        if known:
            (self.projects / "p" / "s" / "subagents" / f"agent-{aid}.meta.json").write_text('{"model": "opus"}')

    def findings(self, name, kind="FULL", lenses="CORRECTNESS, SPEC", head=None, by="verifier", confirmed="- NIL", base=None):
        n = re.search(r"(\d+)", name).group(1)
        f = self.d / f"{name}.md"
        f.write_text(self.FINDINGS.format(n=n, by=by, kind=kind, lenses=lenses, base=(base or self.base)[:9],
                                          head=(head or self.head)[:9], confirmed=confirmed))
        self.tick(f)

    def full_round(self, n, lenses=("correctness", "spec"), head=None):
        for lens in lenses:
            self.reviewer(f"r{n}", lens)
        self.findings(f"findings-r{n}", lenses=", ".join(x.upper() for x in lenses), head=head)

    def audit(self, *extra, code=0, head=None):
        return self.state("reviews", "--head", head or self.head, *extra, code=code)

    def test_every_owed_lens_ran_on_the_head(self):
        self.full_round(1)
        self.assertEqual(self.audit().strip().splitlines()[-1], "REVIEWS: OK")

    def test_tempo_subagents_wins_over_claude_config_dir(self):
        other = self.tmp / "claude"
        (other / "projects" / "p" / "s" / "subagents").mkdir(parents=True)
        (other / "projects" / "p" / "s" / "subagents" / "agent-other.meta.json").write_text("{}")
        self.env["CLAUDE_CONFIG_DIR"] = str(other)  # TEMPO_SUBAGENTS, set in setUp, holds the reviewers
        self.full_round(1)
        self.assertEqual(self.audit().strip().splitlines()[-1], "REVIEWS: OK")

    def test_a_missing_lens_fails(self):
        self.full_round(1, lenses=("correctness",))
        out = self.audit(code=1)
        self.assertIn("MISSING: r1 spec (no review file)", out)
        self.assertIn("REVIEWS: FAIL", out)

    def test_a_lane_l_task_owes_security(self):
        self.state("set", "--lane", "L")
        self.full_round(1)
        self.assertIn("MISSING: r1 security (no review file)", self.audit(code=1))

    def test_critical_turned_on_mid_task_adds_security_and_a_narrow_round_does_not_clear_it(self):
        self.full_round(1)
        self.audit()
        self.state("set", "--critical", "on", "--gate", "yes, it moves money")
        self.assertIn("MISSING: r1 security", self.audit(code=1))
        for lens in ("correctness", "security"):  # a NARROW round with the missing lens clears nothing
            self.reviewer("r2", lens)
        self.findings("findings-r2", kind="NARROW", lenses="CORRECTNESS, SECURITY")
        self.assertIn("MISSING: r1 security", self.audit(code=1))
        self.full_round(3, lenses=("correctness", "security", "spec"))  # only a FULL round with every lens does
        self.assertEqual(self.audit().strip().splitlines()[-1], "REVIEWS: OK")

    def test_a_narrow_round_owes_correctness_and_the_lenses_with_findings(self):
        self.full_round(1)
        self.findings("findings-r1", confirmed="### F-1: MEDIUM · `app.py:1` · Lens: SPEC · Owner: WO-01")
        self.reviewer("r2", "correctness")
        self.findings("findings-r2", kind="NARROW", lenses="CORRECTNESS")
        self.assertIn("MISSING: r2 spec (no review file)", self.audit(code=1))

    def test_a_zero_candidate_round_the_orchestrator_wrote(self):
        self.full_round(1)
        self.findings("findings-r1", by="orchestrator")
        self.assertIn("REVIEWS: OK", self.audit())
        (self.d / "review" / "spec-r1.md").unlink()  # it lists a lens whose reviewer wrote nothing
        self.assertIn("MISSING: r1 spec (no review file)", self.audit(code=1))

    def test_a_fake_agent_id_is_rejected(self):
        self.reviewer("r1", "correctness")
        self.reviewer("r1", "spec", aid="made-up", known=False)
        self.findings("findings-r1")
        self.assertIn("MISSING: r1 spec (agent made-up unknown to this machine)", self.audit(code=1))

    def test_the_subagent_records_are_read_from_the_config_dir_the_session_uses(self):
        self.reviewer("r1", "correctness")
        self.reviewer("r1", "spec", known=False)
        self.findings("findings-r1")
        self.env.pop("TEMPO_SUBAGENTS")
        self.env["CLAUDE_CONFIG_DIR"] = str(self.tmp)  # its projects/ folder is self.projects
        self.assertIn("MISSING: r1 spec (agent aspecr1 unknown to this machine)", self.audit(code=1))
        self.assertNotIn("r1 correctness", self.audit(code=1))

    def test_a_lens_that_ran_outlives_the_cleanup_of_its_subagent_metadata(self):
        self.reviewer("r1", "correctness")
        self.reviewer("r1", "spec")
        self.findings("findings-r1")
        for name in ("correctness", "spec"):  # the orchestrator's `agent done` when each reviewer replies
            self.state("agent", "done", f"a{name}r1")
        self.assertIn("REVIEWS: OK", self.audit())
        sub = self.projects / "p" / "s" / "subagents"
        for f in sub.glob("agent-*.meta.json"):  # Claude Code pruned the session; other sessions' metadata stays
            f.unlink()
        (sub / "agent-other.meta.json").write_text("{}")
        self.assertIn("REVIEWS: OK", self.audit())
        self.reviewer("r1", "spec", aid="made-up", known=False)  # an id never seen is still unknown
        self.assertIn("REVIEWS: OK", self.audit())  # any one writer seen is enough, as before
        st = tempo_state.read(self.d)
        self.assertEqual(st["agents_seen"], ["acorrectnessr1", "aspecr1"])

    def test_a_reviewer_start_needs_its_review_file_as_output(self):
        r = subprocess.run(self.cmd("agent", "start", "a1", "--label", "reviewer-correctness-r1", "--output",
                                    "/private/tmp/x/tasks/a1.output"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("review file", r.stderr)

    def test_a_task_that_recorded_the_live_output_file_is_read_by_its_labels(self):
        # Before 2.7 named the review file, a run recorded the Agent tool's live output file: its label (and for a
        # lens label with no lens, the last word of the id) says which review the agent wrote.
        (self.d / "review").mkdir(exist_ok=True)
        events = []
        for lens in ("correctness", "spec"):
            f = self.d / "review" / f"{lens}-r1.md"
            f.write_text(f"# Raw Findings: T-001 / {lens.upper()} / r1\n")
            self.tick(f)
            aid = f"a{lens}r1"
            (self.projects / "p" / "s" / "subagents" / f"agent-{aid}.meta.json").write_text("{}")
            events.append({"ev": "agent", "action": "start", "id": f"{aid} {lens}", "label": "reviewer--r1",
                           "output": f"/private/tmp/c/tasks/{aid} {lens}.output"})
        f = self.d / "review" / "order-01.md"
        f.write_text("# Order check\n")
        (self.projects / "p" / "s" / "subagents" / "agent-ao1.meta.json").write_text("{}")
        events.append({"ev": "agent", "action": "start", "id": "ao1", "label": "reviewer-order-01",
                       "output": "/private/tmp/c/tasks/ao1.output"})
        for e in events:
            tempo_state.add_event(self.d, **e)
        self.findings("findings-r1")
        st = self.json()
        st["work_orders"] = {"WO-01": {"status": "DONE"}}
        state_seed.seed_task(self.d.parent, self.d.name, st)
        out = self.audit("--order-check")
        self.assertEqual(out.strip().splitlines()[-1], "REVIEWS: OK", out)
        # `--record` keeps their agent ids (the id's first word, as the metadata names it): the audit still passes
        # once Claude Code prunes that metadata
        self.audit("--order-check", "--record")
        self.assertEqual(self.json()["agents_seen"], ["acorrectnessr1", "ao1", "aspecr1"])
        sub = self.projects / "p" / "s" / "subagents"
        for f in sub.glob("agent-*.meta.json"):
            f.unlink()
        (sub / "agent-other.meta.json").write_text("{}")
        out = self.audit("--order-check")
        self.assertEqual(out.strip().splitlines()[-1], "REVIEWS: OK", out)

    def test_reviews_record_remembers_the_agents_it_saw(self):
        self.full_round(1)
        self.audit("--record")
        for f in (self.projects / "p" / "s" / "subagents").glob("agent-*.meta.json"):
            f.unlink()
        (self.projects / "p" / "s" / "subagents" / "agent-other.meta.json").write_text("{}")
        self.assertIn("REVIEWS: OK", self.audit())

    def test_a_file_no_agent_start_wrote_is_rejected(self):
        self.full_round(1)
        (self.d / "review" / "security-r1.md").write_text("x")
        self.state("set", "--lane", "L")
        self.assertIn("MISSING: r1 security (no agent start wrote it)", self.audit(code=1))

    def test_head_drift(self):
        self.full_round(1)
        (self.repo / "README.md").write_text("docs\n")
        doc = self.commit("docs")
        self.assertIn("REVIEWS: OK", self.audit(head=doc))  # a doc-only move keeps the review
        (self.repo / "app.py").write_text("x = 3\n")
        code = self.commit("more code")
        out = self.audit(head=code, code=1)
        self.assertIn("UNREVIEWED: app.py", out)
        self.assertIn(f"NOTE: newest reviewed head: {self.head[:12]} (r1)", out)

    def to_qa(self, *args, code=0):
        """The move to QA, by `log REVIEW` or by the command given: what it said."""
        self.git("branch", "-f", "feat/x")
        r = subprocess.run(self.cmd(*(args or ("log", "REVIEW", "findings-r1.md", "PASS", "--to", "QA"))),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return r.stderr

    def test_qa_is_refused_while_a_lens_is_missing(self):
        self.state("set", "--task-branch", "feat/x", "--lane", "L", "--stage", "REVIEW")
        self.full_round(1, lenses=("correctness",))
        for args in ((), ("set", "--stage", "QA"), ("set", "--stage", "QA", "--status", "RUNNING")):
            out = self.to_qa(*args, code=1)
            self.assertIn("MISSING: r1 security (no review file)", out)
            self.assertIn("MISSING: r1 spec (no review file)", out)
            self.assertIn(f"--accept-audit 6 --hash {self.head}", out)
        self.assertEqual((self.json()["stage"], self.json()["log"]), ("REVIEW", []))  # nothing was written
        self.full_round(2, lenses=("correctness", "security", "spec"))
        self.to_qa()
        self.assertEqual(self.json()["stage"], "QA")

    def test_what_the_same_set_changes_is_owed_too(self):
        self.state("set", "--task-branch", "feat/x")
        self.full_round(1)
        self.assertIn("MISSING: r1 security", self.to_qa("set", "--lane", "L", "--stage", "QA", code=1))
        self.to_qa("set", "--stage", "QA")

    def test_qa_is_refused_on_code_newer_than_the_review(self):
        self.state("set", "--task-branch", "feat/x")
        self.full_round(1)
        (self.repo / "README.md").write_text("docs\n")
        doc = self.commit("docs")
        self.to_qa()  # docs need no review
        (self.repo / "app.py").write_text("x = 3\n")
        fix = self.commit("fix")
        for args in ((), ("set", "--stage", "QA"), ("log", "INTEGRATE", "integration.md", "PASS", "--to", "QA")):
            out = self.to_qa(*args, code=1)
            self.assertIn("UNREVIEWED: app.py", out)
            self.assertIn(f"unreviewed commits: {fix[:12]}\n", out)
            self.assertNotIn(doc[:12], out)
        self.reviewer("r2", "correctness")
        self.findings("findings-r2", kind="NARROW", lenses="CORRECTNESS", head=fix, base=self.head)
        self.to_qa()

    def test_a_change_without_lines_after_the_review_is_unreviewed(self):
        (self.repo / "logo.bin").write_bytes(b"\0\1")
        (self.repo / "caf\u00e9.py").write_text("a = 1\n", encoding="utf-8")
        self.head = self.commit("more files")
        self.full_round(1)
        (self.repo / "logo.bin").write_bytes(b"\0\2")
        self.assertIn("UNREVIEWED: logo.bin", self.audit(head=self.commit("binary"), code=1))
        self.git("reset", "-q", "--hard", self.head)
        (self.repo / "caf\u00e9.py").write_text("a = 2\n", encoding="utf-8")
        self.assertIn("UNREVIEWED: caf", self.audit(head=self.commit("a name git quotes"), code=1))

    def test_a_mode_change_and_a_text_file_that_is_no_doc_are_unreviewed(self):
        self.full_round(1)
        self.git("update-index", "--chmod=+x", "app.py")  # the task's own file: its lines stay as reviewed
        self.git("commit", "-q", "-m", "mode")
        self.assertIn("UNREVIEWED: app.py", self.audit(head=self.git("rev-parse", "HEAD"), code=1))
        self.git("reset", "-q", "--hard", self.head)
        (self.repo / "requirements.txt").write_text("lib\n")
        (self.repo / "README.md").write_text("docs\n")
        out = self.audit(head=self.commit("a new dependency"), code=1)
        self.assertIn("UNREVIEWED: requirements.txt\n", out)

    def test_a_file_that_is_not_utf_8_is_named_not_a_traceback(self):
        self.full_round(1)
        (self.repo / "app.py").write_bytes(b"x = '\xe9'\n")
        self.assertIn("UNREVIEWED: app.py", self.audit(head=self.commit("latin"), code=1))

    def test_a_mode_change_the_round_saw_is_reviewed_after_a_rebase(self):
        self.git("update-index", "--chmod=+x", "other.py")
        self.git("commit", "-q", "-m", "mode")
        self.head = self.git("rev-parse", "HEAD")
        self.git("reset", "-q", "--hard")
        self.full_round(1)
        self.git("checkout", "-q", "-b", "task")
        self.git("branch", "-f", "main", self.base)
        self.git("checkout", "-q", "main")
        (self.repo / "other.py").write_text("y = 2\n")
        base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        self.git("rebase", "-q", "main")
        self.state("set", "--base-commit", base)
        self.assertIn("REVIEWS: OK", self.audit(head=self.git("rev-parse", "HEAD")))

    def test_a_binary_file_only_the_base_changed_is_not_unreviewed(self):
        self.full_round(1)
        self.git("checkout", "-q", "-b", "task")
        self.git("checkout", "-q", "main")
        self.git("reset", "-q", "--hard", self.base)
        (self.repo / "logo.bin").write_bytes(b"\0\1")
        base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        self.git("rebase", "-q", "main")
        self.state("set", "--base-commit", base)
        self.assertIn("REVIEWS: OK", self.audit(head=self.git("rev-parse", "HEAD")))

    def test_the_round_past_the_limit_covers_the_last_fix(self):
        self.state("set", "--task-branch", "feat/x")
        self.full_round(1)
        (self.repo / "app.py").write_text("x = 3\n")
        fix = self.commit("fixup! change")
        self.to_qa("set", "--stage", "QA", code=1)
        self.reviewer("qa0", "correctness")  # orchestrator 3.10.6.2
        self.findings("findings-qa-0", kind="NARROW", lenses="CORRECTNESS", head=fix, base=self.head)
        self.to_qa("set", "--stage", "QA")

    def test_a_linked_tempo_is_judged_on_the_checkout_that_has_it(self):
        self.state("set", "--task-branch", "feat/x")
        self.full_round(1)
        self.git("branch", "-f", "feat/x")
        other = self.tmp / "other"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(other)], check=True, capture_output=True)
        os.symlink(self.repo / ".tempo", other / ".tempo")
        with mock.patch.object(tempo_state, "review_audit", return_value=("OK", [], [], [], {})) as audit:
            st = {**self.json(), "flow": "FEATURE"}
            subprocess.run(["git", "-C", str(other), "branch", "feat/x", "origin/feat/x"], check=True, capture_output=True)
            self.assertIsNone(tempo_state.qa_review_miss(other / ".tempo" / "T-001", st))
        self.assertEqual(audit.call_args.args[3], other)

    def test_an_accepted_head_goes_to_qa_and_stays_accepted_with_the_same_code(self):
        self.state("set", "--task-branch", "feat/x")
        self.full_round(1)
        (self.repo / "app.py").write_text("x = 3\n")
        fix = self.commit("fixup! change")
        self.assertNotIn("--accept-audit", self.to_qa(code=1))  # a round clears it: nobody is asked
        self.state("decide", "--accept-audit", "6", "--hash", fix, "--gate", "(b) accepted")
        self.to_qa()
        self.git("reset", "-q", "--soft", self.base)
        folded = self.commit("change")  # what the SHIP fold does: another commit, the same tree
        self.assertIn("REVIEWS: ACCEPTED", self.audit(head=folded))
        (self.repo / "README.md").write_text("docs\n")
        self.assertIn("REVIEWS: ACCEPTED", self.audit(head=self.commit("docs")))
        (self.repo / "requirements.txt").write_text("lib\n")  # a text file `bars` runs tests for
        self.assertIn("REVIEWS: FAIL", self.audit(head=self.commit("a new dependency"), code=1))
        (self.repo / "app.py").write_text("x = 4\n")
        self.assertIn("REVIEWS: FAIL", self.audit(head=self.commit("more"), code=1))
        self.to_qa(code=1)

    def test_qa_needs_a_task_branch_that_is_there(self):
        self.full_round(1)
        self.assertIn("names no task branch", self.to_qa(code=1))
        self.state("set", "--task-branch", "feat/gone")
        self.assertIn("has no branch feat/gone", self.to_qa(code=1))

    def test_a_ci_round_that_touches_no_production_code_owes_no_review(self):
        """Orchestrator 3.12.1 step 5 reviews a CI fix diff only when it touches production code."""
        self.full_round(1)
        (self.repo / "tests").mkdir(exist_ok=True)
        (self.repo / "tests" / "test_app.py").write_text("def test_x():\n    assert True\n")
        (self.repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        (self.repo / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
        flaky = self.commit("ci: fix flaky test")
        out = self.audit(head=flaky, code=1)  # no CI round: a test change after the review is unreviewed
        self.assertIn("UNREVIEWED: .github/workflows/ci.yml tests/test_app.py", out)
        (self.d / "findings-ci-1.md").write_text("# Findings: T-001 / ci1\n")
        out = self.audit(head=flaky)
        self.assertIn("NOTE: not production code, changed in CI rounds (ci1) that owe no review: "
                      ".github/workflows/ci.yml tests/test_app.py", out)
        self.assertEqual(out.strip().splitlines()[-1], "REVIEWS: OK")
        (self.repo / "app.py").write_text("x = 4\n")  # production code in the same round still owes its NARROW review
        code = self.commit("fix: the real cause")
        out = self.audit(head=code, code=1)
        self.assertIn("UNREVIEWED: app.py", out)
        self.assertNotIn("tests/test_app.py", out.split("UNREVIEWED:")[1].splitlines()[0])

    def test_a_rebase_onto_a_new_base_is_not_unreviewed(self):
        self.full_round(1)
        self.git("checkout", "-q", "-b", "task")
        self.git("checkout", "-q", "main")
        self.git("reset", "-q", "--hard", self.base)
        (self.repo / "other.py").write_text("y = 2\n")
        new_base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        self.git("rebase", "-q", new_base)
        rebased = self.git("rev-parse", "HEAD")
        self.state("set", "--base-commit", new_base)
        self.assertIn("REVIEWS: OK", self.audit(head=rebased))

    def rebased_after_a_fix_round(self, narrow_base=None):
        """r1 FULL on the head, a fix commit, r2 NARROW on the fix, then CI-WAIT's UPDATE rebases onto a moved base."""
        self.full_round(1)
        (self.repo / "app.py").write_text("x = 3\n")
        fix = self.commit("fix: r1 finding")
        self.reviewer("r2", "correctness")
        self.findings("findings-r2", kind="NARROW", lenses="CORRECTNESS", head=fix, base=narrow_base)
        self.git("checkout", "-q", "-b", "task")
        self.git("checkout", "-q", "main")
        self.git("reset", "-q", "--hard", self.base)
        (self.repo / "other.py").write_text("y = 2\n")
        new_base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        self.git("rebase", "-q", new_base)
        return new_base, self.git("rev-parse", "HEAD")

    def test_a_rebase_after_a_fix_round_compares_the_newest_round(self):
        new_base, rebased = self.rebased_after_a_fix_round()
        self.state("set", "--base-commit", new_base)
        self.assertEqual(self.audit(head=rebased).strip().splitlines()[-1], "REVIEWS: OK")

    def test_a_rebase_whose_base_commit_was_never_set_finds_the_base_on_the_base_branch(self):
        _, rebased = self.rebased_after_a_fix_round()
        self.assertEqual(self.audit(head=rebased).strip().splitlines()[-1], "REVIEWS: OK")

    def test_a_rebase_after_a_narrow_round_whose_diff_line_is_the_fix_diff(self):
        new_base, rebased = self.rebased_after_a_fix_round(narrow_base=self.head)
        self.state("set", "--base-commit", new_base)
        self.assertEqual(self.audit(head=rebased).strip().splitlines()[-1], "REVIEWS: OK")

    def test_a_change_after_a_rebase_is_still_unreviewed(self):
        new_base, _ = self.rebased_after_a_fix_round()
        self.state("set", "--base-commit", new_base)
        (self.repo / "app.py").write_text("x = 4\n")
        late = self.commit("unreviewed change")
        out = self.audit(head=late, code=1)
        self.assertIn("UNREVIEWED: app.py", out)
        self.assertNotIn("other.py", out)
        self.assertIn("(r2)", out)

    def test_order_checks_are_owed_when_on(self):
        self.full_round(1)
        self.state("wo", "WO-01", "--status", "DONE")
        self.assertIn("REVIEWS: OK", self.audit())
        self.assertIn("MISSING: order WO-01 (no review file)", self.audit("--order-check", code=1))
        self.reviewer("01", "order")  # review/order-01.md
        self.assertIn("REVIEWS: OK", self.audit("--order-check"))
        self.state("set", "--pattern", "on")  # a pattern task skips the order check
        (self.d / "review" / "order-01.md").unlink()
        self.assertIn("REVIEWS: OK", self.audit("--order-check"))

    def test_a_round_with_review_files_and_no_findings_is_not_finished(self):
        self.full_round(1)
        self.reviewer("r2", "correctness")
        self.assertIn("MISSING: r2 findings (review files but no findings file)", self.audit(code=1))

    def test_no_round_at_all_fails(self):
        self.assertIn("MISSING: r1 correctness spec (no FULL review round)", self.audit(code=1))

    def test_record_keeps_the_audit_for_the_dashboard_and_an_accept_passes_that_head_only(self):
        self.full_round(1, lenses=("correctness",))
        before = json.dumps(tempo_state.read(self.d))
        self.audit(code=1)
        self.assertEqual(json.dumps(tempo_state.read(self.d)), before)  # read-only without --record
        out = self.audit("--record", code=1)
        self.assertIn("STATE:", out)
        a = self.json()["review_audit"]
        self.assertEqual((a["result"], a["missing"], a["head"]), ("FAIL", ["r1 spec (no review file)"], self.head))
        ev = tempo_state.events(self.d)
        self.assertEqual([(e["result"], e["missing"]) for e in ev if e["ev"] == "reviews"], [("FAIL", ["r1 spec (no review file)"])])
        self.assertIn("- Review audit: FAIL at", tempo_state.render(tempo_state.read(self.d)))
        self.state("decide", "--accept-audit", "6", "--hash", self.head, "--gate", "(b) accepted: ship without the spec lens")
        self.assertIn(f"| check 6 | head {self.head} |", (self.d / "decisions.md").read_text())
        out = self.audit()
        self.assertIn("REVIEWS: ACCEPTED", out)
        self.assertIn("MISSING: r1 spec", out)  # still named
        (self.repo / "app.py").write_text("x = 9\n")
        self.assertIn("REVIEWS: FAIL", self.audit(head=self.commit("new head"), code=1))

    def test_a_pattern_task_and_a_slice_owe_correctness_only(self):
        self.full_round(1, lenses=("correctness",))
        self.audit(code=1)  # lane M owes spec
        self.state("set", "--pattern", "on")
        self.assertIn("REVIEWS: OK", self.audit())
        self.d = self.tmp / "repo" / ".tempo" / "T-001-s1"
        self.state("init", "--task", "T-001-s1", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", self.base, "--parent", str(self.tmp / "repo" / ".tempo" / "T-001"))
        self.state("set", "--lane", "L")
        self.full_round(1, lenses=("correctness",))
        self.assertIn("REVIEWS: OK", self.audit())

    def test_a_workspace_childs_audit_passes_a_head_the_parent_accepted(self):
        # A workspace AUDIT (orchestrator 6.8) records the accepts on the parent; check 6 runs on each child.
        child = self.d
        self.full_round(1, lenses=("correctness",))
        ws = self.tmp / "ws" / ".tempo" / "W-1"
        self.d = ws
        self.state("init", "--task", "W-1", "--flow", "WORKSPACE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "NIL")
        self.state("decide", "--accept-audit", "6", "--hash", self.head, "--gate", "(b) accepted")
        self.d = child
        self.assertIn("REVIEWS: FAIL", self.audit(code=1))  # no link to the parent: its accept does not count
        out = self.audit("--accepts", ws)
        self.assertIn("REVIEWS: ACCEPTED", out)
        self.assertIn(f"A-1 in {(ws / 'decisions.md').as_posix()}", out)
        st = self.json()
        st["parent"] = str(ws)  # init --parent <workspace task folder>
        state_seed.seed_task(child.parent, child.name, st)
        self.assertIn("REVIEWS: ACCEPTED", self.audit())
        (self.repo / "app.py").write_text("x = 9\n")
        self.assertIn("REVIEWS: FAIL", self.audit("--accepts", ws, head=self.commit("new head"), code=1))

    def test_a_split_parents_accept_does_not_pass_a_slice_by_the_parent_link(self):
        child = self.d
        self.full_round(1, lenses=("correctness",))
        par = self.tmp / "repo" / ".tempo" / "P-1"
        self.d = par
        self.state("init", "--task", "P-1", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", self.base)
        self.state("decide", "--accept-audit", "6", "--hash", self.head, "--gate", "(b) accepted")
        self.d = child
        st = self.json()
        st["parent"] = str(par)
        state_seed.seed_task(child.parent, child.name, st)
        self.assertIn("REVIEWS: FAIL", self.audit(code=1))

    # #198: a conflict the merge of the base resolved, classed from the file at the reviewed head.
    COMMON = "def f():\n    return 1\n"
    TASK = "\n\ndef task():\n    return 2\n"
    BASE = "\n\ndef base():\n    return 3\n"

    def merged(self, resolved):
        return self._merged_files(self.COMMON, self.COMMON + self.TASK, self.COMMON + self.BASE, resolved)

    def _merged_files(self, common, task, base, resolved):
        """lib.py at the base; the task appends TASK (r1 FULL reviews it), the base appends BASE, and the merge of
        the base into the task branch conflicts and is resolved as `resolved`; docs/.acks.json, the docs home's acks
        file, conflicts too. Returns the merge commit."""
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\ndocs:\n  home: docs\n")
        self.git("checkout", "-q", "-b", "task", self.base)
        (self.repo / "lib.py").write_text(common)
        (self.repo / "docs").mkdir(exist_ok=True)
        (self.repo / "docs" / ".acks.json").write_text('{"a": 1}\n')
        self.base = self.commit("base with lib.py")
        self.git("branch", "-f", "main", self.base)
        (self.repo / "lib.py").write_text(task)
        (self.repo / "docs" / ".acks.json").write_text('{"a": 2}\n')
        self.head = self.commit("task")
        self.state("set", "--base-commit", self.base)
        self.full_round(1)
        self.git("checkout", "-q", "main")
        (self.repo / "lib.py").write_text(base)
        (self.repo / "docs" / ".acks.json").write_text('{"a": 3}\n')
        new_base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.test", "-c", "user.name=t",
                        "merge", "-q", "--no-ff", "--no-commit", "main"], capture_output=True, text=True)
        (self.repo / "lib.py").write_text(resolved)
        (self.repo / "docs" / ".acks.json").write_text('{"a": 4}\n')
        merge = self.commit("merge the base")
        self.assertEqual(len(self.git("rev-list", "--parents", "-n", "1", merge).split()), 3)  # a merge commit
        self.state("set", "--base-commit", new_base)
        return merge

    def test_a_resolution_that_only_adds_the_bases_lines_is_adds_only_and_autopilot_can_accept_it(self):
        merge = self.merged(self.COMMON + self.TASK + self.BASE)
        out = self.audit(head=merge, code=1)
        self.assertIn("RESOLUTION: ADDS-ONLY lib.py | keeps all 6 reviewed lines in order and adds 4 lines, each one the base added", out)
        self.assertIn("RESOLUTION: BOOKKEEPING docs/.acks.json | no code: alone it runs BARS: NONE", out)
        self.assertIn("AUTOPILOT: ACCEPTABLE", out)
        self.assertEqual(out.strip().splitlines()[-1], "REVIEWS: FAIL")
        ask = ("decide", "SMALL-ASK", "--question", "AUDIT check 6 at the merge", "--choice", "accept it",
               "--why", "every unreviewed file is ADDS-ONLY or BOOKKEEPING")
        self.assertIn("only an AUDIT check 6", self.refused(*ask, "--from", "1.4", "--accept-audit", "6", "--hash", merge))
        self.assertIn("only with --accept-audit 6", self.refused(*ask, "--from", "3.12 check 6"))
        self.state(*ask, "--from", "3.12 check 6", "--accept-audit", "6", "--hash", merge[:10])
        dec = (self.d / "decisions.md").read_text()
        self.assertIn("| SMALL-ASK | AUDIT check 6 at the merge | Chose: accept it |", dec)
        self.assertIn("| From: 3.12 check 6", dec)
        self.assertIn(f"- A-1 | ", dec)
        self.assertIn(f"| check 6 | head {merge} | Autopilot accepted (D-1): BOOKKEEPING docs/.acks.json; ADDS-ONLY lib.py", dec)
        self.assertIn("REVIEWS: ACCEPTED", self.audit(head=merge))
        (self.repo / "lib.py").write_text(self.COMMON + self.TASK + self.BASE + "# later\n")
        self.assertIn("REVIEWS: FAIL", self.audit(head=self.commit("new head"), code=1))  # that head only

    def refused(self, *args):
        r = subprocess.run(self.cmd(*args), capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        return r.stderr

    def assert_rewrites(self, resolved, why):
        merge = self.merged(resolved)
        out = self.audit(head=merge, code=1)
        self.assertIn(f"RESOLUTION: REWRITES lib.py | {why}", out)
        self.assertIn("AUTOPILOT: ASK (lib.py", out)
        r = self.refused("decide", "SMALL-ASK", "--from", "3.12 check 6", "--accept-audit", "6", "--hash", merge,
                         "--question", "q", "--choice", "c", "--why", "w")
        self.assertIn("autopilot does not accept check 6", r)
        self.assertFalse(self.json().get("audit_accepts"))
        self.assertFalse(self.json().get("decisions"))

    def test_a_dropped_task_line_rewrites(self):
        self.assert_rewrites(self.COMMON + "\n\ndef task():\n" + self.BASE, "removes or changes 1 of the 6 reviewed lines")

    def test_an_edit_that_keeps_the_line_count_rewrites(self):
        self.assert_rewrites(self.COMMON + self.TASK.replace("return 2", "return 5") + self.BASE,
                             "removes or changes 1 of the 6 reviewed lines")

    def test_a_whitespace_only_change_rewrites(self):
        self.assert_rewrites(self.COMMON + self.TASK.replace("    return 2", "\treturn 2") + self.BASE,
                             "removes or changes 1 of the 6 reviewed lines")

    def test_moved_lines_rewrite(self):
        self.assert_rewrites(self.TASK.lstrip("\n") + "\n\n" + self.COMMON + self.BASE, "moves reviewed lines")

    def test_a_line_of_the_resolutions_own_rewrites(self):
        self.assert_rewrites(self.COMMON + self.TASK + self.BASE + "f = None\n", "adds 1 line the base did not add")

    def test_a_base_line_put_inside_the_reviewed_code_rewrites(self):
        # Review of #198: the base's `    return 3` as the first line of the reviewed task(), and the rest of the base's
        # hunk after it. Every reviewed line is kept and every added line is the base's, yet task() now returns 3.
        self.assert_rewrites(self.COMMON + "\n\ndef task():\n    return 3\n    return 2\n" + "\n\ndef base():\n",
                             "is not the task's side then the base's inserted lines")

    def test_a_base_first_resolution_is_unreviewed_and_rewrites(self):
        # Review of #198 (N1) and #206: the task adds a guard before the return, the base changes the return. Resolved
        # base first, get() returns before check(user). Its diff lines equal the task's, yet it is no reviewed file.
        self.COMMON, self.TASK, self.BASE = "def get(user):\n", "    check(user)\n    return load(user)\n", "    return load_cached(user)\n"
        self.assert_rewrites(self.COMMON + self.BASE + self.TASK, "is not the task's side then the base's inserted lines")

    def test_a_conflict_where_the_base_changed_a_line_rewrites(self):
        # The base changed the line the task put its guard in front of: keeping every line is still a rewrite.
        merge = self._merged_files("def get(user):\n    return load(user)\n",
                                   "def get(user):\n    check(user)\n    return load(user)\n",
                                   "def get(user):\n    return load_cached(user)\n",
                                   "def get(user):\n    check(user)\n    return load(user)\n    return load_cached(user)\n")
        out = self.audit(head=merge, code=1)
        self.assertIn("RESOLUTION: REWRITES lib.py", out)
        self.assertIn("AUTOPILOT: ASK (lib.py", out)

    def test_a_file_without_a_final_newline_rewrites(self):
        self.BASE = "\n\ndef base():\n    return 3"
        self.assert_rewrites(self.COMMON + self.TASK + self.BASE, "git cannot merge it line by line")

    def rebased(self, start, task, base):
        """lib.py at the base; the task changes it (r1 FULL reviews that), the base changes it elsewhere, and the task
        is rebased cleanly onto the base. Returns the rebased head."""
        self.git("checkout", "-q", "-b", "task", self.base)
        (self.repo / "lib.py").write_bytes(start)
        self.base = self.commit("lib")
        self.git("branch", "-f", "main", self.base)
        (self.repo / "lib.py").write_bytes(task)
        self.head = self.commit("task")
        self.state("set", "--base-commit", self.base)
        self.full_round(1)
        self.git("checkout", "-q", "main")
        (self.repo / "lib.py").write_bytes(base)
        new_base = self.commit("base moved")
        self.git("checkout", "-q", "task")
        self.git("rebase", "-q", "main")
        self.state("set", "--base-commit", new_base)
        return self.git("rev-parse", "HEAD")

    def test_a_clean_rebase_of_a_file_without_a_final_newline_is_reviewed(self):
        # #206 review (N3): the re-apply check must not stop on a file that lacks a final newline.
        head = self.rebased(b"a = 1\nb = 1\nc = 1\nd = 1", b"a = 1\nb = 1\nc = 1\nd = 2", b"import os\na = 1\nb = 1\nc = 1\nd = 1")
        self.assertIn("REVIEWS: OK", self.audit(head=head))

    def test_a_clean_rebase_git_merges_with_histogram_is_reviewed(self):
        # #206 review (N4): repeated lines that git's merge (histogram) applies cleanly, and myers would call a conflict.
        head = self.rebased(b"}\n}\n}\n\n}\n{\n\n{\n\nx();\n",
                            b"}\n}\n}\n\n}\nw();\n\n{\n\nreturn 0;\nz();\nx();\n",
                            b"}\n}\n}\nw();\n}\n{\n{\n}\n{\n\nq();\n\nx();\n")
        self.assertIn("REVIEWS: OK", self.audit(head=head))

    ASK = ("decide", "SMALL-ASK", "--from", "3.12 check 6", "--question", "q", "--choice", "c", "--why", "w",
           "--accept-audit", "6", "--hash")

    def test_the_autopilot_accept_reads_order_check_from_the_config(self):
        # Review of #198: an accept without --order-check hid a missing order check; decide reads the config itself.
        merge = self.merged(self.COMMON + self.TASK + self.BASE)  # its config leaves limits.order_check at true
        self.state("wo", "WO-01", "--status", "DONE")
        self.assertIn("AUTOPILOT: ASK (a review lens is missing)", self.audit("--order-check", head=merge, code=1))
        self.assertIn("autopilot does not accept check 6", self.refused(*self.ASK, merge))
        self.assertFalse(self.json().get("audit_accepts"))
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\ndocs:\n  home: docs\nlimits:\n  order_check: false\n")
        self.state(*self.ASK, merge)
        self.assertIn("REVIEWS: ACCEPTED", self.audit(head=merge))

    def test_an_autopilot_accept_says_so(self):
        merge = self.merged(self.COMMON + self.TASK + self.BASE)
        self.state(*self.ASK, merge)
        out = self.audit(head=merge)
        self.assertIn("NOTE: accepted by autopilot: A-1 in decisions.md", out)
        self.assertNotIn("accepted by Jorge", out)

    def test_a_workspace_child_is_never_accepted_by_autopilot(self):
        merge = self.merged(self.COMMON + self.TASK + self.BASE)
        st = self.json()
        st["parent"] = str(self.tmp / "repo" / ".tempo" / "W-1")
        state_seed.seed_task(self.d.parent, self.d.name, st)
        self.assertIn("is Jorge's to accept", self.refused(*self.ASK, merge))
        self.assertFalse(self.json().get("audit_accepts"))

    def test_a_missing_lens_is_never_acceptable(self):
        merge = self.merged(self.COMMON + self.TASK + self.BASE)
        (self.d / "review" / "spec-r1.md").unlink()
        out = self.audit(head=merge, code=1)
        self.assertIn("RESOLUTION: ADDS-ONLY lib.py", out)
        self.assertIn("AUTOPILOT: ASK (a review lens is missing)", out)

    def test_a_workspace_parent_owes_no_review(self):
        d = self.tmp / "repo" / ".tempo" / "W-1"
        self.d = d
        self.state("init", "--task", "W-1", "--flow", "WORKSPACE", "--title", "t", "--base-branch", "main", "--base-commit", self.base)
        self.assertIn("REVIEWS: OK", self.audit())


class Costly(Base):
    """A decision marked COSTLY stops on autopilot: `decide` refuses it (orchestrator 4.5.1)."""

    def decide(self, *args):
        return subprocess.run(self.cmd("decide", *args), capture_output=True, text=True, env=self.env)

    def test_decide_refuses_a_costly_decision(self):
        self.init("--autopilot")
        (self.d / "spec.md").write_text(
            "# Spec: T-001\n\n## 1 Assumptions and open decisions\n"
            "- D-1: Which label? Options: (a) Save (b) Store. Recommended: a, because the screen says Save.\n"
            "- D-2: Who may export? Options: (a) admins (b) every member. Recommended: a, because the role table "
            "has export for admins only. COSTLY: ACCESS: the code and ticket leave it open, and a wrong choice exposes data.\n")
        r = self.decide("COSTLY", "--question", "q", "--choice", "c", "--why", "w")
        self.assertEqual((r.returncode, "does not accept COSTLY" in r.stderr), (1, True), r.stderr)
        r = self.decide("GATE-SPEC", "--question", "D-2: Who may export?", "--choice", "(a)", "--why", "w", "--from", "spec.md §1")
        self.assertEqual((r.returncode, "D-2 in spec.md is marked COSTLY" in r.stderr), (1, True), r.stderr)
        r = self.decide("GATE-SPEC", "--question", "Who may export?", "--choice", "(a)", "--why", "w", "--from", "spec.md §1")
        self.assertEqual((r.returncode, "COSTLY line of spec.md" in r.stderr), (1, True), r.stderr)
        r = self.decide("GATE-SPEC", "--question", "COSTLY: who may export?", "--choice", "(a)", "--why", "w")
        self.assertEqual(r.returncode, 1, r.stderr)
        # D-1 is not COSTLY, but the GATE-SPEC carries D-2's COSTLY stop: autopilot takes none of its decisions.
        r = self.decide("GATE-SPEC", "--question", "D-1: Which label?", "--choice", "(a)", "--why", "w", "--from", "spec.md §1")
        self.assertEqual((r.returncode, "GATE-SPEC while D-2 in spec.md is marked COSTLY" in r.stderr), (1, True), r.stderr)
        # The same through the gate's esc file: GATE-SPEC reads spec.md whatever --from names.
        (self.d / "esc-1.md").write_text("# Escalation: T-001 / ESC-1\nRaised by: architect\n\n## 1 Question\nq\n\n"
                                         "## 2 Kind\nGATE-SPEC\n\n## 3 Context\n- x\n")
        r = self.decide("GATE-SPEC", "--question", "D-1: Which label?", "--choice", "(a)", "--why", "w", "--from", "esc-1.md")
        self.assertEqual((r.returncode, "GATE-SPEC while D-2 in spec.md is marked COSTLY" in r.stderr), (1, True), r.stderr)
        # A bare resume took D-2's recommendation as an assumption and closed it: the gate's other decisions go through.
        (self.d / "spec.md").write_text(
            "# Spec: T-001\n\n## 1 Assumptions and open decisions\n"
            "- Assumption: admins only export — instead of every member — if wrong: AC-3 and the role check change. "
            "(COSTLY ACCESS, taken without words)\n"
            "- D-1: Which label? Options: (a) Save (b) Store. Recommended: a, because the screen says Save.\n")
        self.assertEqual(self.decide("GATE-SPEC", "--question", "D-1: Which label?", "--choice", "(a)", "--why", "w",
                                     "--from", "spec.md §1").returncode, 0)
        self.assertEqual(len(self.json()["decisions"]), 1)

    def test_decide_refuses_a_plan_gate_that_carries_a_costly_decision(self):
        self.init("--autopilot")
        (self.d / "plan.md").write_text(
            "# Plan: T-001\n\n## 1 Assumptions and open decisions\n"
            "- D-1: Which label? Options: (a) Save (b) Store. Recommended: a, because the screen says Save.\n"
            "- D-3: Drop the old column? Options: (a) keep (b) drop. Recommended: a, because a reader may remain. "
            "COSTLY: DATA: a drop cannot be undone and no source says who reads it.\n")
        r = self.decide("GATE-PLAN", "--question", "D-1: Which label?", "--choice", "(a)", "--why", "w", "--from", "plan.md")
        self.assertEqual((r.returncode, "GATE-PLAN while D-3 in plan.md is marked COSTLY" in r.stderr), (1, True), r.stderr)
        # Another kind reading plan.md is judged by the D-n it names only.
        r = self.decide("LOOP-LIMIT", "--question", "D-1: Which label?", "--choice", "(a)", "--why", "w", "--from", "plan.md")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_decide_refuses_a_costly_task_card_question(self):
        self.init("--autopilot")
        (self.d / "task.md").write_text(
            "## 6 Questions for Jorge\n"
            "- Q-1: Delete old rows on migrate? Options: (a) keep (b) delete. Recommended: a, because safe. "
            "COSTLY: DATA: rows are stored\n"
            "- Q-2: Which label? Options: (a) Save (b) Store. Recommended: a, because the screen says Save.\n")
        r = self.decide("GATE-CLARIFY", "--question", "Q-1: Delete old rows on migrate?", "--choice", "(a) keep",
                        "--why", "safe", "--from", "task.md")
        self.assertEqual((r.returncode, "Q-1 in task.md is marked COSTLY" in r.stderr), (1, True), r.stderr)
        r = self.decide("GATE-CLARIFY", "--question", "Delete old rows on migrate?", "--choice", "(a) keep",
                        "--why", "safe", "--from", "task.md")
        self.assertEqual(r.returncode, 1, r.stderr)
        r = self.decide("GATE-CLARIFY", "--question", "Q-2: Which label?", "--choice", "(a)", "--why", "w", "--from", "task.md")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_decide_refuses_a_costly_escalation(self):
        self.init("--autopilot")
        (self.d / "esc-1.md").write_text("# Escalation: T-001 / ESC-1\nRaised by: architect\n\n## 1 Question\nq\n\n"
                                         "## 2 Kind\nCOSTLY\n\n## 3 Context\n- x\n")
        r = self.decide("GATE-SPEC", "--question", "q", "--choice", "(a)", "--why", "w", "--from", "esc-1.md")
        self.assertEqual((r.returncode, "COSTLY escalation" in r.stderr), (1, True), r.stderr)

    def test_a_decision_in_the_three_part_form(self):
        self.init("--autopilot")
        r = self.decide("GATE-SPEC", "--question", "D-1: Which label?", "--choice", "(a) Save", "--why", "w", "--instead-of", "Store")
        self.assertEqual((r.returncode, "come together" in r.stderr), (1, True), r.stderr)
        self.state("decide", "GATE-SPEC", "--question", "D-1: Which label?", "--choice", "(a) Save", "--why", "the screen says Save",
                   "--instead-of", "(b) Store", "--if-wrong", "one label changes", "--from", "spec.md §1")
        self.assertIn("| Chose: (a) Save | Instead of: (b) Store | If wrong: one label changes | Why: the screen says Save | From: spec.md §1",
                      (self.d / "decisions.md").read_text())


class DropTest(Base):
    """DROPPED: written only by `drop`, ends the task, and `set --status RUNNING` revives it."""

    def setUp(self):
        super().setUp()
        owners = sorted(o for o in session_owner.owners(self.env) if o.isdigit() and int(o))
        if owners:
            self.env["TEMPO_OWNER"] = owners[0]

    def waiting_task(self):
        self.init()
        self.state("set", "--stage", "SPEC")
        self.state("followup", "add", "--text", "tidy up")
        self.state("followup", "add", "--text", "already done")
        self.state("followup", "done", "F-2")
        self.state("agent", "start", "a-1", "--label", "scout-x", "--output", "explore/x.md")
        self.state("wait", "esc-1.md")

    def run_drop(self, *args, env=None):
        return subprocess.run(self.cmd("drop", *args), capture_output=True, text=True, env=env or self.env)

    def session_file(self, pid, *dirs):
        state_seed.seed_session(pid, [Path(x).resolve() for x in dirs], cache=self.tmp / "cache")

    def test_drop_waiting_task(self):
        self.waiting_task()
        before = self.json()
        r = self.run_drop("--why", "done in PR #9", "--evidence", "pr merged #9", "--evidence", "idle 20 days",
                          "--guard", "unpushed work x", "--child", "../T-001-api", "--by", "sweep")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], f"DROPPED: {self.d.as_posix()}  WHY: done in PR #9")
        self.assertTrue(lines[1].startswith(f"STATE: {self.d.as_posix()}  STAGE: "), lines)
        s = self.json()
        self.assertEqual((s["status"], s["stage"]), ("DROPPED", "SPEC"))
        self.assertEqual(before["stage"], "SPEC")
        for k in ("waiting", "next"):
            self.assertIsNone(s[k])
        for k in ("waiting_since", "wait_kind", "notified_via"):
            self.assertNotIn(k, s)
        self.assertEqual(s["agents"], {})
        d = s["dropped"]
        self.assertRegex(d.pop("at"), r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(d, {"why": "done in PR #9", "by": "sweep", "evidence": ["pr merged #9", "idle 20 days"],
                             "guards": ["unpushed work x"], "followups": ["F-1"], "children": ["../T-001-api"]})
        f1, f2 = s["followups"]
        self.assertEqual((f1["status"], f1["why"]), ("DROPPED", "task dropped: done in PR #9"))
        self.assertEqual(f2["status"], "DONE")
        last = tempo_state.events(self.d)[-1]
        self.assertEqual((last["ev"], last["why"], last["state"]), ("drop", "done in PR #9", "SPEC/DROPPED"))
        md = tempo_state.render(tempo_state.read(self.d))
        self.assertIn("- Status: DROPPED\n- Dropped: done in PR #9", md)
        self.state("show")  # renders

    def test_drop_by_defaults_to_jorge(self):
        self.init()
        self.assertEqual(self.run_drop("--why", "x").returncode, 0)
        self.assertEqual(self.json()["dropped"]["by"], "jorge")

    def test_drop_refusals(self):
        self.init()
        raw = lambda: json.dumps(tempo_state.read(self.d))
        before = raw()
        for args, why in ((("--why", ""), "no --why"), ((), "no --why"),
                          (("--why", "x", "--expect", "WAITING-ON-JORGE"), "status changed to RUNNING")):
            r = self.run_drop(*args)
            self.assertEqual((r.returncode, r.stderr.strip()), (1, f"REFUSED: {why}"), args)
            self.assertEqual(raw(), before)
        self.state("set", "--status", "DONE")
        before = raw()
        r = self.run_drop("--why", "x")
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "REFUSED: task is DONE"))
        self.assertEqual(raw(), before)
        self.state("set", "--status", "RUNNING", "--stage", "BUILD")
        self.assertEqual(self.run_drop("--why", "x").returncode, 0)
        before = raw()
        r = self.run_drop("--why", "y")
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "REFUSED: already DROPPED"))
        self.assertEqual(raw(), before)

    def test_set_dropped_refused_and_revive(self):
        self.waiting_task()
        r = subprocess.run(self.cmd("set", "--status", "DROPPED"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("drop --why", r.stderr)
        self.assertEqual(self.json()["status"], "WAITING-ON-JORGE")
        self.assertEqual(self.run_drop("--why", "gone").returncode, 0)
        r = subprocess.run(self.cmd("set", "--stage", "BUILD"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)  # an ended task needs --status
        self.state("set", "--status", "RUNNING")
        s = self.json()
        self.assertEqual((s["status"], s["stage"]), ("RUNNING", "SPEC"))
        self.assertNotIn("dropped", s)
        f1, f2 = s["followups"]
        self.assertEqual(f1["status"], "OPEN")
        self.assertNotIn("why", f1)
        self.assertEqual(f2["status"], "DONE")
        last = tempo_state.events(self.d)[-1]
        self.assertEqual((last["ev"], last["why"]), ("revive", "gone"))
        self.assertNotIn("Dropped:", tempo_state.render(tempo_state.read(self.d)))

    def test_set_on_a_dropped_task_needs_the_revive(self):
        self.waiting_task()
        self.run_drop("--why", "gone")
        for args in (("--stage", "DONE"), ("--status", "DONE"), ("--status", "FAILED"), ("--status", "ABORTED"),
                     ("--status", "WAITING-ON-JORGE"), ("--next", "x")):
            before = json.dumps(tempo_state.read(self.d))
            r = subprocess.run(self.cmd("set", *args), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("set --status RUNNING", r.stderr)
            self.assertEqual(json.dumps(tempo_state.read(self.d)), before)
        self.assertEqual(self.json()["status"], "DROPPED")

    def test_revive_keeps_a_followup_done_meanwhile(self):
        self.waiting_task()
        self.run_drop("--why", "gone")
        self.state("followup", "done", "F-1")
        self.state("set", "--status", "RUNNING")
        self.assertEqual(self.json()["followups"][0]["status"], "DONE")

    def run_main(self, *args):
        import tempo_state
        with mock.patch.object(tempo_state, "start_notifier") as notifier, \
                mock.patch.object(tempo_state, "teardown") as teardown, \
                mock.patch.dict(os.environ, self.env):
            code = tempo_state.main(["drop", str(self.d), *args])
        return code, notifier, teardown

    def test_drop_closes_wait_and_tears_down(self):
        self.waiting_task()
        seq = self.json()["wait_seq"]
        code, notifier, teardown = self.run_main("--why", "x")
        self.assertEqual(code, 0)
        notifier.assert_called_once_with(self.d, "close", seq)
        teardown.assert_called_once_with(self.d, services_only=False)

    def test_a_refused_drop_starts_nothing(self):
        self.waiting_task()
        code, notifier, teardown = self.run_main("--why", "x", "--expect", "RUNNING")
        self.assertEqual(code, 1)
        notifier.assert_not_called()
        teardown.assert_not_called()

    def test_drop_without_a_wait_sends_no_close(self):
        self.init()
        code, notifier, teardown = self.run_main("--why", "x")
        self.assertEqual(code, 0)
        notifier.assert_not_called()
        teardown.assert_called_once_with(self.d, services_only=False)

    def test_drop_stops_a_started_process(self):
        self.init()
        env = {**self.env, "TEMPO_OWNER": "0"}
        out = self.tmp / "start.out"
        with open(out, "w") as f:  # a file, not a pipe: the started process keeps its output open
            r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_procs.py"), "start", "--task", str(self.d), "--label", "nap",
                                "--", "sleep", "600"], stdout=f, stderr=subprocess.STDOUT, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, out.read_text())
        pid = int(re.search(r"\bpid[=: ]+(\d+)", out.read_text(), re.I).group(1))
        os.kill(pid, 0)
        self.assertEqual(self.run_drop("--why", "x").returncode, 0)
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.2)
        with self.assertRaises(OSError):
            os.kill(pid, 0)

    def test_drop_refuses_live_session(self):
        import tempo_state
        self.init()
        stub = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stub.wait)  # cleanups run last first: kill, then wait
        self.addCleanup(stub.kill)
        self.session_file(stub.pid, self.d)
        raw = json.dumps(tempo_state.read(self.d))
        tp = tempo_state.tempo_procs

        def is_claude(pid, table):
            return pid == stub.pid

        with mock.patch.object(tp, "is_claude", is_claude), mock.patch.object(tp, "find_owner", return_value=0):
            code, _, _ = self.run_main("--why", "x")
            self.assertEqual(code, 1)  # a live session lists the folder
            self.assertEqual(json.dumps(tempo_state.read(self.d)), raw)
            with mock.patch.object(tp, "find_owner", return_value=stub.pid):
                code, _, _ = self.run_main("--why", "x")  # the caller's own session
            self.assertEqual(code, 0)
        self.assertEqual(self.json()["status"], "DROPPED")

    def test_wait_on_dropped_refused(self):
        import tempo_state
        self.waiting_task()
        self.assertEqual(self.run_drop("--why", "gone").returncode, 0)
        raw = json.dumps(tempo_state.read(self.d))
        for args in (("spec.md",), ("--clear",)):
            with mock.patch.object(tempo_state, "start_notifier") as notifier:
                r = subprocess.run(self.cmd("wait", *args), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("set --status RUNNING", r.stderr)
            self.assertEqual(json.dumps(tempo_state.read(self.d)), raw)
            notifier.assert_not_called()
        for args in (("spec.md",), ("--clear",)):  # in process too: the notifier is the one patched here
            with mock.patch.object(tempo_state, "start_notifier") as notifier, mock.patch.dict(os.environ, self.env):
                with self.assertRaises(SystemExit) as e:
                    tempo_state.main(["wait", str(self.d), *args])
            self.assertIn("set --status RUNNING", str(e.exception.code))
            notifier.assert_not_called()
        self.assertEqual(json.dumps(tempo_state.read(self.d)), raw)
        self.state("set", "--status", "RUNNING")
        s = self.json()
        self.assertNotIn("dropped", s)
        self.assertEqual(s["followups"][0]["status"], "OPEN")

    def parent_with_children(self, *keys):
        """The parent task and one child task folder per key, listed in the parent's children{}."""
        self.init()
        out = {}
        for k in keys:
            c = self.tmp / "repo" / ".tempo" / f"T-001-{k}"
            subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "init", str(c), "--task", f"T-001-{k}", "--flow",
                            "FEATURE", "--title", "c", "--base-branch", "main", "--base-commit", "abc"], env=self.env, check=True,
                           capture_output=True)
            self.state("child", k, "--folder", str(c))
            out[k] = c
        return out

    def live_stub(self, *dirs):
        stub = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stub.wait)  # cleanups run last first: kill, then wait
        self.addCleanup(stub.kill)
        self.session_file(stub.pid, *dirs)
        return stub

    def test_drop_refuses_live_child_session(self):
        import tempo_state
        kids = self.parent_with_children("api")
        child = kids["api"]
        stub = self.live_stub(child)  # lists only the child
        tp = tempo_state.tempo_procs
        files = lambda: (json.dumps(tempo_state.read(self.d)), json.dumps(tempo_state.read(child)))
        before = files()
        with mock.patch.object(tp, "is_claude", lambda pid, table: pid == stub.pid), mock.patch.object(tp, "find_owner", return_value=0):
            for guards in ((), ("session running",), ("session running (pid 1)",), ("child nosuch: session running",)):
                code, _, teardown = self.run_main("--why", "x", *[x for g in guards for x in ("--guard", g)])
                self.assertEqual(code, 1, guards)  # a bare guard waives the parent's folder only
                self.assertEqual(files(), before)
                teardown.assert_not_called()
            code, _, teardown = self.run_main("--why", "x", "--guard", "child api: session running")
            self.assertEqual(code, 0)
            teardown.assert_called_once_with(self.d, services_only=False)
        self.assertEqual(self.json()["dropped"]["guards"], ["child api: session running"])

    def test_each_session_running_guard_waives_only_its_own_folder(self):
        import tempo_state
        kids = self.parent_with_children("api", "web")
        tp = tempo_state.tempo_procs
        for others, guards in (((kids["web"],), ("child api: session running", "child web: session running")),
                               ((self.d,), ("session running", "child api: session running"))):
            stub_api = self.live_stub(kids["api"])
            stub_other = self.live_stub(*others)
            live = {stub_api.pid, stub_other.pid}
            raw = json.dumps(tempo_state.read(self.d))
            with mock.patch.object(tp, "is_claude", lambda pid, table: pid in live), mock.patch.object(tp, "find_owner", return_value=0):
                code, _, teardown = self.run_main("--why", "x", "--guard", "child api: session running")
                self.assertEqual(code, 1, others)  # the second live folder has no guard of its own
                self.assertEqual(json.dumps(tempo_state.read(self.d)), raw)
                teardown.assert_not_called()
                code, _, teardown = self.run_main("--why", "x", *[x for g in guards for x in ("--guard", g)])
                self.assertEqual(code, 0, guards)
                teardown.assert_called_once_with(self.d, services_only=False)
            self.state("set", "--status", "RUNNING")
            for f in (self.tmp / "cache" / "sessions").glob("*.json"):
                f.unlink()

    def test_drop_guard_session_running_passes_the_check(self):
        import tempo_state
        self.init()
        stub = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stub.wait)  # cleanups run last first: kill, then wait
        self.addCleanup(stub.kill)
        self.session_file(stub.pid, self.d)
        tp = tempo_state.tempo_procs
        with mock.patch.object(tp, "is_claude", lambda pid, table: pid == stub.pid), mock.patch.object(tp, "find_owner", return_value=0):
            code, _, _ = self.run_main("--why", "x", "--guard", "session running (pid 1)")
        self.assertEqual(code, 0)
        self.assertEqual(self.json()["dropped"]["guards"], ["session running (pid 1)"])

    def test_a_dead_or_other_folder_session_does_not_refuse(self):
        import tempo_state
        self.init()
        other = self.tmp / "repo" / ".tempo" / "T-002"
        stub = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stub.wait)  # cleanups run last first: kill, then wait
        self.addCleanup(stub.kill)
        self.session_file(stub.pid, other)  # live, lists another folder
        self.session_file(999999, self.d)  # lists this one, not a Claude process
        tp = tempo_state.tempo_procs
        with mock.patch.object(tp, "is_claude", lambda pid, table: pid == stub.pid), mock.patch.object(tp, "find_owner", return_value=0):
            code, _, _ = self.run_main("--why", "x")
        self.assertEqual(code, 0)

    def test_drop_refuses_refused_message_for_live_session(self):
        import tempo_state
        self.init()
        stub = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stub.wait)  # cleanups run last first: kill, then wait
        self.addCleanup(stub.kill)
        self.session_file(stub.pid, self.d)
        tp = tempo_state.tempo_procs
        err = io.StringIO()
        with mock.patch.object(tp, "is_claude", lambda pid, table: pid == stub.pid), mock.patch.object(tp, "find_owner", return_value=0), \
                mock.patch.object(sys, "stderr", err):
            self.run_main("--why", "x")
        self.assertEqual(err.getvalue().strip(), "REFUSED: guard: session running")


if __name__ == "__main__":
    unittest.main()


class ReportFlows(Base):
    """/tempo:qa (flow QA) and /tempo:investigate (flow INV) report and build nothing (orchestrator 12, 13)."""

    def init_flow(self, flow, *extra):
        return self.state("init", "--task", "QA-AV-1", "--flow", flow, "--title", "QA of PR 7", "--base-branch", "main",
                          "--base-commit", "abc", *extra)

    def test_qa_starts_at_qa_and_reaches_only_done(self):
        out = self.init_flow("QA", "--task-branch", "feat/AV-1", "--qa-limit", "1")
        self.assertIn("STAGE: QA", out)
        s = self.json()
        self.assertEqual((s["stage"], s["next"]), ("QA", "Run QA"))
        for stage in ("BUILD", "TRIAGE", "SHIP", "CI-WAIT"):
            self.state("set", "--stage", stage, code=1)
        err = subprocess.run(self.cmd("log", "QA", "qa-r1.md", "FAIL", "--to", "REVIEW"), capture_output=True, text=True, env=self.env)
        self.assertEqual(err.returncode, 1)
        self.assertIn("flow QA reports and builds nothing", err.stderr)
        out = self.state("log", "QA", "qa-r1.md", "FAIL")
        self.assertNotIn("LOOP-LIMIT", out)  # a standalone QA's FAIL is its report, never a loop to stop
        self.assertEqual(self.json()["counters"]["qa"], 1)
        self.state("set", "--stage", "DONE")
        self.assertEqual((self.json()["stage"], self.json()["status"]), ("DONE", "DONE"))

    def test_inv_starts_at_investigate_and_reaches_only_done(self):
        self.init_flow("INV")
        self.assertEqual(self.json()["stage"], "INVESTIGATE")
        self.state("set", "--stage", "SPEC", code=1)
        self.state("log", "INVESTIGATE", "investigation.md", "PASS")
        self.state("set", "--stage", "DONE")
        self.assertIn("Flow: INV", tempo_state.render(tempo_state.read(self.d)))

    def test_inv_keeps_the_base_commit_it_was_read_at(self):
        self.init_flow("INV")
        r = subprocess.run(self.cmd("set", "--base-commit", "def"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("flow INV keeps the base commit", r.stderr)
        self.state("log", "INVESTIGATE", "investigation.md", "PASS")
        self.state("set", "--stage", "DONE")
        self.state("set", "--base-commit", "def", code=1)
        self.assertEqual(self.json()["base_commit"], "abc")
        self.state("set", "--base-commit", "abc")  # the same commit is no move

    def test_report_flows_take_no_build_options(self):
        for extra in (("--draft",), ("--pr-base", "x"), ("--from", "INV-1"), ("--explain",), ("--mode", "PLAN-ONLY")):
            r = subprocess.run(self.cmd("init", "--task", "Q", "--flow", "QA", "--title", "t", "--base-branch", "main",
                                        "--base-commit", "abc", *extra), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, extra)
            self.assertIsNone(tempo_state.read(self.d))


class RunOptions(Base):
    """--base, --draft and --from on feature, bug and plan (orchestrator 1.0.5, 1.0.6, 1.0.8)."""

    def test_init_stores_the_pr_base_the_draft_and_the_investigation(self):
        self.state("init", "--task", "T-001", "--flow", "BUG", "--title", "t", "--base-branch", "feat/AV-1",
                   "--base-commit", "abc", "--pr-base", "feat/AV-1", "--draft", "--from", "INV-AV-1")
        s = self.json()
        self.assertEqual((s["base_branch"], s["pr_base"], s["draft"], s["from"]), ("feat/AV-1", "feat/AV-1", True, "INV-AV-1"))
        md = tempo_state.render(tempo_state.read(self.d))
        for line in ("- Base branch: feat/AV-1 at abc", "- PR base: feat/AV-1", "- Draft PR: yes", "- From: INV-AV-1"):
            self.assertIn(line, md)

    def test_a_plain_task_shows_none_of_them(self):
        self.init()
        s, md = self.json(), tempo_state.render(tempo_state.read(self.d))
        self.assertFalse({"pr_base", "draft", "from"} & set(s))
        self.assertNotIn("PR base:", md)
        self.assertNotIn("Draft PR:", md)

    def test_a_draft_run_never_enters_ci_wait(self):
        self.init("--draft", "--ci-limit", "3")
        self.state("set", "--stage", "SHIP")
        r = subprocess.run(self.cmd("set", "--pr", "https://github.com/o/r/pull/7", "--stage", "CI-WAIT"),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("draft", r.stderr)
        self.assertEqual(self.json()["stage"], "SHIP")
        r = subprocess.run(self.cmd("log", "SHIP", "pr.md", "PASS", "--to", "CI-WAIT"), capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1)
        # Jorge marked it ready and wants it watched: the draft goes off, then CI-WAIT is allowed
        self.state("set", "--draft", "off", "--stage", "CI-WAIT")
        self.assertEqual(self.json()["stage"], "CI-WAIT")
        self.assertFalse(self.json()["draft"])

    def test_a_draft_gate_pr_waits_on_jorge_and_never_ends_done_under_the_wait(self):
        self.init("--draft", "--ci-limit", "3")
        self.state("set", "--stage", "SHIP")
        self.state("set", "--pr", "https://github.com/o/r/pull/1")
        self.state("wait", "pr.md")  # GATE-PR (orchestrator 1.0.6, 3.12 last step)
        for args in (("--stage", "DONE"), ("--pr", "https://github.com/o/r/pull/1", "--stage", "DONE"), ("--status", "DONE")):
            r = subprocess.run(self.cmd("set", *args), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("GATE-PR", r.stderr)
        s = self.json()
        self.assertEqual((s["stage"], s["status"], s["waiting"]), ("SHIP", "WAITING-ON-JORGE", "pr.md"))
        # Jorge's words end it (resume step 5): the wait clears first, and DONE leaves no wait behind
        self.state("wait", "--clear")
        self.state("set", "--stage", "DONE")
        s = self.json()
        self.assertEqual((s["stage"], s["status"], s["waiting"]), ("DONE", "DONE", None))

    def test_a_green_pr_that_waited_on_its_merge_ends_done_with_no_wait_left(self):
        self.init("--ci-limit", "3")
        self.state("set", "--stage", "SHIP")
        self.state("set", "--pr", "https://github.com/o/r/pull/1", "--stage", "CI-WAIT")
        self.state("wait", "pr.md")  # 3.12.1 step 2.3: green, waits on the merge
        self.state("set", "--stage", "DONE")  # MERGED:
        s = self.json()
        self.assertEqual((s["stage"], s["status"], s["waiting"]), ("DONE", "DONE", None))
        r = subprocess.run(self.cmd("wait"), capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, "waits on nothing" in r.stderr), (1, True), r.stderr)

    def test_draft_is_not_for_a_workspace_or_a_child_task(self):
        for extra in (("--flow", "WORKSPACE"), ("--flow", "FEATURE", "--parent", "../W-1")):
            r = subprocess.run(self.cmd("init", "--task", "T-001", "--title", "t", "--base-branch", "main",
                                        "--base-commit", "abc", "--draft", *extra), capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 1, extra)
            self.assertIn("not for a workspace task", r.stderr)
            self.assertIsNone(tempo_state.read(self.d))
        self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", "--parent", "../W-1")
        self.state("set", "--draft", "on", code=1)
        self.assertNotIn("draft", self.json())

    def test_set_records_an_investigation_taken_later(self):
        self.init()
        self.state("set", "--from", "INV-AV-1")
        self.assertIn("- From: INV-AV-1", tempo_state.render(tempo_state.read(self.d)))
