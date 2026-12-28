"""The hooks on the store: what they decide from the session's tasks, and what they say when they cannot read it.

Every hook runs as Claude Code runs it, as a process of its own with its input on stdin.

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_spawn_store.py
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import state_seed  # noqa: E402
import tempo_db  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import owners, register  # noqa: E402

DETACH = "nohup sleep 100 > out.log 2>&1 &"
GUARDS = {
    "guard_spawn.py": ("Bash", {"command": DETACH}, None),
    "guard_push.py": ("Bash", {"command": "git push origin develop"}, None),
    "guard_write.py": ("Write", {"file_path": "src/a.py", "content": "x"}, "tempo:reviewer"),
}
BLOCKED = """import os, sys
if not os.environ.get("TEMPO_TEST_SQLITE"):
    sys.modules["sqlite3"] = None
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-hooks-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache, self.repo = self.tmp / "cache", self.tmp / "repo"
        self.machine = self.tmp / "machine" / "machine.json"
        self.machine.parent.mkdir()
        (self.repo / "src").mkdir(parents=True)
        state_seed.use(self, self.cache)
        self.env = {**os.environ, "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
                    "TEMPO_CACHE": str(self.cache), "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
                    "TEMPO_MACHINE_FILE": str(self.machine), "TEMPO_NOTIFY": "0", "TEMPO_OWNER": "4242",
                    "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("TEMPO_PYTHON_SWITCH", "TEMPO_TEST_SQLITE", "PYTHONPATH"):
            self.env.pop(name, None)

    def task(self, status="RUNNING", register_it=True, **extra):
        d = state_seed.seed_task(self.repo / ".tempo", "T-001",
                                 {"task": "T-001", "stage": "BUILD", "status": status, "base_branch": "develop",
                                  **extra})
        if register_it:
            register(self.cache, [d], self.env)
        return d

    def hook(self, name, env=None):
        tool, value, agent = GUARDS[name]
        payload = {"tool_name": tool, "tool_input": value, "cwd": str(self.repo), "hook_event_name": "PreToolUse",
                   **({"agent_type": agent} if agent else {})}
        return self.run_hook(name, payload, env)

    def run_hook(self, name, payload, env=None, script=None):
        r = subprocess.run([sys.executable, str(script or PLUGIN / "hooks" / name)], input=json.dumps(payload),
                           capture_output=True, text=True, env=env or self.env, cwd=str(self.tmp), timeout=60)
        self.assertEqual((r.returncode, "Traceback" in r.stderr), (0, False), r.stderr)
        return r.stdout

    def denies(self, out):
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny", out)

    def off(self, out, *why):
        """The call is allowed, and the message says that the guard is off, why, and a command."""
        data = json.loads(out)
        self.assertEqual(set(data), {"systemMessage"}, out)
        said = data["systemMessage"]
        for part in ("guard is off", "tempo_state.py db status", *why):
            self.assertIn(part, said)

    def every_guard(self, check, env=None):
        for name in GUARDS:
            with self.subTest(name):
                check(self.hook(name, env))


class Decisions(Base):
    def test_a_running_task_of_the_session_is_guarded_as_before(self):
        self.task()
        self.every_guard(self.denies)

    def test_an_ended_task_and_a_session_with_none_pass_silently(self):
        self.task("DONE")
        self.every_guard(lambda out: self.assertEqual(out, ""))

    def test_a_claimed_task_with_no_state_counts_as_open_for_guard_spawn(self):
        d = state_seed.seed_claim(self.repo / ".tempo", "T-001", 4242)
        register(self.cache, [d], self.env)
        self.denies(self.hook("guard_spawn.py"))
        self.assertEqual(self.hook("guard_push.py"), "")
        self.assertEqual(self.hook("guard_write.py"), "")

    def test_a_task_that_cannot_be_read_leaves_the_push_and_write_guards_saying_they_are_off(self):
        d = self.task()
        state_seed.break_state(d)
        for name in ("guard_push.py", "guard_write.py"):
            with self.subTest(name):
                self.off(self.hook(name), "cannot be read")
        self.denies(self.hook("guard_spawn.py"))  # it counts such a task as open

    def test_another_task_that_makes_the_guards_deny_says_nothing_of_it(self):
        bad = self.task(register_it=False)
        good = state_seed.seed_task(self.repo / ".tempo", "T-002",
                                    {"task": "T-002", "status": "RUNNING", "base_branch": "develop"})
        register(self.cache, [bad, good], self.env)
        state_seed.break_state(bad)
        for name in ("guard_push.py", "guard_write.py"):
            with self.subTest(name):
                out = self.hook(name)
                self.denies(out)
                self.assertNotIn("systemMessage", out)

    def test_a_call_the_other_task_allows_says_that_one_cannot_be_read(self):
        bad = self.task(register_it=False)
        good = state_seed.seed_task(self.repo / ".tempo", "T-002",
                                    {"task": "T-002", "status": "RUNNING", "base_branch": "develop"})
        register(self.cache, [bad, good], self.env)
        state_seed.break_state(bad)
        self.off(self.run_hook("guard_push.py", {"tool_input": {"command": "git push origin other"},
                                                  "cwd": str(self.repo)}), "cannot be read")

    def test_no_task_row_is_written(self):
        d = self.task()
        (d / ".task").unlink()  # a read that records the task would write the Marker and the row again

        def rows():
            with tempo_state._backend().read() as db:
                return db.all("SELECT * FROM tasks ORDER BY uid")

        before = rows()
        for name in GUARDS:
            self.hook(name)
        self.assertEqual(rows(), before)
        self.assertFalse((d / ".task").exists())


class Off(Base):
    def test_a_newer_store(self):
        self.task()
        con = sqlite3.connect(self.cache / "tempo.db", isolation_level=None)
        con.execute("UPDATE schema_info SET version = version + 1, min_plugin = version + 1")
        con.close()
        self.every_guard(lambda out: self.off(out, "update TEMPO"))

    def test_a_lost_store(self):
        env = {**self.env, "TEMPO_CHECKOUT_STORE": "1"}
        del env["TEMPO_CACHE"]
        self.machine.write_text(json.dumps({"state_db": {"backend": "sqlite", "password_env": None,
                                                         "location": str(self.tmp / "gone" / "tempo.db")}}))
        self.every_guard(lambda out: self.off(out, "is gone"), env)

    def test_no_store_was_ever_made(self):
        self.every_guard(lambda out: self.assertEqual(out, ""))
        self.assertFalse((self.cache / "tempo.db").exists())

    def test_no_store_and_an_old_session_file_that_names_this_session(self):
        (self.cache / "sessions").mkdir(parents=True)
        for owner in owners(self.env):
            (self.cache / "sessions" / f"{owner}.json").write_text("[]")
        self.every_guard(lambda out: self.off(out, "NOT IMPORTED", "db import-files"))
        self.assertFalse((self.cache / "tempo.db").exists())

    def test_old_files_that_wait_for_the_import(self):
        state_seed.seed_task(self.tmp / "other" / ".tempo", "T-009", {"status": "DONE"})
        with tempo_state._backend().write() as db:
            db.run("DELETE FROM imports")
        (self.cache / "tasks").mkdir(parents=True, exist_ok=True)
        (self.cache / "tasks" / "a.json").write_text(json.dumps({"dir": str(self.repo / ".tempo" / "T-002")}))
        self.every_guard(lambda out: self.off(out, "NOT IMPORTED", "db import-files"))

    def test_a_plugin_checkout_without_a_cache(self):
        env = {**self.env}
        del env["TEMPO_CACHE"]
        env.pop("TEMPO_CHECKOUT_STORE", None)
        self.every_guard(lambda out: self.off(out, "TEMPO_CHECKOUT_STORE"), env)


class FixedPython(Base):
    """A hook on a Python that may not open the store: `sqlite3` is taken from it."""

    def setUp(self):
        super().setUp()
        self.setUp_blocked()

    def setUp_blocked(self):
        (self.tmp / "blocked").mkdir()
        (self.tmp / "blocked" / "sitecustomize.py").write_text(BLOCKED)
        self.without = {**self.env, "PYTHONPATH": str(self.tmp / "blocked")}

    def record(self):
        other = self.tmp / "python3"
        other.write_text(f'#!/bin/sh\nTEMPO_TEST_SQLITE=1 exec "{sys.executable}" "$@"\n')
        other.chmod(0o700)
        (self.machine.parent / "python.json").write_text(json.dumps({"path": str(other), "sqlite": "x"}))

    def test_none_is_recorded(self):
        self.task()
        self.every_guard(lambda out: self.off(out, "no fixed Python"), self.without)
        self.assertFalse((self.machine.parent / "python.json").exists())  # a hook never searches for one

    @unittest.skipIf(os.name == "nt", "needs a shell script as the other Python")
    def test_the_recorded_one_answers_with_the_same_input_in_under_3_s(self):
        self.task()
        self.record()
        for name in GUARDS:
            with self.subTest(name):
                began = time.monotonic()
                self.denies(self.hook(name, self.without))
                self.assertLess(time.monotonic() - began, 3)

    @unittest.skipIf(os.name == "nt", "needs a shell script as the other Python")
    def test_reorient_runs_again_on_the_recorded_one_and_adds_its_note(self):
        self.task()
        self.record()
        out = self.run_hook("reorient.py", {"source": "compact", "cwd": str(self.repo)}, self.without)
        self.assertIn("- T-001 (", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_a_call_that_needs_no_store_is_silent_without_it(self):
        self.task()
        for name, payload in (("guard_push.py", {"tool_input": {"command": "git status"}}),
                              ("guard_spawn.py", {"tool_input": {"command": "ls"}}),
                              ("guard_write.py", {"tool_input": {"file_path": "a.py"}, "agent_type": "tempo:builder"})):
            with self.subTest(name):
                self.assertEqual(self.run_hook(name, {"cwd": str(self.repo), **payload}, self.without), "")


class Moved(Base):
    """A checkout renamed since the store recorded its tasks: the note is still given, and nothing is written."""

    def rows(self):
        with tempo_state._backend().read() as db:
            return db.all("SELECT * FROM tasks ORDER BY uid"), db.all("SELECT * FROM checkouts ORDER BY uid")

    def note(self, folder):
        return self.run_hook("reorient.py", {"source": "compact", "cwd": str(folder)})

    def test_the_task_is_told_by_its_marker(self):
        self.task(register_it=False)
        moved = self.tmp / "renamed"
        self.repo.rename(moved)
        before = self.rows()
        text = json.loads(self.note(moved))["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"- T-001 ({(moved / '.tempo' / 'T-001').as_posix()}): stage BUILD", text)
        self.assertEqual(self.rows(), before)

    def test_a_copy_of_a_task_folder_gets_no_note(self):
        d = self.task(register_it=False)
        other = self.tmp / "other"
        shutil.copytree(d, other / ".tempo" / "T-001")
        self.assertEqual(self.note(other), "")


class Busy(Base):
    """A store another process holds: every hook gives up after its 1 s, well inside the time Claude Code gives it."""

    def test_no_hook_waits_for_it(self):
        self.task()
        con = sqlite3.connect(self.cache / "tempo.db", isolation_level=None)
        self.addCleanup(con.close)
        con.execute("PRAGMA locking_mode=EXCLUSIVE")
        con.execute("BEGIN EXCLUSIVE")
        con.execute("COMMIT")  # in this mode the lock stays
        calls = {name: (lambda name=name: self.off(self.hook(name), "database is locked")) for name in GUARDS}
        calls["reorient.py"] = lambda: self.assertEqual(
            self.run_hook("reorient.py", {"source": "compact", "cwd": str(self.repo)}), "")
        for name, call in calls.items():
            with self.subTest(name):
                began = time.monotonic()
                call()
                self.assertLess(time.monotonic() - began, 3)


class OneSecond(Base):
    def test_a_hook_waits_one_second_at_most(self):
        with tempo_state.short_waits():
            self.assertEqual(tempo_db.open_backend(tempo_db.location())._limit, 1)
        self.assertEqual(tempo_db.open_backend(tempo_db.location())._limit, 30)


if __name__ == "__main__":
    unittest.main()
