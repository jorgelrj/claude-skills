"""Tests for tempo_usage.py: the per-worker cost its status line keeps, and the runs of a task's agents.

Run: python3 -m unittest tests.test_usage
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_db  # noqa: E402
import tempo_state  # noqa: E402
import tempo_usage as tu  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-usage-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"TEMPO_CACHE": str(self.tmp / "cache"), "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        # tempo_procs may be loaded by another test module: its cache then wins
        if "tempo_procs" in sys.modules:
            q = mock.patch.object(sys.modules["tempo_procs"], "HOME_CACHE", self.tmp / "cache")
            q.start()
            self.addCleanup(q.stop)


class Record(Case):
    def record(self, data, fleet="K-1"):
        env = {"TEMPO_FLEET": fleet} if fleet else {}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.StringIO(
                data if isinstance(data, str) else json.dumps(data))), contextlib.redirect_stdout(out):
            if not fleet:
                os.environ.pop("TEMPO_FLEET", None)
            code = tu.cmd_record()
        return code, out.getvalue().strip()

    def kept(self, key="K-1"):
        return tempo_state.record("usd", key)

    def test_keeps_each_sessions_cost(self):
        rl = {"five_hour": {"used_percentage": 42, "resets_at": 1765000000}}
        code, line = self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.5}, "rate_limits": rl})
        self.assertEqual((code, line.startswith("TEMPO K-1")), (0, True))
        self.assertIn("5h 42%", line)
        self.record({"session_id": "s2", "cost": {"total_cost_usd": 0.75}})
        self.assertEqual(self.kept(), {"sessions": {"s1": 0.5, "s2": 0.75}})
        self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.6}})  # the session's running total grows
        self.assertEqual(self.kept()["sessions"], {"s1": 0.6, "s2": 0.75})
        self.assertEqual(tu.worker_usd("K-1"), 1.35)
        self.assertIn("used_pct", json.dumps(tempo_state.record("usage", tu.dir_key())))  # rate limits stored too
        tu.forget_worker_usd("K-1")
        self.assertIsNone(self.kept())
        self.assertIsNone(tu.worker_usd("K-1"))
        tu.forget_worker_usd("K-1")  # gone already: no error

    def test_ignores_a_missing_or_bad_cost(self):
        for data, fleet in (({"session_id": "s1", "cost": {"total_cost_usd": 0.5}}, None),  # no TEMPO_FLEET
                            ({"session_id": "s1"}, "K-1"),
                            ({"session_id": "s1", "cost": {"total_cost_usd": "x"}}, "K-1"),
                            ({"session_id": "s1", "cost": {"total_cost_usd": True}}, "K-1"),
                            ({"cost": {"total_cost_usd": 0.5}}, "K-1"),
                            ({"session_id": 7, "cost": {"total_cost_usd": 0.5}}, "K-1"),
                            ("not json", "K-1"), ([1], "K-1")):
            code, line = self.record(data, fleet)
            self.assertEqual(code, 0, data)
            self.assertTrue(line.startswith("TEMPO"), line)
            self.assertIsNone(self.kept(), data)
        self.assertIsNone(tu.worker_usd("K-1"))
        tempo_state.change_record("usd", "K-1", lambda r: r.update(sessions="broken"))  # a bad record: no cost
        self.assertIsNone(tu.worker_usd("K-1"))

    def test_a_busy_store_is_waited_for_once_for_all_a_record_does(self):
        self.record({"session_id": "s1"})
        tempo_state.change_record("usage", tu.dir_key(), lambda r: None)  # the store is there
        other = sqlite3.connect(Path(tempo_db.location()["location"]).expanduser(), isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")  # another process writes
        asked, real = [], tempo_db.SqliteBackend.write

        @contextlib.contextmanager
        def write(backend):  # the busy limit of each write the held lock turned away
            try:
                with real(backend) as db:
                    yield db
            except tempo_db.StoreError:
                asked.append(backend._limit)
                raise

        with mock.patch.object(tempo_db.SqliteBackend, "write", write):
            code, line = self.record({"session_id": "s1", "cost": {"total_cost_usd": 1},
                                      "rate_limits": {"five_hour": {"used_percentage": 42}}})
        other.execute("ROLLBACK")
        self.assertEqual((code, line.startswith("TEMPO K-1")), (0, True))
        # the limits, not the time taken: a slow machine changes the second only towards 0, and two waits ask for 2
        self.assertTrue(asked)
        self.assertLess(sum(asked), tempo_state.HOOK_WAIT * 1.5, asked)

    def test_ten_status_lines_at_once_keep_the_highest_use(self):
        script = SCRIPTS / "tempo_usage.py"
        env = {**os.environ, "TEMPO_FLEET": "K-1", "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
               "TEMPO_LOCK_DIR": str(self.tmp / "locks")}
        running = []
        for n in range(10):
            p = subprocess.Popen([sys.executable, str(script), "record"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True, env=env)
            p.stdin.write(json.dumps({"session_id": f"s{n}", "cost": {"total_cost_usd": 1},
                                      "rate_limits": {"five_hour": {"used_percentage": n * 10,
                                                                    "resets_at": 4102444800}}}))
            running.append(p)
        for p in running:
            out, _ = p.communicate(timeout=60)
            self.assertEqual((p.returncode, out.startswith("TEMPO")), (0, True), out)
        self.assertEqual(tempo_state.record("usage", tu.dir_key())["five_hour"]["used_pct"], 90.0)
        self.assertEqual(tu.worker_usd("K-1"), 10.0)

    def test_a_store_that_cannot_be_read_still_prints_the_line(self):
        with mock.patch.object(tempo_state, "change_record", side_effect=tempo_state.StoreError("newer schema")):
            code, line = self.record({"rate_limits": {"five_hour": {"used_percentage": 5}}})
        self.assertEqual((code, line), (0, "TEMPO K-1  5h 5%"))

    def test_prints_the_line_when_the_write_fails(self):
        with mock.patch.object(tempo_state, "change_record", side_effect=tempo_state.StoreError("denied")):
            code, line = self.record({"session_id": "s1", "cost": {"total_cost_usd": 0.5}})
        self.assertEqual(code, 0)
        self.assertTrue(line.startswith("TEMPO K-1"), line)
        self.assertIsNone(self.kept())


class Runs(Case):
    """The rows of a task's agents, from made-up transcripts."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.task = self.repo / ".tempo" / "T-001"
        self.task.mkdir(parents=True)
        self.folder = self.tmp / "claude" / "projects" / "p" / "s1" / "subagents"
        self.folder.mkdir(parents=True)
        for patch in (mock.patch.object(tempo_state, "SUBAGENTS", str(self.tmp / "claude" / "projects")),
                      mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s1"}),
                      mock.patch.object(tempo_state, "start_import")):
            patch.start()
            self.addCleanup(patch.stop)
        self.state("init", "--task", "T-001", "--flow", "BUG", "--title", "x", "--base-branch", "b", "--base-commit", "c")

    def state(self, cmd, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tempo_state.main([cmd, str(self.task), *args]), 0)
        return out.getvalue()

    def runs(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tu.main(["runs", *args])
        return code, out.getvalue()

    def message(self, mid, minute, output, stop="tool_use"):
        usage = {"input_tokens": 1, "output_tokens": output, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 10}
        return {"type": "assistant", "timestamp": f"2026-12-23T10:{minute:02}:00.000Z",
                "message": {"id": mid, "model": "m-1", "stop_reason": stop, "usage": usage}}

    def agent(self, aid, *messages, prompt="Task folder: .tempo/T-001/", **meta):
        lines = [{"type": "user", "timestamp": "2026-12-23T10:00:00.000Z", "cwd": str(self.repo),
                  "message": {"role": "user", "content": prompt}}, *messages]
        (self.folder / f"agent-{aid}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        (self.folder / f"agent-{aid}.meta.json").write_text(json.dumps({"agentType": "tempo:scout", **meta}))

    def test_an_agent_is_counted_once_per_message_and_completed_by_a_later_look(self):
        self.state("agent", "start", "a1", "--label", "scout", "--output", "x.md")
        self.agent("a1", self.message("m1", 1, 5), self.message("m1", 1, 5), self.message("m2", 2, 7))
        self.agent("a2", self.message("m3", 1, 50), prompt="Task folder: .tempo/T-002/", finished=True)  # another task's
        tu.look(self.task)
        (row,) = tempo_state.agent_runs(self.task)[0]["runs"]
        self.assertEqual([row[k] for k in tu.TOKENS], [2, 12, 200, 20])
        self.assertEqual((row["role"], row["model"], row["stage"], row["ended_at"], row["result"]),
                         ("scout", "m-1", "TRIAGE", None, None))
        self.agent("a1", self.message("m1", 1, 5), self.message("m2", 2, 7), self.message("m4", 9, 1, "end_turn"))
        tu.look(self.task)
        (row,) = tempo_state.agent_runs(self.task)[0]["runs"]
        self.assertEqual((row["output_tokens"], row["ended_at"], row["result"]), (13, "2026-12-23T10:09:00.000000Z", "DONE"))

    def test_a_done_task_prints_its_total_and_runs_gives_it_again(self):
        self.state("agent", "start", "a1", "--label", "scout", "--output", "x.md")
        self.agent("a1", self.message("m1", 4, 5), finished=True)
        self.agent("a2", self.message("m2", 4, 6), finished=True)  # never told to TEMPO: its prompt names the task
        self.state("set", "--lane", "M")
        state_seed.seed_task(self.task.parent, self.task.name, {**tempo_state.read(self.task), "flow_rules": 2},
                             cache=self.tmp / "cache")  # no QA ran: the refusal of SHIP is not what this is about
        self.state("set", "--pr", "https://example.com/o/r/pull/1", "--stage", "SHIP")
        out = self.state("set", "--stage", "DONE")
        self.assertIn("RUNS: T-001  LANE: M  AGENTS: 2  TOKENS: input 2, output 11, cache read 200, cache write 20  "
                      "START TO PR: 0 min", out)
        code, text = self.runs("T-001", "--json")
        (task,) = json.loads(text)
        self.assertEqual((code, task["agents"], task["output_tokens"], task["lane"], [r["role"] for r in task["runs"]]),
                         (0, 2, 11, "M", ["scout", "scout"]))
        self.assertIsNotNone(task["start_to_pr_minutes"])
        self.assertIn("RUN: scout | TRIAGE | m-1 | ", self.runs("T-001")[1])
        self.assertEqual(self.runs("T-009")[0], 1)

    def test_a_look_that_fails_does_not_fail_the_command(self):
        with mock.patch.object(tu, "look", side_effect=OSError("no")):
            self.assertIn("STAGE: DONE", self.state("set", "--stage", "DONE"))

    def test_the_rows_survive_an_export_and_a_load(self):
        self.agent("a1", self.message("m1", 4, 5), finished=True)
        tu.look(self.task)
        before, file = tempo_state.agent_runs(self.task)[0]["runs"], self.tmp / "out.jsonl"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tempo_state.main(["db", "export", str(file)]), 0)
            with mock.patch.dict(os.environ, {"TEMPO_CACHE": str(self.tmp / "other")}):
                self.assertEqual(tempo_state.main(["db", "load", str(file)]), 0)
                self.assertEqual(tempo_state.agent_runs()[0]["runs"], before)


if __name__ == "__main__":
    unittest.main()
