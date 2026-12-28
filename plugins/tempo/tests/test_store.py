"""Tests for the access functions of tempo_state.py on the store: identity, rows, records, processes, leases and the
place of the store.

Run: python3 -m unittest discover -s <plugin>/tests -v
Every test has a HOME, a cache, a lock folder and a machine file of its own, and switches the import groups on in this
process only.
"""
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PLUGIN / "tests"))
import tempo_db  # noqa: E402
import tempo_import  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402
import tempo_state  # noqa: E402
import _inproc  # noqa: E402
import state_seed  # noqa: E402

UNSET = ("TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME", "TEMPO_PYTHON_SWITCH", "GIT_DIR", "GIT_COMMON_DIR",
         "GIT_WORK_TREE")


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                   check=True, capture_output=True)


def state(label="T-001", **more):
    return {**tempo_state.new_state(label, "FEATURE", "A title", "develop", "abc1234"), **more}


def raw(path, sql, args=()):
    """One statement on the file itself, past the store's rules."""
    with contextlib.closing(sqlite3.connect(str(path))) as con, con:
        return con.execute(sql, args).fetchall()


def dump(path):
    """Every row of every table of a store, read past its rules."""
    with contextlib.closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as con:
        return list(con.iterdump())


def listing(folder):
    """(name, size, mode) of what lies under a folder, the store's sidecars and a maker's lock file left out."""
    return sorted((p.relative_to(folder).as_posix(), p.stat().st_size if p.is_file() else 0, p.stat().st_mode & 0o777)
                  for p in folder.rglob("*") if not p.name.endswith(("-wal", "-shm", ".making")))


def db(case, *args, code=0):
    """`tempo_state.py db ...` as a person runs it; what it prints."""
    patches = ((tempo_procs, "HOME_CACHE", Path(os.environ["TEMPO_CACHE"])),) if "TEMPO_CACHE" in os.environ else ()
    r = _inproc.run_main(tempo_state.main, ["db", *map(str, args)], cwd=case.tmp, patches=patches)
    out = r.stdout + r.stderr
    case.assertEqual(r.returncode, code, out)
    return out


@contextlib.contextmanager
def other_process(*words):
    """The pid of a process that runs for the block, with `words` in its command line."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words])
    try:
        yield proc.pid
    finally:
        proc.kill()
        proc.wait()


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-store-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._git_tpl = cls._cls_tmp / "repo-tpl"
        cls._git_tpl.mkdir()
        git(cls._git_tpl, "init", "-q")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-store-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
            "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
            "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json"), "TEMPO_NOTIFY": "0"})
        patch.start()
        self.addCleanup(patch.stop)
        for name in UNSET:
            os.environ.pop(name, None)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.tmp)  # without TEMPO_CACHE the store looks for old files from the working folder up
        self.repo = self.checkout("repo")
        self.task = self.repo / ".tempo" / "T-001"

    def checkout(self, name, remote=None):
        folder = self.tmp / name
        shutil.copytree(self._git_tpl, folder)
        if remote:
            git(folder, "remote", "add", "origin", remote)
        return folder

    def made(self, folder=None, **more):
        folder = folder or self.task
        self.assertIsNotNone(tempo_state.create(folder, state(folder.name, **more)))
        return folder

    def rows(self, table, store=None):
        place = {"backend": "sqlite", "location": str(store), "password_env": None} if store else tempo_db.location()
        with tempo_db.open_backend(place).read() as db:
            return db.all(f"SELECT * FROM {table}")

    def run_sql(self, sql, args=(), leases=False):
        with tempo_db.open_backend(tempo_db.location(leases)).write() as db:
            return db.run(sql, args)

    def everything(self):
        """Every row of every table, as (table, row): what a change may move."""
        tables = ("repos", "checkouts", "tasks", "task_items", "events", "attrs", "procs", "sessions",
                  "session_tasks", "fleets", "campaigns", "campaign_nodes", "waits")
        return {(t, json.dumps(r, sort_keys=True)) for t in tables for r in self.rows(t)}

    def moved_rows(self, before):
        return sorted((t, json.loads(r)) for t, r in self.everything() - before)

    def held(self, call, point, *args):
        """A process of its own that runs `call` and stops at the step `point` until it is resumed. It says when it
        waits for another maker, so no test has to guess with a sleep."""
        head = ("import os, signal, sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state, tempo_db\n"
                "def at(point):\n"
                "    if point in (sys.argv[2], 'making-waits'):\n"
                "        print('at ' + point, flush=True)\n"
                "        if point == sys.argv[2]:\n"
                "            sys.stdin.readline()\n"
                "tempo_db._at = at\n")
        proc = subprocess.Popen([sys.executable, "-c", head + call, str(SCRIPTS), point, *map(str, args)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                with contextlib.suppress(OSError):
                    pipe.close()

        self.addCleanup(stop)
        return proc

    def reached(self, proc, point):
        said = []
        for line in iter(proc.stdout.readline, ""):
            said.append(line)
            if line.strip() == f"at {point}":
                return
        self.fail(f"the process never reached {point}: {''.join(said)}")

    def resumed(self, proc, code=0):
        out, _ = proc.communicate("\n", timeout=60)
        self.assertEqual(proc.returncode, code, out)
        return out

    DB = "sys.exit(tempo_state.main(['db', *sys.argv[3:]]))\n"
    CREATE = ("tempo_state.create(sys.argv[3], tempo_state.new_state('T-001', 'FEATURE', 'A title', 'develop', "
              "'abc1234'))\n")

    def child(self, code, *args):
        """Run `code` in a process of its own, with the store switched on."""
        head = ("import os, signal, sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n")
        return subprocess.run([sys.executable, "-c", head + code, str(SCRIPTS), *map(str, args)],
                              capture_output=True, text=True, timeout=60)


class Gate(Case):
    def test_the_level_is_the_number_of_import_groups(self):
        self.assertEqual(tempo_state.LEVEL, len(tempo_import.GROUPS))

    def test_the_errors_are_the_stores(self):
        self.assertIs(tempo_state.StoreError, tempo_db.StoreError)
        self.assertIs(tempo_state.NotImported, tempo_db.NotImported)


class Create(Case):
    def test_a_task_is_made_with_its_rows_and_its_marker(self):
        made = tempo_state.create(self.task, state(), event={"ev": "init"})
        self.assertEqual(made["task"], "T-001")
        self.assertIsInstance(made, tempo_state.TaskState)
        [row] = self.rows("tasks")
        self.assertEqual((row["label"], row["folder"], row["status"]), ("T-001", ".tempo/T-001", "RUNNING"))
        self.assertEqual((self.task / ".task").read_text(encoding="utf-8").strip(), row["uid"])
        self.assertEqual([e["ev"] for e in tempo_state.events(self.task)], ["init"])
        self.assertEqual(tempo_state.read(self.task), made)

    def test_a_change_on_a_mistyped_folder_makes_nothing(self):
        self.made()
        before = self.everything()
        wrong = self.repo / ".tempo" / "T-01"
        called = []
        self.assertIsNone(tempo_state.read(wrong))
        self.assertIsNone(tempo_state.change(wrong, called.append))
        self.assertIsNone(tempo_state.change_procs(wrong, called.append))
        tempo_state.add_event(wrong, ev="set")
        tempo_state.register(wrong, os.getpid())
        self.assertEqual((tempo_state.events(wrong), tempo_state.procs(wrong), tempo_state.touched(wrong)),
                         ([], [], 0.0))
        self.assertEqual(called, [])
        self.assertFalse(wrong.exists())
        wrong.mkdir()
        self.assertIsNone(tempo_state.change(wrong, called.append))
        tempo_state.add_event(wrong, ev="set")
        tempo_state.register(wrong, os.getpid())
        self.assertEqual(list(wrong.iterdir()), [])
        self.assertEqual(self.everything(), before)

    def test_an_existing_task_is_left_alone(self):
        self.made()
        before = self.everything()
        self.assertIsNone(tempo_state.create(self.task, state(title="Another"), event={"ev": "init"}))
        self.assertEqual(self.everything(), before)

    def test_a_claimed_row_becomes_open(self):
        self.made()
        self.run_sql("UPDATE tasks SET status = ?, stage = NULL, flow = NULL, written_at = NULL", ("CLAIMED",))
        self.run_sql("DELETE FROM attrs")
        self.run_sql("DELETE FROM task_items")
        [row] = self.rows("tasks")
        self.assertIsNone(tempo_state.read(self.task))
        self.assertIsNone(tempo_state.change(self.task, lambda st: self.fail("called")))
        tempo_state.register(self.task, os.getpid())  # a claimed folder counts as a task
        self.assertEqual(len(self.rows("session_tasks")), 1)
        self.assertEqual(tempo_state.tasks(), [])
        self.assertIsNotNone(tempo_state.create(self.task, state()))
        self.assertEqual([(r["uid"], r["status"]) for r in self.rows("tasks")], [(row["uid"], "RUNNING")])

    def test_a_deleted_folder_used_again_is_a_new_task(self):
        self.made(title="First")
        [old] = self.rows("tasks")
        shutil.rmtree(self.task)
        self.assertIsNone(tempo_state.read(self.task))
        self.assertEqual(tempo_state.tasks(), [])
        self.made(title="Second")
        rows = {r["uid"]: r for r in self.rows("tasks")}
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[old["uid"]]["replaced_at"])
        self.assertEqual(tempo_state.read(self.task)["title"], "Second")
        self.assertEqual([p for p, _ in tempo_state.tasks()], [self.task])

    def test_a_moved_task_comes_back_from_replaced(self):
        self.made(title="First")
        [old] = self.rows("tasks")
        aside = self.tmp / "aside"
        self.task.rename(aside)
        self.made(title="Second")  # the folder was gone: the first row is marked replaced
        archived = self.repo / ".tempo" / "archive" / "T-001"
        archived.parent.mkdir(parents=True)
        aside.rename(archived)
        self.assertEqual(tempo_state.read(archived)["title"], "First")
        rows = {r["uid"]: r for r in self.rows("tasks")}
        self.assertIsNone(rows[old["uid"]]["replaced_at"])
        self.assertEqual(rows[old["uid"]]["folder"], ".tempo/archive/T-001")

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_folder_made_again_before_create_is_a_new_task(self):
        self.made(title="First", status="DONE")
        tempo_state.add_event(self.task, ev="done")
        [old] = self.rows("tasks")
        shutil.rmtree(self.task)
        self.task.mkdir()
        (self.task / "task.md").write_text("Again.\n", encoding="utf-8")
        self.assertIsNone(tempo_state.read(self.task))
        self.assertIsNone(tempo_state.change(self.task, lambda st: self.fail("called")))
        tempo_state.add_event(self.task, ev="set")
        self.assertEqual((tempo_state.tasks(), tempo_state.events(self.task)), ([], []))
        self.assertFalse((self.task / ".task").exists())
        self.assertIsNotNone(tempo_state.create(self.task, state(title="Second")))
        rows = {r["uid"]: r for r in self.rows("tasks")}
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[old["uid"]]["replaced_at"])
        self.assertEqual(tempo_state.read(self.task)["title"], "Second")
        self.assertEqual(tempo_state.events(self.task), [])
        self.assertEqual([r["task_uid"] for r in self.rows("events")], [old["uid"]])

    def test_a_folder_made_again_and_created_at_once(self):
        self.made(title="First")
        shutil.rmtree(self.task)
        self.task.mkdir()
        self.assertIsNotNone(tempo_state.create(self.task, state(title="Second")))  # no call came in between
        self.assertEqual(tempo_state.read(self.task)["title"], "Second")

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_killed_between_the_marker_and_its_record(self):
        code = ("tempo_state._confirm = lambda *a: os.kill(os.getpid(), signal.SIGKILL)\n"
                "tempo_state.create(sys.argv[2], tempo_state.new_state('T', 'FEATURE', 'A', 'develop', 'abc'))\n")
        r = self.child(code, self.task)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
        [row] = self.rows("tasks")
        self.assertIsNone(row["marked_at"])
        self.assertEqual(tempo_state.read(self.task)["title"], "A")  # its Marker is seen, and recorded as written
        self.assertIsNotNone(self.rows("tasks")[0]["marked_at"])
        self.assertEqual(self.rows("tasks")[0]["revision"], row["revision"])
        (self.task / ".task").unlink()
        self.assertIsNone(tempo_state.read(self.task))

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_killed_at_each_step(self):
        kill = "os.kill(os.getpid(), signal.SIGKILL)"
        steps = {"before the commit": "tempo_state._add_event = lambda *a: " + kill,
                 "before the marker": "tempo_state._write_marker = lambda *a: " + kill}
        for name, patch in steps.items():
            with self.subTest(name):
                task = self.repo / ".tempo" / ("T-%d" % (10 + len(self.rows("tasks"))))
                code = (patch + "\ntempo_state.create(sys.argv[2], tempo_state.new_state("
                        "'T', 'FEATURE', 'A', 'develop', 'abc'), event={'ev': 'init'})\n")
                r = self.child(code, task)
                self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
                self.assertTrue(task.is_dir())
                self.assertFalse((task / ".task").exists())
                if name == "before the commit":
                    self.assertIsNone(tempo_state.read(task))
                    self.assertIsNotNone(tempo_state.create(task, state()))
                else:
                    self.assertEqual(tempo_state.read(task)["title"], "A")
                self.assertTrue((task / ".task").is_file())


@unittest.skipIf(os.name == "nt", "SIGKILL")
class Crash(Case):
    def test_kill_inside_a_transaction(self):
        self.made()
        tempo_state.add_event(self.task, ev="init")
        before = (tempo_state.read(self.task), tempo_state.events(self.task), self.everything())
        code = ("tempo_state._add_event = lambda *a: os.kill(os.getpid(), signal.SIGKILL)\n"
                "tempo_state.change(sys.argv[2], lambda st: st.update(next='x', lane='M'), event={'ev': 'set'})\n")
        r = self.child(code, self.task)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
        self.assertEqual((tempo_state.read(self.task), tempo_state.events(self.task), self.everything()), before)
        tempo_state.change(self.task, lambda st: st.update(next="y"), event={"ev": "set"})
        self.assertEqual(tempo_state.read(self.task)["next"], "y")
        self.assertEqual(len(tempo_state.events(self.task)), 2)


class Rows(Case):
    def revisions(self, table):
        return sorted((r.get("name") or r.get("item_key"), r["revision"]) for r in self.rows(table))

    def test_only_changed_rows_move(self):
        entries = [["a", "b", "TRIAGE", "task.md", "PASS"], ["b", "c", "SPEC", "spec.md", "PASS"]]
        self.made(log=entries, work_orders={"WO-01": {"status": "ISSUED"}, "WO-02": {"status": "ISSUED"}},
                  followups=[{"id": "F-1"}, {"id": "F-2"}, {"id": "F-3"}])
        self.made(self.repo / ".tempo" / "T-002")
        before = self.everything()
        tempo_state.change(self.task, lambda st: st.update(next="x"), event={"ev": "set"})
        moved = self.moved_rows(before)
        self.assertEqual([t for t, _ in moved], ["attrs", "events", "tasks"])
        self.assertEqual({t: r["revision"] for t, r in moved}, {"attrs": 2, "events": 1, "tasks": 2})

        for edit, table, key in ((lambda st: st["work_orders"]["WO-02"].update(status="DONE"), "task_items", "WO-02"),
                                 (lambda st: st["log"][1].__setitem__(4, "FAIL"), "task_items", None),
                                 (lambda st: st.update(status="DONE"), None, None)):
            before = self.everything()
            revision = self.task_row()["revision"]
            tempo_state.change(self.task, edit)
            moved = self.moved_rows(before)
            self.assertEqual([t for t, _ in moved], sorted(filter(None, [table, "tasks"])))
            self.assertEqual(self.task_row()["revision"], revision + 1)
            if key:
                self.assertEqual(moved[0][1]["item_key"], key)

        before = self.everything()  # an entry taken out of the middle of a list, and one added
        tempo_state.change(self.task, lambda st: st["followups"].pop(1))
        self.assertEqual([t for t, _ in self.moved_rows(before)], ["tasks"])
        self.assertEqual([f["id"] for f in tempo_state.read(self.task)["followups"]], ["F-1", "F-3"])
        before = self.everything()
        tempo_state.change(self.task, lambda st: st["followups"].append({"id": "F-4"}))
        self.assertEqual([t for t, _ in self.moved_rows(before)], ["task_items", "tasks"])
        self.assertEqual([f["id"] for f in tempo_state.read(self.task)["followups"]], ["F-1", "F-3", "F-4"])
        tempo_state.change(self.task, lambda st: st["followups"].insert(1, {"id": "F-5"}))
        self.assertEqual([f["id"] for f in tempo_state.read(self.task)["followups"]], ["F-1", "F-5", "F-3", "F-4"])

    def task_row(self):
        return next(r for r in self.rows("tasks") if r["label"] == "T-001")

    def test_nothing_is_written_when_nothing_differs_or_fn_says_no(self):
        self.made()
        before = self.everything()
        self.assertEqual(tempo_state.change(self.task, lambda st: None)["task"], "T-001")

        def refuse(st):
            st["next"] = "x"
            return False

        tempo_state.change(self.task, refuse, event={"ev": "set"})
        self.assertEqual(self.everything(), before)

    def test_a_state_comes_back_as_it_was_given(self):
        given = state(lane=None, wait_seq=2, draft=False, counters={"review": 1}, prs=[], agents={},
                      gates=["G"], synced={"a": 1}, notified_via=[{"seq": 1}], waiting=None, zero=0)
        self.made(**given)
        self.assertEqual(dict(tempo_state.read(self.task)), given)
        for key in ("prs", "gates", "synced", "wait_seq", "stage"):
            tempo_state.change(self.task, lambda st: st.pop(key))
            self.assertNotIn(key, tempo_state.read(self.task))
        tempo_state.change(self.task, lambda st: st.update(flow=None, status=None))
        self.assertIsNone(tempo_state.read(self.task)["flow"])
        self.assertIsNone(tempo_state.read(self.task)["status"])


class Read(Case):
    def test_written_belongs_to_the_state_read(self):
        self.made()
        first = tempo_state.read(self.task)
        time.sleep(0.02)
        tempo_state.change(self.task, lambda st: st.update(next="x"))
        second = tempo_state.read(self.task)
        self.assertGreater(second.written, first.written)
        self.assertNotEqual(second.written, int(second.written))
        self.assertEqual((first["next"], second["next"]), ("Run TRIAGE" if first["next"] else None, "x"))
        self.assertNotIn("written", second)
        time.sleep(0.02)
        tempo_state.add_event(self.task, ev="set")
        tempo_state.change_procs(self.task, lambda rows: rows.append({"label": "web", "pid": 1}))
        self.assertEqual(tempo_state.read(self.task).written, second.written)

    def test_touched_counts_a_process_row_only_when_asked(self):
        self.made()
        written = tempo_state.read(self.task).written
        self.assertEqual(tempo_state.touched(self.task), written)
        time.sleep(0.02)
        tempo_state.add_event(self.task, ev="set")
        event = tempo_state.touched(self.task)
        self.assertGreater(event, written)
        time.sleep(0.02)
        tempo_state.change_procs(self.task, lambda rows: rows.append({"label": "web", "pid": 1}))
        self.assertEqual(tempo_state.touched(self.task), event)
        self.assertGreater(tempo_state.touched(self.task, procs=True), event)

    def test_tasks_of_a_checkout(self):
        self.made()
        other = self.checkout("other")
        self.made(other / ".tempo" / "T-007")
        self.assertEqual(sorted(p for p, _ in tempo_state.tasks()), [other / ".tempo" / "T-007", self.task])
        self.assertEqual([p for p, _ in tempo_state.tasks(other)], [other / ".tempo" / "T-007"])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "modes")
    def test_a_value_that_cannot_be_read_is_never_no_task(self):
        self.made()
        self.run_sql("UPDATE attrs SET value = '{' WHERE name = 'title'")
        for call in (lambda: tempo_state.read(self.task),
                     lambda: tempo_state.change(self.task, lambda st: self.fail("not read"))):
            with self.assertRaisesRegex(tempo_state.StoreError, "cannot be read"):
                call()
        self.assertTrue(tempo_state.is_task(self.task))
        self.assertIsNone(tempo_state.create(self.task, state()))  # nothing overwrites it
        unread = []
        self.assertEqual(tempo_state.tasks(self.repo, unreadable=unread), [])
        self.assertEqual([p for p, _ in unread], [self.task])

    def test_only_no_such_file_is_no_task(self):
        self.task.parent.mkdir(parents=True)
        self.assertFalse(tempo_state.is_task(self.task))  # no folder
        self.task.write_text("x", encoding="utf-8")
        self.assertFalse(tempo_state.is_task(self.task))  # a file as the folder
        self.task.unlink()
        self.made()
        if os.name != "nt" and not (hasattr(os, "getuid") and os.getuid() == 0):
            self.task.chmod(0)
            try:
                for call in (lambda: tempo_state.is_task(self.task), lambda: tempo_state.create(self.task, state()),
                             lambda: tempo_state.change(self.task, lambda st: self.fail("not read"))):
                    with self.assertRaises(tempo_state.StoreError):
                        call()
            finally:
                self.task.chmod(0o700)  # before the cleanup of the folder, also when a check fails

class Waiting(Case):
    """A cache of its own for the importer, which reads the old files tempo_procs points at."""

    def setUp(self):
        super().setUp()
        self.cache = self.tmp / "cache"
        patch = mock.patch.object(tempo_procs, "HOME_CACHE", self.cache)
        patch.start()
        self.addCleanup(patch.stop)

    def old(self, folder, record=True):
        """The state.json an older TEMPO wrote in `folder`, and with `record` its line in that TEMPO's task list."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "state.json").write_text(json.dumps(state(folder.name)), encoding="utf-8")
        if record:
            (self.cache / "tasks").mkdir(parents=True, exist_ok=True)
            (self.cache / "tasks" / f"{tempo_procs.tag(folder)}.json").write_text(
                json.dumps({"dir": str(folder), "task": folder.name}), encoding="utf-8")


class NotImportedReaders:
    """The access functions of a group that waits: tests of NotImported."""

    def test_every_reader_raises_while_the_group_waits(self):
        self.made()
        root, other = self.repo / ".tempo", self.repo / ".tempo" / "T-002"
        self.old(other)
        calls = {
            "read": lambda: tempo_state.read(self.task),
            "is_task": lambda: tempo_state.is_task(self.task),
            "create": lambda: tempo_state.create(root / "T-009", state("T-009")),
            "claim": lambda: tempo_state.claim(root),
            "change": lambda: tempo_state.change(self.task, lambda st: self.fail("called")),
            "events": lambda: tempo_state.events(self.task),
            "add_event": lambda: tempo_state.add_event(self.task, ev="x"),
            "touched": lambda: tempo_state.touched(self.task),
            "tasks": lambda: tempo_state.tasks(),
            "tasks of a checkout": lambda: tempo_state.tasks(self.repo, unreadable=[]),
            "folders": lambda: tempo_state.folders(),
            "prune": lambda: tempo_state.prune(),
            "procs": lambda: tempo_state.procs(self.task),
            "change_procs": lambda: tempo_state.change_procs(self.task, lambda rows: self.fail("called")),
            "sessions": lambda: tempo_state.sessions(),
            "register": lambda: tempo_state.register(self.task, 0),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaises(tempo_state.NotImported) as caught:
                call()
            self.assertRegex(str(caught.exception), r"\Atasks, 2 old files: run .*tempo_state\.py.* db import-files\Z")
        self.assertFalse((root / "T-009").exists())
        self.assertEqual([p.name for p in root.iterdir() if p.name.startswith("T-")].count("T-003"), 0)

    def test_one_folder_raises_and_the_list_goes_on(self):
        imported = self.repo / ".tempo" / "T-002"
        self.old(imported)
        tempo_import.run()
        self.made()
        late = self.repo / ".tempo" / "T-003"
        self.old(late, record=False)
        copy = self.repo / ".tempo" / "T-004"
        shutil.copytree(self.task, copy)
        (copy / "state.json").write_text("{}", encoding="utf-8")
        calls = {
            "read": lambda: tempo_state.read(late),
            "create": lambda: tempo_state.create(late, state("T-003")),
            "change": lambda: tempo_state.change(late, lambda st: self.fail("called")),
            "events": lambda: tempo_state.events(late),
            "add_event": lambda: tempo_state.add_event(late, ev="x"),
            "touched": lambda: tempo_state.touched(late),
            "procs": lambda: tempo_state.procs(late),
            "change_procs": lambda: tempo_state.change_procs(late, lambda rows: self.fail("called")),
            "register": lambda: tempo_state.register(late, 0),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaises(tempo_state.NotImported) as caught:
                call()
            self.assertTrue(str(caught.exception).startswith(f"{late}: run "), caught.exception)
        self.assertTrue(tempo_state.is_task(late))
        for checkout in (self.repo, None):
            with self.subTest(checkout=checkout):
                unread = []
                found = tempo_state.tasks(checkout, unreadable=unread)
                self.assertEqual([p.name for p, _ in found], ["T-001", "T-002"])
                self.assertEqual([(p, type(e)) for p, e in unread], [(late, tempo_state.NotImported)])
                self.assertEqual([p.name for p, _ in tempo_state.tasks(checkout)], ["T-001", "T-002"])
        self.assertEqual([p.name for p in tempo_state.folders()], ["T-001", "T-002"])
        self.assertEqual(tempo_state.prune(), [])
        self.assertEqual(tempo_state.sessions(), [])

    def test_lock_files_alone_wait_for_nothing(self):
        bare = self.repo / ".tempo" / "T-002"
        bare.mkdir(parents=True)
        self.made()
        for path in (self.task / ".state.lock", bare / ".procs.lock", self.repo / ".tempo" / ".claim.lock",
                     self.cache / "usage.lock", self.cache / "fleet" / "K-1.lock"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
        self.assertIsNone(tempo_state.read(bare))
        self.assertFalse(tempo_state.is_task(bare))
        self.assertEqual([p.name for p, _ in tempo_state.tasks(self.repo)], ["T-001"])
        self.assertEqual(tempo_state.sessions(), [])

    def old_fleet(self):
        (self.cache / "fleet").mkdir(parents=True, exist_ok=True)
        (self.cache / "fleet" / "K-1.json").write_text(json.dumps({"key": "K-1", "status": "DONE"}), encoding="utf-8")

    def test_the_records_of_fleet_raise_while_it_waits(self):
        self.old_fleet()
        calls = {
            "records": lambda: tempo_state.records("fleet"),
            "records with a list": lambda: tempo_state.records("ledger", unreadable=[]),
            "record": lambda: tempo_state.record("usage", "/x"),
            "change_record": lambda: tempo_state.change_record("usd", "K-1", lambda r: self.fail("called")),
            "new_record": lambda: tempo_state.new_record("fleet", "K-2", {}),
            "add_record": lambda: tempo_state.add_record("ledger", {}),
            "forget_record": lambda: tempo_state.forget_record("usd", "K-1"),
            "a watcher": lambda: tempo_state.record("watcher", "fleet"),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaises(tempo_state.NotImported) as caught:
                call()
            self.assertRegex(str(caught.exception), r"\Afleet, 1 old files: run .* db import-files\Z")

    def old_campaign(self):
        (self.cache / "campaigns" / "c-1").mkdir(parents=True, exist_ok=True)
        (self.cache / "campaigns" / "c-1" / "campaign.json").write_text(json.dumps({"id": "c-1", "nodes": {}}),
                                                                        encoding="utf-8")

    def test_the_records_of_campaign_raise_while_it_waits(self):
        self.old_campaign()
        calls = {
            "records": lambda: tempo_state.records("campaign"),
            "records with a list": lambda: tempo_state.records("campaign", unreadable=[]),
            "record": lambda: tempo_state.record("campaign", "c-2"),
            "change_record": lambda: tempo_state.change_record("campaign", "c-1", lambda r: self.fail("called")),
            "new_record": lambda: tempo_state.new_record("campaign", "c-2", {}),
            "a watcher": lambda: tempo_state.record("watcher", "campaign"),
            "a change of a watcher": lambda: tempo_state.change_record("watcher", "campaign:c-1", lambda r: None),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaises(tempo_state.NotImported) as caught:
                call()
            self.assertRegex(str(caught.exception), r"\Acampaign, 1 old files: run .* db import-files\Z")

    def test_dash_campaigns_exits_4_while_a_group_waits(self):
        self.made()
        self.old_campaign()
        for more in ((), ("--json",)):
            with self.subTest(more=more):
                script = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_dash.py"
                r = subprocess.run([sys.executable, str(script), "campaigns", *more], cwd=str(self.tmp),
                                   capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
                self.assertEqual((r.returncode, r.stdout), (4, ""), r.stderr)
                self.assertRegex(r.stderr, r"(?m)^NOT IMPORTED: campaign, 1 old files: run .* db import-files$")


class NotImportedScripts(Waiting):
    """What NotImported.test_<script> shares."""

    def cli(self, script, *args):
        folder = PLUGIN / "skills" / ("distill" if script == "tempo_distill.py" else
                                      "config" if script == "tempo_config.py" else "orchestrator") / "scripts"
        return subprocess.run([sys.executable, str(folder / script), *map(str, args)], cwd=str(self.tmp),
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)


class NotImported(NotImportedReaders, NotImportedScripts):
    WAITS = r"(?m)^NOT IMPORTED: tasks, \d+ old files: run .*tempo_state\.py.* db import-files$"

    def waiting(self, *calls):
        """While the group waits, each command exits 4 with the line, prints no list and leaves the old files."""
        self.old(self.task)
        for script, *args in calls:
            with self.subTest(script=script, args=args[:2]):
                r = self.cli(script, *args)
                self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
                self.assertRegex(r.stderr, self.WAITS)
                self.assertNotRegex(r.stdout, "(?i)none|nil|total|no open")
        self.assertTrue((self.task / "state.json").is_file())

    def late_folder(self):
        """Once imported: T-001 is in the store, and T-003 holds old files the store does not know."""
        tempo_import.run()
        if tempo_state.change(self.task, lambda st: st.update(stage="DONE", status="DONE")) is None:
            self.made(stage="DONE", status="DONE")
        late = self.repo / ".tempo" / "T-003"
        self.old(late, record=False)
        return late

    def given(self, late, script, *args):
        r = self.cli(script, *args)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn(f"NOT IMPORTED: {late}: run ", r.stderr)

    def listed(self, late, script, *args):
        r = self.cli(script, *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((r.stdout + r.stderr).count(f"NOT IMPORTED: {late}: run "), 1, r.stdout + r.stderr)
        return r.stdout

    def test_stale(self):
        self.waiting(("tempo_stale.py", "scan", "--root", self.repo, "--offline"),
                     ("tempo_stale.py", "drop", "--task", self.task, "--why", "x", "--offline"),
                     ("tempo_stale.py", "archive", "--task", self.task, "--offline"),
                     ("tempo_stale.py", "revive", "--task", self.task))
        late = self.late_folder()
        self.assertIn("1 read", self.listed(late, "tempo_stale.py", "scan", "--root", self.repo, "--offline"))
        for verb, more in (("drop", ["--why", "x", "--offline"]), ("archive", ["--offline"]), ("revive", [])):
            self.given(late, "tempo_stale.py", verb, "--task", late, *more)

    def test_stale_checks_every_named_folder_before_it_changes_one(self):
        late = self.late_folder()
        tempo_state.change(self.task, lambda st: st.update(status="DROPPED"))
        self.given(late, "tempo_stale.py", "archive", "--task", self.task, "--task", late, "--offline")
        self.assertTrue(self.task.is_dir())

    def test_stale_revives_nothing_beside_a_child_that_is_not_imported(self):
        late = self.late_folder()
        other = self.made(self.repo / ".tempo" / "T-002", status="DROPPED")
        tempo_state.change(self.task, lambda st: st.update(
            status="DROPPED", dropped={"why": "x", "children": [str(late), str(other)]}))
        self.given(late, "tempo_stale.py", "revive", "--task", self.task)
        self.assertEqual([tempo_state.read(d)["status"] for d in (self.task, other)], ["DROPPED", "DROPPED"])

    def test_stale_and_distill_ask_for_fleet_before_they_move_anything(self):
        self.made(stage="DONE", status="DONE")
        (self.cache / "fleet").mkdir(parents=True, exist_ok=True)
        (self.cache / "fleet" / "K-1.json").write_text('{"key": "K-1"}', encoding="utf-8")
        for script, *args in (("tempo_stale.py", "archive", "--task", self.task, "--offline"),
                              ("tempo_distill.py", "apply", "--task", "T-001", "--archive", "--repo", self.repo),
                              ("tempo_distill.py", "archive", "--days", "30", "--repo", self.repo)):
            with self.subTest(script=script, args=args[:2]):
                r = self.cli(script, *args)
                self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
                self.assertIn("NOT IMPORTED: fleet, 1 old files: run ", r.stderr)
        self.assertTrue(self.task.is_dir())

    def test_distill(self):
        self.waiting(("tempo_distill.py", "list", "--repo", self.repo),
                     ("tempo_distill.py", "list", "--json", "--repo", self.repo),
                     ("tempo_distill.py", "apply", "--task", "T-001", "--delete", "--repo", self.repo),
                     ("tempo_distill.py", "due", "--threshold", "1", "--repo", self.repo),
                     ("tempo_distill.py", "archive", "--days", "30", "--repo", self.repo),
                     ("tempo_distill.py", "archive", "--days", "30", "--delete", "T-002", "--repo", self.repo))
        late = self.late_folder()
        self.assertIn("T-001", self.listed(late, "tempo_distill.py", "list", "--repo", self.repo))
        out = self.listed(late, "tempo_distill.py", "list", "--json", "--repo", self.repo)
        self.assertEqual([x["id"] for x in json.loads(out)], ["T-001"])
        self.given(late, "tempo_distill.py", "apply", "--task", "T-003", "--delete", "--repo", self.repo)
        self.assertTrue((late / "state.json").is_file())
        archived = self.repo / ".tempo" / "archive" / "T-004"
        self.old(archived, record=False)
        r = self.cli("tempo_distill.py", "archive", "--days", "1", "--repo", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"NOT IMPORTED: {archived}: run ", r.stdout)
        self.given(archived, "tempo_distill.py", "archive", "--days", "1", "--delete", "T-004", "--repo", self.repo)
        self.assertTrue(archived.is_dir())

    def test_branches(self):
        self.waiting(("tempo_branches.py", "finish", "--repo", self.repo, "--task", self.task),
                     ("tempo_branches.py", "sweep", "--repo", self.repo))
        late = self.late_folder()
        self.given(late, "tempo_branches.py", "finish", "--repo", self.repo, "--task", late)
        self.given(late, "tempo_branches.py", "sweep", "--repo", self.repo)  # it deletes branches: nothing goes

    def test_report(self):
        body = self.tmp / "body.md"
        body.write_text("x", encoding="utf-8")
        filing = ("tempo_report.py", "file", "--title", "t", "--body-file", body, "--dry-run", "--target", "a/b",
                  "--repo", self.repo, "--snapshot")
        self.waiting(("tempo_report.py", "context", "--repo", self.repo), (*filing, self.task))
        late = self.late_folder()
        out = self.listed(late, "tempo_report.py", "context", "--full-context", "--repo", self.repo)
        self.assertIn("T-001", out)
        out = self.cli("tempo_report.py", "context", "--repo", self.repo).stdout
        self.assertIn("NOT IMPORTED: <repo>/.tempo/T-003: run ", out)
        self.assertNotIn(str(self.tmp), out)
        self.given(late, "tempo_report.py", "context", "--task", "T-003", "--repo", self.repo)
        self.given(late, *filing, late)

    def test_audit(self):
        self.waiting(("tempo_audit.py", self.task, "--head", "x", "--base", "y"))
        late = self.late_folder()
        self.given(late, "tempo_audit.py", late, "--head", "x", "--base", "y")

    def test_inv(self):
        root = self.repo / ".tempo"
        self.waiting(("tempo_inv.py", "find", root, "--ticket", "K-1"),
                     ("tempo_inv.py", "check", self.task, "--repo", self.repo, "--head", "abc"))
        late = self.late_folder()
        self.made(root / "INV-K-1", flow="INV", status="DONE")
        other = root / "INV-K-1-2"
        self.old(other, record=False)
        out = self.listed(other, "tempo_inv.py", "find", root, "--ticket", "K-1")
        self.assertIn("INV: INV-K-1 DONE", out)
        self.given(late, "tempo_inv.py", "check", late, "--repo", self.repo, "--head", "abc")

    def test_evidence(self):
        args = lambda d: ("tempo_evidence.py", "render", "--task", d, "--report", self.tmp / "qa.md", "--out",
                          d / "qa" / "c.md", "--task-branch", "feat/x")
        self.waiting(args(self.task))
        late = self.late_folder()
        self.given(late, *args(late))

    def test_prompt(self):
        self.waiting(("tempo_prompt.py", "common", self.task))
        late = self.late_folder()
        self.given(late, "tempo_prompt.py", "common", late)
        self.assertFalse((late / "prompts").exists())

    def test_integrate(self):
        args = lambda d: ("tempo_integrate.py", d, "--cfg", "c", "--repo", self.repo, "--worktree", self.repo,
                          "--task-branch", "t", "--base", "b", "--base-branch", "main", "--kind", "WAVE")
        self.waiting(args(self.task))
        late = self.late_folder()
        self.given(late, *args(late))

    def test_config(self):
        args = lambda d: ("tempo_config.py", "sync", "start", "--repo", self.repo, "--text", "nothing", "--task", d)
        if subprocess.run([sys.executable, "-c", "import yaml, jsonschema"], capture_output=True).returncode:
            self.skipTest("pyyaml and jsonschema cannot be imported")
        (self.repo / ".tempo").mkdir(exist_ok=True)
        (self.repo / ".tempo" / "config.yaml").write_text("version: 1\n", encoding="utf-8")
        self.old(self.task)
        r = self.cli(*args(self.task))
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("NOT IMPORTED: tasks, 2 old files: run ", r.stdout + r.stderr)

    def test_dash(self):
        roots = ["--root", self.repo]
        self.waiting(("tempo_dash.py", "list", *roots), ("tempo_dash.py", "list", "--only-roots", *roots),
                     ("tempo_dash.py", "list", "--json"), ("tempo_dash.py", "prs", *roots))
        late = self.late_folder()
        for more in ([], ["--only-roots"]):
            self.assertIn("T-001", self.listed(late, "tempo_dash.py", "list", "--hours", "0", *more, *roots))
        body = json.loads(self.cli("tempo_dash.py", "list", "--json", "--hours", "0", *roots).stdout)
        self.assertEqual([t["task"] for t in body["tasks"]], ["T-001"])
        self.assertEqual([u["dir"] for u in body["unreadable"]], [str(late)])
        self.assertTrue(body["unreadable"][0]["why"].startswith(f"NOT IMPORTED: {late}: run "), body["unreadable"])
        self.listed(late, "tempo_dash.py", "prs", "--hours", "0", *roots)

    def test_the_records_of_notify_raise_while_it_waits(self):
        self.made()
        (self.cache / "notify").mkdir(parents=True, exist_ok=True)
        (self.cache / "notify" / "held.json").write_text("[]", encoding="utf-8")
        calls = {
            "records": lambda: tempo_state.records("wait"),
            "records with a list": lambda: tempo_state.records("held", unreadable=[]),
            "record": lambda: tempo_state.record("digest", "2026-01-02/pushover"),
            "record of a wait": lambda: tempo_state.record("wait", str(self.task)),
            "change_record": lambda: tempo_state.change_record("wait", str(self.task), lambda r: self.fail("called")),
            "add_record": lambda: tempo_state.add_record("held", {}),
            "forget_record": lambda: tempo_state.forget_record("digest", "2026-01-02/pushover"),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaises(tempo_state.NotImported) as caught:
                call()
            self.assertRegex(str(caught.exception), r"\Anotify, 1 old files: run .* db import-files\Z")

    def test_notify_list(self):
        self.waiting(("tempo_notify.py", "list"), ("tempo_notify.py", "list", "--json"),
                     ("tempo_notify.py", "preview", self.task))
        late = self.late_folder()
        self.listed(late, "tempo_notify.py", "list")
        body = json.loads(self.cli("tempo_notify.py", "list", "--json").stdout)
        self.assertEqual([u["dir"] for u in body["unreadable"]], [str(late)])
        self.assertTrue(body["unreadable"][0]["why"].startswith(f"NOT IMPORTED: {late}: run "), body)
        self.given(late, "tempo_notify.py", "preview", late)
        self.given(late, "tempo_notify.py", "dismiss", late)

    def test_the_commands_that_stale_and_audit_start_start_no_import(self):
        import tempo_audit
        import tempo_stale
        done = subprocess.CompletedProcess([], 0, "REVIEWS: OK\n", "")
        with mock.patch.object(subprocess, "run", return_value=done) as run:
            tempo_stale.call_state(["set", self.task])
            tempo_audit.check_reviews(self.task, self.repo, types.SimpleNamespace(head="x", order_check=False))
        for call in run.call_args_list:
            words = call.args[0]
            self.assertEqual(words[words.index(str(SCRIPTS / "tempo_state.py")) + 1], "--no-import", words)


class ArchivedChildren(Case):
    """Every walk over a task's children leaves out one in .tempo/archive/, where the store's link follows it."""

    def test_each_walk_leaves_it_out(self):
        import tempo_campaign
        import tempo_notify
        here, away = self.repo / ".tempo" / "T-002", self.repo / ".tempo" / "archive" / "T-003"
        url = "https://x/pull/{}".format
        for folder, n in ((here, 2), (away, 3)):
            self.made(folder, task_branch=f"feat/{n}", status="RUNNING",
                      prs=[{"url": url(n), "state": "OPEN"}], pr=url(n))
        self.made(children={"a": {"folder": str(here)}, "b": {"folder": str(away)}}, stage="CI-WAIT")
        st = tempo_state.read(self.task)
        self.assertEqual([f.name for f, _ in tempo_notify.child_states(st)], ["T-002"])
        self.assertEqual(tempo_notify.workspace_prs(st), url(2))
        self.assertEqual([Path(f).name for f in tempo_procs.children_of(self.task)], ["T-002"])
        self.assertEqual([name for name, _, _ in tempo_state.live_children(st)], ["a"])
        node = {"task_dir": str(self.task), "prs": [{"url": url(n), "state": "OPEN"} for n in (2, 3)]}
        heads, left = tempo_campaign.node_branches({"nodes": {"n": node}}, "n")
        self.assertEqual(([h["branch"] for h in heads], left), (["feat/2"], [url(3)]))
        self.assertNotIn("feat/3", tempo_campaign.node_branch_map({"nodes": {"n": node}}))


    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_link_on_the_way_hides_no_archive_and_makes_none(self):
        (self.tmp / "data" / "T-002").mkdir(parents=True)
        (self.tmp / "data" / "archive" / "T-003").mkdir(parents=True)
        (self.repo / ".tempo").symlink_to(self.tmp / "data")
        self.assertTrue(tempo_state.archived(self.repo / ".tempo" / "archive" / "T-003"))
        self.assertFalse(tempo_state.archived(self.repo / ".tempo" / "T-002"))
        (self.tmp / "shortcut").symlink_to(self.tmp / "data" / "T-002")
        self.assertFalse(tempo_state.archived(self.tmp / "shortcut"))
        other = self.tmp / "other" / ".tempo"
        (self.tmp / "elsewhere" / "T-004").mkdir(parents=True)
        other.mkdir(parents=True)
        (other / "archive").symlink_to(self.tmp / "elsewhere")
        self.assertTrue(tempo_state.archived(other / "archive" / "T-004"))


class TaskList(Case):
    def names(self, folders):
        return [p.name for p in folders]

    def row(self, label="T-001"):
        return next(r for r in self.rows("tasks") if r["label"] == label)

    def test_a_gone_folder_is_given_once(self):
        self.made()
        other = self.made(self.repo / ".tempo" / "T-002")
        self.assertEqual(self.names(tempo_state.folders()), ["T-001", "T-002"])
        shutil.rmtree(other)
        self.assertEqual(self.names(tempo_state.folders()), ["T-001"])
        self.assertEqual(tempo_state.prune(write=False), [other])
        self.assertEqual(tempo_state.prune(under=self.task, write=False), [])
        self.assertIsNone(self.row("T-002")["replaced_at"])
        self.assertEqual(tempo_state.prune(under=self.repo), [other])
        self.assertIsNotNone(self.row("T-002")["replaced_at"])
        self.assertEqual(tempo_state.prune(), [])

    def test_a_claim_being_made_is_not_pruned(self):
        tid, created = tempo_state.claim(self.repo / ".tempo")
        self.assertTrue(created)
        folder = self.repo / ".tempo" / tid
        self.assertEqual(tempo_state.folders(), [folder])
        self.assertEqual(tempo_state.tasks(), [])
        self.assertIsNone(tempo_state.read(folder))
        self.assertFalse(tempo_state.is_task(folder))
        self.assertEqual([p.name for p in folder.iterdir()], [tempo_state.MARKER])
        self.run_sql("UPDATE tasks SET marked_at = NULL")
        shutil.rmtree(folder)
        self.assertEqual(tempo_state.prune(), [])
        self.assertIsNone(self.row(tid)["replaced_at"])

    def test_a_pruned_task_comes_back_with_its_marker(self):
        self.made()
        away = self.tmp / "away"
        self.task.rename(away)
        self.assertEqual(tempo_state.prune(), [self.task])
        self.assertIsNone(tempo_state.read(self.task))
        away.rename(self.task)
        self.assertEqual(self.names(p for p, _ in tempo_state.tasks(self.repo)), ["T-001"])
        self.assertIsNone(self.row()["replaced_at"])
        self.assertEqual(tempo_state.folders(), [self.task])
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_archived_tasks_are_in_no_list(self):
        self.made()
        archived = self.repo / ".tempo" / "archive" / "T-001"
        archived.parent.mkdir()
        self.task.rename(archived)
        self.assertEqual(tempo_state.tasks(), [])
        self.assertEqual(tempo_state.tasks(self.repo), [])
        self.assertEqual(tempo_state.folders(), [])
        self.assertEqual(tempo_state.prune(), [])
        self.assertEqual(tempo_state.read(archived)["task"], "T-001")
        shutil.rmtree(archived)
        self.assertEqual(tempo_state.prune(), [])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "modes")
    def test_a_folder_that_may_not_be_entered_is_not_gone(self):
        self.made()
        other = self.made(self.checkout("second") / ".tempo" / "T-002")
        before = dict(self.row())
        for closed in (self.task, self.repo):
            with self.subTest(closed=closed.name):
                closed.chmod(0)
                try:
                    self.assertEqual(tempo_state.prune(), [])
                    unread = []
                    self.assertEqual([p for p, _ in tempo_state.tasks(unreadable=unread)], [other])
                    self.assertEqual([p for p, _ in unread], [self.task])
                    self.assertIsInstance(unread[0][1], tempo_state.StoreError)
                    self.assertEqual(tempo_state.folders(), [self.task, other])
                    with self.assertRaises(tempo_state.StoreError):
                        tempo_state.read(self.task)
                finally:
                    closed.chmod(0o700)
                self.assertEqual(self.row(), before)


class Commands(Case):
    """Commands of tempo_state.py as processes of their own, on the store of this test."""

    def setUp(self):
        super().setUp()
        self.made()

    def command(self, verb, *args, task=None):
        return [sys.executable, str(SCRIPTS / "tempo_state.py"), verb, str(task or self.task), *map(str, args)]

    def run_command(self, verb, *args, task=None, code=0, timeout=60):
        r = subprocess.run(self.command(verb, *args, task=task), capture_output=True, text=True, timeout=timeout)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr


class Concurrent(Commands):
    def test_ten_writers_and_a_reader(self):
        names = [f"WO-{n:02d}" for n in range(1, 11)]
        writers = [subprocess.Popen(self.command("wo", name, "--status", "BUILDING"), stdout=subprocess.DEVNULL)
                   for name in names]
        self.addCleanup(lambda: [p.kill() for p in writers if p.poll() is None])
        while any(p.poll() is None for p in writers):
            st = tempo_state.read(self.task)
            self.assertEqual((st["task"], st["status"]), ("T-001", "RUNNING"))
            self.assertTrue(all(w["status"] == "BUILDING" for w in st["work_orders"].values()), st["work_orders"])
        self.assertEqual([p.wait() for p in writers], [0] * 10)
        self.assertEqual(sorted(tempo_state.read(self.task)["work_orders"]), names)
        self.assertEqual(sorted(e["wo"] for e in tempo_state.events(self.task) if e["ev"] == "wo"), names)


class SlowWork(Commands):
    """AC-3: what waits for another process waits outside the transaction. Each command runs with the slow call held
    until `release` is there, and says each time it gets to it."""

    HELD = ("import os, sys, time\nsys.path.insert(0, sys.argv[1])\nimport tempo_state as t, tempo_procs as p\n"
            "release = sys.argv[2]\n"
            "def held(real):\n"
            "    def call(*a, **k):\n"
            "        print('at slow', file=sys.__stderr__, flush=True)\n"
            "        while not os.path.exists(release):\n"
            "            time.sleep(0.02)\n"
            "        return real(*a, **k)\n"
            "    return call\n")
    # what is slow, and a command that waits on it
    CASES = {"git": ("t.review_audit = held(t.review_audit)", ("reviews", "--head", "HEAD", "--record"), 1),
             "ps": ("t.live_session = held(t.live_session)", ("drop", "--why", "no longer wanted"), 0),
             "config": ("p.cfg = held(lambda *a: '')", ("set", "--stage", "BUILD"), 0)}

    def setUp(self):
        super().setUp()
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "first")

    def held_command(self, name):
        patch, command, code = self.CASES[name]
        release = self.tmp / f"release-{name}"
        verb, *args = command
        proc = subprocess.Popen(
            [sys.executable, "-c", self.HELD + patch + "\nsys.exit(t.main(sys.argv[3:]))", str(SCRIPTS), str(release),
             verb, str(self.task), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.ended, proc)
        late = threading.Timer(30, proc.kill)  # one that never gets to its slow call fails the test, not hangs it
        late.start()
        try:
            self.assertEqual(proc.stderr.readline().strip(), "at slow")
        finally:
            late.cancel()
        return proc, release, code

    def finish(self, proc, release, code):
        release.write_text("")
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, code, out + err)
        return out, err.count("at slow")

    def ended(self, proc):
        """A held command that a failed case left is ended: nothing waits on it."""
        proc.kill()
        proc.communicate(timeout=30)

    def again(self):
        shutil.rmtree(self.task)
        self.made()

    def test_a_slow_command_blocks_no_other_writer(self):
        other = self.made(self.repo / ".tempo" / "T-002")
        for name in self.CASES:
            with self.subTest(name):
                proc, release, code = self.held_command(name)
                try:
                    self.run_command("wo", "WO-01", "--status", "BUILDING", task=other, timeout=20)
                    self.assertIsNone(proc.poll())
                    self.finish(proc, release, code)
                finally:
                    proc.kill()
                self.again()

    def changed_meanwhile(self, verb, *args):
        for name in self.CASES:
            with self.subTest(name):
                proc, release, code = self.held_command(name)
                try:
                    self.run_command(verb, *args, timeout=20)
                    number = tempo_state.read(self.task).number
                    _, ran = self.finish(proc, release, code)
                finally:
                    proc.kill()
                self.assertEqual(ran, 1)  # one more, after the first line that held_command read
                st = tempo_state.read(self.task)
                self.assertGreater(st.number, number)
                yield st
                self.again()

    def test_a_change_during_slow_work_is_read_again(self):
        for st in self.changed_meanwhile("wo", "WO-01", "--status", "BUILDING"):
            self.assertEqual(list(st["work_orders"]), ["WO-01"])

    def test_an_agent_only_change_is_seen(self):
        for st in self.changed_meanwhile("agent", "start", "a1", "--label", "scout", "--output", "explore/a.md"):
            self.assertIn(st["status"], ("RUNNING", "DROPPED"))
            self.assertEqual(bool(st["agents"]), st["status"] == "RUNNING")  # a drop ends the agent it then sees


class Busy(Commands):
    def test_reads_pass_and_a_write_gives_up(self):
        with tempo_db.open_backend(tempo_db.location()).write():
            began = time.monotonic()
            self.assertIn("# Task State: T-001", self.run_command("show"))
            self.assertLess(time.monotonic() - began, 10)
            said = self.run_command("set", "--next", "never", code=5, timeout=90)
        self.assertEqual(said.strip(), f"REFUSED: the TEMPO database {tempo_db.location()['location']} is busy")
        self.assertIsNone(tempo_state.read(self.task)["next"])


class Guards(Case):
    """What a list or a look does when one thing cannot be read or another process came first."""

    def test_a_folder_given_by_another_process_is_not_given_again(self):
        self.made()
        shutil.rmtree(self.task)
        real = tempo_state._row

        def taken(db, uid):
            return {**real(db, uid), "replaced_at": "2026-01-01T00:00:00Z"}

        with mock.patch.object(tempo_state, "_row", taken):
            self.assertEqual(tempo_state.prune(), [])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "modes")
    def test_a_moved_task_comes_although_its_neighbour_cannot_be_read(self):
        first, second = self.made(), self.made(self.repo / ".tempo" / "T-002")
        there = self.checkout("other")
        self.made(there / ".tempo" / "T-009")
        for folder in (first, second):
            folder.rename(there / ".tempo" / folder.name)
        marker = there / ".tempo" / "T-002" / tempo_state.MARKER
        marker.chmod(0)
        self.addCleanup(marker.chmod, 0o600)
        self.assertEqual(tempo_state.read(there / ".tempo" / "T-001")["task"], "T-001")

    def test_a_folder_that_cannot_be_told_still_has_the_archive_looked_at(self):
        self.made()
        archived = self.repo / ".tempo" / "archive" / "T-001"
        archived.parent.mkdir()
        self.task.rename(archived)
        real, told = tempo_state._standing, []

        def standing(row):  # the first look cannot tell, as for a folder that may not be read just then
            if not told:
                told.append(row)
                return tempo_state.StoreError("cannot be told")
            return real(row)

        with mock.patch.object(tempo_state, "_standing", standing):
            tempo_state.tasks(self.repo)
        self.assertEqual([r["folder"] for r in self.rows("tasks")], [".tempo/archive/T-001"])

    def test_activity_is_now_while_the_store_cannot_be_read(self):
        with mock.patch.object(tempo_state, "touched", side_effect=tempo_state.StoreError("busy")):
            os.utime(self.tmp, (0, 0))  # the output file is old: only "now" is close to now
            self.assertAlmostEqual(tempo_state.activity(self.task, self.tmp), time.time(), delta=60)


class Procs(Case):
    def test_order_is_kept_and_only_changed_rows_move(self):
        self.made()
        written = tempo_state.read(self.task).written
        rows = [{"label": "web", "pid": 11, "start": "a"}, {"label": "web", "pid": 12, "start": "b"},
                {"label": "db", "pid": 0, "stop": "true"}]
        revision = self.rows("tasks")[0]["revision"]
        tempo_state.change_procs(self.task, lambda r: r.extend(dict(x) for x in rows))
        self.assertEqual(tempo_state.procs(self.task), rows)
        self.assertEqual(self.rows("tasks")[0]["revision"], revision + 1)
        before = self.everything()
        tempo_state.change_procs(self.task, lambda r: r[1].update(stopped=True))
        self.assertEqual([t for t, _ in self.moved_rows(before)], ["procs", "tasks"])
        before = self.everything()
        tempo_state.change_procs(self.task, lambda r: r.pop(0))
        self.assertEqual([t for t, _ in self.moved_rows(before)], ["tasks"])
        self.assertEqual([r["pid"] for r in tempo_state.procs(self.task)], [12, 0])
        tempo_state.change_procs(self.task, lambda r: r.insert(0, {"label": "new", "pid": 13}))
        self.assertEqual([r["pid"] for r in tempo_state.procs(self.task)], [13, 12, 0])
        before = self.everything()
        tempo_state.change_procs(self.task, lambda r: None)
        self.assertFalse(tempo_state.change_procs(self.task, lambda r: r.clear() or False) == [])
        self.assertEqual(self.everything(), before)
        self.assertEqual(tempo_state.read(self.task).written, written)


class Identity(Case):
    def test_two_clones_one_repo(self):
        ssh = self.checkout("a", "git@Example.Test:acme/widgets.git")
        https = self.checkout("b", "https://someone:secret@example.test/acme/widgets")
        for clone in (ssh, https):
            self.made(clone / ".tempo" / "T-001")
        [repo] = self.rows("repos")
        self.assertEqual(repo["repo_key"], "example.test/acme/widgets")
        self.assertEqual(len(self.rows("checkouts")), 2)
        tasks = self.rows("tasks")
        self.assertEqual([t["label"] for t in tasks], ["T-001", "T-001"])
        self.assertEqual(len({t["uid"] for t in tasks}), 2)
        for t in tasks:
            self.assertRegex(t["uid"], r"\A[0-9a-f]{32}\Z")

    def test_repo_keys(self):
        for url, key in (("ssh://git@Example.Test:22/acme/w.git/", "example.test/acme/w"),
                         ("ssh://example.test:2222/acme/w", "example.test:2222/acme/w"),
                         ("example.test:acme/w.git", "example.test/acme/w"),
                         ("file:///srv/w.git", None), ("/srv/w.git", None), ("../w", None), (r"C:\srv\w", None)):
            with self.subTest(url):
                self.assertEqual(tempo_state._repo_key_of(url), key)

    def test_a_local_repo_that_gains_a_remote(self):
        self.made()
        [repo] = self.rows("repos")
        self.assertRegex(repo["repo_key"], r"\Alocal:[0-9a-f]{32}\Z")
        git(self.repo, "remote", "add", "upstream", "https://example.test/acme/widgets")
        self.made(self.repo / ".tempo" / "T-002")
        self.assertEqual([(r["uid"], r["repo_key"]) for r in self.rows("repos")],
                         [(repo["uid"], "example.test/acme/widgets")])
        other = self.checkout("other")
        self.made(other / ".tempo" / "T-001")
        git(other, "remote", "add", "origin", "git@example.test:acme/widgets.git")
        self.made(other / ".tempo" / "T-002")
        self.assertEqual({r["repo_uid"] for r in self.rows("checkouts")}, {repo["uid"]})
        self.assertEqual(len(self.rows("repos")), 1)

    def test_a_workspace_root(self):
        root = self.tmp / "workspace"
        (root / ".tempo").mkdir(parents=True)
        (root / ".tempo" / "workspace.yaml").write_text("repos: []\n", encoding="utf-8")
        self.made(root / ".tempo" / "T-001")
        self.assertRegex(self.rows("repos")[0]["repo_key"], r"\Aworkspace:[0-9a-f]{32}\Z")

    def test_a_worktree_finds_the_main_checkouts_task(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        self.made()
        tree = self.tmp / "tree"
        git(self.repo, "worktree", "add", "-q", str(tree))
        self.assertEqual(tempo_state.read(tree / ".tempo" / "T-001"), tempo_state.read(self.task))
        self.made(tree / ".tempo" / "T-002")  # one of its own: another checkout of the same repo
        self.assertEqual(len(self.rows("checkouts")), 2)
        self.assertEqual(len(self.rows("repos")), 1)

    def test_no_path_is_a_reference(self):
        child = self.repo / ".tempo" / "T-001-s1"
        later = self.repo / ".tempo" / "T-001-s2"
        self.made()
        self.made(child, parent=str(self.task))
        later.mkdir()
        tempo_state.change(self.task, lambda st: st.update(children={
            "S-1": {"folder": str(child)}, "S-2": {"folder": str(later)}, "S-3": {"folder": None}}))
        tempo_state.new_record("fleet", "NOV-1", {"key": "NOV-1", "status": "RUNNING", "task_dir": str(self.task)})
        tempo_state.new_record("campaign", "C-1", {"id": "C-1", "nodes": {
            "a": {"status": "DONE", "task_dir": str(child)}, "b": {"status": "WAITING"}}})
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1, dir=str(self.task)))
        tempo_state.register(child, os.getpid())
        # every reference is a uid: no key or reference column, and no stored value, holds the path of a folder
        for table in ("repos", "tasks", "task_items", "attrs", "fleets", "campaigns", "campaign_nodes", "sessions",
                      "session_tasks", "waits"):
            for row in self.rows(table):
                for name, value in row.items():
                    self.assertNotIn(str(self.tmp), str(value), f"{table}.{name}")
        self.assertEqual(tempo_state.read(child)["parent"], str(self.task))
        children = tempo_state.read(self.task)["children"]
        self.assertEqual([c["folder"] for c in children.values()], [str(child), str(later), None])
        self.assertEqual(tempo_state.record("fleet", "NOV-1")["task_dir"], str(self.task))
        self.assertEqual(tempo_state.record("campaign", "C-1")["nodes"]["a"]["task_dir"], str(child))
        self.assertEqual(tempo_state.record("wait", str(self.task))["dir"], str(self.task))
        self.assertEqual(tempo_state.sessions()[0]["dirs"], [str(child)])
        uids = {t["label"]: t["uid"] for t in self.rows("tasks")}
        self.assertEqual(self.rows("session_tasks")[0]["task_uid"], uids["T-001-s1"])
        self.assertEqual([n["task_uid"] for n in self.rows("campaign_nodes") if n["node_key"] == "a"],
                         [uids["T-001-s1"]])
        self.assertEqual(next(t for t in self.rows("tasks") if t["label"] == "T-001-s1")["parent_uid"], uids["T-001"])

    def test_a_moved_checkout_keeps_its_task(self):
        self.made()
        child = self.made(self.repo / ".tempo" / "T-001-s1", parent=str(self.task))
        tempo_state.add_event(self.task, ev="init")
        tempo_state.new_record("fleet", "NOV-1", {"key": "NOV-1", "task_dir": str(self.task)})
        tempo_state.change(self.task, lambda st: st.update(fleet="NOV-1"))
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1))
        before, events = tempo_state.read(self.task), tempo_state.events(self.task)
        uid = (self.task / ".task").read_text(encoding="utf-8")
        moved = self.tmp / "moved"
        self.repo.rename(moved)
        task = moved / ".tempo" / "T-001"
        self.assertEqual(tempo_state.read(task), before)
        self.assertEqual(tempo_state.events(task), events)
        self.assertEqual((task / ".task").read_text(encoding="utf-8"), uid)
        self.assertEqual(tempo_state.record("wait", str(task))["seq"], 1)
        self.assertEqual(tempo_state.record("fleet", "NOV-1")["task_dir"], str(task))
        self.assertEqual(tempo_state.read(moved / ".tempo" / "T-001-s1")["parent"], str(task))
        self.assertEqual(len(self.rows("tasks")), 2)
        self.assertEqual(len(self.rows("repos")), 1)
        self.assertEqual(sorted(p for p, _ in tempo_state.tasks()), [task, moved / ".tempo" / child.name])

    def test_references_made_before_their_task_follow_it(self):
        parent = self.made(self.repo / ".tempo" / "T-002")
        child = self.repo / ".tempo" / "T-002-s1"
        child.mkdir()
        tempo_state.change(parent, lambda st: st.update(children={"S-1": {"folder": str(child)}}))
        tempo_state.new_record("fleet", "K", {"task_dir": str(child)})
        tempo_state.new_record("campaign", "C", {"nodes": {"a": {"task_dir": str(child)}}})
        heir = self.repo / ".tempo" / "T-003"
        tempo_state.create(heir, state("T-003", parent=str(child)))
        revision = next(t for t in self.rows("tasks") if t["label"] == "T-002")["revision"]
        self.made(child)
        uid = (child / ".task").read_text(encoding="utf-8").strip()
        for table, column in (("task_items", "value"), ("attrs", "value"), ("campaign_nodes", "value")):
            self.assertNotIn("$place", "".join(r[column] for r in self.rows(table)), table)
        self.assertEqual(next(t for t in self.rows("tasks") if t["label"] == "T-003")["parent_uid"], uid)
        self.assertEqual(self.rows("campaign_nodes")[0]["task_uid"], uid)
        self.assertEqual(next(t for t in self.rows("tasks") if t["label"] == "T-002")["revision"], revision + 1)
        archived = self.repo / ".tempo" / "archive" / "T-002-s1"  # the child moves alone
        archived.parent.mkdir()
        child.rename(archived)
        tempo_state.read(archived)
        self.assertEqual(tempo_state.read(parent)["children"]["S-1"]["folder"], str(archived))
        self.assertEqual(tempo_state.read(heir)["parent"], str(archived))
        self.assertEqual(tempo_state.record("fleet", "K")["task_dir"], str(archived))
        self.assertEqual(tempo_state.record("campaign", "C")["nodes"]["a"]["task_dir"], str(archived))

    def test_whatever_is_read_first_after_a_move_the_references_follow(self):
        parent = self.made(self.repo / ".tempo" / "T-002")
        child = self.made(self.repo / ".tempo" / "T-002-s1", parent=str(parent))
        later = self.repo / ".tempo" / "T-002-s2"
        later.mkdir()
        tempo_state.change(parent, lambda st: st.update(children={"S-1": {"folder": str(child)},
                                                                  "S-2": {"folder": str(later)}}))
        tempo_state.new_record("fleet", "K", {"task_dir": str(parent)})
        moved = self.tmp / "moved"
        self.repo.rename(moved)
        self.assertEqual(tempo_state.read(moved / ".tempo" / "T-002-s1")["parent"], str(moved / ".tempo" / "T-002"))
        self.assertEqual(tempo_state.record("fleet", "K")["task_dir"], str(moved / ".tempo" / "T-002"))
        self.assertEqual([c["folder"] for c in tempo_state.read(moved / ".tempo" / "T-002")["children"].values()],
                         [str(moved / ".tempo" / "T-002-s1"), str(moved / ".tempo" / "T-002-s2")])
        self.assertEqual(len(self.rows("checkouts")), 1)

    def test_a_list_read_first_after_a_move(self):
        self.made()
        moved = self.tmp / "moved"
        self.repo.rename(moved)
        self.assertEqual([p for p, _ in tempo_state.tasks(moved)], [moved / ".tempo" / "T-001"])

    def test_a_new_task_first_at_a_moved_checkout_makes_no_second_repo(self):
        parent = self.made()
        moved = self.tmp / "moved"
        self.repo.rename(moved)
        self.made(moved / ".tempo" / "T-002")
        self.assertEqual((len(self.rows("repos")), len(self.rows("checkouts"))), (1, 1))
        self.assertEqual(sorted(p.name for p, _ in tempo_state.tasks()), ["T-001", "T-002"])
        self.assertEqual(parent.name, "T-001")

    def test_tasks_left_behind_by_a_move_onto_a_known_checkout(self):
        other = self.checkout("other")
        self.made(other / ".tempo" / "T-009")
        parent = self.made()
        child = self.made(self.repo / ".tempo" / "T-001-s1", parent=str(parent))
        for folder in (parent, child):
            folder.rename(other / ".tempo" / folder.name)
        shutil.rmtree(self.repo)
        self.assertEqual(tempo_state.read(other / ".tempo" / "T-001-s1")["parent"], str(other / ".tempo" / "T-001"))

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_linked_tempo_folder_belongs_to_its_checkout(self):
        clones = []
        for name, url in (("a", "git@example.test:acme/widgets.git"), ("b", "https://example.test/acme/widgets")):
            clone = self.checkout(name, url)
            (self.tmp / f"data-{name}").mkdir()
            (clone / ".tempo").symlink_to(self.tmp / f"data-{name}")
            clones.append(clone)
            self.made(clone / ".tempo" / "T-009")
        self.assertEqual([r["repo_key"] for r in self.rows("repos")], ["example.test/acme/widgets"])
        self.assertEqual(sorted(r["path"] for r in self.rows("checkouts")), [str(c) for c in clones])
        self.assertEqual([p for p, _ in tempo_state.tasks(clones[0])], [clones[0] / ".tempo" / "T-009"])
        direct = self.tmp / "data-a" / "T-009"  # the same folder, named without the link
        self.assertEqual(tempo_state.read(direct), tempo_state.read(clones[0] / ".tempo" / "T-009"))
        (self.tmp / "shortcut").symlink_to(clones[0] / ".tempo" / "T-009")
        self.assertEqual(tempo_state.read(self.tmp / "shortcut")["task"], "T-009")
        self.assertEqual(len(self.rows("checkouts")), 2)

    def listed(self, *checkout):
        return sorted(str(p) for p, _ in tempo_state.tasks(*checkout))

    def folder_of(self, label):
        [row] = [r for r in self.rows("tasks") if r["label"] == label and r["replaced_at"] is None]
        return row["folder"]

    def family(self):
        parent = self.made()
        child = self.made(self.repo / ".tempo" / "T-001-s1", parent=str(parent))
        return parent, child

    def test_a_task_moved_by_hand_is_found_by_the_lists(self):
        parent, child = self.family()
        renamed, archived = self.repo / ".tempo" / "T-001-renamed", self.repo / ".tempo" / "archive" / "T-001"
        archived.parent.mkdir()
        for only in ((self.repo,), ()):
            with self.subTest(only=only):
                parent.rename(renamed)
                self.assertEqual(self.listed(*only), sorted([str(child), str(renamed)]))
                self.assertEqual(self.folder_of("T-001-renamed"), ".tempo/T-001-renamed")
                self.assertEqual(tempo_state.read(child)["parent"], str(renamed))
                renamed.rename(archived)
                self.assertEqual(self.listed(*only), [str(child)])
                self.assertEqual(self.folder_of("T-001"), ".tempo/archive/T-001")
                self.assertEqual(tempo_state.read(child)["parent"], str(archived))
                self.assertEqual(self.listed(*only), [str(child)])
                self.assertIsNotNone(tempo_state.read(archived))
                archived.rename(parent)
                self.assertEqual(self.listed(*only), [str(parent), str(child)])
                self.assertEqual(tempo_state.read(child)["parent"], str(parent))

    def renamed_and_made_again(self):
        parent, child = self.family()
        later = self.repo / ".tempo" / "T-001-s2"
        later.mkdir()
        tempo_state.change(child, lambda st: st.update(children={"S-2": {"folder": str(later)}}))
        later.rmdir()  # a folder of the old checkout that is no task and is not there
        moved = self.tmp / "moved"
        self.repo.rename(moved)
        self.checkout("repo")
        return moved, moved / ".tempo" / "T-001", moved / ".tempo" / "T-001-s1"

    def assert_all_moved(self, moved, parent, child):
        self.assertEqual(self.listed(moved), [str(parent), str(child)])
        self.assertEqual(self.listed(self.tmp / "repo"), [])
        self.assertEqual(tempo_state.read(child)["parent"], str(parent))
        self.assertEqual(tempo_state.read(child)["children"]["S-2"]["folder"], str(moved / ".tempo" / "T-001-s2"))
        again = self.made(self.tmp / "repo" / ".tempo" / "T-001")
        self.assertEqual(self.listed(self.tmp / "repo"), [str(again)])
        self.assertEqual(self.listed(), sorted([str(parent), str(child), str(again)]))
        self.assertEqual(len({r["uid"] for r in self.rows("tasks")}), 3)

    def test_a_renamed_checkout_whose_old_path_is_there_again_listed_first(self):
        moved, parent, child = self.renamed_and_made_again()
        self.assertEqual(self.listed(moved), [str(parent), str(child)])
        self.assert_all_moved(moved, parent, child)

    def test_a_renamed_checkout_whose_old_path_is_there_again_child_first(self):
        moved, parent, child = self.renamed_and_made_again()
        self.assertEqual(tempo_state.read(child)["parent"], str(parent))
        self.assert_all_moved(moved, parent, child)

    def test_a_copy_is_in_no_list(self):
        self.made()
        other = self.checkout("other")
        shutil.copytree(self.task, other / ".tempo" / "T-001")
        stranger = other / ".tempo" / "T-002"
        stranger.mkdir()
        (stranger / ".task").write_text("0" * 32 + "\n", encoding="utf-8")
        before = self.everything()
        self.assertEqual(self.listed(other), [])
        self.assertEqual(self.listed(self.repo), [str(self.task)])
        self.assertEqual(self.listed(), [str(self.task)])
        self.assertEqual(self.everything(), before)

    def test_a_busy_store_stops_a_list(self):
        self.made()
        folder = self.repo / ".tempo" / "T-009"
        self.task.rename(folder)
        backend = tempo_state._backend
        quick = lambda leases=False: tempo_db.open_backend(tempo_db.location(leases), limit=0.2)
        held = sqlite3.connect(tempo_db.location()["location"], isolation_level=None)
        self.addCleanup(held.close)
        held.execute("BEGIN IMMEDIATE")
        for only in ((self.repo,), ()):
            with mock.patch.object(tempo_state, "_backend", quick), self.assertRaises(tempo_state.StoreError):
                tempo_state.tasks(*only)
        held.execute("ROLLBACK")
        self.assertIs(tempo_state._backend, backend)
        self.assertEqual(self.listed(), [str(folder)])

    def test_a_list_with_nothing_moved_writes_nothing_and_reads_no_archive(self):
        self.made()
        archived = self.repo / ".tempo" / "archive" / "T-002"
        self.made(archived)
        patterns, glob = [], Path.glob

        def spy(path, pattern, *a, **kw):
            patterns.append(pattern)
            return glob(path, pattern, *a, **kw)

        before = self.everything()
        with mock.patch.object(Path, "glob", spy):
            self.assertEqual(self.listed(self.repo), [str(self.task)])
            self.assertEqual(self.listed(), [str(self.task)])
        self.assertEqual(self.everything(), before)
        self.assertEqual([p for p in patterns if "archive" in p], [])
        self.assertIsNotNone(tempo_state.read(archived))

    def test_a_worktree_lists_its_own_tasks(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        self.made()
        tree = self.tmp / "tree"
        git(self.repo, "worktree", "add", "-q", str(tree))
        self.assertEqual(self.listed(tree), [])
        own = self.made(tree / ".tempo" / "T-002")
        self.assertEqual(self.listed(tree), [str(own)])
        self.assertEqual(self.listed(self.repo), [str(self.task)])

    def test_unknown_and_copied_folders_are_refused(self):
        self.made()
        copy = self.checkout("other") / ".tempo" / "T-001"
        shutil.copytree(self.task, copy)
        before = self.everything()
        calls = (tempo_state.read, lambda d: tempo_state.change(d, lambda st: st.update(next="x")),
                 lambda d: tempo_state.create(d, state()), tempo_state.events,
                 lambda d: tempo_state.add_event(d, ev="set"), lambda d: tempo_state.register(d, os.getpid()))
        for call in calls:
            with self.assertRaises(tempo_state.StoreError) as raised:
                call(copy)
            line = str(raised.exception)
            self.assertIn("copy", line)
            self.assertIn(str(self.task), line)
            self.assertIn("original", line)
        self.assertEqual(self.everything(), before)
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": str(self.tmp / "empty")}):
            with self.assertRaises(tempo_state.StoreError) as raised:
                tempo_state.read(self.task)
            self.assertIn("db load <export>", str(raised.exception))
            self.assertIn("does not hold", str(raised.exception))
            self.assertFalse((self.tmp / "empty").exists())

    def test_a_marker_that_cannot_be_read_is_not_gone(self):
        self.made()
        (self.task / ".task").unlink()
        (self.task / ".task").mkdir()
        with mock.patch.object(time, "sleep"), self.assertRaises(tempo_state.StoreError):
            tempo_state.read(self.task)


class Processes(Case):
    def session(self):
        [row] = tempo_state.sessions()
        return row

    def test_another_machines_process_is_never_judged(self):
        self.made()
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        with tempo_state.lease("heavy:0") as got:
            self.assertTrue(got)
            self.run_sql("UPDATE leases SET machine_id = ?, pid = ?", ("elsewhere", ended.pid), leases=True)
            self.assertIsNone(tempo_state.leased("heavy:0"))  # another machine's row is another lease
            with tempo_state.lease("heavy:0", wait=0) as second:
                self.assertTrue(second)
                self.assertEqual(len(self.rows_of_leases()), 2)
        self.assertEqual([(r["machine_id"], r["pid"]) for r in self.rows_of_leases()], [("elsewhere", ended.pid)])
        tempo_state.register(self.task, os.getpid())
        self.run_sql("UPDATE sessions SET machine_id = ?", ("elsewhere",))
        self.assertEqual(tempo_state.sessions(), [])

    def rows_of_leases(self):
        with tempo_db.open_backend(tempo_db.location(leases=True)).read() as db:
            return db.all("SELECT * FROM leases")

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_an_isolated_writer_is_this_machine(self):
        self.made()
        with tempo_state.lease("heavy:0"):
            recorded = self.rows_of_leases()[0]["machine_id"]
        self.assertEqual(recorded, (self.tmp / "machine" / "machine-id").read_text(encoding="utf-8").strip())
        code = ("with tempo_state.lease('heavy:1'):\n    print('held', flush=True)\n"
                "    os.kill(os.getpid(), signal.SIGKILL)\n")
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": str(self.tmp / "isolated"),
                                          "TEMPO_MACHINE_FILE": str(self.tmp / "else" / "machine.json")}):
            r = self.child(code)
        self.assertEqual(r.stdout.split(), ["held"], r.stderr)
        [row] = self.rows_of_leases()
        self.assertEqual(row["machine_id"], recorded)
        with tempo_state.lease("heavy:1", wait=0) as got:  # its holder is gone: judged, and taken over
            self.assertTrue(got)

    def test_a_reused_pid_is_not_the_holder(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        with tempo_state.lease("run:a") as got:
            self.assertTrue(got)
            self.run_sql("UPDATE leases SET pid = ?, start_token = ?", (other.pid, "an earlier start"), leases=True)
            self.assertIsNone(tempo_state.leased("run:a"))
            with tempo_state.lease("run:a", wait=0) as second:
                self.assertTrue(second)
                self.assertEqual(tempo_state.leased("run:a")["pid"], os.getpid())

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_holder_in_another_time_zone_and_locale_is_live(self):
        code = ("import time\nwith tempo_state.lease('run:z'):\n    print('held', flush=True)\n    time.sleep(60)\n")
        head = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n")
        holder = subprocess.Popen([sys.executable, "-c", head + code, str(SCRIPTS)], stdout=subprocess.PIPE, text=True,
                                  env={**os.environ, "TZ": "Asia/Tokyo", "LC_ALL": "de_DE.UTF-8"})
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.addCleanup(holder.stdout.close)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with mock.patch.dict(os.environ, {"TZ": "UTC", "LC_ALL": "C"}):
            self.assertEqual(tempo_state.leased("run:z")["pid"], holder.pid)
            with tempo_state.lease("run:z", wait=0) as second:
                self.assertFalse(second)

    def test_a_live_holder_keeps_its_lease(self):
        with tempo_state.lease("run:a"):
            held = tempo_state.leased("run:a")
            self.assertEqual((held["name"], held["pid"]), ("run:a", os.getpid()))
            start = time.monotonic()
            with tempo_state.lease("run:a", wait=0.6) as second:
                self.assertFalse(second)
            self.assertGreaterEqual(time.monotonic() - start, 0.5)
            self.assertEqual(tempo_state.leased("run:a"), held)
        self.assertIsNone(tempo_state.leased("run:a"))

    def test_a_waiter_gets_a_released_lease(self):
        taken, release, got = threading.Event(), threading.Event(), []

        def holder():
            with tempo_state.lease("run:b"):
                taken.set()
                release.wait(30)

        thread = threading.Thread(target=holder)
        thread.start()
        taken.wait(30)
        threading.Timer(0.3, release.set).start()
        with tempo_state.lease("run:b", wait=10) as second:
            got.append(second)
        thread.join(30)
        self.assertEqual(got, [True])

    def test_an_unknown_lease_name(self):
        for name in ("", "heavy", "other:1", "fleet-slot", "run:"):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    tempo_state.lease(name).__enter__()
                with self.assertRaises(ValueError):
                    tempo_state.leased(name)

    def test_the_four_places_of_a_run_lease(self):
        with tempo_state.lease("heavy:0"):
            self.assertEqual(tempo_db.location(leases=True)["location"], str(self.tmp / "locks" / "tempo.db"))
        self.assertTrue((self.tmp / "locks" / "tempo.db").is_file())
        os.environ.pop("TEMPO_LOCK_DIR")
        machine = self.tmp / "home" / ".tempo" / "tempo.db"
        with mock.patch.object(tempo_python, "checkout", lambda leases=False: self.tmp if leases else None):
            with tempo_state.lease("heavy:0"):  # a checkout with a cache: its own slots
                self.assertTrue((self.tmp / "cache" / "tempo.db").is_file())
            self.assertFalse(machine.exists())
            os.environ.pop("TEMPO_CACHE")
            with self.assertRaises(tempo_state.StoreError):
                tempo_state.lease("heavy:0").__enter__()
        self.assertFalse(machine.exists())
        os.environ["TEMPO_CACHE"] = str(self.tmp / "cache")
        with mock.patch.object(tempo_python, "checkout", lambda leases=False: None):
            with tempo_state.lease("heavy:0"):  # an installed copy shares the machine's slots, isolated or not
                self.assertTrue(machine.is_file())

    def test_a_lease_of_another_group_is_in_the_active_store(self):
        with tempo_state.lease("fleet-slots"):
            self.assertEqual([r["name"] for r in self.rows("leases")], ["fleet-slots"])
        self.assertFalse((self.tmp / "locks" / "tempo.db").exists())

    def test_sessions(self):
        self.made()
        second = self.made(self.repo / ".tempo" / "T-002")
        tempo_state.register(self.task, os.getpid())
        before = self.everything()
        tempo_state.register(self.task, os.getpid())
        self.assertEqual(self.everything(), before)
        tempo_state.register(second, os.getpid())
        row = self.session()
        self.assertEqual((row["pid"], row["level"]), (os.getpid(), 5))
        self.assertEqual(row["version"], json.loads(
            (PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"])
        self.assertEqual(sorted(row["dirs"]), [str(self.task), str(second)])
        self.assertTrue(tempo_procs.alive(row["pid"], row["start"], tempo_procs.start_table([row["pid"]])))
        self.run_sql("UPDATE sessions SET ended_at = ?", (tempo_db.utc_text(0),))
        self.assertEqual(tempo_state.sessions(), [])
        tempo_state.register(self.task, os.getpid())
        self.assertEqual(self.session()["dirs"], [str(self.task)])  # not what the ended conversation had
        tempo_state.register(self.task, 0)
        self.assertEqual(len(self.rows("sessions")), 1)


class LeaseRelease(Case):
    def test_a_lease_whose_release_failed_is_taken_again_by_its_own_process(self):
        real = tempo_state._delete

        def refused(db, table, where):
            raise tempo_state.StoreError("busy")
        with self.assertRaises(tempo_state.StoreError), mock.patch.object(tempo_state, "_delete", refused):
            with tempo_state.lease("campaign-watch:all"):
                pass
        self.assertIs(tempo_state._delete, real)
        with tempo_state.lease("campaign-watch:all", wait=0) as held:
            self.assertTrue(held)
            with tempo_state.lease("campaign-watch:all", wait=0) as again:  # held here: not taken from itself
                self.assertFalse(again)
        self.assertIsNone(tempo_state.leased("campaign-watch:all"))


class Kinds(Case):
    def test_an_unreadable_record_raises_or_is_named(self):
        for kind, key in (("campaign", "c"), ("watcher", "campaign:aa")):
            with self.subTest(kind=kind):
                state_seed.seed_record(kind, key, {"n": 1})
                state_seed.break_record(kind, key)
                for call in (lambda: tempo_state.record(kind, key), lambda: tempo_state.records(kind)):
                    with self.assertRaises(tempo_state.StoreError):
                        call()
                unread = []
                self.assertEqual(tempo_state.records(kind, unreadable=unread), {})
                self.assertEqual([k for k, _ in unread], [key])
                state_seed.drop_record(kind, key)
                self.assertIsNone(tempo_state.record(kind, key))

    def test_unreadable_rows_are_named(self):
        cases = {"fleet": ("K-1", "K-2"), "campaign": ("c-1", "c-2"), "usage": ("/a", "/b"), "usd": ("K-1", "K-2"), "ledger": ("1", "2"),
                 "watcher": ("fleet", "fleet:aa")}
        for kind, (bad, good) in cases.items():
            with self.subTest(kind):
                for key in (bad, good):
                    state_seed.seed_record(kind, key, {"n": key})
                state_seed.break_record(kind, bad)
                for call in (lambda: tempo_state.record(kind, bad), lambda: tempo_state.records(kind)):
                    with self.assertRaises(tempo_state.StoreError) as raised:
                        call()
                unread = []
                self.assertEqual(list(tempo_state.records(kind, unreadable=unread)), [good])
                self.assertEqual([(k, type(e)) for k, e in unread], [(bad, tempo_state.StoreError)])

    def test_unreadable_rows_of_notify_are_named(self):
        first, second = str(self.made()), str(self.made(self.repo / ".tempo" / "T-002"))
        for key in (first, second):
            tempo_state.change_record("wait", key, lambda rec: rec.update(seq=1))
        for key in ("2026-01-02/a", "2026-01-02/b"):
            state_seed.seed_record("digest", key, {"n": 1})
        for _ in (1, 2):
            tempo_state.add_record("held", {"n": 1})
        for kind, bad, good in (("wait", first, second), ("digest", "2026-01-02/a", "2026-01-02/b"),
                                ("held", "1", "2")):
            with self.subTest(kind):
                state_seed.break_record(kind, bad)
                for call in (lambda: tempo_state.record(kind, bad), lambda: tempo_state.records(kind)):
                    with self.assertRaises(tempo_state.StoreError):
                        call()
                unread = []
                self.assertEqual(list(tempo_state.records(kind, unreadable=unread)), [good])
                self.assertEqual([k for k, _ in unread], [bad])

    def test_a_wait_changes_only_while_the_task_is_the_one_read(self):
        self.made()
        number = tempo_state.read(self.task).number
        tempo_state.change(self.task, lambda st: st.update(next="on"))
        with self.assertRaises(tempo_state.ChangedMeanwhile):
            tempo_state.change_record("wait", str(self.task), lambda rec: self.fail("called"), number=number)
        number = tempo_state.read(self.task).number
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1), number=number)
        self.assertEqual(tempo_state.record("wait", str(self.task))["seq"], 1)

    def test_a_folder_that_may_not_be_entered_keeps_its_wait(self):
        self.made()
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1))
        with mock.patch.object(tempo_state, "_read_marker", side_effect=tempo_state._Closed("closed")):
            unread = []
            self.assertEqual(tempo_state.records("wait", unreadable=unread), {})
        self.assertEqual([k for k, _ in unread], [str(self.task)])

    def test_a_new_kind_needs_only_a_table_and_an_entry(self):
        table = tempo_db.Migration(2, (tempo_db._table("notes", "uid TEXT PRIMARY KEY", "name TEXT NOT NULL",
                                                       "value TEXT NOT NULL", "UNIQUE (machine_id, name)"),), True)
        kind = tempo_state.Kind("notes", ("name",), True, "fleet", "make")
        with mock.patch.multiple(tempo_db, MIGRATIONS=[*tempo_db.MIGRATIONS, table], SCHEMA=2), \
                mock.patch.dict(tempo_state.KINDS, {"note": kind}):
            tempo_state.change_record("note", "b", lambda rec: rec.update(text="two"))
            tempo_state.change_record("note", "a", lambda rec: rec.update(text="one"))
            self.assertEqual(tempo_state.records("note"), {"a": {"text": "one"}, "b": {"text": "two"}})
            self.assertEqual(tempo_state.records("note", "b"), {"b": {"text": "two"}})
            self.assertTrue(tempo_state.forget_record("note", "a"))
            self.assertIsNone(tempo_state.record("note", "a"))

    def test_the_list_of_kinds(self):
        self.assertEqual(set(tempo_state.KINDS), {"fleet", "campaign", "watcher", "usage", "usd", "ledger", "wait",
                                                  "held", "digest", "claims", "lease"})
        self.assertEqual([k for k, v in tempo_state.KINDS.items() if not v.exported], ["lease"])
        with self.assertRaises(ValueError):
            tempo_state.records("lease")

    def test_each_key_finds_its_row(self):
        self.made()
        keys = {"watcher": ("fleet", "fleet:a", "campaign", "campaign:C-1"), "usage": ("/a/.claude",),
                "usd": ("NOV-1",), "digest": ("2026-12-23/slack:a/b",), "claims": ("fleet:NOV-1.ab12/7",),
                "wait": (str(self.task),)}
        for kind, names in keys.items():
            for key in names:
                with self.subTest(kind=kind, key=key):
                    self.assertIsNone(tempo_state.record(kind, key))
                    made = tempo_state.change_record(kind, key, lambda rec: rec.update(n=key))
                    self.assertEqual(made["n"], key)
                    before = self.everything()
                    tempo_state.change_record(kind, key, lambda rec: rec.update(n=key))
                    tempo_state.change_record(kind, key, lambda rec: False)
                    self.assertEqual(self.everything(), before)
                    self.assertEqual(tempo_state.record(kind, key)["n"], key)
            self.assertEqual(list(tempo_state.records(kind)), sorted(names))
            self.assertTrue(tempo_state.forget_record(kind, names[0]))
            self.assertFalse(tempo_state.forget_record(kind, names[0]))
        for kind in ("fleet", "campaign", "ledger", "held"):
            self.assertIsNone(tempo_state.change_record(kind, "9", lambda rec: self.fail("called")))
        self.assertIsNone(tempo_state.change_record("wait", str(self.tmp / "no"), lambda rec: self.fail("called")))
        self.assertIsNone(tempo_state.record("claims", "no-slash"))

    def test_the_lists_keep_their_order(self):
        tempo_state.new_record("fleet", "NOV-1", {"key": "NOV-1"})
        for kind in ("ledger", "held"):
            with self.subTest(kind):
                numbers = [tempo_state.add_record(kind, {"key": "NOV-1", "n": n}) for n in range(11)]
                self.assertEqual(numbers, [str(n) for n in range(1, 12)])
                self.assertEqual(list(tempo_state.records(kind)), numbers)
                tempo_state.change_record(kind, "10", lambda rec: rec.update(n=100))
                self.assertEqual(tempo_state.record(kind, "10")["n"], 100)
        self.assertTrue(tempo_state.forget_record("held", "11"))
        self.assertEqual(tempo_state.add_record("held", {}), "11")
        with self.assertRaises(ValueError):
            tempo_state.forget_record("ledger", "1")
        with self.assertRaises(ValueError):
            tempo_state.add_record("fleet", {})
        [uid] = [r["uid"] for r in self.rows("fleets")]
        self.assertEqual({r["fleet_uid"] for r in self.rows("fleet_ledger")}, {uid})

    def test_a_key_used_again_is_a_new_record(self):
        for kind, extra in (("fleet", {}), ("campaign", {"nodes": {"a": {"status": "DONE"}}})):
            with self.subTest(kind):
                tempo_state.new_record(kind, "K", {"status": "DONE", "n": 1, **extra})
                tempo_state.new_record(kind, "K", {"status": "RUNNING", "n": 2, **extra})
                self.assertEqual(tempo_state.record(kind, "K")["n"], 2)
                self.assertEqual([r["n"] for r in tempo_state.records(kind).values()], [2])
                rows = self.rows(kind + "s")
                self.assertEqual(sorted(r["replaced_at"] is None for r in rows), [False, True])
        with self.assertRaises(ValueError):
            tempo_state.forget_record("fleet", "K")
        with self.assertRaises(ValueError):
            tempo_state.new_record("usd", "K", {})

    def test_moves_count_the_status_changes(self):
        tempo_state.new_record("fleet", "K", {"status": "QUEUED"})
        self.assertEqual(tempo_state.record("fleet", "K")["moves"], 0)
        tempo_state.change_record("fleet", "K", lambda rec: rec.update(status="RUNNING"))
        tempo_state.change_record("fleet", "K", lambda rec: rec.update(note="x", moves=0))
        self.assertEqual(tempo_state.record("fleet", "K")["moves"], 1)
        tempo_state.new_record("campaign", "C", {"state": "RUNNING", "nodes": {"a": {"status": "WAITING"}}})
        before = self.everything()
        tempo_state.change_record("campaign", "C", lambda rec: rec["nodes"]["a"].update(status="DONE"))
        rec = tempo_state.record("campaign", "C")
        self.assertEqual((rec["moves"], rec["nodes"]["a"]["moves"]), (0, 1))
        self.assertEqual([t for t, _ in self.moved_rows(before)], ["campaign_nodes", "campaigns"])
        tempo_state.change_record("campaign", "C", lambda rec: rec.update(state="DONE", nodes={}))
        rec = tempo_state.record("campaign", "C")
        self.assertEqual((rec["moves"], rec["nodes"]), (1, {}))
        self.assertEqual(self.rows("campaign_nodes"), [])

    def test_another_machines_rows_are_not_seen(self):
        tempo_state.new_record("fleet", "K", {"status": "DONE"})
        tempo_state.change_record("usd", "K", lambda rec: rec.update(usd=1))
        tempo_state.add_record("held", {"n": 1})
        for table in ("fleets", "worker_usd", "held_events"):
            self.run_sql(f"UPDATE {table} SET machine_id = ?", ("elsewhere",))
        for kind, key in (("fleet", "K"), ("usd", "K"), ("held", "1")):
            self.assertEqual((tempo_state.records(kind), tempo_state.record(kind, key)), ({}, None))
        tempo_state.change_record("usd", "K", lambda rec: rec.update(usd=2))
        self.assertEqual(tempo_state.add_record("held", {"n": 2}), "1")
        self.assertEqual(len(self.rows("worker_usd")), 2)

    def test_two_repos_claim_the_same_card_number(self):
        for repo in ("aaaa", "bbbb"):
            tempo_state.change_record("claims", f"fleet:NOV-1.{repo}/7", lambda rec: rec.update(repo=repo))
        self.assertEqual([r["repo"] for r in tempo_state.records("claims", "fleet:NOV-1.").values()],
                         ["aaaa", "bbbb"])

    def test_a_reused_folders_wait_starts_from_the_old_receipt(self):
        self.made()
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=3, receipt="r"))
        shutil.rmtree(self.task)
        self.assertEqual(tempo_state.records("wait"), {})
        self.made()
        self.assertIsNone(tempo_state.record("wait", str(self.task)))
        seen = []
        tempo_state.change_record("wait", str(self.task), lambda rec: seen.append(dict(rec)) or rec.update(seq=1))
        self.assertEqual(seen, [{"seq": 3, "receipt": "r"}])
        self.assertEqual(tempo_state.record("wait", str(self.task))["seq"], 1)
        self.assertEqual(sorted(r["wait_seq"] for r in self.rows("waits")), [1, 3])


class LeftBehind(Case):
    """A data file of the cache that the store has no record in use for (spec §4 Records left behind)."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(tempo_import, "GROUPS", ("tasks", "fleet"))
        patch.start()
        self.addCleanup(patch.stop)
        self.cache = self.tmp / "cache"
        patch = mock.patch.object(tempo_procs, "HOME_CACHE", self.cache)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, name, content):
        path = self.cache / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        return path

    def assert_left(self, call, path):
        with self.assertRaises(tempo_state.NotImported) as raised:
            call()
        self.assertRegex(str(raised.exception), re.escape(str(path)) + r": run .* db import-files\Z")

    def test_a_skipped_record_raises_and_is_named(self):
        broken = self.write("fleet/K-1.json", b"{")
        self.write("fleet/K-2.json", {"key": "K-2"})
        tempo_import.run()
        self.assertTrue(broken.is_file())
        for call in (lambda: tempo_state.record("fleet", "K-1"),
                     lambda: tempo_state.change_record("fleet", "K-1", lambda rec: self.fail("called")),
                     lambda: tempo_state.new_record("fleet", "K-1", {}),
                     lambda: tempo_state.records("fleet")):
            self.assert_left(call, broken)
        unread = []
        self.assertEqual(list(tempo_state.records("fleet", unreadable=unread)), ["K-2"])
        self.assertEqual([(k, type(e)) for k, e in unread], [("K-1", tempo_state.NotImported)])
        self.assertEqual(list(tempo_state.records("fleet", "K-2")), ["K-2"])
        self.assertEqual([r["name"] for r in self.rows("fleets")], ["K-2"])
        campaign = self.write("campaigns/c/campaign.json", b"{")
        self.assert_left(lambda: tempo_state.record("campaign", "c"), campaign)
        self.assert_left(lambda: tempo_state.new_record("campaign", "c", {}), campaign)

    def test_a_row_in_use_wins(self):
        state_seed.mark_imported(group="fleet")
        tempo_state.new_record("fleet", "K-1", {"n": 1})
        tempo_state.change_record("usd", "K-1", lambda rec: rec.update(n=1))
        self.write("fleet/K-1.json", b"{")
        self.write("fleet/usd/K-1.json", b"{")
        self.assertEqual(tempo_state.record("fleet", "K-1")["n"], 1)
        self.assertEqual(tempo_state.record("usd", "K-1"), {"n": 1})
        tempo_state.change_record("fleet", "K-1", lambda rec: rec.update(n=2))
        tempo_state.new_record("fleet", "K-1", {"n": 3})
        unread = []
        self.assertEqual(tempo_state.records("fleet", unreadable=unread)["K-1"]["n"], 3)
        self.assertEqual(unread, [])

    def test_a_status_line_and_a_watcher_go_on(self):
        state_seed.mark_imported(group="fleet")
        files = {("usage", "/x/.claude"): ("usage.json", {"dirs": {"/x/.claude": {}}}),
                 ("usd", "K-1"): ("fleet/usd/K-1.json", {}), ("watcher", "fleet"): ("fleet/watcher.state", {}),
                 ("watcher", "fleet:aa"): ("fleet/watcher.aa.state", {})}
        for (kind, key), (name, content) in files.items():
            with self.subTest(kind=kind, key=key):
                path = self.write(name, content)
                self.assert_left(lambda: tempo_state.record(kind, key), path)
                self.assert_left(lambda: tempo_state.records(kind), path)
                seen = []
                tempo_state.change_record(kind, key, lambda rec: seen.append(dict(rec)) or rec.update(n=1))
                self.assertEqual(seen, [{}])
                self.assertEqual(tempo_state.record(kind, key), {"n": 1})

    def test_the_kinds_of_the_later_groups_are_named_too(self):
        self.made()
        files = {("wait", str(self.task)): f"notify/waits/{tempo_procs.tag(self.task)}.json",
                 ("digest", "2026-12-23/slack:a"): "notify/digest.json",
                 ("claims", "fleet:K-1.ab/7"): "fleet/claims/K-1.ab.json",
                 ("claims", "campaign:C-1.ab/7"): "campaigns/C-1/claims.ab.json"}
        for (kind, key), name in files.items():
            with self.subTest(kind=kind, key=key):
                # a digest is judged by the days and channels its file holds
                path = self.write(name, {"2026-12-23": {"slack:a": {}}} if kind == "digest" else {"7": {}})
                self.assert_left(lambda: tempo_state.record(kind, key), path)
                unread = []
                tempo_state.records(kind, unreadable=unread)
                self.assertEqual([type(e) for _, e in unread], [tempo_state.NotImported])
                path.unlink()
        held = self.write("notify/held.json", [{"at": "x"}])
        unread = []
        self.assertEqual(tempo_state.records("held", unreadable=unread), {})
        self.assertEqual([k for k, _ in unread], ["held.json:1"])
        self.assertEqual(tempo_state.add_record("held", {}), "1")
        self.assert_left(lambda: tempo_state.records("held"), held)

    def test_a_ledger_that_was_skipped_is_named(self):
        ledger = self.write("fleet/ledger.tsv", b"\xff\n")
        tempo_import.run()
        self.assertTrue(ledger.is_file())
        unread = []
        self.assertEqual(tempo_state.records("ledger", unreadable=unread), {})
        self.assertEqual([(k, type(e)) for k, e in unread], [("ledger.tsv", tempo_state.NotImported)])
        self.assert_left(lambda: tempo_state.records("ledger"), ledger)
        self.assertEqual(tempo_state.add_record("ledger", {"key": "K-1"}), "1")
        self.assertEqual(tempo_state.record("ledger", "1"), {"key": "K-1"})

    def left(self, kind, prefix=""):
        unread = []
        tempo_state.records(kind, prefix, unreadable=unread)
        return [k for k, _ in unread]

    def test_a_usage_file_is_left_behind_only_for_what_the_store_lacks(self):
        state_seed.mark_imported(group="fleet")
        tempo_state.change_record("usage", "/x/.claude", lambda rec: rec.update(n=1))
        path = self.write("usage.json", {"dirs": {"/x/.claude": {}}})
        self.assertEqual(list(tempo_state.records("usage")), ["/x/.claude"])
        self.assertIsNone(tempo_state.record("usage", "/y/.claude"))
        self.write("usage.json", {"dirs": {"/x/.claude": {}, "/y/.claude": {}}})
        self.assertEqual(self.left("usage"), ["/y/.claude"])
        self.assertEqual(self.left("usage", "/x"), [])
        self.assert_left(lambda: tempo_state.record("usage", "/y/.claude"), path)
        path.write_bytes(b"{")
        self.assertEqual(self.left("usage", "/x"), ["usage.json"])
        self.assertEqual(tempo_state.record("usage", "/x/.claude"), {"n": 1})

    def test_a_ledger_is_left_behind_only_for_the_rows_the_store_lacks(self):
        state_seed.mark_imported(group="fleet")
        tempo_state.add_record("ledger", {"key": "K-1"})
        path = self.write("fleet/ledger.tsv", b"key\nK-1\n")
        self.assertEqual(list(tempo_state.records("ledger")), ["1"])
        path.write_bytes(b"key\nK-1\nK-1\n")
        self.assertEqual(self.left("ledger"), ["ledger.tsv:2"])

    def test_claims_and_held_are_left_behind_by_what_they_hold(self):
        tempo_state.change_record("claims", "fleet:K-1.ab/7", lambda rec: rec.update(n=1))
        tempo_state.add_record("held", {"n": 1})
        self.write("fleet/claims/K-1.ab.json", {"7": {}, "8": {}})
        self.write("notify/held.json", [{"n": 1}, {"n": 2}])
        self.assertEqual(self.left("claims"), ["fleet:K-1.ab/8"])
        self.assertEqual(self.left("claims", "fleet:K-1.ab/"), ["fleet:K-1.ab/8"])
        self.assertEqual(self.left("claims", "fleet:K-2"), [])
        self.assertEqual(self.left("held"), ["held.json:2"])
        self.write("fleet/claims/K-1.ab.json", [])
        self.assertEqual(self.left("claims", "fleet:K-1.ab/"), ["fleet:K-1.ab"])
        self.assertEqual(self.left("claims", "campaign:"), [])

    def test_a_digest_is_left_behind_by_the_days_its_file_holds(self):
        tempo_state.change_record("digest", "2026-01-02/pushover", lambda rec: rec.update(state="sent"))
        self.write("notify/digest.json", {"2026-01-02": {"pushover": {"state": "failed"}}})
        self.assertIsNone(tempo_state.record("digest", "2026-01-03/pushover"))

    def test_a_wait_in_use_is_not_named_by_its_file(self):
        self.made()
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1))
        self.write(f"notify/waits/{tempo_procs.tag(self.task)}.json", {})
        self.assertEqual(self.left("wait"), [])
        self.write("notify/waits/ffff.json", {})
        self.assertEqual(self.left("wait"), ["ffff.json"])

    def test_an_unreadable_row_outside_the_prefix_is_left_out(self):
        for key in ("K-1", "K-2"):
            tempo_state.new_record("fleet", key, {"n": 1})
        state_seed.break_record("fleet", "K-1")
        self.assertEqual(list(tempo_state.records("fleet", "K-2")), ["K-2"])

    def test_a_folder_that_cannot_be_listed_is_named_for_every_prefix(self):
        state_seed.mark_imported(group="fleet")
        real = os.listdir
        closed = {self.cache / name for name in ("fleet", "fleet/usd", "fleet/claims", "campaigns", "notify/waits")}

        def listdir(path="."):
            if Path(path) in closed:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        with mock.patch.object(os, "listdir", listdir):
            for kind, name in (("fleet", "fleet"), ("usd", "usd"), ("watcher", "fleet"), ("campaign", "campaigns"),
                               ("claims", "campaigns"), ("claims", "claims"), ("wait", "waits")):
                with self.subTest(kind=kind, folder=name):
                    self.assertIn(name, self.left(kind, "" if kind == "watcher" else "zz"))

    def test_nothing_left_behind_costs_one_look(self):
        state_seed.mark_imported(group="fleet")
        tempo_state.new_record("fleet", "K-1", {})
        looks = []
        for name in ("lstat", "stat", "listdir", "scandir"):
            real = getattr(os, name)

            def counted(path=".", *a, real=real, name=name, **k):
                if str(path).startswith(str(self.cache / "fleet")):
                    looks.append(name)
                return real(path, *a, **k)

            patch = mock.patch.object(os, name, counted)
            patch.start()
            self.addCleanup(patch.stop)
        for call, expected in ((lambda: tempo_state.record("fleet", "K-1"), 0),
                               (lambda: tempo_state.record("fleet", "K-2"), 1),
                               (lambda: tempo_state.change_record("fleet", "K-1", lambda rec: False), 0),
                               (lambda: tempo_state.records("fleet"), 1),
                               (lambda: tempo_state.records("ledger"), 1),
                               (lambda: tempo_state.records("usd"), 1)):
            looks.clear()
            call()
            self.assertEqual(len(looks), expected, looks)


class Location(Case):
    def test_the_order_of_the_places(self):
        self.assertEqual(tempo_db.location(), {"backend": "sqlite", "location": str(self.tmp / "cache" / "tempo.db"),
                                               "password_env": None})
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        default = self.tmp / "home" / ".tempo" / "tempo.db"
        self.assertEqual(tempo_db.location()["location"], str(default))
        machine = self.tmp / "machine" / "machine.json"
        machine.parent.mkdir(parents=True, exist_ok=True)
        named = {"backend": "sqlite", "location": str(self.tmp / "named.db"), "password_env": None}
        machine.write_text(json.dumps({"max_sessions": 3, "state_db": named}), encoding="utf-8")
        self.assertEqual(tempo_db.location(), named)
        machine.write_text("{", encoding="utf-8")
        with self.assertRaises(tempo_state.StoreError):
            tempo_db.location()

    def test_the_machine_file_names_the_store_once_it_is_made_and_keeps_its_keys(self):
        machine = self.tmp / "machine" / "machine.json"
        machine.parent.mkdir(parents=True)
        machine.write_text('{"max_sessions": 3}', encoding="utf-8")
        self.made()  # under TEMPO_CACHE: not the machine's store
        self.assertEqual(json.loads(machine.read_text(encoding="utf-8")), {"max_sessions": 3})
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.assertIsNone(tempo_state.read(self.repo / ".tempo" / "none"))
        self.assertFalse((self.tmp / "home" / ".tempo").exists())
        self.made(self.repo / ".tempo" / "T-002")
        default = str(self.tmp / "home" / ".tempo" / "tempo.db")
        self.assertEqual(json.loads(machine.read_text(encoding="utf-8")),
                         {"max_sessions": 3, "state_db": {"backend": "sqlite", "location": default,
                                                          "password_env": None}})
        self.assertEqual(tempo_procs.machine_cap(), 3)

    # ---- db use ----

    def home_store(self):
        """The machine's own store, in the scratch HOME."""
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.first = self.tmp / "home" / ".tempo" / "tempo.db"
        self.second = self.tmp / "other" / "tempo.db"
        self.made()

    def names(self, location):
        config = self.repo / ".tempo" / "config.local.yaml"
        config.parent.mkdir(exist_ok=True)
        config.write_text("" if location is None else f"state:\n  db:\n    location: {location}\n", encoding="utf-8")

    def use(self, code=0):
        return db(self, "use", "--repo", self.repo, code=code)

    def machine(self):
        return (self.tmp / "machine" / "machine.json").read_text(encoding="utf-8")

    def next_of(self):
        return tempo_state.read(self.task)["next"]

    def write_next(self, text):
        self.assertIsNotNone(tempo_state.change(self.task, lambda st: st.update(next=text)))

    def test_use_moves_the_store_and_sends_the_old_file_to_it(self):
        self.home_store()
        self.names(self.second)
        self.use()
        self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(self.second))
        [old] = raw(self.first, "SELECT moved_to, store_uid FROM schema_info")
        [new] = raw(self.second, "SELECT moved_to, store_uid, copied_from FROM schema_info")
        self.assertEqual((old[0], new[0], new[2]), (str(self.second), None, old[1]))
        self.assertNotEqual(new[1], old[1])
        self.assertEqual(os.stat(self.second).st_mode & 0o777, 0o600)
        old_place = {"backend": "sqlite", "location": str(self.first), "password_env": None}
        with tempo_db.open_backend(old_place).write() as handle:
            handle.run("UPDATE repos SET revision = revision + 1")
        self.assertEqual(raw(self.second, "SELECT revision FROM repos"), [(2,)])
        self.assertEqual(raw(self.first, "SELECT revision FROM repos"), [(1,)])

    def test_an_open_of_the_old_file_corrects_the_machine_file(self):
        self.home_store()
        machine = self.machine()
        self.names(self.second)
        self.use()
        (self.tmp / "machine" / "machine.json").write_text(machine, encoding="utf-8")
        self.write_next("after")
        self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(self.second))

    def test_use_says_what_it_kept(self):
        self.home_store()
        part = Path(f"{self.second}.part")
        part.parent.mkdir(parents=True)
        part.write_text("notes", encoding="utf-8")
        self.second.write_bytes(b"")
        Path(f"{self.second}-journal").write_text("a journal", encoding="utf-8")
        self.names(self.second)
        said = self.use()
        kept = {p.read_bytes(): p for p in self.second.parent.iterdir() if ".broken-" in p.name}
        for data in (b"notes", b"a journal"):
            self.assertIn(data, kept)
            self.assertIn(f"KEPT ASIDE: {kept[data]}", said)
        self.assertEqual(len(self.rows("tasks", self.second)), 1)

    def test_use_from_a_store_never_made_keeps_the_journal_of_an_empty_target(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        target = self.tmp / "other" / "tempo.db"
        target.parent.mkdir()
        target.write_bytes(b"")
        Path(f"{target}-journal").write_text("a journal", encoding="utf-8")
        self.names(target)
        said = self.use()
        [kept] = target.parent.glob("tempo.db.broken-*-journal")
        self.assertEqual(kept.read_text(encoding="utf-8"), "a journal")
        self.assertIn(f"KEPT ASIDE: {kept}", said)
        self.assertEqual(self.rows("tasks", target), [])

    def test_no_location_moves_nothing(self):
        self.home_store()
        self.names(self.second)
        self.use()
        # the store's folder, not the home: there `uv`, which reads the config, keeps a cache of its own
        before = (self.machine(), listing(self.tmp / "other"), listing(self.tmp / "home" / ".tempo"))
        self.names(None)
        out = self.use()
        self.assertIn("names no", out)
        self.assertIn(str(self.second), out)
        self.assertEqual((self.machine(), listing(self.tmp / "other"), listing(self.tmp / "home" / ".tempo")), before)

    def test_the_place_the_store_is_at_is_nothing_to_move_also_with_a_live_lease(self):
        self.home_store()
        self.names(self.first)
        with other_process() as pid:
            self.run_sql("INSERT INTO leases (uid, name, pid, machine_id, updated_at, revision) SELECT 'l', 'x', ?, "
                         "machine_id, updated_at, 1 FROM schema_info", (pid,))
            self.assertIn("already", self.use())

    def test_a_missing_store_is_made_at_the_new_place(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.names(self.tmp / "other" / "tempo.db")
        self.use()
        self.assertTrue((self.tmp / "other" / "tempo.db").is_file())
        # the place the store was not made at holds what its lock needs, and no store
        self.assertEqual(sorted(p.name for p in (self.tmp / "home" / ".tempo").iterdir()),
                         [".gitignore", "tempo.db.making"])
        self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(self.tmp / "other" / "tempo.db"))

    def test_use_refusals(self):
        self.home_store()
        self.names(self.second)

        def refused(said):
            before = (self.machine(), dump(self.first))
            out = self.use(code=1)
            self.assertIn(said, out)
            self.assertEqual((self.machine(), dump(self.first)), before)
            self.assertFalse(Path(f"{self.second}.part").exists())

        with other_process() as pid:
            tempo_state.register(self.task, pid)
            refused("session")
        self.run_sql("DELETE FROM sessions")
        with other_process() as pid:
            self.run_sql("INSERT INTO leases (uid, name, pid, machine_id, updated_at, revision) SELECT 'l', "
                         "'fleet-slots', ?, machine_id, updated_at, 1 FROM schema_info", (pid,))
            refused("lease")
        self.run_sql("DELETE FROM leases")
        with other_process("_supervise", "K-1") as pid:
            tempo_state.new_record("fleet", "K-1", {"key": "K-1", "supervisor_pid": pid})
            refused("supervisor")
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": str(self.tmp / "cache")}):
            self.assertIn("TEMPO_CACHE", self.use(code=1))
        other = {"backend": "sqlite", "location": str(self.second), "password_env": None}
        with tempo_db.open_backend(other).write() as handle:
            handle.run("INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) VALUES "
                       "('r', 'k', 'm', 'x', 1)")
        refused("already holds rows")
        self.second.unlink()
        self.second.write_text("not a database, but somebody's file\n" * 100, encoding="utf-8")
        refused("already holds")
        self.second.unlink()
        for escape in ("a", "0"):  # a BEL, and the NUL that no path can even be resolved with
            (self.repo / ".tempo" / "config.local.yaml").write_text(
                f'state:\n  db:\n    location: "{self.tmp}/a\\{escape}b/tempo.db"\n', encoding="utf-8")
            refused("control character")
        self.assertFalse((self.tmp / "a\ab").exists())
        self.names(self.second)
        self.use()

    def test_wal_that_cannot_be_turned_on_there_refuses(self):
        self.home_store()
        wal = tempo_db.SqliteBackend._use_wal

        def no_wal(backend, connection):
            if str(backend._path).endswith(".part"):
                raise tempo_db.StoreError(f"{backend._path}: WAL mode cannot be turned on here")
            return wal(backend, connection)

        before = (self.machine(), dump(self.first))
        with mock.patch.object(tempo_db.SqliteBackend, "_use_wal", no_wal), \
                self.assertRaisesRegex(tempo_db.Refused, "WAL"):
            tempo_db.move(tempo_db.location(), str(self.second))
        self.assertEqual((self.machine(), dump(self.first)), before)
        self.assertEqual(listing(self.second.parent), [])

    def test_wal_that_cannot_be_turned_on_where_no_store_was_made_yet_exits_1(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.names(self.tmp / "other" / "tempo.db")
        wal = tempo_db.SqliteBackend._use_wal

        def no_wal(backend, connection):
            if ".new-" in str(backend._path):
                raise tempo_db.StoreError(f"{backend._path}: WAL mode cannot be turned on here")
            return wal(backend, connection)

        said = io.StringIO()
        with mock.patch.object(tempo_db.SqliteBackend, "_use_wal", no_wal), contextlib.redirect_stderr(said):
            code = tempo_state.main(["db", "use", "--repo", str(self.repo)])
        self.assertEqual(code, 1, said.getvalue())
        self.assertIn("WAL", said.getvalue())
        self.assertEqual(listing(self.tmp / "other"), [])
        self.assertFalse((self.tmp / "machine" / "machine.json").exists())

    def way_back(self, windows):
        """The lines of the refusal of a move back, between paths with spaces and quotes, as one platform prints it."""
        self.home_store()
        first = self.tmp / "a b's $x" / "tempo.db"
        for target in (first, self.second):
            self.assertTrue(tempo_db.move(tempo_db.location(), str(target)))
        again = ["python3", str(self.tmp / "it's" / "tempo_state.py"), "db", "use", "--repo", str(self.tmp / "my repo")]
        with mock.patch.object(tempo_os, "WINDOWS", windows), \
                self.assertRaises(tempo_db.Refused) as refused:
            tempo_db._check_target(first, self.second, None, again)
        return first, again, [line.strip() for line in str(refused.exception).splitlines()]

    def renames(self, first, lines, start):
        """The (from, to) words of the rename lines, one for each file that is there."""
        found = [line for line in lines if line.startswith(start)]
        self.assertEqual(len(found), len([s for s in ("", "-wal", "-shm") if os.path.lexists(f"{first}{s}")]))
        return found

    @unittest.skipIf(os.name == "nt", "POSIX paths")
    def test_the_way_back_for_a_posix_shell(self):
        first, again, lines = self.way_back(windows=False)
        for line in self.renames(first, lines, "mv "):
            words = shlex.split(line)
            self.assertEqual((len(words), words[0]), (3, "mv"), line)
            self.assertTrue(words[1].startswith(str(first)), line)
            self.assertTrue(words[2].startswith(f"{first}.moved-"), line)
        self.assertNotIn("&&", "\n".join(lines))
        self.assertEqual(shlex.split(lines[-1]), again)
        for line in self.renames(first, lines, "mv "):
            subprocess.run(line, shell=True, check=True)
        self.assertFalse(first.exists())

    def test_the_way_back_for_powershell_and_cmd(self):
        first, again, lines = self.way_back(windows=True)
        self.assertNotIn("&&", "\n".join(lines))
        self.assertEqual([line for line in lines if line.startswith("mv ")], [])

        def powershell(word):
            return "'" + word.replace("'", "''") + "'"

        python, script, *words, repo = again

        for line in self.renames(first, lines, "Move-Item "):
            self.assertTrue(line.startswith(f"Move-Item -LiteralPath {powershell(str(first))[:-1]}"), line)
            self.assertIn(f" -Destination {powershell(str(first) + '.moved-')[:-1]}", line)
        for line in self.renames(first, lines, "move "):
            self.assertTrue(line.startswith(f'move "{first}'), line)
            self.assertIn(f'" "{first}.moved-', line)
            self.assertEqual(line.count('"'), 4, line)
        self.assertIn(f"& {powershell(python)} {powershell(script)} {' '.join(words)} {powershell(repo)}", lines)
        self.assertIn(f'"{python}" "{script}" {" ".join(words)} "{repo}"', lines)
        self.assertLess(next(i for i, x in enumerate(lines) if "PowerShell" in x),
                        next(i for i, x in enumerate(lines) if "cmd.exe" in x))

    def test_moving_back_gives_the_way_out(self):
        self.home_store()
        self.names(self.second)
        self.use()
        self.write_next("only at B")
        self.names(self.first)
        old = dump(self.first)
        out = self.use(code=1)
        self.assertIn("already holds", out)
        self.assertIn("moved", out)
        self.assertEqual(dump(self.first), old)
        for line in out.splitlines():
            if line.strip().startswith("mv "):
                subprocess.run(line.strip(), shell=True, check=True)
        self.assertIn("db use --repo", out)
        self.use()
        self.assertEqual(self.next_of(), "only at B")
        self.assertEqual(raw(self.first, "SELECT moved_to FROM schema_info"), [(None,)])
        [kept] = [p for p in self.first.parent.glob("tempo.db.moved-*") if not p.name.endswith(("-wal", "-shm"))]
        self.assertEqual(dump(kept), old)
        place = {"backend": "sqlite", "location": str(self.second), "password_env": None}
        self.assertEqual(tempo_db.open_backend(place).status()["location"], str(self.first))

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_use_killed_at_each_step(self):
        self.home_store()
        code = ("import tempo_db\n"
                "def at(point):\n"
                "    if point == sys.argv[2]:\n"
                "        os.kill(os.getpid(), signal.SIGKILL)\n"
                "tempo_db._at = at\n"
                "tempo_db.move(tempo_db.location(), sys.argv[3])\n")
        for point in ("locked", "copied", "stamped", "renamed", "marked", "committed", "switched"):
            with self.subTest(point):
                shutil.rmtree(self.second.parent, True)
                shutil.rmtree(self.first.parent, True)
                (self.tmp / "machine" / "machine.json").unlink(missing_ok=True)  # else the removed store is lost
                shutil.rmtree(self.repo / ".tempo", True)
                self.made()
                self.write_next("before")
                r = self.child(code, point, self.second)
                self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
                self.assertEqual(self.next_of(), "before")
                self.write_next(point)
                self.names(self.second)
                self.use()
                self.assertEqual(self.next_of(), point)
                self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(self.second))
                self.assertFalse(Path(f"{self.second}.part").exists())

    def empty_target_with_a_wal(self):
        """A store at the target that holds no rows, as a first write killed after its schema leaves it."""
        r = self.child("import tempo_db\n"
                       "tempo_db._at = lambda point: point == 'first-schema' and os.kill(os.getpid(), signal.SIGKILL)\n"
                       "with tempo_db.open_backend({'backend': 'sqlite', 'location': sys.argv[2]}).write():\n"
                       "    pass\n", self.second)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
        self.assertGreater(os.path.getsize(f"{self.second}-wal"), 0)

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_use_killed_while_it_replaces_the_target(self):
        self.home_store()
        code = KILL_AT + "tempo_db.move(tempo_db.location(), sys.argv[3])\n"
        for point in ("replace-store", "replace-wal", "replace-shm", "replace-journal"):
            with self.subTest(point):
                shutil.rmtree(self.second.parent, True)
                shutil.rmtree(self.first.parent, True)
                (self.tmp / "machine" / "machine.json").unlink(missing_ok=True)
                shutil.rmtree(self.repo / ".tempo", True)
                self.made()
                self.empty_target_with_a_wal()
                r = self.child(code, point, self.second)
                self.assertEqual(r.returncode, -signal.SIGKILL, r.stdout + r.stderr)
                self.names(self.second)
                self.use()
                self.assertEqual(tempo_state.read(self.task)["task"], "T-001")
                self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(self.second))

    def test_a_row_written_at_the_target_meanwhile_refuses(self):
        self.home_store()
        other = {"backend": "sqlite", "location": str(self.second), "password_env": None}
        with tempo_db.open_backend(other).write():
            pass

        def at(point):
            if point == "target-checked":
                raw(self.second, "INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) "
                                 "VALUES ('r', 'k', 'm', 'x', 1)")

        before = (self.machine(), dump(self.first))
        with mock.patch.object(tempo_db, "_at", at), \
                self.assertRaisesRegex(tempo_db.Refused, "already holds rows"):
            tempo_db.move(tempo_db.location(), str(self.second))
        self.assertEqual((self.machine(), dump(self.first)), before)
        self.assertEqual(raw(self.second, "SELECT uid FROM repos"), [("r",)])

    def test_a_target_without_tables_gets_a_store(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        target = self.tmp / "other" / "tempo.db"
        target.parent.mkdir()
        raw(target, "PRAGMA user_version = 1")
        self.assertGreater(target.stat().st_size, 0)
        self.names(target)
        self.use()
        self.assertEqual(raw(target, "SELECT version FROM schema_info"), [(1,)])
        self.made()

    def test_a_first_write_while_a_missing_store_moves(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        default = self.tmp / "home" / ".tempo" / "tempo.db"
        target = self.tmp / "other" / "tempo.db"
        move = "tempo_db.move(tempo_db.location(), sys.argv[3])\n"
        for first in ("the write", "the move"):
            with self.subTest(first=first):
                for folder in (default.parent, target.parent, self.tmp / "machine", self.repo / ".tempo"):
                    shutil.rmtree(folder, True)
                if first == "the write":
                    writer = self.held(self.CREATE, "first-file", self.task)
                    self.reached(writer, "first-file")
                    mover = self.held(move, "none", target)
                    self.reached(mover, "making-waits")
                    self.resumed(writer)
                    self.resumed(mover)
                else:
                    mover = self.held(move, "use-locked", target)
                    self.reached(mover, "use-locked")
                    writer = self.held(self.CREATE, "none", self.task)
                    self.reached(writer, "making-waits")
                    self.resumed(mover)
                    self.resumed(writer)
                    self.assertFalse(default.exists())
                self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(target))
                self.assertEqual(tempo_state.read(self.task)["task"], "T-001")
                self.assertEqual([r["label"] for r in self.rows("tasks")], ["T-001"])

    def test_a_first_write_into_a_file_without_tables_goes_to_the_named_place(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        default = self.tmp / "home" / ".tempo" / "tempo.db"
        target = self.tmp / "other" / "tempo.db"
        backend = tempo_db.open_backend(tempo_db.location())  # of the default place, before the store moved
        self.names(target)
        self.use()
        raw(default, "PRAGMA user_version = 1")
        with backend.write() as handle:
            handle.run("INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) VALUES ('r','k','m','x',1)")
        self.assertEqual(raw(target, "SELECT uid FROM repos"), [("r",)])
        self.assertEqual(raw(default, "SELECT count(*) FROM sqlite_master"), [(0,)])

    def never_made(self):
        """No store yet, in the scratch HOME: (the default place, the settings of it)."""
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.default = self.tmp / "home" / ".tempo" / "tempo.db"
        return {"backend": "sqlite", "location": str(self.default), "password_env": None}

    def test_a_block_inside_a_redirected_write_joins(self):
        settings = self.never_made()
        for led_by in ("machine.json", "moved_to"):
            with self.subTest(led_by):
                target = self.tmp / led_by / "tempo.db"
                for folder in (self.default.parent, self.tmp / "machine", self.repo / ".tempo"):
                    shutil.rmtree(folder, True)
                self.names(target)
                moved = []

                def at(point):
                    if point != "peeked" or moved:
                        return
                    moved.append(True)
                    if led_by == "moved_to":  # a store is made and moved away, and the machine file not corrected
                        with tempo_db.open_backend(settings).write():
                            pass
                        machine = self.machine()
                        self.use()
                        (self.tmp / "machine" / "machine.json").write_text(machine, encoding="utf-8")
                    else:
                        self.use()

                insert = ("INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) "
                          "VALUES (?, ?, 'm', 'x', 1)")
                backend = tempo_db.open_backend(settings, limit=1.0)
                with mock.patch.object(tempo_db, "_at", at), backend.write() as outer:
                    outer.run(insert, ("o", "outer"))
                    for number, inner in enumerate((backend, tempo_db.open_backend(settings, limit=1.0))):
                        with inner.read() as read:
                            self.assertIn({"uid": "o"}, read.all("SELECT uid FROM repos"))
                        with inner.write() as write:
                            write.run(insert, (f"i{number}", f"inner {number}"))
                self.assertTrue(moved)
                self.assertEqual(sorted(raw(target, "SELECT uid FROM repos")), [("i0",), ("i1",), ("o",)])

    @unittest.skipIf(os.name == "nt", "file modes")
    def test_an_adopted_store_is_for_its_owner_alone(self):
        self.never_made()
        target = self.tmp / "other" / "tempo.db"
        with tempo_db.open_backend({"backend": "sqlite", "location": str(target), "password_env": None}).write():
            pass
        os.chmod(target, 0o644)
        self.names(target)
        self.use()
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)

    def test_two_moves_of_a_store_never_made(self):
        self.never_made()
        first, second = self.tmp / "one" / "tempo.db", self.tmp / "two" / "tempo.db"
        mover = self.held("tempo_db.move(tempo_db.location(), sys.argv[3])\n", "use-looked", first)
        self.reached(mover, "use-looked")
        self.names(second)
        self.use()
        self.made()
        self.resumed(mover)
        self.assertEqual(json.loads(self.machine())["state_db"]["location"], str(first))
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_a_read_of_an_empty_file_goes_to_the_named_place(self):
        settings = self.never_made()
        target = self.tmp / "other" / "tempo.db"
        backend = tempo_db.open_backend(settings)  # of the default place, before the store moved
        self.names(target)
        self.use()
        with tempo_db.open_backend(tempo_db.location()).write() as handle:
            handle.run("INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) VALUES ('r','k','m','x',1)")
        self.default.write_bytes(b"")
        with backend.read() as handle:
            self.assertEqual(handle.all("SELECT uid FROM repos"), [{"uid": "r"}])
        self.assertEqual(self.default.read_bytes(), b"")

    def test_a_place_that_keeps_changing_is_refused(self):
        self.never_made()
        places, looks = [self.tmp / "one" / "tempo.db", self.tmp / "two" / "tempo.db"], []

        def flips(backend):
            looks.append(True)
            backend._path = places[len(looks) % 2]

        self.names(self.tmp / "other" / "tempo.db")
        real, said = tempo_db.open_backend, io.StringIO()
        with mock.patch.object(tempo_db.SqliteBackend, "_current", flips), contextlib.redirect_stderr(said), \
                mock.patch.object(tempo_db, "open_backend", lambda settings: real(settings, limit=0.2)):
            code = tempo_state.main(["db", "use", "--repo", str(self.repo)])
        self.assertEqual(code, 5, said.getvalue())
        self.assertIn("kept changing", said.getvalue())
        held = [place for place in places if os.path.exists(f"{place}.making")]
        self.assertTrue(held)
        for place in held:
            with open(f"{place}.making", "r+") as f:
                tempo_os.lock(f, block=False)  # nobody holds it

    def test_the_last_line_names_the_place_that_was_used(self):
        self.never_made()
        target = self.tmp / "other" / "tempo.db"
        self.names(target)
        mover = self.held(self.DB, "use-looked", "use", "--repo", self.repo)
        self.reached(mover, "use-looked")
        self.use()
        out = self.resumed(mover)
        self.assertIn(f"NOTHING TO MOVE: the store is already at {target}", out)
        export = self.tmp / "a.jsonl"
        self.made()
        db(self, "export", export)
        further = self.tmp / "further" / "tempo.db"
        loader = self.held(self.DB, "connected", "load", export)
        self.reached(loader, "connected")
        self.names(further)
        self.use()
        out = self.resumed(loader)
        self.assertIn(f"into {further}", out)

    def test_a_writer_during_the_move(self):
        self.home_store()
        writers = []

        def at(point):
            if point == "copied":
                writers.append(subprocess.Popen(
                    [sys.executable, "-c", "import sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n"
                     "print('up', flush=True)\n"
                     "tempo_state.change(sys.argv[2], lambda st: st.update(next='during'))\n",
                     str(SCRIPTS), str(self.task)], stdout=subprocess.PIPE, text=True))
                self.assertEqual(writers[0].stdout.readline().strip(), "up")
                time.sleep(0.5)
                self.assertIsNone(writers[0].poll())  # it waits for the write lock

        with mock.patch.object(tempo_db, "_at", at):
            self.assertTrue(tempo_db.move(tempo_db.location(), str(self.second)))
        with writers[0].stdout:
            self.assertEqual(writers[0].wait(timeout=60), 0)
        self.assertEqual(self.next_of(), "during")
        self.assertEqual(raw(self.second, "SELECT value FROM attrs WHERE name = 'next'"), [('"during"',)])
        self.assertNotEqual(raw(self.first, "SELECT value FROM attrs WHERE name = 'next'"), [('"during"',)])

    def test_the_copy_takes_tables_this_plugin_does_not_know(self):
        self.home_store()
        raw(self.first, "CREATE TABLE a_later_table (uid TEXT PRIMARY KEY, note TEXT)")
        raw(self.first, "INSERT INTO a_later_table VALUES ('1', 'kept')")
        raw(self.first, "UPDATE schema_info SET version = 2")
        self.names(self.second)
        self.use()
        self.assertEqual(raw(self.second, "SELECT * FROM a_later_table"), [("1", "kept")])


class Export(Case):
    def filled(self):
        self.made()
        tempo_state.change(self.task, lambda st: st.update(next="one"), event={"ev": "set"})
        tempo_state.change_record("usd", "NOV-1", lambda rec: rec.update(n=1))
        with tempo_state.lease("heavy:0"):
            out = self.tmp / "a.jsonl"
            db(self, "export", out)
        return out

    def empty_cache(self):
        os.environ["TEMPO_CACHE"] = str(self.tmp / "second")

    def lines(self, path):
        return path.read_text(encoding="utf-8").splitlines()

    def test_round_trip(self):
        first = self.filled()
        header, *rows = self.lines(first)
        header = json.loads(header)
        self.assertEqual((header["format"], header["schema"]), ("tempo-export", 1))
        self.assertRegex(header["time"], r"Z$")
        self.assertTrue(header["machine_id"])
        tables = [json.loads(r)["table"] for r in rows]
        self.assertEqual({t: tables.count(t) for t in tables}, {t: n for t, n in header["rows"].items() if n})
        self.assertEqual({"leases", "schema_info"} & (set(tables) | set(header["rows"])), set())
        self.assertEqual(os.stat(first).st_mode & 0o777, 0o600)
        self.empty_cache()
        db(self, "load", first)
        second = self.tmp / "b.jsonl"
        db(self, "export", second)
        self.assertEqual(self.lines(second)[1:], rows)
        self.assertEqual(tempo_state.read(self.task)["next"], "one")

    def test_the_tables_of_the_export_are_the_schemas(self):
        self.made()
        path = tempo_db.location()["location"]
        found = {r[0] for r in raw(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(set(tempo_db.TABLES), found - {"leases", "schema_info"})
        for table, spec in tempo_db.TABLES.items():
            with self.subTest(table):
                info = raw(path, f"PRAGMA table_info({table})")
                self.assertEqual(spec.key, tuple(r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]))
                self.assertEqual(tempo_db.columns(table), tuple(r[1] for r in info))
                unique = {tuple(c[2] for c in raw(path, f"PRAGMA index_info({i[1]})"))
                          for i in raw(path, f"PRAGMA index_list({table})") if i[2] and i[3] != "pk"}
                self.assertEqual({cols for cols, _ in spec.unique}, unique)

    def test_a_load_keeps_the_stores_own_identity(self):
        first = self.filled()
        self.empty_cache()
        db(self, "new")
        path = tempo_db.location()["location"]
        own = raw(path, "SELECT * FROM schema_info")
        raw(path, "INSERT INTO machines (uid, name, machine_id, updated_at, revision) "
                  "SELECT machine_id, 'own', machine_id, updated_at, 7 FROM schema_info")
        db(self, "load", first)
        self.assertEqual(raw(path, "SELECT * FROM schema_info"), own)
        self.assertEqual(raw(path, "SELECT name, revision FROM machines"), [(None, 1)])
        raw(path, "UPDATE machines SET name = 'renamed'")  # a store with rows: a known machine is never a conflict
        db(self, "load", first)
        self.assertEqual(raw(path, "SELECT name FROM machines"), [("renamed",)])

    def test_another_machines_export_leaves_both_machines(self):
        first = self.filled()
        os.environ["TEMPO_MACHINE_FILE"] = str(self.tmp / "else" / "machine.json")
        self.empty_cache()
        db(self, "new")
        path = tempo_db.location()["location"]
        raw(path, "INSERT INTO machines (uid, machine_id, updated_at, revision) "
                  "SELECT machine_id, machine_id, updated_at, 1 FROM schema_info")
        db(self, "load", first)
        self.assertEqual(len(raw(path, "SELECT * FROM machines")), 2)

    def test_load_adds_the_missing_rows_and_skips_the_same(self):
        first = self.filled()
        before = dump(tempo_db.location()["location"])
        db(self, "load", first)
        self.assertEqual(dump(tempo_db.location()["location"]), before)
        self.run_sql("DELETE FROM events")
        db(self, "load", first)
        self.assertEqual([e["ev"] for e in tempo_state.events(self.task)], ["set"])

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_task_confirmed_after_the_export_loads(self):
        code = ("tempo_state._confirm = lambda *a: os.kill(os.getpid(), signal.SIGKILL)\n"
                "tempo_state.create(sys.argv[2], tempo_state.new_state('T', 'FEATURE', 'A', 'develop', 'abc'))\n")
        self.assertEqual(self.child(code, self.task).returncode, -signal.SIGKILL)
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        [row] = self.rows("tasks")
        self.assertIsNone(row["marked_at"])
        self.assertIsNotNone(tempo_state.read(self.task))
        [confirmed] = self.rows("tasks")
        self.assertIsNotNone(confirmed["marked_at"])
        self.assertEqual({**confirmed, "marked_at": None}, row)  # nothing but the mark
        self.assertIn("LOADED: 0 rows", db(self, "load", out))

    def test_a_marker_confirmed_since_the_export_is_no_conflict(self):
        stored = {"uid": "u", "revision": 1, "marked_at": "2026-01-02T03:04:05.000000Z"}
        self.assertTrue(tempo_state._same_row("tasks", stored, {**stored, "marked_at": None}))
        self.assertTrue(tempo_state._same_row("tasks", {**stored, "marked_at": None}, stored))
        self.assertFalse(tempo_state._same_row("tasks", stored, {**stored, "revision": 2}))

    def refused(self, path, *said):
        store = tempo_db.location()["location"]
        before = dump(store)
        out = db(self, "load", path, code=1)
        for text in said:
            self.assertIn(text, out)
        self.assertEqual(dump(store), before)
        return out

    def test_load_refusals(self):
        first = self.filled()
        header, *rows = self.lines(first)
        bad = self.tmp / "bad.jsonl"

        def write(*lines, end="\n"):
            bad.write_text("\n".join(lines) + end, encoding="utf-8")
            return bad

        self.refused(write(header, *rows[:-1]), f"expected {len(rows)} rows")
        self.refused(write(header, *rows[:-1], rows[-1][:20], end=""), f"expected {len(rows)} rows")
        self.refused(write("{}"), "not an export")
        self.refused(write("hello"), "not an export")
        self.refused(write(""), "not an export")
        self.refused(self.tmp / "none.jsonl", "none.jsonl")
        self.refused(write(json.dumps({**json.loads(header), "schema": 2}), *rows), "newer schema")
        self.refused(write(header, *rows[:-1], json.dumps({"table": "leases", "row": {}})), "not an export")
        tempo_state.change(self.task, lambda st: st.update(next="two"))
        self.refused(first, "T-001", "differs")
        # the same folder under another uid, and a second record in use for one KEY
        for table, change, said in (("tasks", {"uid": "other"}, "folder"),
                                    ("worker_usd", {"uid": "other"}, "fleet_name")):
            entry = next(json.loads(r) for r in rows if json.loads(r)["table"] == table)
            entry["row"].update(change)
            one = {**json.loads(header), "rows": {table: 1}}
            self.refused(write(json.dumps(one), json.dumps(entry)), said)
        many = [json.loads(r) for r in rows if json.loads(r)["table"] == "attrs"]
        for entry in many:
            entry["row"]["value"] = '"changed"'
        head = {**json.loads(header), "rows": {"attrs": len(many)}}
        out = self.refused(write(json.dumps(head), *map(json.dumps, many)))
        self.assertGreater(len(many), 10)
        self.assertEqual(len([l for l in out.splitlines() if l.startswith("- ")]), 10)
        orphan = {"table": "events", "row": {**next(json.loads(r)["row"] for r in rows
                                                     if json.loads(r)["table"] == "events"), "task_uid": "none"}}
        self.refused(write(json.dumps({**json.loads(header), "rows": {"events": 1}}), json.dumps(orphan)), "events")

    def test_a_refused_load_makes_no_store(self):
        first = self.filled()
        header, *rows = self.lines(first)
        self.empty_cache()
        twin = json.loads(next(r for r in rows if json.loads(r)["table"] == "tasks"))
        twin["row"]["label"] = "T-9"
        head = {**json.loads(header), "rows": {"repos": 0, "tasks": 1}}
        bad = self.tmp / "bad.jsonl"
        bad.write_text(json.dumps(head) + "\n" + json.dumps(twin) + "\n", encoding="utf-8")
        db(self, "load", bad, code=1)  # its checkout is not in the file
        self.assertEqual(listing(self.tmp / "second"), [])

    def newer(self):
        path = tempo_db.location()["location"]
        raw(path, "UPDATE schema_info SET version = 2")
        return path

    def test_an_older_plugin_refuses_to_export(self):
        self.made()
        self.newer()
        out = db(self, "export", self.tmp / "a.jsonl", code=5)
        self.assertIn("schema 2", out)
        self.assertIn("knows schema 1", out)
        self.assertEqual(list(self.tmp.glob("*a.jsonl*")), [])

    def test_an_older_plugin_refuses_to_load(self):
        first = self.filled()
        path = self.newer()
        before = dump(path)
        out = db(self, "load", first, code=5)
        self.assertIn("schema 2", out)
        self.assertIn("knows schema 1", out)
        self.assertEqual(dump(path), before)

    def test_export_never_replaces_a_store_that_came_there(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.made()
        out = self.tmp / "other" / "tempo.db"
        out.parent.mkdir()
        exporter = self.held(self.DB, "export-written", "export", out)
        self.reached(exporter, "export-written")
        config = self.repo / ".tempo" / "config.local.yaml"
        config.write_text(f"state:\n  db:\n    location: {out}\n", encoding="utf-8")
        db(self, "use", "--repo", self.repo)
        self.assertIn("is the store itself", self.resumed(exporter, code=1))
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")
        self.assertEqual([p.name for p in out.parent.iterdir() if p.name.endswith(".tmp")], [])
        other = self.tmp / "a.jsonl"
        exporter = self.held(self.DB, "export-written", "export", other)
        self.reached(exporter, "export-written")
        other.write_text("came meanwhile\n", encoding="utf-8")
        self.assertIn("meanwhile", self.resumed(exporter, code=1))
        self.assertEqual(other.read_text(encoding="utf-8"), "came meanwhile\n")

    def test_export_to_the_target_while_the_move_runs(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.made()
        target = self.tmp / "other" / "tempo.db"
        config = self.repo / ".tempo" / "config.local.yaml"
        config.write_text(f"state:\n  db:\n    location: {target}\n", encoding="utf-8")
        mover = self.held(self.DB, "renamed", "use", "--repo", self.repo)
        self.reached(mover, "renamed")
        self.assertIn("is no earlier export", db(self, "export", target, code=1))
        self.resumed(mover)
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_export_replaces_only_an_earlier_export(self):
        self.made()
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        first = out.read_bytes()
        tempo_state.change(self.task, lambda st: st.update(next="later"))
        db(self, "export", out)
        self.assertNotEqual(out.read_bytes(), first)
        database = self.tmp / "other.db"
        with contextlib.closing(sqlite3.connect(database)) as con:
            con.execute("CREATE TABLE t (x)")
        kept = {"empty": b"", "text": b"notes\n", "other json": b'{"format": "x"}\n', "a list": b"[1]\n",
                "not utf-8": b"\xff\xfe\x00", "deep": b"[" * 70000, "a database": database.read_bytes()}
        for name, data in kept.items():
            with self.subTest(name):
                out.write_bytes(data)
                self.assertIn(f"REFUSED: {out} is no earlier export", db(self, "export", out, code=1))
                self.assertEqual(out.read_bytes(), data)
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.endswith(".tmp")], [])

    def test_export_never_writes_over_the_store(self):
        self.made()
        path = tempo_db.location()["location"]
        before = dump(path)
        db(self, "export", path, code=1)
        self.assertEqual(dump(path), before)

    def test_status(self):
        self.assertIn("no store", db(self, "status"))
        self.assertFalse((self.tmp / "cache" / "tempo.db").exists())
        self.made()
        out = db(self, "status")
        for said in (str(self.tmp / "cache" / "tempo.db"), "version 1", "min_plugin 1", "wal", "SQLite 3."):
            self.assertIn(said, out)


    # ---- a store that cannot be read whole ----

    def spoil(self, *positions):
        """One event's text is no UTF-8, for each position; the store in one file."""
        path = tempo_db.location()["location"]
        for position in positions:
            raw(path, "UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE position = ?", (position,))
        with contextlib.closing(sqlite3.connect(path)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return Path(path)

    def unfit_index(self):
        store = self.spoil()
        with contextlib.closing(sqlite3.connect(store)) as con, con:
            con.execute("PRAGMA writable_schema=ON")
            con.execute("UPDATE sqlite_master SET sql = 'CREATE INDEX tasks_label ON tasks (folder)' "
                        "WHERE name = 'tasks_label'")

    def with_events(self, count):
        self.made()
        for n in range(count):
            tempo_state.add_event(self.task, ev="set", next=str(n))

    def header(self, path):
        return json.loads(self.lines(path)[0])

    def test_a_partial_export_saves_the_rest(self):
        self.with_events(3)
        store = self.spoil(1)
        before, out = store.read_bytes(), self.tmp / "a.jsonl"
        said = db(self, "export", out, code=5)
        self.assertIn("db export --partial", said)
        self.assertFalse(out.exists())
        said = db(self, "export", "--partial", out, code=1)
        [uid] = [row[0] for row in raw(store, "SELECT uid FROM tasks")]
        self.assertIn(f"INCOMPLETE: left out: 1 row: events {uid}/1\n", said)
        self.assertEqual(store.read_bytes(), before)
        header = self.header(out)
        self.assertEqual((header["partial"], header["rows"]["events"]), (True, 2))
        self.assertEqual([(g["table"], g["key"]) for g in header["left_out"]], [("events", f"{uid}/1")])
        self.assertEqual(header["machine_id"], raw(store, "SELECT machine_id FROM schema_info")[0][0])
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)

    def test_a_partial_export_names_ten_rows_and_keeps_them_all(self):
        self.with_events(1000)
        self.spoil(*range(900))
        out = self.tmp / "a.jsonl"
        said = db(self, "export", "--partial", out, code=1)
        [line] = [one for one in said.splitlines() if one.startswith("INCOMPLETE:")]
        self.assertIn("900 rows", line)
        self.assertIn("and 890 more", line)
        self.assertEqual(line.count("events "), 10)
        self.assertEqual(len(self.header(out)["left_out"]), 900)
        self.assertGreater(len(self.lines(out)[0]), 65536)
        db(self, "export", "--partial", out, code=1)  # an earlier export is replaced, however long its first line is

    def test_a_partial_export_of_a_sound_store_and_of_none(self):
        out = self.tmp / "a.jsonl"
        self.assertIn("no store", db(self, "export", "--partial", out, code=1))
        self.assertFalse(out.exists())
        self.with_events(2)
        said = db(self, "export", "--partial", out)
        self.assertNotRegex(said, "INCOMPLETE:|WARN:")
        self.assertEqual((self.header(out)["partial"], self.header(out)["left_out"]), (True, []))

    def test_a_partial_export_is_refused_as_before(self):
        self.with_events(1)
        store = Path(tempo_db.location()["location"])
        out = self.tmp / "a.jsonl"
        raw(store, "UPDATE schema_info SET version = 2")
        self.assertIn("update TEMPO", db(self, "export", "--partial", out, code=5))
        for suffix in ("-wal", "-shm"):
            Path(f"{store}{suffix}").unlink(missing_ok=True)
        store.write_bytes(b"not a database\n" * 300)
        for args in (("export", out), ("export", "--partial", out)):
            self.assertNotIn("--partial", db(self, *args, code=5))
        self.assertFalse(out.exists())

    def test_a_damaged_index_costs_no_row(self):
        self.with_events(3)
        self.unfit_index()
        out = self.tmp / "a.jsonl"
        self.assertIn("db export --partial", db(self, "export", out, code=5))
        said = db(self, "export", "--partial", out)
        self.assertIn("WARN:", said)
        self.assertIn("damaged", said)
        self.assertNotIn("INCOMPLETE:", said)
        self.assertEqual((self.header(out)["left_out"], self.header(out)["rows"]["events"]), ([], 3))

    def test_rows_a_page_no_longer_counts_are_no_whole_export(self):
        self.with_events(3)
        store = self.spoil()
        data = bytearray(store.read_bytes())
        [(root,)] = raw(store, "SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = 'events'")
        count = (root - 1) * int.from_bytes(data[16:18], "big") + 3
        data[count:count + 2] = (2).to_bytes(2, "big")
        store.write_bytes(bytes(data))
        out = self.tmp / "a.jsonl"
        said = db(self, "export", "--partial", out, code=1)
        self.assertIn("INCOMPLETE: left out: an unknown number of rows: events (an unknown number of rows)", said)
        self.assertNotIn("WARN:", said)
        header = self.header(out)
        self.assertEqual(header["rows"]["events"], 2)
        self.assertEqual([(g["table"], g["key"]) for g in header["left_out"]], [("events", None)])

    def linked(self):
        """A task with a child, a fleet and a campaign, and a row of each kind that names a task."""
        self.made()
        tempo_state.new_record("fleet", "f1", {"status": "RUNNING"})
        child = self.made(self.repo / ".tempo" / "T-001-s1", parent=str(self.task))
        tempo_state.change(child, lambda st: st.update(fleet="f1", next="one"))
        tempo_state.change(self.task, lambda st: st["children"].update(
            s1={"folder": str(child), "stage": None, "status": None, "pr": None}))
        tempo_state.new_record("campaign", "c1", {"nodes": {"n1": {"task_dir": str(self.task)}}})
        tempo_state.change_record("wait", str(self.task), lambda rec: rec.update(seq=1))
        tempo_state.change_procs(self.task, lambda rows: rows.append({"label": "web", "pid": 1}))
        tempo_state.register(self.task, os.getpid())
        return child

    def saved_and_loaded(self, sql):
        """Spoil the store with `sql`, save what can be read, and load it into an empty store."""
        path = tempo_db.location()["location"]
        raw(path, sql)
        out = self.tmp / "a.jsonl"
        db(self, "export", "--partial", out, code=1)
        self.empty_cache()
        self.assertIn("LOADED:", db(self, "load", out))
        self.assertIn("LOADED: 0 rows", db(self, "load", out))

    def set_next(self, folder):
        """What `set --next` changes, through the access function of the store."""
        tempo_state.change(folder, lambda st: st.update(next="two"), event={"ev": "set"})
        self.assertEqual(tempo_state.read(folder)["next"], "two")

    def test_a_row_that_names_a_lost_task_or_fleet_is_kept_and_works(self):
        child = self.linked()
        [fleet] = self.rows("fleets")
        self.saved_and_loaded("UPDATE tasks SET label = CAST(x'ff' AS TEXT) WHERE folder = '.tempo/T-001'")
        raw(tempo_db.location()["location"], "DELETE FROM fleets")  # as when its row is lost
        [row] = self.rows("tasks")
        self.assertTrue(row["parent_uid"])
        self.assertEqual(row["fleet_uid"], fleet["uid"])
        for table in ("waits", "procs", "session_tasks", "campaign_nodes"):
            with self.subTest(table):
                [kept] = self.rows(table)
                self.assertNotIn(kept["task_uid"], (None, row["uid"]))
        found = tempo_state.read(child)
        self.assertIsNone(found["parent"])
        self.assertEqual(found["fleet"], "f1")
        self.set_next(child)
        self.assertEqual(tempo_state.records("wait"), {})
        self.assertIsNone(tempo_state.records("campaign")["c1"]["nodes"]["n1"]["task_dir"])
        self.assertEqual([s["dirs"] for s in tempo_state.sessions()], [[]])

    def test_a_task_whose_child_was_lost_works(self):
        child = self.linked()
        self.saved_and_loaded("UPDATE tasks SET label = CAST(x'ff' AS TEXT) WHERE folder = '.tempo/T-001-s1'")
        self.assertIsNone(tempo_state.read(self.task)["children"]["s1"]["folder"])
        self.set_next(self.task)
        self.assertIn("| s1 |", tempo_state.tracker(self.task, tempo_state.read(self.task)) or
                      (self.task / "tracker.md").read_text(encoding="utf-8"))

    def test_a_place_whose_checkout_was_lost_reads_as_none(self):
        other = self.checkout("other")
        self.made(parent=str(other / ".tempo" / "T-008"))
        tempo_state.change(self.task, lambda st: st["children"].update(
            s1={"folder": str(other / ".tempo" / "T-009"), "stage": None, "status": None, "pr": None}))
        tempo_state.new_record("campaign", "c1", {"nodes": {"n1": {"task_dir": str(other / ".tempo" / "T-009")}}})
        self.saved_and_loaded(f"UPDATE checkouts SET path = CAST(x'ff' AS TEXT) WHERE path = '{other}'")
        found = tempo_state.read(self.task)
        self.assertEqual((found["parent"], found["children"]["s1"]["folder"]), (None, None))
        self.assertIsNone(tempo_state.records("campaign")["c1"]["nodes"]["n1"]["task_dir"])
        stored = self.rows("task_items")
        self.set_next(self.task)
        self.assertEqual([r["value"] for r in self.rows("task_items")], [r["value"] for r in stored])
        tempo_state.change(self.task, lambda st: st["children"]["s1"].update(stage="BUILD"))
        tempo_state.change_record("campaign", "c1", lambda rec: rec["nodes"]["n1"].update(status="RUNNING"))
        for table in ("task_items", "campaign_nodes"):
            [row] = self.rows(table)
            self.assertIn("$place", row["value"], table)

    def test_a_load_ties_folders_to_the_checkout_the_store_has(self):
        other = self.checkout("other")
        place = other / ".tempo" / "T-009"
        self.made(parent=str(other / ".tempo" / "T-008"))
        tempo_state.change(self.task, lambda st: st["children"].update(
            s1={"folder": str(place), "stage": None, "status": None, "pr": None}))
        tempo_state.new_record("campaign", "c1", {"nodes": {"n1": {"task_dir": str(place)}}})
        tempo_state.new_record("fleet", "f1", {"task_dir": str(place)})
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        self.empty_cache()
        self.made(self.repo / ".tempo" / "T-002")
        self.made(other / ".tempo" / "T-007")  # both repos have a checkout row of their own here
        db(self, "load", out)
        found = tempo_state.read(self.task)
        self.assertEqual((found["parent"], found["children"]["s1"]["folder"]),
                         (str(other / ".tempo" / "T-008"), str(place)))
        self.assertEqual(tempo_state.records("campaign")["c1"]["nodes"]["n1"]["task_dir"], str(place))
        self.assertEqual(tempo_state.records("fleet")["f1"]["task_dir"], str(place))
        self.assertEqual(sorted(r["path"] for r in self.rows("checkouts")), sorted([str(self.repo), str(other)]))
        rows = self.everything()
        self.assertIn("LOADED: 0 rows", db(self, "load", out))
        self.assertEqual(self.everything(), rows)

    def test_a_load_over_the_same_folder_of_another_task_changes_nothing(self):
        self.made()
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        self.empty_cache()
        shutil.rmtree(self.task)
        self.made()
        rows = self.everything()
        self.assertIn("another row with the same folder", db(self, "load", out, code=1))
        self.assertEqual(self.everything(), rows)

    def test_a_load_names_what_was_left_out(self):
        self.with_events(3)
        self.spoil(1)
        out = self.tmp / "a.jsonl"
        db(self, "export", "--partial", out, code=1)
        self.empty_cache()
        said = db(self, "load", out)
        self.assertRegex(said, r"(?s)INCOMPLETE: left out: 1 row: events \w+/1\n.*LOADED:")
        self.assertEqual(len(tempo_state.events(self.task)), 2)
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")
        self.assertIn("LOADED: 0 rows", db(self, "load", out))
        lines = self.lines(out)
        out.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        self.assertIn("cut short", db(self, "load", out, code=1))
        header = {**json.loads(lines[0]), "left_out": "nothing"}
        out.write_text("\n".join([json.dumps(header), *lines[1:]]) + "\n", encoding="utf-8")
        self.assertIn("not an export", db(self, "load", out, code=1))

    @unittest.skipUnless(os.path.exists("/dev/stdin"), "no /dev/stdin")
    def test_what_is_no_export_on_stdin_is_refused_and_makes_no_store(self):
        for given in (b"{}\n", b""):
            with self.subTest(given):
                r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "db", "load", "/dev/stdin"],
                                   cwd=str(self.tmp), input=given, capture_output=True, timeout=120)
                said = (r.stdout + r.stderr).decode()
                self.assertEqual(r.returncode, 1, said)
                self.assertIn("it is not an export of `db export`", said)
                self.assertFalse((self.tmp / "cache" / "tempo.db").exists())


class LoadFromStdin(Case):
    @unittest.skipUnless(os.path.exists("/dev/stdin"), "no /dev/stdin")
    def test_an_export_on_stdin_loads_as_the_named_file_does(self):
        self.made(next="one")
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        os.environ["TEMPO_CACHE"] = str(self.tmp / "named")
        loaded = re.search(r"LOADED: [1-9]\d* rows", db(self, "load", out))[0]
        for how in ("piped", "redirected"):
            with self.subTest(how), open(out, "rb") as f:
                os.environ["TEMPO_CACHE"] = str(self.tmp / how)  # an empty store
                given = {"input": f.read()} if how == "piped" else {"stdin": f}
                r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "db", "load", "/dev/stdin"],
                                   cwd=str(self.tmp), capture_output=True, timeout=120, **given)
                said = (r.stdout + r.stderr).decode()
                self.assertEqual(r.returncode, 0, said)
                self.assertIn(loaded, said)
                self.assertEqual(tempo_state.read(self.task)["next"], "one")


class Broken(Case):
    def home_store(self):
        os.environ.pop("TEMPO_CACHE", None)
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.store = self.tmp / "home" / ".tempo" / "tempo.db"
        self.made()
        self.out = self.tmp / "a.jsonl"
        db(self, "export", self.out)

    def damage(self):
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        self.store.write_bytes(b"not a database\n" * 300)

    def refused(self, *said):
        before = listing(self.tmp / "home")
        for args in (("status",), ("export", self.tmp / "b.jsonl"), ("use", "--repo", self.repo)):
            with self.subTest(args[0]):
                out = db(self, *args, code=5)
                for text in (str(self.store), *said):
                    self.assertIn(text, out)
        self.assertEqual(listing(self.tmp / "home"), before)
        for call in (lambda: tempo_state.read(self.task), lambda: tempo_state.create(self.repo / ".tempo" / "T-9",
                                                                                     state("T-9"))):
            with self.assertRaises(tempo_state.StoreError):
                call()
        self.assertEqual(listing(self.tmp / "home"), before)

    def test_a_lost_store(self):
        self.home_store()
        shutil.rmtree(self.store.parent)
        self.refused("is gone", "db load", "db new")
        db(self, "load", self.out)
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_new_after_a_lost_store(self):
        self.home_store()
        self.store.unlink()
        Path(f"{self.store}-wal").write_bytes(b"left over")
        db(self, "new")
        self.assertEqual(self.rows("tasks"), [])
        [kept] = self.store.parent.glob("tempo.db.broken-*-wal")
        self.assertEqual(kept.read_bytes(), b"left over")

    def bytes_of(self, store):
        return {suffix: (os.stat(f"{store}{suffix}").st_ino, Path(f"{store}{suffix}").read_bytes())
                for suffix in ("", "-wal") if os.path.lexists(f"{store}{suffix}")} \
            | {"-shm": os.stat(f"{store}-shm").st_ino}

    def test_a_folder_at_a_sidecar_name(self):
        self.home_store()
        with contextlib.closing(sqlite3.connect(self.store)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        sound = self.store.read_bytes()
        kept = self.tmp / "kept"
        kept.write_text("kept", encoding="utf-8")
        for data in (sound, b"not a database\n" * 300):
            for suffix in ("-wal", "-shm", "-journal"):
                for what in ("a folder", "a link"):
                    if what == "a link" and os.name == "nt":
                        continue
                    with self.subTest(suffix=suffix, what=what, damaged=data != sound):
                        for name in ("-wal", "-shm", "-journal"):
                            beside = Path(f"{self.store}{name}")
                            if beside.is_dir() and not beside.is_symlink():
                                shutil.rmtree(beside)
                            else:
                                beside.unlink(missing_ok=True)
                        self.store.write_bytes(data)
                        beside = Path(f"{self.store}{suffix}")
                        if what == "a folder":
                            beside.mkdir()
                        else:
                            beside.symlink_to(kept)
                        for args in (("status",), ("export", self.tmp / "b.jsonl"), ("new",), ("load", self.out)):
                            said = db(self, *args, code=5)
                            self.assertIn(f"{beside} is a folder or a link, and SQLite needs that name", said)
                        self.assertEqual(self.store.read_bytes(), data)
                        self.assertTrue(os.path.lexists(beside))
                        self.assertEqual(kept.read_text(encoding="utf-8"), "kept")

    def test_make_beside_a_store_made_meanwhile(self):
        self.made()
        export = self.tmp / "a.jsonl"
        db(self, "export", export)
        for number, command in enumerate((("new",), ("load", export))):
            with self.subTest(command[0]):
                os.environ["TEMPO_CACHE"] = str(self.tmp / f"cache-{number}")
                store = Path(tempo_db.location()["location"])
                maker = self.held(self.DB, "make-built", *command)
                self.reached(maker, "make-built")
                task = self.made(self.repo / ".tempo" / f"T-{number + 2}")
                with contextlib.closing(sqlite3.connect(str(store))) as other:  # it stays open: the -wal is there
                    other.execute("SELECT count(*) FROM tasks").fetchone()
                    tempo_state.change(task, lambda st: st.update(next="before"))
                    files = self.bytes_of(store)
                    self.assertEqual(set(files), {"", "-wal", "-shm"})
                    self.assertIn("a store was made here meanwhile", self.resumed(maker, code=5))
                    self.assertEqual(self.bytes_of(store), files)
                    tempo_state.change(task, lambda st: st.update(next="after"))
                self.assertEqual(tempo_state.read(task)["next"], "after")
                self.assertEqual([p for p in store.parent.iterdir() if "broken" in p.name or ".new-" in p.name], [])

    def test_a_built_file_with_a_wal_is_not_placed(self):
        store = Path(tempo_db.location()["location"])

        def at(point):
            if point == "make-built":
                [part] = [p for p in store.parent.glob("tempo.db.new-*") if not p.name.endswith(("-wal", "-shm"))]
                Path(f"{part}-wal").write_bytes(b"rows that were not folded in")

        with mock.patch.object(tempo_db, "_at", at), \
                self.assertRaisesRegex(tempo_state.StoreError, "-wal"):
            tempo_db.make(tempo_db.location())
        self.assertFalse(store.exists())
        self.assertEqual(list(store.parent.glob("tempo.db.new-*")), [])

    def test_two_new_at_a_damaged_store(self):
        self.home_store()
        self.damage()
        second = self.held(self.DB, "aside", "new")
        self.reached(second, "aside")
        db(self, "new")
        task = self.made(self.repo / ".tempo" / "T-002")
        before = dump(self.store)
        self.assertIn("readable", self.resumed(second, code=1))
        self.assertEqual(dump(self.store), before)
        self.assertEqual(tempo_state.read(task)["task"], "T-002")
        self.assertEqual(len([p for p in self.store.parent.glob("tempo.db.broken-*")
                              if not p.name.endswith(("-wal", "-shm"))]), 1)

    def moved_store(self):
        """A store at the default place A that has moved to B, the machine file still naming A."""
        self.home_store()
        other = self.tmp / "other" / "tempo.db"
        named = (self.tmp / "machine" / "machine.json").read_text(encoding="utf-8")
        tempo_db.move(tempo_db.location(), str(other))
        (self.tmp / "machine" / "machine.json").write_text(named, encoding="utf-8")
        return other

    def unwritable_machine_file(self):
        folder = self.tmp / "machine"
        os.chmod(folder, 0o500)
        self.addCleanup(lambda: folder.is_dir() and os.chmod(folder, 0o700))

    def asides(self, store):
        return [p for p in store.parent.glob("tempo.db.broken-*") if not p.name.endswith(("-wal", "-shm"))]

    def empty_of(self, store, data):
        for suffix in ("-wal", "-shm"):
            Path(f"{store}{suffix}").unlink(missing_ok=True)
        store.write_bytes(data)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_two_new_at_a_damaged_store_that_moved(self):
        store = self.moved_store()
        self.empty_of(store, b"not a database\n" * 300)
        self.unwritable_machine_file()
        first = self.held(self.DB, "aside-judged", "new")
        self.reached(first, "aside-judged")
        os.chmod(self.tmp / "machine", 0o700)
        second = self.held(self.DB, "make-built", "new")
        self.assertEqual(second.stdout.readline().strip(), "at making-waits")  # for the lock the first one holds
        outs = [proc.communicate("\n", timeout=60)[0] for proc in (first, second)]
        self.assertEqual(sorted(proc.returncode == 0 for proc in (first, second)), [False, True], outs)
        self.assertNotIn("Traceback", "".join(outs))
        self.assertEqual((len(self.asides(self.store)), self.asides(store)), (1, []))
        self.assertEqual(self.rows("tasks"), [])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_a_new_that_is_late_at_a_moved_store_leaves_the_rows(self):
        store = self.moved_store()
        self.empty_of(store, b"not a database\n" * 300)
        self.unwritable_machine_file()
        first = self.held(self.DB, "aside", "new")
        self.reached(first, "aside")
        os.chmod(self.tmp / "machine", 0o700)
        db(self, "new")
        task = self.made(self.repo / ".tempo" / "T-002")
        self.assertIn("readable", self.resumed(first, code=1))
        self.assertEqual(tempo_state.read(task)["task"], "T-002")
        self.assertEqual((len(self.asides(self.store)), self.asides(store)), (1, []))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_new_and_load_when_the_machine_file_cannot_be_corrected(self):
        for how, command in (("damaged", "new"), ("gone", "new"), ("gone", "load")):
            with self.subTest(how=how, command=command):
                for folder in (self.tmp / "home", self.tmp / "other", self.tmp / "machine", self.repo / ".tempo"):
                    if folder.exists():
                        os.chmod(folder, 0o700)
                        shutil.rmtree(folder)
                store = self.moved_store()
                old = {"backend": "sqlite", "location": str(self.tmp / "home" / ".tempo" / "tempo.db"),
                       "password_env": None}
                self.empty_of(store, b"not a database\n" * 300)
                if how == "gone":
                    store.unlink()
                self.unwritable_machine_file()
                if command == "load":  # there is nothing to load into until `db new` has made the store
                    db(self, "load", self.out, code=5)
                db(self, "new")
                if command == "load":
                    db(self, "load", self.out)
                status = tempo_db.open_backend(old).status()
                self.assertEqual((status["location"], status["exists"]), (old["location"], True))
                with tempo_db.open_backend(old).read() as handle:
                    self.assertEqual(len(handle.all("SELECT uid FROM tasks")), 1 if command == "load" else 0)
                os.chmod(self.tmp / "machine", 0o700)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_an_emptied_file_at_the_new_place_is_damaged(self):
        store = self.moved_store()
        self.empty_of(store, b"")
        self.unwritable_machine_file()
        with self.assertRaisesRegex(tempo_state.StoreError, "damaged"):
            tempo_state.change(self.task, lambda st: st.update(next="x"))
        self.assertIn("damaged", db(self, "status", code=5))
        self.assertEqual(store.read_bytes(), b"")

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_status_new_and_load_at_an_emptied_new_place(self):
        for held in ("nothing", "a database without tables"):
            with self.subTest(held):
                for folder in (self.tmp / "home", self.tmp / "other", self.tmp / "machine", self.repo / ".tempo"):
                    if folder.exists():
                        os.chmod(folder, 0o700)
                        shutil.rmtree(folder)
                store = self.moved_store()
                old = {"backend": "sqlite", "location": str(self.tmp / "home" / ".tempo" / "tempo.db"),
                       "password_env": None}
                self.empty_of(store, b"")
                if held != "nothing":
                    with contextlib.closing(sqlite3.connect(store)) as con:
                        con.execute("PRAGMA user_version=1")
                self.unwritable_machine_file()
                self.assertIn("db new", db(self, "status", code=5))
                out = db(self, "new")
                self.assertEqual((len(self.asides(self.store)), self.asides(store)), (1, []))
                self.assertIn(f"MOVED ASIDE: {self.asides(self.store)[0]}", out)
                self.assertIn(old["location"], db(self, "status"))
                db(self, "load", self.out)
                with tempo_db.open_backend(old).read() as handle:
                    self.assertEqual(len(handle.all("SELECT uid FROM tasks")), 1)
                os.chmod(self.tmp / "machine", 0o700)

    def files_of(self, store):
        """The bytes of the store file and of a -wal that holds any (a reader leaves an empty one); -shm is SQLite's
        scratch."""
        wal = Path(f"{store}-wal")
        return store.read_bytes(), wal.read_bytes() if wal.exists() else b""

    def set_aside_whole(self, *said):
        before = self.files_of(self.store)
        for args in (("status",), ("export", self.tmp / "b.jsonl"), ("load", self.out)):
            with self.subTest(args[0]):
                out = db(self, *args, code=5)
                for text in (str(self.store), "db new", *said):
                    self.assertIn(text, out)
        self.assertEqual(self.files_of(self.store), before)
        self.assertIn("MOVED ASIDE", db(self, "new"))
        (aside,) = [p for p in self.store.parent.glob("tempo.db.broken-*") if not p.name.endswith(("-wal", "-shm"))]
        self.assertEqual(self.files_of(aside), before)
        self.assertEqual(self.rows("tasks"), [])

    def test_a_schema_format_sqlite_does_not_know(self):
        self.home_store()
        with contextlib.closing(sqlite3.connect(self.store)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        with open(self.store, "r+b") as f:
            f.seek(47)
            f.write(b"\xff")
        self.set_aside_whole("unsupported file format")

    def test_another_programs_schema_info(self):
        for journal in ("delete", "wal"):
            with self.subTest(journal):
                shutil.rmtree(self.tmp / "home", True)
                (self.tmp / "machine" / "machine.json").unlink(missing_ok=True)
                shutil.rmtree(self.repo / ".tempo", True)
                self.home_store()
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{self.store}{suffix}").unlink(missing_ok=True)
                # ended without a close: in WAL mode its rows are only in the -wal
                subprocess.run([sys.executable, "-c",
                                "import os, sqlite3, sys\n"
                                "con = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                                "con.execute('PRAGMA journal_mode=' + sys.argv[2])\n"
                                "con.execute('CREATE TABLE schema_info (name TEXT)')\n"
                                "con.execute(\"INSERT INTO schema_info VALUES ('theirs')\")\n"
                                "os._exit(0)\n", str(self.store), journal], check=True)
                self.assertEqual(Path(f"{self.store}-wal").exists(), journal == "wal")
                self.set_aside_whole("not a TEMPO store", "no such column")

    def test_on_windows_the_set_aside_file_is_not_opened_to_write(self):
        self.home_store()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        subprocess.run([sys.executable, "-c",
                        "import os, sqlite3, sys\n"
                        "con = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                        "con.execute('PRAGMA journal_mode=wal')\n"
                        "con.execute('CREATE TABLE schema_info (name TEXT)')\n"
                        "os._exit(0)\n", str(self.store)], check=True)
        before = self.files_of(self.store)
        windows = types.SimpleNamespace(**{**vars(tempo_os), "WINDOWS": True})  # the lock stays this system's
        with mock.patch.object(tempo_db, "tempo_os", windows):
            aside = tempo_db.set_aside(str(self.store))
        self.assertEqual(self.files_of(Path(aside)), before)

    def test_an_error_that_says_nothing_about_the_file_is_not_damage(self):
        for why in ("database is locked", "database table is busy", "database or disk is full", "disk I/O error",
                    "attempt to write a readonly database", "unable to open database file"):
            with self.subTest(why):
                error = sqlite3.OperationalError(why)
                self.assertNotIsInstance(tempo_db._failed("x", error), tempo_db.Damaged)

                class Failing:  # the list of tables answers, the look at schema_info fails
                    def execute(self, sql):
                        if "sqlite_master" in sql:
                            return [("schema_info",)]
                        raise error

                with self.assertRaises(sqlite3.OperationalError):
                    tempo_db.SqliteBackend(self.tmp / "x.db")._row(Failing())

    def test_a_write_version_sqlite_does_not_know_is_still_read(self):
        self.home_store()
        with contextlib.closing(sqlite3.connect(self.store)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        with open(self.store, "r+b") as f:
            f.seek(18)
            f.write(b"\x03")
        db(self, "status")
        db(self, "export", self.tmp / "b.jsonl")
        with self.assertRaisesRegex(tempo_state.StoreError, "readonly") as raised:
            tempo_state.change(self.task, lambda st: st.update(next="x"))
        self.assertNotIsInstance(raised.exception, tempo_db.Damaged)
        self.assertIn("readable store", db(self, "new", code=1))
        self.assertEqual(list(self.store.parent.glob("tempo.db.broken-*")), [])

    def test_every_byte_of_the_schema_row(self):
        """Every other value of each byte of the row's record, and of its cell header: the file is read, or it is
        Damaged, or it needs a newer plugin. Nothing else comes out, a traceback or a bare SQLite text least of all."""
        path = self.tmp / "small" / "tempo.db"
        path.parent.mkdir()
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as con:
            for statement in tempo_db.MIGRATIONS[0].sql:  # every table: the full check asks for them by name
                con.execute(statement)
            con.execute("INSERT INTO schema_info VALUES (1, 1, 1, 'store', 'from', NULL, 'machine', 'then', 1)")
            size = con.execute("PRAGMA page_size").fetchone()[0]
            page = con.execute("SELECT rootpage FROM sqlite_master WHERE name = 'schema_info'").fetchone()[0]
        data = bytearray(path.read_bytes())
        leaf = (page - 1) * size
        cell = leaf + int.from_bytes(data[leaf + 8:leaf + 10], "big")
        length = data[cell]  # one byte of payload length, then one of rowid
        self.assertLess(length, 0x80)
        odd, seen = {}, set()
        backend = tempo_db.SqliteBackend(path)
        for at in range(cell, cell + 2 + length):
            was = data[at]
            for value in range(256):
                if value == was:
                    continue
                data[at] = value
                path.write_bytes(data)
                try:
                    backend._peek()
                    backend._check()
                    with backend._open_file() as con:
                        con.execute("SELECT * FROM schema_info").fetchall()
                    seen.add("read")
                except tempo_db.Damaged:
                    seen.add("damaged")
                except tempo_db.StoreError as e:
                    if "update TEMPO" in str(e):
                        seen.add("newer")
                    else:
                        odd.setdefault(f"StoreError: {str(e).replace(str(path), '')[:60]}", (at - cell, value))
                except Exception as e:
                    odd.setdefault(f"{type(e).__name__}: {str(e)[:60]}", (at - cell, value))
            data[at] = was
        self.assertEqual(odd, {})
        self.assertEqual(seen, {"read", "damaged", "newer"})

    def schema_rows(self):
        """(name, the columns, the expression of one of them) of each schema_info the store cannot use."""
        columns = tempo_db.columns("schema_info")
        for column in columns:
            yield f"no {column}", [c for c in columns if c != column], None
        kinds = {"NULL": "NULL", "text": "'1'", "a blob": "x'31'", "a number": "7", "a real": "1.5", "zero": "0",
                 "negative": "-1", "a NUL": "'a' || char(0) || 'b'", "not UTF-8": "CAST(x'ff' AS TEXT)"}
        count = ("NULL", "text", "a blob", "a real", "zero", "negative")
        either = ("a blob", "a number", "a NUL", "not UTF-8")  # NULL or a path
        name = ("NULL", "a blob", "a number", "not UTF-8")
        wrong = {"version": count, "min_plugin": count, "moved_to": either, "copied_from": either, "store_uid": name,
                 "machine_id": name, "updated_at": ("not UTF-8",), "revision": ("not UTF-8",)}
        for column, held in wrong.items():
            for kind in held:
                yield f"{column} {kind}", list(columns), (column, kinds[kind])

    def reshape(self, pristine, columns, change=None):
        """The store of `pristine` with a schema_info of these columns, none with a declared type, in one file."""
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        self.store.write_bytes(pristine)
        with contextlib.closing(sqlite3.connect(self.store, isolation_level=None)) as con:
            con.execute(f"CREATE TABLE other ({', '.join(columns)})")
            con.execute(f"INSERT INTO other SELECT {', '.join(columns)} FROM schema_info")
            con.execute("DROP TABLE schema_info")
            con.execute("ALTER TABLE other RENAME TO schema_info")
            if change:
                con.execute(f"UPDATE schema_info SET {change[0]} = {change[1]}")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return self.store.read_bytes()

    def pristine_home_store(self):
        self.home_store()
        with contextlib.closing(sqlite3.connect(self.store)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return self.store.read_bytes()

    def test_a_schema_row_the_store_cannot_use(self):
        pristine = self.pristine_home_store()
        for name, columns, change in self.schema_rows():
            with self.subTest(name):
                before = self.reshape(pristine, columns, change)
                for args in (("status",), ("export", self.tmp / "b.jsonl")):
                    said = db(self, *args, code=5)
                    self.assertIn("db new", said)
                    self.assertNotIn("Traceback", said)
                self.assertEqual(self.store.read_bytes(), before)
                self.assertIn("MOVED ASIDE", db(self, "new"))
                (aside,) = [p for p in self.store.parent.glob("tempo.db.broken-*")
                            if not p.name.endswith(("-wal", "-shm"))]
                self.assertEqual(aside.read_bytes(), before)
                for file in self.store.parent.glob("tempo.db.broken-*"):
                    file.unlink()

    def test_a_table_text_that_is_no_utf_8(self):
        before = bytearray(self.pristine_home_store())
        # the last copy is the one in use: a page that was split keeps the old bytes of the one before
        # the name in SQLite's table of tables, which its error message quotes
        before[before.rindex(b"tableschema_infoschema_info") + len(b"table")] = 0x80
        self.store.write_bytes(bytes(before))
        self.assertIn("db new", db(self, "status", code=5))
        self.assertIn("MOVED ASIDE", db(self, "new"))
        (aside,) = [p for p in self.store.parent.glob("tempo.db.broken-*") if not p.name.endswith(("-wal", "-shm"))]
        self.assertEqual(aside.read_bytes(), bytes(before))

    def test_a_newer_schema_may_have_other_columns(self):
        pristine = self.pristine_home_store()
        columns = [c for c in tempo_db.columns("schema_info") if c not in ("copied_from", "moved_to")]
        before = self.reshape(pristine, columns, ("min_plugin", "2"))
        for args in (("status",), ("export", self.tmp / "b.jsonl"), ("new",)):
            with self.subTest(args[0]):
                self.assertIn("update TEMPO", db(self, *args, code=5))
        self.assertEqual(self.store.read_bytes(), before)

    def one_file(self, path):
        with contextlib.closing(sqlite3.connect(path)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    def put_back(self, pristine):
        for file in self.store.parent.glob("tempo.db*"):
            if file.name != "tempo.db.making":
                file.unlink()
        self.store.write_bytes(pristine)

    def test_a_moved_to_that_leads_to_no_store(self):
        pristine = self.pristine_home_store()
        machine = self.tmp / "machine" / "machine.json"
        named = machine.read_bytes()
        others = self.tmp / "others"
        cases = ("relative", "home", "a control character", "missing", "a folder", "a text file", "an empty file",
                 "its own path", "a chain whose end is gone")
        for case in cases:
            with self.subTest(case):
                shutil.rmtree(others, True)
                others.mkdir()
                self.put_back(pristine)
                machine.write_bytes(named)
                there = others / "tempo.db"
                moved = {"relative": "somewhere/tempo.db", "home": "~/q.db",
                         "a control character": f"{others}/a\x1bb.db", "missing": f"{others}/none/tempo.db",
                         "its own path": str(self.store)}.get(case, str(there))
                if case == "a folder":
                    there.mkdir()
                elif case == "a text file":
                    there.write_text("somebody's notes\n" * 100, encoding="utf-8")
                elif case == "an empty file":
                    there.write_bytes(b"")
                elif case == "a chain whose end is gone":
                    there.write_bytes(pristine)
                    raw(there, "UPDATE schema_info SET moved_to = ?", (str(others / "gone" / "tempo.db"),))
                    self.one_file(there)
                raw(self.store, "UPDATE schema_info SET moved_to = ?", (moved,))
                self.one_file(self.store)
                before = self.store.read_bytes()

                def other_end():
                    return sorted((str(p), p.read_bytes() if p.is_file() else None) for p in others.rglob("*")
                                  if not p.name.endswith((".making", "-wal", "-shm")))

                end = other_end()
                for args in (("status",), ("export", self.tmp / "b.jsonl")):
                    said = db(self, *args, code=5)
                    self.assertIn(str(self.store), said)
                    self.assertNotIn("\x1b", said)
                    if case not in ("relative", "home", "a control character"):
                        self.assertIn(moved, said)
                    if case == "a chain whose end is gone":
                        self.assertIn(str(others / "gone" / "tempo.db"), said)
                self.assertEqual(machine.read_bytes(), named)
                db(self, "new")
                (aside,) = self.asides(self.store)
                self.assertEqual(aside.read_bytes(), before)
                self.assertEqual(other_end(), end)
                self.assertFalse((self.repo / "somewhere").exists() or (self.tmp / "somewhere").exists())
                self.assertIn(str(self.store), db(self, "status"))
                db(self, "load", self.out)

    def test_a_text_that_cannot_be_read(self):
        pristine = self.pristine_home_store()
        config = self.repo / ".tempo" / "config.local.yaml"
        config.parent.mkdir(exist_ok=True)
        config.write_text(f"state:\n  db:\n    location: {self.tmp}/next/tempo.db\n", encoding="utf-8")

        def sql(*statements):
            with contextlib.closing(sqlite3.connect(self.store, isolation_level=None)) as con:
                for statement in statements:
                    con.execute(statement)
            self.one_file(self.store)

        def patch(mark, offset, value=0x80):
            data = bytearray(self.store.read_bytes())
            data[data.rindex(mark) + offset] = value
            self.store.write_bytes(bytes(data))

        repo = ("INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) VALUES "
                "('z', CAST(x'ff41' AS TEXT), 'm', 'x', 1)")
        cases = {
            "a table name of another program": lambda: (self.store.unlink(), sql("CREATE TABLE zzqq (x)"),
                                                        patch(b"tablezzqqzzqq", 5)),
            "a repo_key": lambda: sql(repo),
            "a column name": lambda: patch(b"repo_key TEXT", 0),
            "an index name": lambda: (sql("CREATE INDEX qqzz ON tasks (label)"), patch(b"indexqqzz", 5)),
            "a blob": lambda: sql("UPDATE tasks SET label = x'31'"),
            "a missing column": lambda: sql("ALTER TABLE tasks DROP COLUMN flow"),
        }
        for case, break_it in cases.items():
            with self.subTest(case):
                self.put_back(pristine)
                break_it()
                before = self.store.read_bytes()
                for args in (("status",), ("export", self.tmp / "b.jsonl"), ("use", "--repo", self.repo)):
                    said = db(self, *args, code=5)
                    self.assertIn(str(self.store), said)
                    self.assertIn("db new", said)
                    self.assertNotIn("Traceback", said)
                if case == "a repo_key":
                    self.assertEqual(tempo_state.read(self.task)["task"], "T-001")
                self.assertEqual(self.store.read_bytes(), before)  # a reader leaves at most an empty -wal
                db(self, "new")
                (aside,) = self.asides(self.store)
                self.assertEqual(aside.read_bytes(), before)
        with self.subTest("an ESC in the text of a table"):
            self.put_back(pristine)
            patch(b"CREATE TABLE repos", len(b"CREATE TABLE repos "), 0x1b)
            for args in (("status",), ("export", self.tmp / "b.jsonl"), ("new",)):
                said = db(self, *args, code=0 if args == ("new",) else 5)
                self.assertNotIn("\x1b", said)

    # ---- every byte, through the commands ----

    BYTE_STEP = int(os.environ.get("TEMPO_BYTE_STEP", "17"))  # 1 takes every byte in use
    BYTE_PART = os.environ.get("TEMPO_BYTE_PART", "1/1")  # "k/n": the k-th of n shares, to run them side by side
    REASONS = (r"it is no database", r"a page of it is malformed", r"the text of its tables is damaged",
               r"unsupported file format", r"a text in it is no UTF-8", r"not a TEMPO store(: no such column)?",
               r"a table of TEMPO is missing", r"SQLite cannot read it", r"its full check failed",
               r"it holds a blob, which no table of TEMPO does", r"a (table|column) of TEMPO is missing",
               r"it holds nothing", r"it holds no tables", r"it is not a file",
               r"\w+ of schema_info (cannot be read|holds no value TEMPO writes there)", r"it says it moved to .*")

    def small_store(self, path, moved_to=None):
        """A store in one file of small pages with a row in every table, every text of it marked."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as con:
            con.execute("PRAGMA page_size=512")
            for statement in tempo_db.MIGRATIONS[0].sql:
                con.execute(statement)
            con.execute("INSERT INTO schema_info VALUES (1, 1, 1, 'Zq-store', 'Zq-from', ?, 'Zq-machine', 'Zq-then', "
                        "1)", (moved_to,))
            made = {}
            tables = [row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND "
                                                    "name != 'schema_info' ORDER BY rowid")]
            for table in tables:
                columns = list(con.execute(f"PRAGMA table_info({table})"))
                parents = {row[3]: row[2] for row in con.execute(f"PRAGMA foreign_key_list({table})")}
                values = [made[parents[c[1]]] if c[1] in parents else 1 if c[2] == "INTEGER" else f"Zq-{table}-{c[1]}"
                          for c in columns]
                made[table] = values[0]
                con.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(values))})", values)
            con.execute("PRAGMA journal_mode=WAL")
        return path.read_bytes()

    def command(self, *args):
        """(exit code, what it printed) of `db ...`, run in this process. Nothing but the exit comes out of it."""
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            code = tempo_state.main(["db", *map(str, args)])
        return code, out.getvalue() + errors.getvalue()

    @staticmethod
    def changed(was, turn):
        return (0x80, was ^ 1, 0x1b, 0)[turn % 4]

    def test_every_byte_through_the_commands(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.store = self.tmp / "home" / ".tempo" / "tempo.db"
        pristine = self.small_store(self.store)
        tempo_db._name_store(self.store)
        machine = self.tmp / "machine" / "machine.json"
        named, out = machine.read_bytes(), self.tmp / "out.jsonl"
        self.assertEqual((self.command("status")[0], self.command("export", out)[0]), (0, 0))
        out.unlink()
        used = [i for i in range(len(pristine)) if any(pristine[max(i - 6, 0):i + 7])]
        number, parts = map(int, self.BYTE_PART.split("/"))
        chosen = list(enumerate(used[::self.BYTE_STEP]))[number - 1::parts]
        answers, odd = set(), {}
        for count, (turn, at) in enumerate(chosen):
            data = bytearray(pristine)
            data[at] = self.changed(data[at], turn)
            if data[at] == pristine[at]:
                data[at] = 0x80
            self.put_back(bytes(data))
            try:
                status, said = self.command("status")
                export, other = self.command("export", out)
                out.unlink(missing_ok=True)
                problem = None
                if (status, export) not in ((0, 0), (5, 5)):
                    problem = f"status {status}, export {export}: {said} {other}"
                elif any(mark in said + other for mark in ("Zq-",)) and status:
                    problem = f"text of the file: {said} {other}"
                elif any(not c.isprintable() and c != "\n" for c in said + other):
                    problem = f"not printable: {said!r} {other!r}"
                elif machine.read_bytes() != named:
                    problem = "machine.json changed"
                reasons = re.findall(r"is damaged or is no database \((.*)\): run", said + other)
                problem = problem or next((f"reason: {r}" for r in reasons
                                           if not any(re.fullmatch(p, r) for p in self.REASONS)), None)
                answer = (status, tuple(re.sub(r"[0-9]+", "N", r) for r in reasons))
                if not problem and (answer not in answers or count % 50 == 0) and "update TEMPO" not in said:
                    answers.add(answer)
                    before = self.store.read_bytes()
                    code, new = self.command("new")
                    if status == 0 and not (code == 1 and "readable" in new):
                        problem = f"new after 0: {code} {new}"
                    elif status == 5:
                        asides = self.asides(self.store)
                        if code or len(asides) != 1 or asides[0].read_bytes() != before or self.command("status")[0]:
                            problem = f"new after 5: {code} {new}"
                    machine.write_bytes(named)
            except Exception as e:
                problem = f"raised {type(e).__name__}: {e}"
                machine.write_bytes(named)
            if problem:
                odd.setdefault(re.sub(r"[0-9]+", "N", problem.replace(str(self.tmp), ""))[:150], (at, data[at]))
        if "TEMPO_BYTE_STEP" in os.environ:
            print(f"BYTES: {len(chosen)} changes of {len(used)} in use, {len(answers)} answers", file=sys.__stderr__)
        self.assertEqual(odd, {})
        self.assertGreater(len(chosen), 100 // parts)

    def test_every_byte_of_a_moved_to(self):
        """machine.json names the new place only after an open that found the store there, and nothing is made at a
        place it does not name."""
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.store = self.tmp / "home" / ".tempo" / "tempo.db"
        new = self.tmp / "n" / "tempo.db"
        self.small_store(new)
        pristine = self.small_store(self.store, str(new))
        machine = self.tmp / "machine" / "machine.json"
        tempo_db._name_store(self.store)
        named = machine.read_bytes()
        start = pristine.index(str(new).encode())

        def files():
            return {str(p) for p in self.tmp.rglob("*") if not p.name.endswith((".making", "-wal", "-shm"))}

        before = files()
        for at in range(start, start + len(str(new).encode())):
            for turn in range(4):
                data = bytearray(pristine)
                data[at] = self.changed(data[at], turn)
                self.put_back(bytes(data))
                machine.write_bytes(named)
                code, said = self.command("status")
                with self.subTest(at=at - start, value=data[at]):
                    self.assertIn(code, (0, 5), said)
                    if code:
                        self.assertEqual(machine.read_bytes(), named)
                    self.assertEqual(files(), before)
        self.put_back(pristine)
        machine.write_bytes(named)
        self.assertEqual(self.command("status")[0], 0)
        self.assertEqual(json.loads(machine.read_text(encoding="utf-8"))["state_db"]["location"], str(new))

    def test_a_write_that_waits_while_the_file_is_replaced(self):
        self.made()
        store = Path(tempo_db.location()["location"])
        writer = self.held("tempo_state.change(sys.argv[3], lambda st: st.update(next='late'))\n", "connected",
                           self.task)
        self.reached(writer, "connected")
        tempo_db.open_backend(tempo_db.location()).copy_to(str(self.tmp / "copy.db"))
        for suffix in ("", "-wal", "-shm"):
            if os.path.lexists(f"{store}{suffix}"):
                os.rename(f"{store}{suffix}", f"{self.tmp / 'aside.db'}{suffix}")
        os.rename(self.tmp / "copy.db", store)
        self.resumed(writer)
        self.assertEqual(tempo_state.read(self.task)["next"], "late")
        self.assertNotIn(("late",), raw(self.tmp / "aside.db", "SELECT json_extract(value, '$') FROM attrs "
                                                               "WHERE name = 'next'"))

    def test_an_open_makes_no_file_that_went_away(self):
        self.made()
        store = Path(tempo_db.location()["location"])
        def gone(point):
            if point == "peeked" and store.exists():
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{store}{suffix}").unlink(missing_ok=True)

        with mock.patch.object(tempo_db, "_at", gone):
            self.assertEqual(self.rows("tasks"), [])
        self.assertFalse(store.exists())
        shutil.rmtree(self.repo / ".tempo")
        self.home_store()  # a store the machine file names: a write does not make it again
        with mock.patch.object(tempo_db, "_at", lambda point: point == "peeked" and self.store.exists()
                               and self.store.unlink()), \
                self.assertRaisesRegex(tempo_state.StoreError, "is gone"):
            tempo_state.change(self.task, lambda st: st.update(next="x"))
        self.assertFalse(self.store.exists())

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_store_lost_after_a_killed_first_write_is_not_replaced(self):
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        r = self.child("import tempo_db\n"
                       "tempo_db._at = lambda point: point == 'first-schema' and os.kill(os.getpid(), signal.SIGKILL)\n"
                       "tempo_state.create(sys.argv[2], tempo_state.new_state('T-001', 'BUG', 't', 'b', 'c'))\n",
                       self.task)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
        self.made()
        for suffix in ("", "-wal", "-shm"):
            (self.tmp / "home" / ".tempo" / f"tempo.db{suffix}").unlink(missing_ok=True)
        with self.assertRaisesRegex(tempo_state.StoreError, "is gone"):
            tempo_state.create(self.repo / ".tempo" / "T-002", state("T-002"))

    def test_a_store_under_the_cache_is_never_lost(self):
        self.made()
        shutil.rmtree(self.tmp / "cache")
        self.assertIn("no store", db(self, "status"))

    def test_a_damaged_store_is_moved_aside_by_new_only(self):
        self.home_store()
        self.damage()
        bytes_before = self.store.read_bytes()
        self.refused("damaged", "db load", "db new")
        db(self, "load", self.out, code=5)
        self.assertEqual(self.store.read_bytes(), bytes_before)
        out = db(self, "new")
        [kept] = [p for p in self.store.parent.glob("tempo.db.broken-*") if not p.name.endswith(("-wal", "-shm"))]
        self.assertEqual(kept.read_bytes(), bytes_before)
        self.assertIn(str(kept), out)
        db(self, "load", self.out)
        self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_an_emptied_file_at_the_named_place_is_damaged(self):
        self.home_store()
        self.damage()
        self.store.write_bytes(b"")
        self.refused("damaged")

    def test_a_damaged_page_is_found(self):
        self.home_store()
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        data = bytearray(self.store.read_bytes())
        data[4096:] = b"\xab" * (len(data) - 4096)
        self.store.write_bytes(bytes(data))
        self.assertIn("damaged", db(self, "status", code=5))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_a_folder_tempo_may_not_write(self):
        self.home_store()
        os.chmod(self.store.parent, 0o500)
        self.addCleanup(os.chmod, self.store.parent, 0o700)
        self.refused("may not write", "db load", "db new")
        with self.assertRaises(tempo_state.StoreError) as raised:
            tempo_state.read(self.task)
        self.assertNotIsInstance(raised.exception, tempo_db.Damaged)
        db(self, "new", code=5)

    def test_new_refuses_beside_a_readable_store(self):
        self.made()
        before = dump(tempo_db.location()["location"])
        self.assertIn("readable", db(self, "new", code=1))
        self.assertEqual(dump(tempo_db.location()["location"]), before)

    def test_new_leaves_a_newer_plugins_store(self):
        self.made()
        path = tempo_db.location()["location"]
        raw(path, "UPDATE schema_info SET version = 2, min_plugin = 2")
        self.assertIn("update TEMPO", db(self, "new", code=5))
        self.assertEqual(list(Path(path).parent.glob("*broken*")), [])

    def test_every_script_refuses_a_newer_plugins_store_with_one_line(self):
        self.made()
        raw(tempo_db.location()["location"], "UPDATE schema_info SET version = 2, min_plugin = 2")
        root = self.repo / ".tempo"
        for script, *args in (("tempo_stale", "scan", "--offline", "--root", self.repo), ("tempo_distill", "list"),
                              ("tempo_branches", "finish", "--repo", self.repo, "--task", self.task),
                              ("tempo_audit", self.task, "--head", "HEAD", "--base", "HEAD"),
                              ("tempo_inv", "find", root, "--ticket", "AV-1"), ("tempo_usage", "show"),
                              ("tempo_procs", "list", "--task", self.task), ("tempo_notify", "list"),
                              ("tempo_ticket", "init", root, "AV-1", "--title", "T")):
            with self.subTest(script):
                folder = PLUGIN / "skills" / "distill" / "scripts" if script == "tempo_distill" else SCRIPTS
                r = subprocess.run([sys.executable, str(folder / f"{script}.py"), *map(str, args)], cwd=self.repo,
                                   capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
                [line] = r.stderr.splitlines()
                self.assertIn("update TEMPO", line)


KILL_AT = ("import tempo_db\n"
           "def at(point):\n"
           "    if point == sys.argv[2]:\n"
           "        os.kill(os.getpid(), signal.SIGKILL)\n"
           "tempo_db._at = at\n")


class WaysOn(Case):
    """Every state the store's place or the target of `db use` can be found in: what refuses it names a way on, and
    that way then works. Nothing is deleted on the way, and what a link points to is left as it was."""

    ROWS = "(uid, repo_key, machine_id, updated_at, revision) VALUES ('r', 'k', 'm', 'x', 1)"

    def setUp(self):
        super().setUp()
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.home, self.other = self.tmp / "home", self.tmp / "other"
        self.store = self.home / ".tempo" / "tempo.db"
        self.target = self.other / "tempo.db"
        self.machine = self.tmp / "machine" / "machine.json"
        self.export = self.tmp / "a.jsonl"
        self.replaced = False
        self.made()
        self.assertEqual(self.command("export", self.export)[0], 0)
        self.close(self.store)
        self.good = self.store.read_bytes()
        self.addCleanup(self.writable)
        short = mock.patch.object(tempo_db, "open_backend",  # a busy store is given up on soon
                                  lambda settings, real=tempo_db.open_backend: real(settings, limit=0.3))
        short.start()
        self.addCleanup(short.stop)
        short = mock.patch.object(tempo_db.SqliteBackend.__init__, "__defaults__", (0.3,))  # the looks at a target
        short.start()
        self.addCleanup(short.stop)

    def command(self, *args):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = tempo_state.main(["db", *map(str, args)])
        return code, said.getvalue()

    def close(self, path):
        """The store in one file."""
        with contextlib.closing(sqlite3.connect(path)) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    # ---- the states ----

    def writable(self):
        for folder in (self.home, self.other, self.tmp / "volumes", self.tmp / "elsewhere"):
            if folder.is_dir():
                os.chmod(folder, 0o700)
            for path in (folder, *folder.rglob("*")):
                if not path.is_symlink() and path.exists():
                    with contextlib.suppress(OSError):
                        os.chmod(path, 0o700 if path.is_dir() else 0o600)

    def fresh(self, named):
        self.writable()
        for folder in (self.home, self.other, self.tmp / "elsewhere"):
            if folder.is_file():
                folder.unlink()
            shutil.rmtree(folder, True)
        shutil.rmtree(self.tmp / "machine", True)
        self.store.parent.mkdir(parents=True)
        self.other.mkdir()
        (self.tmp / "elsewhere").mkdir()
        if named:
            tempo_db._name_store(self.store)

    def bytes_of_a_store(self, kind):
        """The good store with one thing wrong."""
        path = self.tmp / "elsewhere" / "made.db"
        path.write_bytes(self.good)
        if kind == "a damaged row":
            raw(path, "UPDATE schema_info SET version = 'x'")
        elif kind == "newer":
            raw(path, "UPDATE schema_info SET version = 2, min_plugin = 2")
        elif kind == "moved nowhere":
            raw(path, "UPDATE schema_info SET moved_to = ?", (str(self.tmp / "elsewhere" / "none.db"),))
        elif kind == "with rows":
            raw(path, f"INSERT INTO repos {self.ROWS}")
        elif kind == "another program's":
            path.unlink()
            raw(path, "CREATE TABLE theirs (x)")
        elif kind == "without tables":
            path.unlink()
            raw(path, "PRAGMA user_version = 1")
        self.close(path)
        data = bytearray(path.read_bytes())
        path.unlink()
        if kind == "a damaged page":
            data[4096:] = b"\xab" * (len(data) - 4096)
        elif kind == "cut short":
            del data[6000:]
        elif kind == "no database":
            data = bytearray(b"somebody's notes\n" * 300)
        elif kind == "empty":
            data = bytearray()
        return bytes(data)

    @staticmethod
    def read_only_for_sqlite(data):
        return data[:18] + b"\x03" + data[19:]  # the write version: SQLite reads the file and changes nothing

    def put(self, state, place):
        """Make `state` at `place`; what a person does when a refusal says so, or None."""
        folder, elsewhere = place.parent, self.tmp / "elsewhere" / "kept"

        def away(path=place):
            return lambda: os.rename(path, self.tmp / "elsewhere" / "taken-away")

        def socket_at(path):
            before = os.getcwd()  # bound by a short name: the path is longer than a socket's may be
            os.chdir(path.parent)
            try:
                with socket.socket(socket.AF_UNIX) as made:
                    made.bind(path.name)
            finally:
                os.chdir(before)

        kind, _, how = state.partition(", ")
        if state == "nothing":
            return None
        if state == "no folder":
            shutil.rmtree(folder)
        elif state == "a left -wal and -shm":
            for suffix in ("-wal", "-shm"):
                Path(f"{place}{suffix}").write_bytes(b"left over")
        elif state == "a folder":
            place.mkdir()
            (place / "inside").write_text("kept", encoding="utf-8")
            return away()
        elif state == "a pipe":
            os.mkfifo(place)
            return away()
        elif state == "a socket":
            socket_at(place)
            return away()
        elif state.startswith("a link to "):
            to = state.removeprefix("a link to ")
            if to == "itself":
                place.symlink_to(place)
            else:
                if to == "a folder":
                    elsewhere.mkdir()
                elif to == "a pipe":
                    os.mkfifo(elsewhere)
                elif to != "nowhere":
                    elsewhere.write_bytes(self.good if to == "a good store" else self.bytes_of_a_store("a damaged row"))
                place.symlink_to(elsewhere)
            return lambda: place.unlink()
        elif state == "a file for its folder":
            shutil.rmtree(folder)
            folder.write_text("a file", encoding="utf-8")
            return away(folder)
        elif state == "its folder may not be written":
            os.chmod(folder, 0o500)
            return lambda: os.chmod(folder, 0o700)
        else:
            place.write_bytes(self.good if kind == "good" else self.bytes_of_a_store(kind))
            if how == "may not be read":
                os.chmod(place, 0o200)
                return lambda: os.chmod(place, 0o600)
            if how == "may not be written":
                os.chmod(place, 0o400)
                return lambda: os.chmod(place, 0o600)
            if how == "in a folder that may not be entered":
                os.chmod(folder, 0o600)
                return lambda: os.chmod(folder, 0o700)
            if how == "in a folder that may not be written":
                os.chmod(folder, 0o500)
                return lambda: os.chmod(folder, 0o700)
            if how == "read-only for SQLite":
                place.write_bytes(self.read_only_for_sqlite(place.read_bytes()))
                return away()
            if how == "busy":
                holder = sqlite3.connect(place, isolation_level=None)
                holder.execute("PRAGMA locking_mode=EXCLUSIVE")
                holder.execute("BEGIN EXCLUSIVE")
                self.addCleanup(holder.close)
                return holder.close
            return away()
        return None

    STATES = ("nothing", "no folder", "a left -wal and -shm", "a folder", "a pipe", "a socket", "a link to a folder",
              "a link to a pipe", "a link to nowhere", "a link to itself", "a link to a good store",
              "a link to a damaged store", "a file for its folder", "its folder may not be written",
              "good, may not be read", "good, in a folder that may not be entered", "good, may not be written",
              "good, in a folder that may not be written", "a damaged row, may not be written", "empty",
              "without tables", "no database", "another program's", "a damaged row", "a damaged page", "cut short",
              "a damaged row, read-only for SQLite", "a damaged page, read-only for SQLite",
              "moved nowhere, read-only for SQLite", "moved nowhere", "good, busy", "newer")

    def can_make(self, state):
        if os.name == "nt" and any(word in state for word in ("pipe", "socket", "link", "may not")):
            self.skipTest("Windows has no such file or mode")
        if "may not" in state and hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root may read and write everything")

    def held(self):
        """What is there, as {(device, inode): path}, and the bytes of everything outside the folder of the store."""
        found = {}
        for path in self.tmp.rglob("*"):
            if "machine" in path.parts or path.name.endswith(("-shm", ".making", ".tmp", ".gitignore")) \
                    or (path.name.endswith("-wal") and not path.lstat().st_size):
                continue
            with contextlib.suppress(OSError):
                at = path.lstat()
                found[at.st_dev, at.st_ino] = path
        kept = self.tmp / "elsewhere" / "kept"
        return found, kept.read_bytes() if kept.is_file() else None

    def step(self, state, *args):
        """One command: it ends with an exit of its own, deletes nothing and leaves what a link points to."""
        os.chmod(self.home, 0o700)
        before, linked = self.held()
        code, said = self.command(*args)
        self.assertNotIn("Traceback", said)
        after, linked_after = self.held()
        if not self.replaced:
            self.assertEqual([str(before[at]) for at in before.keys() - after.keys()], [], said)
        if "good store" not in state:
            self.assertEqual(linked_after, linked, said)
        return code, said

    def test_the_store_s_place(self):
        for state in self.STATES:
            for named in (True, False):
                with self.subTest(state, named=named):
                    self.can_make(state)
                    self.fresh(named)
                    person = self.put(state, self.store)
                    self.settle(state, person)

    def settle(self, state, person):
        """`db status`, then what its refusal names, until the store can be read and an export goes into it."""
        said_so = []
        for _ in range(4):
            code, said = self.step(state, "status")
            if not code:
                code, said = self.step(state, "load", self.export)
                if not code:
                    return
            elif "db new" in said:
                code, said = self.step(state, "new")
                if not code:
                    continue
            self.assertIn(str(self.tmp), said)
            said_so.append(said)
            self.assertIsNotNone(person, said_so)  # nothing is left to do but what the message says
            busy = "database is locked" if state.endswith("busy") else r"(?!)"  # running it again is the way on
            self.assertRegex(said, r"(?i)give .*access|remove the link|move it away|update TEMPO|run the command again|"
                                   r"rename it|" + busy, said_so)
            person()
            person = None
            if state == "newer" or state.endswith("read-only for SQLite") and state.startswith("good"):
                self.step(state, "new")
        self.fail(said_so)

    def test_the_target_of_db_use(self):
        config = mock.patch.object(tempo_procs, "cfg",  # what `<cfg> state-db` prints, without a process per row
                                   return_value=json.dumps({"location": str(self.target), "password_env": None}))
        config.start()
        self.addCleanup(config.stop)
        extra = ("good, busy", "with rows", "a damaged row, may not be written", "a link to a damaged store")
        for state in dict.fromkeys((*self.STATES, *extra)):
            for used in (True, False):
                with self.subTest(state, a_store_in_use=used):
                    self.can_make(state)
                    if state in ("a link to a good store", "moved nowhere", "moved nowhere, read-only for SQLite"):
                        self.skipTest("a readable store, or one with rows: the rows of the table cover it")
                    self.fresh(False)
                    if used:
                        self.store.write_bytes(self.good)
                        tempo_db._name_store(self.store)
                    person = self.put(state, self.target)
                    # what a move replaces by design: nothing of a person is in it
                    self.replaced = state in ("empty", "without tables", "a left -wal and -shm")
                    code, said = self.step(state, "use", "--repo", self.repo)
                    for action in (person, lambda: os.rename(self.target, self.tmp / "elsewhere" / "moved-on")):
                        if not code:
                            break
                        self.assertIn(str(self.target.parent), said)
                        self.assertNotIn("db new", said)
                        self.assertIsNotNone(action, said)
                        self.assertRegex(said, r"(?i)move it away|name another place", said)
                        action()  # then, where there is still a file in the way, it is moved as the message says
                        code, said = self.step(state, "use", "--repo", self.repo)
                    self.assertEqual(code, 0, said)
                    self.assertEqual(self.step(state, "status")[0], 0)

    # ---- what is on the way to a place ----

    WAYS = ("a disk that is away, the store in it", "a disk that is away, the store one level down",
            "a disk that is away, the store two levels down", "a file higher up", "a link to a good store that may not "
            "be entered", "a link to a good store in a read-only folder", "a folder that is a link to a disk that is "
            "away", "a loop of links higher up", "a folder that is a link to a file")

    def on_the_way(self, way):
        """Make `way`: (the place, what its refusal says, what a person does when they can bring the thing back or give
        access, what they do once it is gone for good), None for what that state does not have."""
        self.writable()
        for folder in (self.tmp / "volumes", self.tmp / "away"):
            shutil.rmtree(folder, True)
        volumes, away, elsewhere = self.tmp / "volumes", self.tmp / "away", self.tmp / "elsewhere"
        disk = volumes / "disk"
        disk.mkdir(parents=True)
        away.mkdir()

        def a_store(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.good)
            return path

        def unplug():
            os.rename(disk, away / "disk")
            os.chmod(volumes, 0o500)

        def plug_in():
            os.chmod(volumes, 0o700)
            os.rename(away / "disk", disk)

        if way.startswith("a disk that is away"):
            levels = ("in it", "one level down", "two levels down").index(way.rpartition(", the store ")[2])
            place = a_store(disk.joinpath(*("a", "b")[:levels], "tempo.db"))
            unplug()
            return place, f"{disk} is not there, and TEMPO may not write {volumes}", plug_in, "take it out"
        if way == "a file higher up":
            (self.other / "file").write_text("a file", encoding="utf-8")
            return (self.other / "file" / "sub" / "tempo.db", f"{self.other / 'file'} is no folder",
                    lambda: os.rename(self.other / "file", away / "file"), None)
        if way.startswith("a link to a good store"):
            kept, mode = a_store(elsewhere / "locked" / "kept.db"), 0o600 if "entered" in way else 0o500
            os.chmod(kept.parent, mode)
            (self.other / "tempo.db").symlink_to(kept)
            return (self.other / "tempo.db", f"give read and write access to {kept.parent}",
                    lambda: os.chmod(kept.parent, 0o700), None)
        link = self.other / "link"
        if way == "a folder that is a link to a disk that is away":
            a_store(disk / "t" / "tempo.db")
            link.symlink_to(disk / "t")
            unplug()
            return link / "tempo.db", f"{link} is a link to {disk / 't'}, where nothing can be found", plug_in, link
        if way == "a loop of links higher up":
            link.symlink_to(self.other / "back")
            (self.other / "back").symlink_to(link)
            back = self.other / "back"

            def unlink_both():  # the text names one link of the circle, then the one that is left leading nowhere
                back.unlink()
                link.unlink()

            return link / "sub" / "tempo.db", f"{back} is a link to {link}", None, unlink_both
        (elsewhere / "a-file").write_text("a file", encoding="utf-8")
        link.symlink_to(elsewhere / "a-file")
        return (link / "tempo.db", f"{link} is a link that leads to {elsewhere / 'a-file'}, which is no folder",
                link.unlink, None)

    def destroy(self):
        """The disk is gone for good, with what was on it."""
        shutil.rmtree(self.tmp / "away" / "disk", True)

    def test_the_way_to_the_store(self):
        self.can_make("a link, may not")
        for way in self.WAYS:
            for gone in (False, True):
                with self.subTest(way, gone_for_good=gone):
                    self.fresh(False)
                    place, says, back, last = self.on_the_way(way)
                    if (last if gone else back) is None:
                        continue
                    tempo_db._name_store(place)
                    for command in (("status",), ("load", self.export), ("new",)):
                        code, said = self.command(*command)
                        self.assertEqual(code, 5, said)
                        self.assertIn(says, said)
                    if not gone:
                        back()
                        if "a good store" in way or "disk" in way:  # it is there again: nothing is made
                            code, said = self.command("status")
                            self.assertEqual(code, 0, said)
                            self.assertIn(f"STORE: {place}", said)
                            continue
                    elif last == "take it out":
                        self.destroy()
                        self.assertIn(f"take state_db out of {self.machine}", said)
                        data = json.loads(self.machine.read_text(encoding="utf-8"))
                        del data["state_db"]
                        self.machine.write_text(json.dumps(data), encoding="utf-8")
                    else:
                        self.destroy()
                        self.assertIn("remove the link", said)
                        getattr(last, "unlink", last)()
                    code, said = self.command("status")
                    if code:
                        self.assertIn("`db new`", said)
                    if "by hand" in said:  # its folder is not there: no store is made there without that
                        self.assertEqual(self.command("new")[0], 5)
                        place.parent.mkdir(parents=True)
                    if code or "no store yet" in said:
                        code, said = self.command("new")
                        self.assertEqual(code, 0, said)
                    self.assertEqual(self.command("load", self.export)[0], 0)
                    self.assertEqual(self.command("status")[0], 0)

    def test_the_way_to_the_target_of_db_use(self):
        self.can_make("a link, may not")
        wanted = {}
        config = mock.patch.object(tempo_procs, "cfg",
                                   lambda *a: json.dumps({"location": str(wanted["at"]), "password_env": None}))
        config.start()
        self.addCleanup(config.stop)
        for way in self.WAYS:
            for used in (True, False):
                for gone in (False, True):
                    with self.subTest(way, a_store_in_use=used, gone_for_good=gone):
                        self.fresh(False)
                        if used:
                            self.store.write_bytes(self.good)
                            tempo_db._name_store(self.store)
                        place, says, back, last = self.on_the_way(way)
                        if (last if gone else back) is None:
                            continue
                        wanted["at"] = place
                        code, said = self.command("use", "--repo", self.repo)
                        self.assertEqual(code, 1, said)
                        self.assertIn(says, said)
                        self.assertNotIn("state_db", said)  # the machine file names the store in use
                        if "link" in way and "a file" not in way:
                            self.assertNotRegex(said, r"(?i)\bmove \S+ away")
                        if not gone:
                            back()
                        else:
                            self.destroy()
                            if last == "take it out":
                                self.assertIn("name another place", said)
                                wanted["at"] = self.target
                            else:
                                self.assertIn("remove the link", said)
                                getattr(last, "unlink", last)()
                        code, said = self.command("use", "--repo", self.repo)
                        if code:  # a good store that came back holds rows, as AC-16 asks
                            self.assertFalse(gone, said)
                            self.assertIn("already holds rows", said)
                            self.assertTrue("a good store" in way or "disk" in way, said)
                        else:
                            status = self.command("status")
                            self.assertEqual(status[0], 0, status)
                            self.assertIn(f"STORE: {wanted['at']}", status[1])

    # ---- a disk that is away, and other places that need a way that works ----

    def moved_to_a_disk(self):
        """The store in use, moved with `db use` to a disk in a folder that may be written; the disk's folder."""
        wanted = self.config_names()
        disk = self.tmp / "other" / "disk"
        wanted["at"] = disk / "tempo.db"
        self.assertEqual(self.command("use", "--repo", self.repo)[0], 0)
        self.assertEqual(self.command("export", self.export)[0], 0)
        self.close(wanted["at"])
        return disk

    def no_export(self):
        path = self.tmp / "no-export"
        path.write_text("notes", encoding="utf-8")
        return path

    def test_a_missing_disk_gets_no_new_store(self):
        self.fresh(True)
        self.store.write_bytes(self.good)
        disk, away = self.moved_to_a_disk(), self.tmp / "other" / "away"
        no_export = self.no_export()
        os.rename(disk, away)
        for command in (("status",), ("new",), ("load", self.export), ("load", no_export)):
            with self.subTest(command):
                code, said = self.command(*command)
                self.assertEqual(code, 5, said)
                for text in (str(disk), "bring that back", "by hand", f"take state_db out of {self.machine}"):
                    self.assertIn(text, said)
                self.assertFalse(os.path.lexists(disk))
        os.rename(away, disk)
        self.assertEqual(self.command("status")[0], 0)
        os.rename(disk, away)
        disk.mkdir()  # by hand: the disk is gone for good
        code, said = self.command("load", self.export)
        self.assertEqual(code, 0, said)
        self.assertEqual(len(self.rows("tasks", disk / "tempo.db")), 1)
        (disk / "tempo.db").unlink()
        code, said = self.command("new")
        self.assertEqual(code, 0, said)

    def test_a_load_after_the_disk_is_given_up(self):
        self.fresh(True)
        self.store.write_bytes(self.good)
        disk = self.moved_to_a_disk()
        os.rename(disk, self.tmp / "other" / "away")
        no_export = self.no_export()
        left = self.store.read_bytes()
        tempo_db._write_machine_file({})
        code, said = self.command("load", no_export)
        self.assertEqual(code, 1, said)
        self.assertEqual(self.store.read_bytes(), left)
        self.assertEqual(self.kept_aside(self.store), [])
        code, said = self.command("load", self.export)
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r"(?s)MOVED ASIDE: .*LOADED:")
        [aside] = self.kept_aside(self.store)
        self.assertEqual(aside.read_bytes(), left)
        self.assertEqual(len(self.rows("tasks", self.store)), 1)
        self.assertFalse(os.path.lexists(disk))

    def test_a_load_that_fails_after_the_move_names_the_file(self):
        self.fresh(False)
        self.store.write_bytes(self.bytes_of_a_store("moved nowhere"))
        lines = self.export.read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        twin = json.loads(next(line for line in lines[1:] if json.loads(line)["table"] == "repos"))
        twin["row"]["uid"] = "another"
        header["rows"]["repos"] += 1
        clash = self.tmp / "clash.jsonl"
        clash.write_text("\n".join([json.dumps(header), *lines[1:], json.dumps(twin)]) + "\n", encoding="utf-8")
        code, said = self.command("load", clash)
        self.assertEqual(code, 1, said)
        [aside] = self.kept_aside(self.store)
        self.assertIn(f"MOVED ASIDE: {aside}", said)
        code, said = self.command("load", self.export)
        self.assertEqual(code, 0, said)

    def test_a_load_leaves_a_damaged_store_that_did_not_move(self):
        for named, kind in ((False, "a damaged row"), (True, "moved nowhere")):
            with self.subTest(kind, named=named):
                self.fresh(named)
                data = self.bytes_of_a_store(kind)
                self.store.write_bytes(data)
                code, said = self.command("load", self.export)
                self.assertEqual(code, 5, said)
                self.assertEqual(self.store.read_bytes(), data)
                self.assertEqual(self.kept_aside(self.store), [])

    def test_an_empty_mount_folder(self):
        self.can_make("a folder that may not be written")
        self.fresh(False)
        mount = self.other / "mount"
        mount.mkdir()
        tempo_db._name_store(mount / "tempo.db")
        os.chmod(mount, 0o500)
        self.addCleanup(os.chmod, mount, 0o700)
        for command in (("status",), ("load", self.export), ("new",)):
            with self.subTest(command[0]):
                code, said = self.command(*command)
                self.assertEqual(code, 5, said)
                self.assertIn("a disk that is not connected", said)
                self.assertIn(f"give read and write access to {mount}", said)
                self.assertEqual(list(mount.iterdir()), [])

    def test_a_link_gone_while_read(self):
        self.can_make("a link")
        self.fresh(False)

        def gone(path, *args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", str(path))

        real = os.readlink
        # a link that leads nowhere is read a second time, for the text of the refusal
        for name, target, reads in (("to nowhere", self.other / "none" / "tempo.db", 1),
                                    ("to a folder", self.tmp / "elsewhere", 0)):
            with self.subTest(name):
                link = self.other / name
                link.symlink_to(target)
                left = [real] * reads
                with mock.patch.object(tempo_db.os, "readlink", lambda path: left.pop()(path) if left else gone(path)), \
                        self.assertRaisesRegex(tempo_db.StoreError, "run the command again"):
                    tempo_db._check_place(link / "tempo.db")

    def test_a_file_for_the_home_folder(self):
        self.fresh(False)
        self.store.parent.rmdir()
        self.store.parent.write_text("a file", encoding="utf-8")
        code, said = self.command("status")
        self.assertEqual(code, 5, said)
        self.assertNotIn("no store yet", said)
        self.assertIn(f"{self.store.parent} is no folder but a file", said)
        self.assertIn(f"move {self.store.parent} away", said)
        self.assertEqual(self.store.parent.read_text(encoding="utf-8"), "a file")
        self.assertFalse(self.machine.exists())
        self.assertEqual(tempo_state.tasks(), [])  # no store was ever made: lists and hooks say nothing
        self.assertIsNone(tempo_state.read(self.repo / ".tempo" / "none"))

    def test_a_machine_file_below_a_store(self):
        for what in ("a store", "a text file"):
            with self.subTest(what):
                self.fresh(False)
                below = self.other / "below.db"
                below.write_bytes(self.good if what == "a store" else b"notes")
                was = below.read_bytes()
                tempo_db._name_store(below / "sub" / "tempo.db")
                for command in (("status",), ("load", self.export), ("new",)):
                    code, said = self.command(*command)
                    self.assertEqual(code, 5, said)
                    self.assertIn(f"{below} is no folder", said)
                    self.assertIn(f"correct state_db in {self.machine}", said)
                    self.assertNotRegex(said, r"(?i)\bmove\b")
                self.assertEqual(below.read_bytes(), was)

    ODD = "a b\u00a0c\u3000d \U0001F469\u200d\U0001F4BB \u202ee's"

    def test_the_rename_lines_work_in_every_shell(self):
        if os.name == "nt":
            self.skipTest("POSIX shells")
        folder = self.tmp / self.ODD
        folder.mkdir()
        old, new = folder / "tempo.db", folder / "tempo.db.moved"
        again = [sys.executable, "-c", "import os, sys; sys.stdout.buffer.write(os.fsencode(sys.argv[1]))", str(folder)]
        text = tempo_db._way_back([(str(old), str(new))], again)
        lines = text.split("\n")
        self.assertEqual([tempo_db.shown(line) for line in lines], lines)  # the filter of a refusal changes nothing
        self.assertEqual([c for c in text if not c.isprintable() and c != "\n"], [])
        rename, run_again = [line.strip() for line in text.split("\n") if line.startswith("  ")]
        for shell in filter(shutil.which, ("sh", "bash", "zsh", "dash", "fish")):
            with self.subTest(shell):
                old.write_text("kept", encoding="utf-8")
                new.unlink(missing_ok=True)
                said = subprocess.run([shell, "-c", f"{rename}\n{run_again}"], capture_output=True, timeout=60)
                self.assertEqual((said.returncode, said.stdout), (0, os.fsencode(folder)), said.stderr)
                self.assertEqual((old.exists(), new.read_text(encoding="utf-8")), (False, "kept"))

    def test_the_rename_lines_on_windows_keep_spaces_and_joiners(self):
        folder = "a\u00a0b\u3000c\U0001F469\u200d\U0001F4BB"
        with mock.patch.object(tempo_os, "WINDOWS", True):
            text = "\n".join(map(tempo_db.shown, tempo_db._way_back([(folder, "moved")], ["python", folder]).split("\n")))
        self.assertEqual(text.count(folder), 4)  # the rename and the command again, for PowerShell and cmd.exe

    def test_the_db_commands_print_a_place_without_what_cannot_be_printed(self):
        self.fresh(False)
        folder = self.tmp / "other" / "a\u202eb"
        folder.mkdir()
        tempo_db._name_store(folder / "tempo.db")
        wanted = {"location": str(folder / "next.db"), "password_env": None}
        config = mock.patch.object(tempo_procs, "cfg", lambda *a: json.dumps(wanted))
        config.start()
        self.addCleanup(config.stop)
        said = []
        said.append(self.command("new")[1])  # NEW
        (folder / "tempo.db").write_bytes(b"no database\n" * 300)
        said.append(self.command("new")[1])  # MOVED ASIDE
        wanted["location"] = str(folder / "tempo.db")
        said.append(self.command("use", "--repo", self.repo)[1])  # already at
        wanted["location"] = None
        said.append(self.command("use", "--repo", self.repo)[1])  # names none
        (folder / "tempo.db").unlink()
        tempo_db._write_machine_file({})
        self.store.parent.rmdir()
        self.store.parent.symlink_to(folder)
        wanted["location"] = str(self.other / "tempo.db")
        said.append(self.command("use", "--repo", self.repo)[1])  # there was none at
        for text, words in zip(said, ("NEW:", "MOVED ASIDE:", "NOTHING TO MOVE", "NOTHING TO MOVE", "NEW:")):
            self.assertIn(words, text)
            self.assertNotIn("\u202e", text)

    def config_names(self):
        """A repo config for `db use` whose location the test sets in the dict it gets."""
        wanted = {}
        config = mock.patch.object(tempo_procs, "cfg",
                                   lambda *a: json.dumps({"location": str(wanted["at"]), "password_env": None}))
        config.start()
        self.addCleanup(config.stop)
        return wanted

    def follow(self, command, gone):
        """Run `command`, and while its refusal names a link that leads nowhere, do what it says once that is gone for
        good: remove the link. The links that were named, and the last answer."""
        named = []
        for _ in range(4):
            code, said = self.command(*command)
            found = re.search(r": ([^:]+?) is a link to [^:]+?, where nothing can be found", said)
            if not code or not found or not gone:
                return named, code, said
            self.assertIn("remove the link", said)
            named.append(Path(found[1]))
            named[-1].unlink()
        self.fail(said)

    def two_links(self):
        """`links` leads to a good folder, and `links/b` in it to a disk that is away."""
        real, disk = self.tmp / "elsewhere" / "real", self.tmp / "elsewhere" / "disk"
        (real / "a").mkdir(parents=True)
        (self.other / "links").symlink_to(real)
        (real / "b").symlink_to(disk / "t")
        return self.other / "links", disk

    def test_two_links_one_after_the_other(self):
        self.can_make("a link")
        wanted = self.config_names()
        for gone in (False, True):
            with self.subTest("the target of db use", gone_for_good=gone):
                self.fresh(False)
                links, disk = self.two_links()
                store = links / "a" / "tempo.db"
                store.write_bytes(self.good)
                tempo_db._name_store(store)
                wanted["at"] = links / "b" / "tempo.db"
                named, code, said = self.follow(("use", "--repo", self.repo), gone)
                if gone:
                    self.assertEqual((named, code), ([self.tmp / "elsewhere" / "real" / "b"], 0), said)
                    self.assertIn(f"STORE: {wanted['at']}", self.command("status")[1])
                else:
                    self.assertEqual(code, 1, said)
                    self.assertIn(f"{self.tmp / 'elsewhere' / 'real' / 'b'} is a link to {disk / 't'}", said)
                    self.assertNotIn(f"{links} is a link", said)
                    self.assertIn(f"STORE: {store}", self.command("status")[1])
            with self.subTest("the store behind them", gone_for_good=gone):
                self.fresh(False)
                links, disk = self.two_links()
                tempo_db._name_store(links / "b" / "tempo.db")
                named, code, said = self.follow(("status",), gone)
                self.assertNotIn(links, named)
                self.assertNotIn(f"{links} is a link", said)
                if not gone:
                    (disk / "t").mkdir(parents=True)
                    (disk / "t" / "tempo.db").write_bytes(self.good)
                    code, said = self.command("status")
                    self.assertEqual(code, 0, said)

    def test_a_chain_of_two_links_that_leads_nowhere(self):
        self.can_make("a link")
        self.fresh(False)
        first, second = self.other / "first", self.tmp / "elsewhere" / "second"
        second.symlink_to(self.tmp / "elsewhere" / "none")
        first.symlink_to(second)
        tempo_db._name_store(first / "tempo.db")
        named, code, said = self.follow(("status",), True)
        self.assertEqual(named, [second, first], said)
        code, said = self.command("new")
        self.assertEqual(code, 5, said)  # the folder of the named store is not there
        self.assertIn("by hand", said)
        first.mkdir()
        self.assertEqual(self.command("new")[0], 0)

    def test_a_target_below_the_store_in_use(self):
        self.can_make("a link")
        wanted = self.config_names()
        for how in ("below the store", "below what the store is a link to", "below its -wal",
                    "below the -wal of what the store is a link to"):
            with self.subTest(how):
                self.fresh(True)
                real = self.tmp / "elsewhere" / "kept.db" if "link" in how else self.store
                real.write_bytes(self.good)
                if real != self.store:
                    self.store.symlink_to(real)
                held = None
                if "-wal" in how:
                    held = sqlite3.connect(self.store)  # a -wal with a row in it is there while this is open
                    self.addCleanup(held.close)
                    held.execute("PRAGMA wal_autocheckpoint=0")
                    held.execute(f"INSERT INTO repos {self.ROWS}")
                    held.commit()
                in_the_way = Path(f"{real}-wal") if held else real
                wanted["at"] = in_the_way / "state.db"
                code, said = self.command("use", "--repo", self.repo)
                self.assertEqual(code, 1, said)
                self.assertIn(f"{in_the_way} belongs to the store in use", said)
                self.assertIn("state.db.location", said)
                self.assertNotRegex(said, r"(?i)\b(move|remove)\b")
                wanted["at"] = self.target
                code, said = self.command("use", "--repo", self.repo)
                self.assertEqual(code, 0, said)

    def files_but_sqlite_s_own(self):
        """(name, bytes or None) of what lies under the test's folder, -wal and -shm files left out: a read of the
        store may make and remove its own."""
        return sorted((str(path.relative_to(self.tmp)), path.read_bytes() if path.is_file() else None)
                      for path in self.tmp.rglob("*")
                      if not path.name.endswith(("-wal", "-shm")) and ".tempo/T-" not in str(path))

    def not_moved(self, wanted, at, store, says="belongs to the store in use"):
        """`db use` to `at` is refused with `says`; nothing is made, changed or lost."""
        wanted["at"] = at
        rows = self.rows("repos", store)
        before, machine = self.files_but_sqlite_s_own(), self.machine.read_bytes()
        there = os.path.lexists(at)
        code, said = self.command("use", "--repo", self.repo)
        self.assertEqual(code, 1, said)
        self.assertIn(says, said)
        self.assertIn("name another place in state.db.location", said)
        self.assertNotRegex(said, r"(?i)\b(move|remove) (it|/)")
        self.assertEqual((self.files_but_sqlite_s_own(), self.machine.read_bytes()), (before, machine))
        if at.is_file():  # what SQLite keeps there is its own, never a store
            self.assertFalse(at.read_bytes().startswith(b"SQLite format 3"))
        elif not there:
            self.assertFalse(os.path.lexists(at) and not str(at).lower().endswith(("-wal", "-shm")))
        self.assertEqual(self.rows("repos", store), rows)

    def test_a_target_that_is_a_file_of_the_store_in_use(self):
        self.can_make("a link")
        wanted = self.config_names()
        for spelled in ("as it is", "through a link to the store", "by the name of the link", "through a linked folder",
                        "in other case"):
            for end in ("-wal", "-shm", "-journal", ".making", ".part", ".part-wal", ".new-123"):
                for state in ("missing", "empty", "in use"):
                    if end not in ("-wal", "-shm", "-journal") and state == "in use":
                        continue
                    with self.subTest(spelled, end=end, state=state):
                        self.fresh(True)
                        real = self.tmp / "elsewhere" / "kept.db" if "link" in spelled and "folder" not in spelled \
                            else self.store
                        real.write_bytes(self.good)
                        if real != self.store:
                            self.store.symlink_to(real)
                        of = self.store if spelled == "by the name of the link" else real
                        if spelled == "through a linked folder":
                            (self.other / "alias").symlink_to(self.store.parent)
                            of = self.other / "alias" / "tempo.db"
                        elif spelled == "in other case":
                            of = self.home / ".TEMPO" / "TEMPO.db"
                            if not of.exists():
                                self.skipTest("this file system tells the cases apart")
                        at, holder = Path(f"{of}{end}"), None
                        if state == "in use":
                            holder = sqlite3.connect(self.store)
                            self.addCleanup(holder.close)
                            holder.execute("PRAGMA wal_autocheckpoint=0")
                            holder.execute(f"INSERT INTO repos {self.ROWS}")
                            holder.commit()
                        elif state == "empty":
                            at.write_bytes(b"")
                        self.not_moved(wanted, at, self.store)
                        if holder:
                            holder.close()
                            self.assertEqual(len(self.rows("repos", self.store)), 2)

    def test_a_target_whose_own_file_is_the_store_in_use(self):
        wanted = self.config_names()
        for end in ("-wal", "-shm", "-journal", ".part", ".making"):
            with self.subTest(end):
                self.fresh(False)
                store = Path(f"{self.target}{end}")
                store.write_bytes(self.good)
                tempo_db._name_store(store)
                self.not_moved(wanted, self.target, store)

    def test_a_folder_that_a_move_would_make_takes_no_name_of_the_store_s_files(self):
        wanted = self.config_names()
        for under in ("tempo.db-journal", "tempo.db-journal/deeper"):
            with self.subTest(under):
                self.fresh(True)
                self.store.write_bytes(self.good)
                self.not_moved(wanted, self.store.parent / under / "tempo.db", self.store)
                self.assertFalse(os.path.lexists(f"{self.store}-journal"))

    def test_a_folder_that_holds_the_store_in_use_is_no_target(self):
        self.can_make("a link")
        wanted = self.config_names()
        for how in ("its folder", "a folder above", "the folder of the file it is a link to"):
            with self.subTest(how):
                self.fresh(True)
                real = self.tmp / "elsewhere" / "deep" / "kept.db" if "link" in how else self.store
                real.parent.mkdir(exist_ok=True)
                real.write_bytes(self.good)
                if real != self.store:
                    self.store.symlink_to(real)
                wanted["at"] = self.home if how == "a folder above" else real.parent
                rows = self.rows("repos", self.store)
                before, machine = self.files_but_sqlite_s_own(), self.machine.read_bytes()
                code, said = self.command("use", "--repo", self.repo)
                self.assertEqual(code, 1, said)
                self.assertIn("the store in use lies in it: name another place in state.db.location", said)
                self.assertNotRegex(said, r"(?i)move it away")
                self.assertEqual((self.files_but_sqlite_s_own(), self.machine.read_bytes()), (before, machine))
                self.assertEqual(self.rows("repos", self.store), rows)

    def test_the_machine_file_is_no_target(self):
        self.can_make("a link")
        wanted = self.config_names()
        cases = {"it": "it is TEMPO's machine.json", "its folder": "TEMPO's machine.json lies in it",
                 "a folder above": "TEMPO's machine.json lies in it", "below it": "it lies below TEMPO's machine.json",
                 "a link to it": "it is TEMPO's machine.json",
                 "a link to its folder": "TEMPO's machine.json lies in it",
                 "it in other case": "it is TEMPO's machine.json",
                 "the file it is a link to": "it is TEMPO's machine.json",
                 "the folder of the file it is a link to": "TEMPO's machine.json lies in it"}
        for how, says in cases.items():
            with self.subTest(how):
                self.fresh(False)
                machine = self.tmp / "machine" / "tempo" / "machine.json"
                machine.parent.mkdir(parents=True)
                kept = self.tmp / "elsewhere" / "dotfiles" / "machine.json"
                with mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": str(machine)}):
                    self.machine, usual = machine, self.machine
                    self.addCleanup(setattr, self, "machine", usual)
                    store = self.other / "tempo.db"
                    store.write_bytes(self.good)
                    tempo_db._name_store(store)
                    if how.startswith("the"):  # linked after the last write: a write puts a file in the link's place
                        kept.parent.mkdir()
                        os.rename(machine, kept)
                        machine.symlink_to(kept)
                    if how == "a link to it":
                        (self.other / "m.db").symlink_to(machine)
                    if how == "a link to its folder":
                        (self.other / "alias").symlink_to(machine.parent)
                    at = {"it": machine, "its folder": machine.parent, "a folder above": machine.parent.parent,
                          "below it": machine / "deeper" / "t.db", "a link to it": self.other / "m.db",
                          "a link to its folder": self.other / "alias",
                          "it in other case": machine.parent / "Machine.JSON", "the file it is a link to": kept,
                          "the folder of the file it is a link to": kept.parent}[how]
                    if how == "it in other case" and not at.exists():
                        self.skipTest("this file system tells the cases apart")
                    self.not_moved(wanted, at, store, says)
                    self.machine = usual

    SQLITE_S = "SQLite keeps names that end like that for itself"

    def test_a_name_that_sqlite_keeps_is_no_target(self):
        self.can_make("a link")
        wanted = self.config_names()
        for name in ("z.db-wal", "z.db-shm", "z.db-journal", "z.db-WAL", "Z.DB-Journal", "a link to z.db-shm",
                     "z.db-journal/deeper/t.db"):
            with self.subTest(name):
                self.fresh(True)
                self.store.write_bytes(self.good)
                at = self.other / name
                if name.startswith("a link"):
                    at = self.other / "t.db"
                    at.symlink_to(self.other / "z.db-shm")
                self.not_moved(wanted, at, self.store, self.SQLITE_S)

    def test_the_shared_memory_name_of_an_old_place_is_no_target(self):
        wanted = self.config_names()
        self.fresh(True)
        self.store.write_bytes(self.good)
        a, b = self.other / "a.db", self.other / "b.db"
        for at in (a, b):
            wanted["at"] = at
            code, said = self.command("use", "--repo", self.repo)
            self.assertEqual(code, 0, said)
        for suffix in ("-shm", "-journal"):
            self.not_moved(wanted, Path(f"{a}{suffix}"), b, self.SQLITE_S)
        wanted["at"] = self.store
        self.assertEqual(self.command("use", "--repo", self.repo)[0], 1)
        self.assertEqual(self.command("status")[0], 0)
        self.assertEqual(len(self.rows("repos", b)), 1)

    def test_export_writes_no_name_that_sqlite_keeps(self):
        self.can_make("a link")
        for name in ("z-wal", "z-shm", "z-journal", "Z-Journal", "tempo.db-journal", "a link to z-wal",
                     "a link named -shm"):
            with self.subTest(name):
                self.fresh(True)
                self.store.write_bytes(self.good)
                out = self.store.with_name(name) if name.startswith("tempo") else self.other / name
                if name == "a link to z-wal":
                    out = self.other / "out.jsonl"
                    out.symlink_to(self.other / "z-wal")
                elif name == "a link named -shm":
                    out = self.other / "out-shm"
                    out.symlink_to(self.other / "out.jsonl")
                self.assertEqual(self.command("status")[0], 0)  # the first open writes its Python record
                before = self.files_but_sqlite_s_own()
                code, said = self.command("export", out)
                self.assertEqual(code, 1, said)
                self.assertIn(self.SQLITE_S, said)
                self.assertEqual(self.files_but_sqlite_s_own(), before)
                if not name.startswith("a link"):
                    self.assertFalse(os.path.lexists(out))

    def test_neighbours_of_the_kept_names_are_ordinary(self):
        wanted = self.config_names()
        for name in ("beside machine.json", "tempo.db2", "my-wal.db", "x-wal.d/t.db"):
            with self.subTest(name):
                self.fresh(True)
                self.store.write_bytes(self.good)
                if name == "x-wal.d/t.db":
                    at = self.other / name
                elif name.startswith("beside"):
                    at = self.machine.with_name("next.db")
                else:
                    at = self.store.with_name(name)
                self.assertEqual(self.command("export", f"{at}.jsonl" if at.parent.is_dir() else self.export)[0], 0)
                wanted["at"] = at
                code, said = self.command("use", "--repo", self.repo)
                self.assertEqual(code, 0, said)
                self.assertEqual(len(self.rows("repos", at)), 1)

    def kept_aside(self, part):
        return [p for p in part.parent.glob(f"{part.name}.broken-*") if not p.name.endswith(("-wal", "-shm"))]

    def test_a_move_keeps_a_file_that_is_not_its_own_at_the_part_name(self):
        wanted = self.config_names()
        for what in ("an export", "a copy of the store", "a store that moved on", "text with a -wal", "a -wal alone",
                     "an empty file"):
            with self.subTest(what):
                self.fresh(True)
                self.store.write_bytes(self.good)
                at, part = self.other / "x.db", self.other / "x.db.part"
                if what == "an export":
                    self.assertEqual(self.command("export", part)[0], 0)
                elif what == "a copy of the store":
                    part.write_bytes(self.good)
                elif what == "a store that moved on":
                    part.write_bytes(self.good)
                    raw(part, "UPDATE schema_info SET copied_from = store_uid, moved_to = ?", (str(self.target),))
                    self.close(part)
                elif what == "text with a -wal":
                    part.write_text("notes", encoding="utf-8")
                    Path(f"{part}-wal").write_text("more notes", encoding="utf-8")
                elif what == "a -wal alone":
                    Path(f"{part}-wal").write_text("more notes", encoding="utf-8")
                else:
                    part.write_bytes(b"")
                main = part if os.path.lexists(part) else Path(f"{part}-wal")
                was = main.read_bytes()
                wanted["at"] = at
                code, said = self.command("use", "--repo", self.repo)
                self.assertEqual(code, 0, said)
                [aside] = self.kept_aside(part) or list(part.parent.glob(f"{part.name}.broken-*-wal"))
                self.assertEqual(aside.read_bytes(), was)
                if what == "text with a -wal":
                    self.assertEqual(Path(f"{aside}-wal").read_text(encoding="utf-8"), "more notes")
                self.assertFalse(os.path.lexists(part))
                self.assertEqual(len(self.rows("tasks", at)), 1)

    def test_a_folder_or_link_at_a_name_the_move_uses_is_not_touched(self):
        self.can_make("a link")
        wanted = self.config_names()
        for how in ("a folder", "a link to a folder", "a link to a file"):
            for end in (".part", ".part-wal", ".part-shm", ".part-journal", "-wal", "-shm", "-journal"):
                with self.subTest(how, end=end):
                    self.fresh(True)
                    part = self.other / f"x.db{end}"
                    if how == "a link to a file":
                        (self.tmp / "elsewhere" / "mine").write_text("mine", encoding="utf-8")
                        part.symlink_to(self.tmp / "elsewhere" / "mine")
                        store = self.store
                    else:  # the store in use lies in it
                        if how == "a folder":
                            part.mkdir()
                        else:
                            (self.other / "real").mkdir()
                            part.symlink_to(self.other / "real")
                        store = part / "tempo.db"
                    store.write_bytes(self.good)
                    tempo_db._name_store(store)
                    self.not_moved(wanted, self.other / "x.db", store, f"{part} is a folder or a link")

    def hot_journal(self, at):
        """The rollback journal a killed writer leaves for a small database, at `at`. SQLite plays it into any file of
        that name it opens for writing."""
        db = self.tmp / "elsewhere" / "crashed.db"
        code = ("import os, sqlite3, sys\n"
                "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                "c.execute('PRAGMA cache_size=1')\n"
                "c.execute('CREATE TABLE t (x)')\n"
                "c.execute('BEGIN')\n"
                "c.executemany('INSERT INTO t VALUES (?)', [('x' * 3000,)] * 200)\n"
                "os._exit(9)\n")
        subprocess.run([sys.executable, "-c", code, str(db)], check=False)
        data = Path(f"{db}-journal").read_bytes()
        self.assertTrue(data.startswith(bytes.fromhex("d9d505f920a163d7")))
        db.unlink()
        os.rename(f"{db}-journal", at)
        return data

    def test_a_journal_left_at_a_name_is_never_played_into_the_store(self):
        wanted = self.config_names()
        for how in ("a move", "a move, at the part name", "db new", "db load", "a first write"):
            with self.subTest(how):
                self.fresh(True)
                self.store.write_bytes(self.good)
                at = self.other / "x.db"
                if how.startswith("a move"):
                    left = Path(f"{at}.part-journal" if "part" in how else f"{at}-journal")
                    data = self.hot_journal(left)
                    wanted["at"] = at
                    code, said = self.command("use", "--repo", self.repo)
                    self.assertEqual(code, 0, said)
                    self.assertEqual(len(self.rows("tasks", at)), 1)
                else:
                    self.assertEqual(self.command("export", self.export)[0], 0)
                    self.fresh(how != "a first write")
                    self.store.parent.mkdir(exist_ok=True)
                    at, left = self.store, Path(f"{self.store}-journal")
                    data = self.hot_journal(left)
                    if how == "a first write":
                        with tempo_db.open_backend(tempo_db.location()).write():
                            pass
                    else:
                        code, said = self.command(*(["new"] if how == "db new" else ["load", self.export]))
                        self.assertEqual(code, 0, said)
                self.assertEqual(self.command("status")[0], 0)
                with tempo_db.open_backend(tempo_db.location()).write():  # it can still be written
                    pass
                kept = [p for p in left.parent.glob("*.broken-*-journal")]
                self.assertEqual([p.read_bytes() for p in kept], [data])

    def test_a_journal_that_keeps_a_store_from_opening_is_named_with_the_way_on(self):
        for how in ("a store with rows", "a first write that was killed"):
            with self.subTest(how):
                self.fresh(True)
                self.store.write_bytes(self.good if "rows" in how else b"")
                left = Path(f"{self.store}-journal")
                if "rows" in how:
                    self.hot_journal(left)
                else:
                    code = ("import os, sqlite3, sys\n"
                            "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                            "c.execute('PRAGMA cache_size=1')\n"
                            "c.execute('BEGIN')\n"
                            "c.execute('CREATE TABLE t (x)')\n"
                            "c.executemany('INSERT INTO t VALUES (?)', [('x' * 3000,)] * 200)\n"
                            "os._exit(9)\n")
                    subprocess.run([sys.executable, "-c", code, str(self.store)], check=False)
                before = self.store.read_bytes(), left.read_bytes()
                for words in (["status"], ["new"], ["export", self.export]):
                    code, said = self.command(*words)
                    self.assertEqual(code, 5, said)
                    self.assertIn(f"{left} is in the way", said)
                    self.assertIn("If another program was changing this store, open the store with that program once", said)
                    self.assertIn("move it to another folder", said)
                    self.assertIn("keep it: it may be needed to repair the store", said)
                    self.assertNotIn("Traceback", said)
                self.assertEqual((self.store.read_bytes(), left.read_bytes()), before)
                os.rename(left, self.tmp / "elsewhere" / "kept")
                if "rows" in how:
                    self.assertEqual(self.command("status")[0], 0)
                    self.assertEqual(len(self.rows("tasks", self.store)), 1)

    def test_the_journal_beside_the_real_file_of_a_linked_store_is_named(self):
        self.can_make("a link")
        self.fresh(True)
        real = self.other / "real.db"
        real.write_bytes(self.good)
        self.store.symlink_to(real)
        left = Path(f"{os.path.realpath(real)}-journal")
        self.hot_journal(left)
        code, said = self.command("status")
        self.assertEqual(code, 5, said)
        self.assertIn(f"{left} is in the way", said)

    def test_a_folder_or_link_beside_a_store_that_is_made_is_not_touched(self):
        self.can_make("a link")
        for damaged in (False, True):
            for end in ("-wal", "-shm", "-journal"):
                for how in ("a folder", "a link"):
                    with self.subTest(how, end=end, damaged=damaged):
                        self.fresh(True)
                        beside = Path(f"{self.store}{end}")
                        real = self.other / "real"
                        real.mkdir()
                        (real / "tempo.db").write_bytes(self.good)
                        if how == "a folder":
                            os.rename(real, beside)
                        else:
                            beside.symlink_to(real)
                        if damaged:
                            self.store.write_bytes(b"no database at all, but long enough to be judged" * 100)
                        code, said = self.command("new")
                        self.assertEqual(code, 5, said)
                        if not damaged or end == "-shm":  # else SQLite says first that it cannot open the file
                            self.assertIn(f"{beside} is a folder or a link", said)
                            self.assertIn("unless a store is in it", said)
                        self.assertNotIn("Traceback", said)
                        self.assertEqual((beside / "tempo.db").read_bytes(), self.good)
                        self.assertEqual(os.path.lexists(self.store), damaged)

    def test_a_move_removes_its_own_unfinished_copy(self):
        wanted = self.config_names()
        self.fresh(True)
        self.store.write_bytes(self.good)
        part = self.other / "x.db.part"
        part.write_bytes(self.good)
        raw(part, "UPDATE schema_info SET copied_from = store_uid, store_uid = 'the copy'")
        self.close(part)
        wanted["at"] = self.other / "x.db"
        self.assertEqual(self.command("use", "--repo", self.repo)[0], 0)
        self.assertEqual([p.name for p in self.other.glob("x.db.part*")], [])

    def test_a_new_store_keeps_a_file_at_the_name_it_is_built_under(self):
        for fails in (False, True):
            with self.subTest("the build is refused first" if fails else "the store is made"):
                self.fresh(True)
                part = Path(f"{self.store}.new-{os.getpid()}")
                part.write_text("mine", encoding="utf-8")
                if fails:
                    with mock.patch.object(tempo_db, "_ignore_store", side_effect=tempo_db.StoreError("no")):
                        self.assertEqual(self.command("new")[0], 5)
                    self.assertEqual(part.read_text(encoding="utf-8"), "mine")
                else:
                    code, said = self.command("new")
                    self.assertEqual(code, 0, said)
                    [aside] = self.kept_aside(part)
                    self.assertEqual(aside.read_text(encoding="utf-8"), "mine")

    BESIDE = ("machine.json", "machine-id", "python.json")

    def test_the_files_beside_the_machine_file_are_no_target(self):
        wanted = self.config_names()
        for name in self.BESIDE:
            for there in (True, False):
                with self.subTest(name, there=there):
                    self.fresh(True)
                    self.store.write_bytes(self.good)
                    self.assertEqual(self.command("status")[0], 0)
                    at = self.machine.with_name(name)
                    if not there and name != "machine.json":
                        at.unlink(missing_ok=True)
                    elif there:
                        self.assertTrue(at.exists() or at.write_text("x", encoding="utf-8"))
                    else:
                        continue
                    self.not_moved(wanted, at, self.store, f"it is TEMPO's {name}")

    def test_export_writes_over_none_of_the_files_of_the_machine_file(self):
        for name in self.BESIDE:
            for there in (True, False):
                with self.subTest(name, there=there):
                    self.fresh(True)
                    self.store.write_bytes(self.good)
                    self.assertEqual(self.command("status")[0], 0)  # the first open writes its Python record
                    at = self.machine.with_name(name)
                    if not there:
                        if name == "machine.json":
                            continue  # the open of the store writes it again
                        at.unlink(missing_ok=True)
                    elif not at.exists():
                        at.write_text("x", encoding="utf-8")
                    before = self.files_but_sqlite_s_own()
                    code, said = self.command("export", at)
                    self.assertEqual(code, 1, said)
                    self.assertIn(f"it is TEMPO's {name}", said)
                    after = self.files_but_sqlite_s_own()
                    if not there and name == "python.json":  # the open of the store writes its record again
                        self.assertIn("path", json.loads(at.read_text(encoding="utf-8")))
                        after = [file for file in after if not file[0].endswith(name)]
                    self.assertEqual(after, before)

    def test_a_file_of_a_store_never_made_is_no_target(self):
        wanted = self.config_names()
        self.fresh(False)
        wanted["at"] = Path(f"{self.store}-wal")
        code, said = self.command("use", "--repo", self.repo)
        self.assertEqual(code, 1, said)
        self.assertIn("belongs to the store in use", said)
        self.assertFalse(wanted["at"].exists())

    def test_a_link_to_a_folder_under_a_folder_that_may_not_be_written(self):
        self.can_make("a link, may not")
        for to in ("a folder", "a device"):
            with self.subTest(to):
                self.fresh(True)
                locked = self.tmp / "elsewhere" / "locked"
                (locked / "folder").mkdir(parents=True)
                os.chmod(locked, 0o500)
                self.store.symlink_to(locked / "folder" if to == "a folder" else os.devnull)
                code, said = self.command("status")
                self.assertIn("`db new`", said)
                code, said = self.command("new")
                self.assertEqual(code, 0, said)
                self.assertEqual(self.command("status")[0], 0)
                os.chmod(locked, 0o700)
                shutil.rmtree(locked)

    def test_a_line_break_in_the_command_to_run_again(self):
        if os.name == "nt":
            self.skipTest("POSIX shells")
        word = "re\npo\u3000\n"
        again = [sys.executable, "-c", "import os, sys; sys.stdout.buffer.write(os.fsencode(sys.argv[1]))", word]
        text = "\n".join(map(tempo_db.shown, tempo_db._way_back([("a", "b")], again).split("\n")))
        command = text.partition("run the same command again:\n  ")[2]
        for shell in filter(shutil.which, ("sh", "bash", "zsh", "dash", "fish")):
            with self.subTest(shell):
                said = subprocess.run([shell, "-c", command], capture_output=True, timeout=60)
                self.assertEqual((said.returncode, said.stdout), (0, os.fsencode(word)), said.stderr)

    def test_no_chmod_goes_through_a_linked_sidecar(self):
        self.can_make("a link")
        self.fresh(False)
        self.store.write_bytes(b"")
        kept = self.tmp / "elsewhere" / "kept"
        kept.write_bytes(b"")
        os.chmod(kept, 0o644)
        for suffix in ("-wal", "-shm"):
            Path(f"{self.store}{suffix}").symlink_to(kept)
        tempo_db._make_private(self.store)
        self.assertEqual((os.stat(self.store).st_mode & 0o777, os.stat(kept).st_mode & 0o777), (0o600, 0o644))

    def test_a_stored_text_is_printed_without_what_cannot_be_printed(self):
        self.fresh(True)
        self.store.write_bytes(self.good)
        with other_process() as pid:
            self.run_sql("INSERT INTO leases (uid, name, pid, machine_id, updated_at, revision) SELECT 'l', ?, ?, "
                         "machine_id, updated_at, 1 FROM schema_info", ("run:\x1b[31m\u202e\n", pid))
            config = self.repo / ".tempo" / "config.local.yaml"
            config.parent.mkdir(exist_ok=True)
            config.write_text(f"state:\n  db:\n    location: {self.target}\n", encoding="utf-8")
            code, said = self.command("use", "--repo", self.repo)
        self.assertEqual(code, 1, said)
        self.assertIn("run:?[31m??", said)
        self.assertEqual([c for c in said if not c.isprintable() and c != "\n"], [])



@unittest.skipIf(os.name == "nt", "file modes")
class HomeFolder(Case):
    def setUp(self):
        super().setUp()
        os.environ.pop("TEMPO_CACHE")
        os.environ["TEMPO_CHECKOUT_STORE"] = "1"
        self.home = self.tmp / "home"
        self.folder = self.home / ".tempo"
        self.home.mkdir()
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)

    def mode(self, path):
        return os.stat(path).st_mode & 0o777

    def test_the_folder_the_store_and_the_ignore_file(self):
        git(self.home, "init", "-q")
        db(self, "new")
        self.assertEqual((self.mode(self.folder), self.mode(self.folder / "tempo.db")), (0o700, 0o600))
        self.assertEqual((self.folder / ".gitignore").read_text(encoding="utf-8"), "/tempo.db*\n/.gitignore\n")
        out = subprocess.run(["git", "-C", str(self.home), "status", "--porcelain", "--untracked-files=all"],
                             capture_output=True, text=True, check=True).stdout
        self.assertNotIn(".tempo", out)
        self.assertEqual([p for p in self.folder.iterdir() if p.is_dir()], [])

    # ---- a store with rows is always named ----

    def named(self):
        """The store the machine file names, else None."""
        machine = self.tmp / "machine" / "machine.json"
        entry = json.loads(machine.read_text(encoding="utf-8")).get("state_db") if machine.exists() else None
        return entry and entry["location"]

    def nothing_left(self):
        for folder in (self.folder, self.tmp / "machine", self.repo / ".tempo"):
            shutil.rmtree(folder, True)

    def killed(self, call, point, *args):
        r = self.child(KILL_AT + call, point, *args)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stdout + r.stderr)

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_killed_first_write_is_named_by_the_next_open(self):
        store = self.folder / "tempo.db"
        for point, named in (("first-file", False), ("first-schema", False), ("first-named", True)):
            for next_open in ("write", "read"):
                with self.subTest(point=point, next=next_open):
                    self.nothing_left()
                    self.killed(self.CREATE, point, self.task)
                    self.assertEqual(self.named(), str(store) if named else None)
                    self.assertTrue((self.folder / ".gitignore").is_file())
                    if next_open == "write":
                        self.made()
                    else:
                        self.assertIsNone(tempo_state.read(self.task))
                    self.assertEqual(self.named(), str(store))

    def empty_at_the_place(self, kind):
        """An empty file, or a SQLite file without tables with a -wal and a -shm, readable by everybody."""
        self.nothing_left()
        self.folder.mkdir()
        store = self.folder / "tempo.db"
        if kind == "empty":
            store.write_bytes(b"")
            os.chmod(store, 0o644)
            return store, (store,)
        con = sqlite3.connect(store, isolation_level=None)  # open over the test, so that the -wal and -shm stay
        self.addCleanup(con.close)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA user_version=1")
        files = (store, Path(f"{store}-wal"), Path(f"{store}-shm"))
        for file in files:
            os.chmod(file, 0o644)
        return store, files

    def an_export(self):
        out = self.tmp / "a.jsonl"
        self.made()
        db(self, "export", out)
        return out

    def load(self, out, code=0):
        """`db load` in this process, so that a patch holds for it."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            got = tempo_state.main(["db", "load", str(out)])
        self.assertEqual(got, code, said.getvalue())
        return said.getvalue()

    def test_a_file_without_tables_gets_the_mode(self):
        out = self.an_export()
        for kind in ("empty", "sqlite"):
            for how in ("write", "read", "load"):
                with self.subTest(kind=kind, how=how):
                    store, files = self.empty_at_the_place(kind)
                    before_rows = []

                    def seen(point):
                        if point == "first-file":  # before the store is opened for writing, so before any row
                            before_rows.append([self.mode(f) for f in files if f.exists()])

                    with mock.patch.object(tempo_db, "_at", seen):
                        backend = tempo_db.open_backend(tempo_db.location())
                        if how == "load":
                            self.load(out)
                        with (backend.write() if how == "write" else backend.read()) as _:
                            opened = [f for f in (store, Path(f"{store}-wal"), Path(f"{store}-shm")) if f.exists()]
                            self.assertEqual([self.mode(f) for f in opened], [0o600] * 3)
                    self.assertEqual(before_rows[0], [0o600] * len(files))

    def test_a_chmod_that_fails_writes_no_row(self):
        out = self.an_export()
        for kind in ("empty", "sqlite"):
            with self.subTest(kind):
                store, _ = self.empty_at_the_place(kind)
                with mock.patch.object(os, "chmod", side_effect=PermissionError("not yours")):
                    with self.assertRaisesRegex(tempo_state.StoreError, "not yours"):
                        with tempo_db.open_backend(tempo_db.location()).write():
                            pass
                    self.assertIn("not yours", self.load(out, code=5))
                self.assertEqual(raw(store, "SELECT name FROM sqlite_master"), [])

    def test_a_finished_store_keeps_its_mode(self):
        self.made()
        store = self.folder / "tempo.db"
        os.chmod(store, 0o644)
        tempo_state.change(self.task, lambda st: st.update(next="x"))
        self.assertEqual(self.mode(store), 0o644)

    def test_status_names_an_unnamed_store(self):
        self.made()
        (self.tmp / "machine" / "machine.json").unlink()
        db(self, "status")
        self.assertEqual(self.named(), str(self.folder / "tempo.db"))

    def test_a_removed_ignore_file_is_not_made_again(self):
        self.made()
        (self.folder / ".gitignore").unlink()
        (self.tmp / "machine" / "machine.json").unlink()
        self.made(self.repo / ".tempo" / "T-002")
        self.assertFalse((self.folder / ".gitignore").exists())

    def test_a_store_under_the_cache_is_never_named(self):
        os.environ["TEMPO_CACHE"] = str(self.folder)
        self.made()
        db(self, "status")
        self.assertIsNone(self.named())

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_a_first_write_that_cannot_name_the_store_writes_no_row(self):
        machine = self.tmp / "machine"
        machine.mkdir()
        (machine / "machine-id").write_text("m1\n", encoding="utf-8")
        os.chmod(machine, 0o500)
        self.addCleanup(os.chmod, machine, 0o700)
        for attempt in (1, 2):
            with self.subTest(attempt), self.assertRaisesRegex(tempo_state.StoreError, "machine.json"):
                tempo_state.create(self.task, state())
        self.assertEqual(self.rows("tasks"), [])  # a read goes on
        self.assertTrue((self.folder / ".gitignore").is_file())
        db(self, "status")
        out = self.tmp / "a.jsonl"
        db(self, "export", out)
        self.assertIn("machine.json", db(self, "load", out, code=5))
        self.assertIsNone(self.named())
        os.chmod(machine, 0o700)
        self.made()
        self.assertEqual(self.named(), str(self.folder / "tempo.db"))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "file modes")
    def test_a_make_that_cannot_name_the_store_makes_none(self):
        machine = self.tmp / "machine"
        machine.mkdir()
        (machine / "machine-id").write_text("m1\n", encoding="utf-8")
        os.chmod(machine, 0o500)
        self.addCleanup(os.chmod, machine, 0o700)
        self.assertIn("machine.json", db(self, "new", code=5))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), [".gitignore", "tempo.db.making"])

    def test_a_make_that_cannot_place_the_store_takes_its_name_back(self):
        with mock.patch.object(os, "link", side_effect=OSError("no")), \
                mock.patch.object(os, "rename", side_effect=OSError("no")), \
                self.assertRaises(tempo_state.StoreError):
            tempo_db.make(tempo_db.location())
        self.assertIsNone(self.named())
        self.assertFalse((self.folder / "tempo.db").exists())

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_killed_make_is_finished_by_the_same_command(self):
        os.environ["TEMPO_CACHE"] = str(self.tmp / "cache")
        self.made()
        export = self.tmp / "a.jsonl"
        db(self, "export", export)
        os.environ.pop("TEMPO_CACHE")
        run = "tempo_state.main(['db', *sys.argv[3:]])\n"
        store = str(self.folder / "tempo.db")
        for command in (("load", export), ("new",)):
            for point in ("make-built", "make-named", "make-placed"):
                with self.subTest(command=command[0], point=point):
                    for folder in (self.folder, self.tmp / "machine"):
                        shutil.rmtree(folder, True)
                    self.killed(run, point, *command)
                    self.assertEqual(self.named(), None if point == "make-built" else store)
                    self.assertEqual(os.path.exists(store), point == "make-placed")
                    self.assertTrue((self.folder / ".gitignore").is_file())
                    if point == "make-named":
                        self.assertIn("is gone", db(self, "status", code=5))
                    # a new store that is in place is refused a second `db new`: it is finished already
                    db(self, *command, code=1 if (command[0], point) == ("new", "make-placed") else 0)
                    self.assertEqual(self.named(), store)
                    self.assertEqual(len(self.rows("tasks")), 1 if command[0] == "load" else 0)

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_kill_leaves_nothing_for_git(self):
        git(self.home, "init", "-q")

        def listed():
            return subprocess.run(["git", "-C", str(self.home), "status", "--porcelain", "--untracked-files=all"],
                                  capture_output=True, text=True, check=True).stdout

        for call, point, args in ((self.CREATE, "ignore-written", (self.task,)),
                                  (self.DB, "ignore-written", ("new",)),
                                  (self.DB, "make-built", ("new",))):
            with self.subTest(point=point, call=args[0]):
                self.nothing_left()
                proc = self.held(call, point, *args)
                self.reached(proc, point)
                proc.kill()
                proc.wait()
                if point == "make-built":  # the built file is there, and git does not see it
                    self.assertTrue(list(self.folder.glob("tempo.db.new-*")))
                    self.assertNotIn(".tempo", listed())
                self.made()
                self.assertNotIn(".tempo", listed())
                self.assertEqual((self.folder / ".gitignore").read_text(encoding="utf-8"),
                                 "/tempo.db*\n/.gitignore\n")

    def test_the_lock_of_a_maker_is_kept_and_is_no_store(self):
        self.made()
        lock = self.folder / "tempo.db.making"
        self.assertEqual(self.mode(lock), 0o600)
        lock.unlink()
        for call in (lambda: tempo_state.read(self.task), lambda: tempo_state.change(self.task,
                                                                                     lambda st: st.update(next="x"))):
            call()
        self.assertFalse(lock.exists())  # an open of a finished store leaves it alone

    def test_a_first_write_makes_them_too(self):
        self.made()
        self.assertEqual((self.mode(self.folder), self.mode(self.folder / "tempo.db")), (0o700, 0o600))
        self.assertTrue((self.folder / ".gitignore").is_file())

    def test_a_folder_that_is_there_keeps_its_files_and_its_mode(self):
        self.folder.mkdir(mode=0o755)
        (self.folder / ".gitignore").write_text("mine\n", encoding="utf-8")
        (self.folder / "config.yaml").write_text("version: 1\n", encoding="utf-8")
        before = listing(self.folder)
        db(self, "new")
        self.assertEqual(self.mode(self.folder), 0o755)
        self.assertEqual([f for f in listing(self.folder) if not f[0].startswith("tempo.db")], before)

    @unittest.skipIf(os.name == "nt", "SIGKILL")
    def test_a_killed_move_into_the_home_folder_leaves_the_ignore_file(self):
        named = self.tmp / "other" / "tempo.db"
        home = self.folder / "tempo.db"
        code = ("import tempo_db\n"
                "def at(point):\n"
                "    if point == sys.argv[2]:\n"
                "        os.kill(os.getpid(), signal.SIGKILL)\n"
                "tempo_db._at = at\n"
                "tempo_db.move(tempo_db.location(), sys.argv[3])\n")
        for point in ("locked", "copied", "stamped", "renamed", "marked", "committed", "switched"):
            with self.subTest(point):
                for folder in (self.folder, named.parent, self.tmp / "machine", self.repo / ".tempo"):
                    shutil.rmtree(folder, True)
                tempo_db.move(tempo_db.location(), str(named))
                self.made()
                shutil.rmtree(self.folder)  # its lock made it: the move back has to write the ignore file itself
                r = self.child(code, point, home)
                self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)
                if point in ("marked", "committed", "switched"):  # the home file may be the store in use already
                    self.assertTrue((self.folder / ".gitignore").is_file())
                tempo_db.move(tempo_db.location(), str(home))
                self.assertTrue((self.folder / ".gitignore").is_file())
                self.assertEqual(tempo_state.read(self.task)["task"], "T-001")

    def test_moving_back_into_the_home_folder_adds_the_ignore_file(self):
        named = self.tmp / "other" / "tempo.db"
        tempo_db.move(tempo_db.location(), str(named))
        self.assertFalse((self.folder / "tempo.db").exists())
        shutil.rmtree(self.folder)
        self.made()
        tempo_db.move(tempo_db.location(), str(self.folder / "tempo.db"))
        self.assertEqual((self.mode(self.folder), self.mode(self.folder / "tempo.db")), (0o700, 0o600))
        self.assertTrue((self.folder / ".gitignore").is_file())


class Fixture(Case):
    """state_fixture.py, run as the live checks run it."""

    def fixture(self, env, *args):
        r = subprocess.run([sys.executable, str(PLUGIN / "tests" / "state_fixture.py"), *map(str, args)], env=env,
                           capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr

    def exports(self, out):
        env = dict(os.environ)
        for line in out.splitlines():
            word, _, rest = line.partition(" ")
            if word == "unset":
                env.pop(rest, None)
            else:
                name, _, value = shlex.split(rest)[0].partition("=")
                env[name] = value
        return env

    def made_fixture(self, verb, *flags):
        root = self.tmp / "F"
        code, out, err = self.fixture(dict(os.environ), verb, root, *flags)
        self.assertEqual(code, 0, err)
        return root, self.exports(out)

    def test_make_access_and_newer_schema(self):
        root, env = self.made_fixture("make")
        task = root / "repo" / ".tempo" / "T-001"
        self.assertEqual(env["TEMPO_CACHE"], str(root / "cache"))
        self.assertTrue((root / "cache" / "tempo.db").is_file())
        self.assertFalse((root / "machine" / "python.json").exists())
        code, out, err = self.fixture(env, "access", root, "next", task, "go on")
        self.assertEqual((code, json.loads(out)["next"]), (0, "go on"), err)
        self.assertEqual(self.fixture(env, "newer-schema", root, "--additive")[0], 0)
        self.assertEqual(self.fixture(env, "access", root, "read", task)[0], 0)
        self.assertEqual(self.fixture(env, "newer-schema", root)[0], 0)
        code, out, err = self.fixture(env, "access", root, "read", task)
        self.assertEqual(code, 5, out)
        self.assertIn("update TEMPO", err)

    def test_the_home_store(self):
        root, env = self.made_fixture("make", "--home")
        self.assertEqual((env["HOME"], env["TEMPO_CHECKOUT_STORE"]), (str(root), "1"))
        self.assertNotIn("TEMPO_CACHE", env)
        self.assertTrue((root / ".tempo" / "tempo.db").is_file())
        self.assertEqual(self.fixture(env, "hold", root, "0")[0], 0)

    def test_lose_and_break_the_store(self):
        root, env = self.made_fixture("make")
        code, _, err = self.fixture(env, "lose-store", root)
        self.assertEqual(code, 1)
        self.assertIn("--home", err)
        self.assertTrue((root / "cache" / "tempo.db").is_file())
        shutil.rmtree(root)
        root, env = self.made_fixture("make", "--home")
        task = root / "repo" / ".tempo" / "T-001"
        self.assertEqual(self.fixture(env, "lose-store", root)[0], 0)
        self.assertIn("is gone", self.fixture(env, "access", root, "read", task)[2])
        shutil.rmtree(root)
        root, env = self.made_fixture("make", "--home")
        self.assertEqual(self.fixture(env, "break-store", root)[0], 0)
        self.assertIn("damaged", self.fixture(env, "access", root, "read", root / "repo" / ".tempo" / "T-001")[2])

    def test_empty_and_clones(self):
        root, _ = self.made_fixture("make", "--home", "--empty")
        self.assertEqual(list(root.iterdir()), [])
        shutil.rmtree(root)
        root, env = self.made_fixture("clones", "--tasks")
        cache = root / "cache" / "tempo.db"
        self.assertEqual(len(self.rows("repos", cache)), 1)
        self.assertEqual([r["label"] for r in self.rows("tasks", cache)], ["T-001", "T-001"])

    def test_a_second_start_takes_the_folder_the_first_one_wrote_into(self):
        root = self.tmp / "F"
        (root / "machine").mkdir(parents=True)
        (root / "machine" / "python.json").write_text("{}", encoding="utf-8")
        code, _, err = self.fixture({**os.environ, "TEMPO_PYTHON_SWITCH": "1:x"}, "make", root)
        self.assertEqual(code, 0, err)

    def test_it_runs_only_under_its_own_exports(self):
        root, env = self.made_fixture("make")
        code, _, err = self.fixture(dict(os.environ), "access", root, "read", root / "repo")
        self.assertEqual(code, 1)
        self.assertIn("exports", err)
        self.assertEqual(self.fixture(env, "make", root)[0], 1)


class Checkout(Case):
    """A copy of the plugin in <scratch>/plugins/tempo, with or without a .git two levels above it."""

    def setUp(self):
        super().setUp()
        self.copy = self.tmp / "copy"
        for part in (".claude-plugin", "skills/orchestrator/scripts"):
            shutil.copytree(PLUGIN / part, self.copy / "plugins" / "tempo" / part,
                            ignore=shutil.ignore_patterns("__pycache__"))
        os.environ.pop("TEMPO_CACHE")
        os.environ.pop("TEMPO_LOCK_DIR")

    def run_copy(self, call, **env):
        code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state, tempo_db\n"
                "try:\n    " + call + "\n    print('OK')\nexcept tempo_state.StoreError as e:\n    print(e)\n")
        scripts = self.copy / "plugins" / "tempo" / "skills" / "orchestrator" / "scripts"
        r = subprocess.run([sys.executable, "-B", "-c", code, str(scripts), str(self.task)], cwd=str(self.tmp),
                           env={**os.environ, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def listing(self):
        return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.tmp.rglob("*"))

    CALLS = ("tempo_state.read(sys.argv[2])", "tempo_db.location()", "tempo_state.records('usd')",
             "tempo_state.lease('heavy:0').__enter__()", "tempo_state.leased('run:a')",
             "tempo_state.lease('fleet-slots').__enter__()",
             "tempo_state.create(sys.argv[2], tempo_state.new_state('T', 'BUG', 't', 'b', 'c'))")

    def refused(self):
        self.task.mkdir(parents=True, exist_ok=True)
        before = self.listing()
        for call in self.CALLS:
            with self.subTest(call):
                line = self.run_copy(call)
                for said in (str(self.copy), "TEMPO_CACHE=<scratch folder>", "TEMPO_CHECKOUT_STORE=1"):
                    self.assertIn(said, line)
                self.assertNotIn("\n", line)
        self.assertEqual(self.listing(), before)

    def test_a_checkout_is_refused_and_changes_nothing(self):
        (self.copy / ".git").mkdir()
        self.refused()
        self.assertEqual(self.run_copy("tempo_state.records('usd')", TEMPO_CHECKOUT_STORE="1"), "OK")

    def test_a_worktree_is_refused(self):
        (self.copy / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        self.refused()

    def test_the_same_copy_without_git_works(self):
        self.assertEqual(self.run_copy(self.CALLS[-1]), "OK")
        self.assertTrue((self.tmp / "home" / ".tempo" / "tempo.db").is_file())

    def test_a_home_repo_does_not_count(self):
        (self.tmp / "home").mkdir()
        git(self.tmp / "home", "init", "-q")
        (self.copy / "plugins" / ".git").mkdir()
        (self.tmp / ".git").mkdir()
        self.assertEqual(self.run_copy(self.CALLS[-1]), "OK")

    def test_run_leases_never_reach_the_machines_store(self):
        (self.copy / ".git").mkdir()
        cache = self.tmp / "scratch"
        self.assertEqual(self.run_copy("tempo_state.lease('heavy:0').__enter__()", TEMPO_CACHE=str(cache)), "OK")
        self.assertTrue((cache / "tempo.db").is_file())
        self.assertFalse((self.tmp / "home" / ".tempo").exists())
        locks = self.tmp / "locks"
        self.assertEqual(self.run_copy("tempo_state.lease('heavy:0').__enter__()", TEMPO_LOCK_DIR=str(locks)), "OK")
        self.assertTrue((locks / "tempo.db").is_file())
        self.assertFalse((self.tmp / "home" / ".tempo").exists())


if __name__ == "__main__":
    unittest.main()
