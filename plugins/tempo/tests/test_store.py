"""Tests for the access functions of tempo_state.py on the store: identity, rows, records, processes, leases and the
place of the store.

Run: python3 -m unittest discover -s <plugin>/tests -v
Every test has a HOME, a cache, a lock folder and a machine file of its own, and switches the import groups on in this
process only.
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_db  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402
import tempo_state  # noqa: E402

GROUPS = {"tasks", "fleet", "campaign", "notify", "run"}
UNSET = ("TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME", "TEMPO_PYTHON_SWITCH", "GIT_DIR", "GIT_COMMON_DIR",
         "GIT_WORK_TREE")


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                   check=True, capture_output=True)


def state(label="T-001", **more):
    return {**tempo_state.new_state(label, "FEATURE", "A title", "develop", "abc1234"), **more}


class Case(unittest.TestCase):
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
        self.switch(GROUPS)
        self.repo = self.checkout("repo")
        self.task = self.repo / ".tempo" / "T-001"

    def switch(self, groups):
        patch = mock.patch.object(tempo_state, "STORE_GROUPS", set(groups))
        patch.start()
        self.addCleanup(patch.stop)

    def checkout(self, name, remote=None):
        folder = self.tmp / name
        folder.mkdir(parents=True)
        git(folder, "init", "-q")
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

    def child(self, code, *args):
        """Run `code` in a process of its own, with the store switched on."""
        head = ("import os, signal, sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n"
                "tempo_state.STORE_GROUPS |= {'tasks', 'fleet', 'campaign', 'notify', 'run'}\n")
        return subprocess.run([sys.executable, "-c", head + code, str(SCRIPTS), *map(str, args)],
                              capture_output=True, text=True, timeout=60)


class Gate(Case):
    def test_a_group_that_is_not_switched_has_no_store_side(self):
        self.switch(())
        for call in (lambda: tempo_state.read(self.task), lambda: tempo_state.create(self.task, state()),
                     lambda: tempo_state.sessions(), lambda: tempo_state.records("fleet"),
                     lambda: tempo_state.record("watcher", "campaign"), lambda: tempo_state.leased("heavy:0"),
                     lambda: tempo_state.lease("hold:x:1").__enter__()):
            with self.assertRaises(NotImplementedError):
                call()
        self.assertFalse(self.task.exists())

    def test_watchers_of_one_side_need_only_that_group(self):
        self.switch({"fleet"})
        self.assertEqual(tempo_state.records("watcher", "fleet"), {})
        with self.assertRaises(NotImplementedError):
            tempo_state.records("watcher")

    def test_the_errors_are_the_stores(self):
        self.assertIs(tempo_state.StoreError, tempo_db.StoreError)
        self.assertIs(tempo_state.NotImported, tempo_db.NotImported)
        self.assertEqual(tempo_state.STORE_GROUPS, GROUPS)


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
        head = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n"
                "tempo_state.STORE_GROUPS |= {'run'}\n")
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
        self.assertEqual(len(self.session()["dirs"]), 2)
        tempo_state.register(self.task, 0)
        self.assertEqual(len(self.rows("sessions")), 1)


class Kinds(Case):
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

    def test_no_location_moves_nothing(self):
        self.home_store()
        self.names(self.second)
        self.use()
        before = (self.machine(), listing(self.tmp / "other"), listing(self.tmp / "home"))
        self.names(None)
        out = self.use()
        self.assertIn("names no", out)
        self.assertIn(str(self.second), out)
        self.assertEqual((self.machine(), listing(self.tmp / "other"), listing(self.tmp / "home")), before)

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
        self.assertFalse((self.tmp / "home" / ".tempo").exists())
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

        for line in self.renames(first, lines, "Move-Item "):
            self.assertTrue(line.startswith(f"Move-Item -LiteralPath {powershell(str(first))[:-1]}"), line)
            self.assertIn(f" -Destination {powershell(str(first) + '.moved-')[:-1]}", line)
        for line in self.renames(first, lines, "move "):
            self.assertTrue(line.startswith(f'move "{first}'), line)
            self.assertIn(f'" "{first}.moved-', line)
            self.assertEqual(line.count('"'), 4, line)
        self.assertIn("& " + " ".join(map(powershell, again)), lines)
        self.assertIn(" ".join(f'"{word}"' for word in again), lines)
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

    def test_a_writer_during_the_move(self):
        self.home_store()
        writers = []

        def at(point):
            if point == "copied":
                writers.append(subprocess.Popen(
                    [sys.executable, "-c", "import sys\nsys.path.insert(0, sys.argv[1])\nimport tempo_state\n"
                     "tempo_state.STORE_GROUPS |= {'tasks'}\nprint('up', flush=True)\n"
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


class Broken(Case):
    def home_store(self):
        os.environ.pop("TEMPO_CACHE")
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
                self.assertFalse(self.folder.exists())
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
        self.assertFalse(self.folder.exists())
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
                "tempo_state.STORE_GROUPS |= {'tasks', 'run', 'fleet'}\n"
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
