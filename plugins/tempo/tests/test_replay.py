"""Tests for tempo_replay.py, which replays the events of a copy of a store against the engine's answers.

Run: python3 plugins/tempo/tests/run_tests.py test_replay
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
REPLAY = SCRIPTS / "tempo_replay.py"
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_replay  # noqa: E402
import tempo_state  # noqa: E402

CMD = "python3 /s/tempo_state.py"


def init(**extra):
    return {"ev": "init", "task": "T-001", "flow": "FEATURE", "mode": "FULL", "title": "secret title",
            "base_branch": "main", "base_commit": "abc", "state": "TRIAGE/RUNNING", "at": "2026-01-01T00:00:00", **extra}


def ev(name, state="TRIAGE/RUNNING", **extra):
    return {"ev": name, "state": state, "at": "2026-01-01T00:00:00", **extra}


def start(state="TRIAGE/RUNNING"):
    return ev("agent", state, action="start", id="a1", label="triage", output="task.md")


def answer(action, do=(), then="NIL"):
    return lambda state, facts: (action, list(do), then, "why")


class Classes(unittest.TestCase):
    def one(self, events, decide):
        with mock.patch.object(tempo_replay, "EXPLAINED", {}):  # the classes, whatever the table explains today
            return tempo_replay.replay([{"folder": "T", "events": events}], decide)

    def test_agrees(self):
        cases = [
            ("AGENT triage", "NIL", start()),
            ("ASK clarify", "NIL", ev("wait", file="task.md")),
            ("WAIT agents", "NIL", ev("wo", wo="WO-01")),
            ("RUN triage-done", f"{CMD} log '/a b' TRIAGE task.md PASS --to EXPLORE",
             ev("log", stage="TRIAGE", artifact="task.md", result="PASS", to="EXPLORE")),
            ("JUDGE fit", f"{CMD} set /d --fast off", ev("set", fast="off")),
            ("JUDGE external", f"{CMD} judge /d external <yes|no> --why x",
             ev("judge", code="external", choice="no"))]
        for action, then, nxt in cases:
            with self.subTest(action):
                got = self.one([init(), nxt], answer(action, then=then))
                self.assertEqual(got, Counter({("TRIAGE", "AGREES"): 1}))

    def test_regression(self):
        for action, then, nxt in (
                ("AGENT triage", "NIL", ev("log", stage="TRIAGE", artifact="task.md", result="PASS")),
                ("RUN triage-done", f"{CMD} log /d TRIAGE task.md PASS --to HANDOFF",
                 ev("log", stage="TRIAGE", artifact="task.md", result="PASS", to="SPEC")),
                ("DONE done", "NIL", ev("set"))):
            with self.subTest(action):
                got = self.one([init(), nxt], answer(action, then=then))
                self.assertEqual(got, Counter({("TRIAGE", "REGRESSION"): 1}))

    def test_a_stop_written_on_autopilot_agrees_with_its_wait_or_its_decide(self):
        for nxt, wanted in ((ev("wait", file="esc-1.md"), "AGREES"), (ev("decide", kind="ASK"), "AGREES"),
                            (ev("log", stage="TRIAGE", artifact="task.md", result="PASS"), "REGRESSION")):
            with self.subTest(nxt["ev"]):
                got = self.one([init(), nxt], answer("RUN stop-file", then="then ask again"))
                self.assertEqual(got, Counter({("TRIAGE", wanted): 1}))

    def test_agrees_assumed(self):
        def decide(state, facts):
            if "external" not in (state.get("judgements") or {}):
                return "JUDGE external", [], f"{CMD} judge /d external <yes|no> --why x", "why"
            return ("AGENT scouts" if state["judgements"]["external"]["choice"] == "no" else "RUN x"), [], "NIL", "why"

        got = self.one([init(), start()], decide)
        self.assertEqual(got, Counter({("TRIAGE", "AGREES-ASSUMED"): 1}))

    def test_not_comparable(self):
        got = self.one([init(), start()], answer("READ unplaced"))
        self.assertEqual(got, Counter({("TRIAGE", "NOT-COMPARABLE"): 1}))

    def test_a_row_of_the_table_covers_a_mismatch(self):
        table = {("TRIAGE", "ticket-sync", "agent"): ("OLD-FLOW", "1.9.1", "the rule came later")}
        with mock.patch.object(tempo_replay, "EXPLAINED", table):
            got = tempo_replay.replay([{"folder": "T", "events": [init(), start()]}], answer("RUN ticket-sync"))
        self.assertEqual(got, Counter({("TRIAGE", "NOT-COMPARABLE"): 1}))

    def test_a_stage_it_does_not_hold_and_a_step_that_waits_are_skipped(self):
        self.assertEqual(self.one([init(), start()], lambda s, f: None), Counter())
        waiting = [init(), ev("wait", "TRIAGE/WAITING-ON-JORGE", file="task.md"), ev("wait", clear=True)]
        got = self.one(waiting, answer("ASK clarify"))
        self.assertEqual(got, Counter({("TRIAGE", "AGREES"): 1}))

    def test_runs_and_their_ends_move_nothing(self):
        got = self.one([init(), {"ev": "run", "id": "r", "label": "x", "dir": "/x"}, {"ev": "run-end", "id": "r"},
                        start()], answer("AGENT triage"))
        self.assertEqual(got, Counter({("TRIAGE", "AGREES"): 1}))

    def test_the_rows_of_one_agent_command_are_one_step(self):
        def decide(state, facts):
            if not state["agents"]:
                return "AGENT scouts", [], "NIL", "why"
            return "WAIT agents", [], "NIL", "why"

        def row(action, aid):
            return ev("agent", "EXPLORE/RUNNING", action=action, id=aid, label=f"scout-{aid}", output=f"explore/{aid}.md")

        events = [init(), ev("log", "EXPLORE/RUNNING", stage="TRIAGE", artifact="task.md", result="PASS", to="EXPLORE"),
                  row("start", "a1"), row("start", "a2"), row("done", "a1"), row("done", "a2")]
        got = self.one(events, lambda s, f: decide(s, f) if s["stage"] == "EXPLORE" else None)
        self.assertEqual(got, Counter({("EXPLORE", "AGREES"): 2}))

    def test_the_facts_and_the_state_at_each_step(self):
        seen = []

        def decide(state, facts):
            seen.append((state["stage"], facts["card"], facts["git"], facts["dir"], facts["label"], facts["claimed"],
                         facts["ready"], sorted(state["agents"]), facts["runs"]))

        self.one([init(), start(), ev("agent", action="done", id="a1"),
                  ev("log", "EXPLORE/RUNNING", stage="TRIAGE", artifact="task.md", result="PASS", to="EXPLORE"),
                  ev("set", "EXPLORE/RUNNING", next="x")], decide)
        self.assertEqual([x[1] for x in seen], [{}, {}, None, None])  # absent until it is made, then unknown
        self.assertEqual([x[7] for x in seen], [[], ["a1"], [], []])
        self.assertEqual(seen[3][0], "EXPLORE")
        self.assertIsNone(seen[0][2])
        self.assertEqual(seen[0][5:7], (False, []))

    def test_replay_keeps_no_sync(self):
        seen = []

        def decide(state, facts):
            seen.append((bool(state.get("no_sync")), facts["sync_due"]))

        later = ev("synced", event="start")  # a replayed start sync is due only when the task recorded one later
        self.one([init(no_sync=True), start(), later], decide)
        self.assertEqual(set(seen), {(True, False)})
        seen.clear()
        self.one([init(), ev("set", no_sync="on"), start(), later], decide)
        self.assertEqual(seen[:2], [(False, True), (True, False)])

    def test_the_flow_and_the_judgements_come_from_the_events(self):
        seen = []

        def decide(state, facts):
            seen.append((state["flow"], facts["judged"]))

        self.one([init(), ev("set", flow="BUG"), ev("judge", code="external", choice="no"), ev("set", next="x")], decide)
        self.assertEqual(seen, [("FEATURE", {}), ("BUG", {}), ("BUG", {"external": 2})])

    def test_the_default_decide_asks_the_engine(self):
        self.assertEqual(self.one([init(), start()], tempo_replay.decide), Counter({("TRIAGE", "AGREES"): 1}))
        busy = [init(), start(), ev("agent", action="done", id="a1")]
        self.assertEqual(self.one(busy, tempo_replay.decide), Counter({("TRIAGE", "AGREES"): 2}))


class Late(unittest.TestCase):
    """The facts of the four stages after the integrate: there or not from the log, unknown where only a file says."""

    def seen(self, events):
        out = []
        tempo_replay.replay([{"folder": "T", "events": events}],
                            lambda s, f: out.append((s["stage"], f)) if s["stage"] in ("REVIEW", "QA", "SHIP") else None)
        return out

    def test_every_stage_with_a_rule_is_replayed(self):
        self.assertEqual(set(tempo_replay.MOVED), set(tempo_replay.tempo_flow.STAGES))

    def test_every_fact_a_late_stage_needs_is_built(self):
        needs = {**tempo_replay.tempo_flow.tempo_flow_review.NEEDS, **tempo_replay.tempo_flow.tempo_flow_ship.NEEDS}
        state = tempo_replay._new_state(init())
        facts = tempo_replay._facts(state, [init()], False)
        for stage, names in needs.items():
            self.assertEqual([n for n in names if n not in facts], [], stage)
        self.assertEqual((facts["findings"], facts["qa"], facts["pr_md"], facts["docs_checks"], facts["prs"]),
                         ({}, {}, {}, {}, []))
        self.assertEqual(set(facts["ship"].values()), {None})
        self.assertIsNone(facts["criteria"])
        self.assertIsNone(facts["subjects"])
        self.assertEqual(facts["extra"]["high_files"], [])

    def test_what_only_a_file_holds_is_unknown_once_the_file_is_there(self):
        review = "REVIEW/RUNNING"
        events = [init(), ev("log", review, stage="INTEGRATE", artifact="integration.md", result="PASS", to="REVIEW"),
                  ev("bump", review, counter="review", count=1, refused=0),
                  ev("agent", review, action="start", id="a1", label="reviewer-spec-r1", output="review/spec-r1.md"),
                  ev("agent", review, action="done", id="a1"),
                  ev("log", "QA/RUNNING", stage="REVIEW", artifact="findings-r1.md", result="PASS", to="QA"),
                  ev("set", "QA/RUNNING")]
        stage, facts = self.seen(events)[-1]
        self.assertEqual(stage, "QA")
        self.assertIsNone(facts["findings"])
        self.assertEqual(facts["bumps"]["review"], {"count": 1, "refused": 0, "position": 2})
        self.assertEqual(facts["review"]["raw"], {"spec-r1.md": 3})
        self.assertIsNone(facts["review"]["lenses"]["full"])
        extra = self.seen([*events[:-1], ev("agent", "QA/RUNNING", action="start", id="a2", label="reviewer-spec-qa0",
                                            output="findings-qa-0.md"),
                           ev("agent", "QA/RUNNING", action="done", id="a2"), events[-1]])[-1][1]["extra"]
        self.assertEqual(extra["file"], "findings-qa-0.md")
        self.assertIsNone(extra["high_files"])  # whether it holds a HIGH is in its text
        ci = self.seen([*events[:-1], ev("agent", "QA/RUNNING", action="start", id="a3", label="reviewer-spec-ci1",
                                         output="findings-ci-1-review.md"),
                        ev("agent", "QA/RUNNING", action="done", id="a3"), events[-1]])[-1][1]["extra"]
        self.assertEqual(ci["file"], "")  # no Extra round's file
        self.assertIsNone(ci["high_files"])  # a CI round's review may hold a HIGH


class Base(unittest.TestCase):
    second = [init(), ev("set", next="y")]  # the engine would start triage here: one regression

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = self.tmp / "copy"
        self.home = self.tmp / "home"
        self.home.mkdir()
        state_seed.use(self, self.store)
        self.seed()

    def seed(self):
        for tid, events in (("T-001", [init(), start()]), ("T-002", self.second)):
            state = tempo_state.new_state(tid, "FEATURE", "secret title", "main", "abc")
            state_seed.seed_task(self.tmp / "secret-repo" / ".tempo", tid, state, events=events)

    def run_replay(self, *args, **env):
        return subprocess.run([sys.executable, str(REPLAY), *map(str, args)], capture_output=True, text=True,
                              encoding="utf-8", cwd=str(self.tmp),
                              env={**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home),
                                   "TEMPO_CACHE": str(self.tmp / "unused"), **env})

    def rows(self):
        with sqlite3.connect(self.store / "tempo.db") as con:
            return list(con.iterdump())


class Clean(Base):
    second = [init(), start()]

    def test_totals_and_the_exit_code(self):
        r = self.run_replay("--store", self.store)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("REGRESSION 0", r.stdout)
        for word in ("T-001", "T-002", "secret"):
            self.assertNotIn(word, r.stdout + r.stderr)


class Output(Base):
    def test_a_regression_is_exit_1_with_its_shape_only(self):
        with mock.patch.object(tempo_replay, "decide", answer("AGENT triage")), \
                mock.patch.object(tempo_replay, "EXPLAINED", {}), \
                mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": str(self.tmp / "machine.json")}), \
                mock.patch("sys.stdout", new_callable=__import__("io").StringIO) as out:
            code = tempo_replay.main(["--store", str(self.store), "--shapes"])
        said = out.getvalue()
        self.assertEqual(code, 1, said)
        self.assertIn("REGRESSION 1", said)
        self.assertIn("MISMATCH: TRIAGE triage set REGRESSION", said)
        self.assertNotIn("secret", said)

    def test_a_stage_mostly_not_comparable_is_not_shown_and_a_stage_can_be_picked(self):
        with mock.patch.object(tempo_replay, "decide", answer("READ unplaced")), \
                mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": str(self.tmp / "machine.json")}), \
                mock.patch("sys.stdout", new_callable=__import__("io").StringIO) as out:
            self.assertEqual(tempo_replay.main(["--store", str(self.store)]), 0)
            self.assertIn("NOT SHOWN", out.getvalue())
            out.seek(0)
            out.truncate()
            self.assertEqual(tempo_replay.main(["--store", str(self.store), "--stage", "BUILD"]), 0)
            self.assertNotIn("TRIAGE", out.getvalue())

    def test_a_task_whose_folder_is_gone_is_replayed(self):
        shutil.rmtree(self.tmp / "secret-repo")
        with mock.patch.object(tempo_replay, "decide", answer("AGENT triage")), \
                mock.patch.object(tempo_replay, "EXPLAINED", {}), \
                mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": str(self.tmp / "machine.json")}), \
                mock.patch("sys.stdout", new_callable=__import__("io").StringIO) as out:
            tempo_replay.main(["--store", str(self.store)])
        self.assertIn("REGRESSION 1", out.getvalue())

    def test_a_folder_with_no_store(self):
        r = self.run_replay("--store", self.tmp / "none")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertFalse((self.tmp / "none").exists())


class Safe(Base):
    second = [init(), start()]

    def test_no_row_of_the_store_changes(self):
        before = self.rows()
        self.assertEqual(self.run_replay("--store", self.store).returncode, 0)
        self.assertEqual(self.rows(), before)

    def test_the_store_of_the_machine_is_refused(self):
        default = self.home / ".tempo"
        default.mkdir()
        shutil.copy(self.store / "tempo.db", default / "tempo.db")
        named = self.tmp / "named"
        named.mkdir()
        shutil.copy(self.store / "tempo.db", named / "tempo.db")
        machine = self.tmp / "machine.json"
        machine.write_text(json.dumps({"state_db": {"backend": "sqlite", "location": str(named / "tempo.db")}}))
        for folder in (default, named):
            with self.subTest(folder.name):
                before = (folder / "tempo.db").read_bytes(), sorted(os.listdir(folder))
                r = self.run_replay("--store", folder, TEMPO_MACHINE_FILE=str(machine))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertEqual(((folder / "tempo.db").read_bytes(), sorted(os.listdir(folder))), before)

    def test_a_folder_in_a_git_checkout_is_refused(self):
        inside = self.tmp / "checkout" / "a" / "b"
        inside.mkdir(parents=True)
        (self.tmp / "checkout" / ".git").mkdir()
        shutil.copy(self.store / "tempo.db", inside / "tempo.db")
        r = self.run_replay("--store", inside)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("git checkout", r.stderr)
        self.assertEqual(sorted(os.listdir(inside)), ["tempo.db"])


if __name__ == "__main__":
    unittest.main()
