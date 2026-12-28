"""Tests for tempo_import.py: the one-time import of the old files, its Backup and its deletion.

Run: python3 -m unittest discover -s <plugin>/tests -v
Every test has a HOME, a cache, a lock folder, a machine file and a working folder of its own, writes its old files by
hand there, and fails on any deletion outside its scratch folder.
"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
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
import tempo_import  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

UNSET = ("TEMPO_CHECKOUT_STORE", "TEMPO_CACHE", "XDG_CONFIG_HOME", "TEMPO_PYTHON_SWITCH", "GIT_DIR", "GIT_COMMON_DIR",
         "GIT_WORK_TREE", "TEMPO_OWNER")
WRITTEN = 1_790_000_000  # the write time of the old files, long before now


class Kill(BaseException):
    """Stands for a killed process: no handler of the import catches it."""


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                   check=True, capture_output=True)


def state(label="T-001", **more):
    s = tempo_state.new_state(label, "FEATURE", "A title", "develop", "abc1234")
    s.update(started="2026-12-01 09:00", stage_since="2026-12-01 09:00")
    s.update(more)
    return s


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def arc(path):
    return os.path.realpath(path).lstrip("/")


@contextlib.contextmanager
def other_process(*words):
    """The pid of a process that runs for the block, with `words` in its command line."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words])
    try:
        yield process.pid
    finally:
        process.kill()
        process.wait()


class Case(unittest.TestCase):
    scoped = False  # TEMPO_CACHE set

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-import-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        home = self.tmp / "home"
        self.cache = self.tmp / "cache" if self.scoped else home / ".cache" / "tempo"
        env = {"HOME": str(home), "USERPROFILE": str(home), "TEMPO_LOCK_DIR": str(self.tmp / "locks"),
               "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json"), "TEMPO_NOTIFY": "0"}
        env.update({"TEMPO_CACHE": str(self.cache)} if self.scoped else {"TEMPO_CHECKOUT_STORE": "1"})
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in UNSET:
            if name not in env:
                os.environ.pop(name, None)
        self.patch(tempo_procs, "HOME_CACHE", self.cache)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.tmp)
        unlink = tempo_import._unlink_old

        def guarded(path, hash_):
            self.assertIn(self.tmp, Path(path).resolve().parents, "a deletion outside the scratch folder")
            return unlink(path, hash_)

        self.patch(tempo_import, "_unlink_old", guarded)
        self.store = (self.cache if self.scoped else home / ".tempo") / "tempo.db"
        self.repo = self.checkout("repo")
        self.task = self.repo / ".tempo" / "T-001"

    def patch(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)
        return patch

    def scope(self):
        """Set TEMPO_CACHE after the setup."""
        self.cache = self.tmp / "cache"
        os.environ["TEMPO_CACHE"] = str(self.cache)
        os.environ.pop("TEMPO_CHECKOUT_STORE", None)
        self.patch(tempo_procs, "HOME_CACHE", self.cache)
        self.store = self.cache / "tempo.db"

    def checkout(self, name):
        folder = self.tmp / name
        folder.mkdir(parents=True)
        git(folder, "init", "-q")
        return folder

    def write(self, path, content, at=WRITTEN):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        os.utime(path, (at, at))
        return path

    def register(self, folder):
        tag = hashlib.sha1(str(folder).encode()).hexdigest()[:12]
        return self.write(self.cache / "tasks" / f"{tag}.json", {"dir": str(folder), "task": folder.name})

    def old(self, folder=None, events=({"at": "2026-12-01T09:00:00+01:00", "ev": "init"},), procs=None,
            registered=True, **more):
        """A task as 0.53.1 leaves it: its state, the rendered state.md, events, the claim note and its lock file."""
        folder = folder or self.task
        s = state(folder.name, **more)
        self.write(folder / "state.json", s)
        self.write(folder / "state.md", tempo_state.render(s))
        self.write(folder / "events.jsonl", "".join(json.dumps(e) + "\n" for e in events), WRITTEN + 100)
        self.write(folder / ".claim", {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 0})
        self.write(folder / ".state.lock", "")
        if procs is not None:
            self.write(folder / "procs.json", procs, WRITTEN + 200)
        if registered:
            self.register(folder)
        return folder

    def session(self, pid, folders, at=None):
        return self.write(self.cache / "sessions" / f"{pid}.json", [str(f) for f in folders],
                          time.time() if at is None else at)

    @contextlib.contextmanager
    def claude(self):
        """A process that reads as a Claude session."""
        fake = self.tmp / "bin" / "claude"
        self.write(fake, "import time\ntime.sleep(60)\n")
        process = subprocess.Popen([sys.executable, str(fake)])
        try:
            yield process.pid
        finally:
            process.kill()
            process.wait()

    def ended_pid(self):
        process = subprocess.Popen([sys.executable, "-c", ""])
        process.wait()
        return process.pid

    def rows(self, table):
        if not self.store.exists():
            return []
        with contextlib.closing(sqlite3.connect(self.store.as_uri() + "?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute(f"SELECT * FROM {table}")]

    def files(self, *folders):
        """{path: hash} of every file below the folders, the store's own left out."""
        out = {}
        for folder in folders or (self.repo / ".tempo", self.cache, self.tmp / "machine"):
            for path in sorted(Path(folder).rglob("*")):
                if path.is_file() and not path.name.startswith("tempo.db"):
                    out[str(path)] = sha(path)
        return out

    def backups(self):
        return sorted(self.store.parent.glob("tempo.db.import-*.tar.gz"))

    def members(self):
        """{name: hash} of every file in every Backup."""
        out = {}
        for backup in self.backups():
            with tarfile.open(backup, "r:gz") as tar:
                for member in tar:
                    out[member.name] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
        return out

    def run_import(self, **kw):
        return tempo_import.run(**kw)

    def at(self, point, action, times=1):
        """Call `action` when the import reaches `point`, the first `times` times."""
        left = [times]

        def hit(now):
            if now == point and left[0]:
                left[0] -= 1
                action()

        return mock.patch.object(tempo_import, "_at", hit)

    def stopped(self, **kw):
        with self.assertRaises(tempo_import.Stopped) as raised:
            tempo_import.run(**kw)
        return raised.exception

    def assert_gone(self, before, kept=()):
        """Each file of `before` that is gone is in a Backup with the hash it had."""
        members = self.members()
        for path, hash_ in before.items():
            if not os.path.exists(path):
                self.assertEqual(members.get(arc(path)), hash_, path)
        for path in kept:
            self.assertTrue(os.path.exists(path), path)

    def read(self, folder=None):
        return tempo_state.read(folder or self.task)


def rich(tmp):
    """A state with every kind of field."""
    s = state(stage="BUILD", status="WAITING-ON-JORGE", lane="M", next="wait for the answer", waiting="state.md",
              wait_seq=2, task_branch="tempo/total", autopilot=True)
    s["counters"].update(review=1, qa=2)
    s["log"] = [["2026-12-01 09:00", "2026-12-01 09:30", "TRIAGE", "task.md", "PASS"]]
    s["work_orders"] = {"WO-01": {"worktree": "/w/wt", "branch": "tempo/total-wo-01", "status": "DONE"}}
    s["agents"] = {"a1": {"label": "builder", "output": "/w/out.log", "prompt": None, "started": "2026-12-01 10:00"}}
    s["children"] = {"api": {"folder": str(tmp / "api" / ".tempo" / "T-002"), "stage": "BUILD", "status": "RUNNING",
                             "pr": None}}
    url = "https://example.test/acme/widgets/pull/4"
    s["pr"] = url
    s["prs"] = [{**tempo_state.pr_entry(url, base="develop"), "main": True}]
    s["followups"] = [{"id": "F-1", "status": "OPEN", "text": "tidy the test", "after": [url]}]
    s["decisions"] = [{"at": "2026-12-01 09:05", "kind": "ASK", "question": "q", "choice": "c", "why": "w"}]
    s["a_later_key"] = {"kept": [1, 2.5, None, True]}
    return s


class Tasks(Case):
    def test_every_field_is_kept(self):
        source = rich(self.tmp)
        events = [{"at": "2026-12-01T09:00:00+01:00", "ev": "init"}, {"at": "2026-12-01T09:30:00+01:00", "ev": "set"}]
        rows = [{"label": "db", "pid": 0, "stop": "true"}, {"label": "web", "pid": 41, "start": "7"}]
        self.old(procs=rows, events=events)
        self.write(self.task / "state.json", source)
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task", lines)
        got = self.read()
        self.assertEqual(dict(got), {**source, "waiting": "task.md"})
        self.assertEqual(tempo_state.events(self.task), events)
        self.assertEqual(tempo_state.procs(self.task), rows)
        self.assertEqual(sorted(p.name for p in self.task.iterdir()), [".task"])

    def test_the_write_times_are_those_of_the_files(self):
        self.old(procs=[{"label": "db", "pid": 0}])
        before = ((self.task / "state.json").stat().st_mtime, (self.task / "events.jsonl").stat().st_mtime,
                  (self.task / "procs.json").stat().st_mtime)
        self.run_import()
        after = (self.read().written, tempo_state.touched(self.task), tempo_state.touched(self.task, procs=True))
        for a, b in zip(before, after):
            self.assertAlmostEqual(a, b, places=4)
        self.assertEqual((before[1], before[2]), (WRITTEN + 100, WRITTEN + 200))

    def test_a_claimed_folder_is_a_claim_row(self):
        self.write(self.task / ".claim", {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 5})
        self.register(self.task)
        self.assertIn("IMPORTED: 1 claimed folder", self.run_import())
        [row] = self.rows("tasks")
        self.assertEqual(row["status"], tempo_state.CLAIMED)
        self.assertIsNone(self.read())
        self.assertIsNotNone(tempo_state.create(self.task, state()))
        self.assertEqual(self.read()["task"], "T-001")
        self.assertEqual(len(self.rows("tasks")), 1)

    def test_parents_children_and_the_archive_are_found(self):
        api = self.checkout("api")
        self.old(children={"api": {"folder": str(api / ".tempo" / "T-002"), "stage": "BUILD"}})
        self.old(api / ".tempo" / "T-002", registered=False, parent=str(self.task))
        self.old(api / ".tempo" / "T-003", registered=False)
        self.old(self.repo / ".tempo" / "archive" / "T-000", registered=False)
        os.chdir(api)  # a link alone brings in T-002; T-003 beside it needs a checkout the run scans
        self.assertIn("IMPORTED: 4 tasks", self.run_import())
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")),
                         [".tempo/T-001", ".tempo/T-002", ".tempo/T-003", ".tempo/archive/T-000"])

    def test_a_link_is_followed_only_to_a_task_folder_of_tempo(self):
        api = self.checkout("api")
        child = self.old(api / ".tempo" / "T-002", registered=False)
        outside = self.old(self.tmp / "otherapp", registered=False)  # TEMPO's state, but in no .tempo/
        foreign = self.tmp / "other" / ".tempo" / "cache"
        self.write(foreign / "state.json", {"name": "not TEMPO's"})
        links = {"api": str(child), "up": "../otherapp", "other": str(foreign)}
        self.old(children={k: {"folder": v, "stage": "BUILD"} for k, v in links.items()})
        os.chdir(self.repo)
        lines = self.run_import()
        self.assertIn("IMPORTED: 2 tasks", lines, lines)
        for folder in (outside, foreign):
            self.assertTrue((folder / "state.json").is_file(), folder)
            self.assertFalse((folder / ".task").exists(), folder)
            self.assertTrue(any(x.startswith(f"SKIPPED: {folder}: ") and "link" in x for x in lines), lines)
        self.assertEqual([x for x in lines if x.startswith("IMPORTED OUTSIDE")],
                         [f"IMPORTED OUTSIDE: {child}: it is not in the current checkout"])

    def test_an_entry_of_tempo_that_links_outside_it_is_left(self):
        outside = [self.old(self.tmp / name, registered=False) for name in ("otherapp", "elsewhere/T-009")]
        self.old(registered=False)
        entries = [self.repo / ".tempo" / "x", self.repo / ".tempo" / "archive" / "T-009"]
        os.symlink(outside[0], entries[0])
        os.symlink(self.tmp / "elsewhere", entries[1].parent)
        os.chdir(self.repo)
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task", lines, lines)
        for folder, entry in zip(outside, entries):
            self.assertTrue((folder / "state.json").is_file(), folder)
            self.assertFalse((folder / ".task").exists(), folder)
            self.assertTrue(any(x.startswith(f"SKIPPED: {entry}: ") and "link" in x for x in lines), lines)

    def test_a_folder_that_is_not_tempos_is_left_wherever_it_is_listed(self):
        cache = self.repo / ".tempo" / "cache"  # listed in a real .tempo/
        self.write(cache / "state.json", {"name": "not TEMPO's"})
        self.write(cache / "events.jsonl", '{"a": 1}\n')
        clone = self.checkout("projects/clone")  # its .tempo is a link to the folder it lies in
        os.symlink("..", clone / ".tempo")
        foreign = clone.parent / "otherapp"
        self.write(foreign / "state.json", {"name": "not TEMPO's"})
        self.write(foreign / "events.jsonl", '{"a": 1}\n')
        renamed = clone.parent / "copy"  # TEMPO's fields, in a folder that is not called after its task
        self.old(renamed, registered=False)
        self.write(renamed / "state.json", state("T-001"))
        self.old(clone.parent / "T-002", registered=False)
        again = self.old(clone.parent / "archive" / "T-000-2", registered=False)  # as a second archive names it
        self.write(again / "state.json", state("T-000"))
        before = self.files(cache, foreign, renamed)
        os.chdir(clone)
        lines = self.run_import()
        os.chdir(self.repo)
        lines += self.run_import()
        self.assertEqual(self.files(cache, foreign, renamed), before, lines)
        for folder in (cache, clone / ".tempo" / "otherapp", clone / ".tempo" / "copy"):
            self.assertTrue(any(x.startswith(f"SKIPPED: {folder}: ") for x in lines), (folder, lines))
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")),
                         [".tempo/T-002", ".tempo/archive/T-000-2"], lines)

    def test_a_neighbour_with_no_state_json_is_left_where_tempo_links_outside(self):
        clone = self.checkout("projects/clone")
        os.symlink("..", clone / ".tempo")
        near = clone.parent
        self.write(near / "rendered" / "state.md", tempo_state.render(state("T-005")))
        self.write(near / "early" / "state.md", "TASK STATE  T-006\nFLOW: BUG\n")
        self.write(near / "early" / "events.jsonl", '{"a": 1}\n')
        self.write(near / "early" / ".claim", {"claimed": "2026-12-01 09:00"})
        self.write(near / "nameless" / "state.md", "TASK STATE\n")
        self.write(near / "claimed" / ".claim", {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 0})
        self.write(near / "archive" / "old" / "state.md", tempo_state.render(state("T-007")))
        left = [near / x for x in ("rendered", "early", "nameless", "claimed", "archive/old")]
        fits = [near / "T-008", near / "archive" / "T-009-2"]
        self.write(fits[0] / "state.md", tempo_state.render(state("T-008")))
        self.write(fits[1] / "state.md", "TASK STATE  T-009\nFLOW: BUG\n")
        before = self.files(*left)
        os.chdir(clone)
        lines, _ = tempo_import.start(clone / ".tempo" / "claimed", list(tempo_import.GROUPS))
        lines += self.run_import()
        self.assertEqual(self.files(*left), before, lines)
        for folder in left:
            spelt = clone / ".tempo" / folder.relative_to(near)
            self.assertTrue(any(x.startswith(f"SKIPPED: {spelt}: ") and "leads outside" in x for x in lines),
                            (spelt, lines))
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")), [".tempo/T-008", ".tempo/archive/T-009-2"])

    def test_a_claim_alone_is_still_taken_where_tempo_links_inside(self):
        (self.repo / "state").mkdir()
        os.symlink("state", self.repo / ".tempo")
        self.write(self.task / ".claim", {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 0})
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 1 claimed folder", self.run_import())

    def test_what_is_not_tempos_is_in_no_list_of_unreadable_tasks(self):
        self.old()
        self.write(self.repo / ".tempo" / "cache" / "state.json", {"name": "not TEMPO's"})
        os.chdir(self.repo)
        self.run_import()
        unreadable = []
        self.assertEqual(len(tempo_state.tasks(self.repo, unreadable=unreadable)), 1)
        self.assertEqual(unreadable, [])
        with self.assertRaises(tempo_state.NotImported) as raised:  # asked for by its name it is still told
            self.read(self.repo / ".tempo" / "cache")
        self.assertIn("move it out of .tempo/", str(raised.exception))

    def test_a_checkout_that_a_command_names_is_said_to_be_outside(self):
        (self.repo / ".tempo").mkdir()
        for name, runs_there in (("other", False), ("third", True)):
            holder = self.checkout(name)
            folders = [self.old(holder / ".tempo" / x, registered=False) for x in ("T-001", "T-002")]
            os.chdir(holder if runs_there else self.repo)
            lines, _ = tempo_import.start(folders[0], ["tasks"])
            self.assertIn("IMPORTED: 2 tasks", lines)
            self.assertEqual([x.split(": ")[1] for x in lines if x.startswith("IMPORTED OUTSIDE: ")],
                             [] if runs_there else list(map(str, folders)), lines)

    def linked(self):
        """(the checkout only a link led to, the task the link brought in from it)."""
        api = self.checkout("api")
        child = self.old(api / ".tempo" / "T-002", registered=False)
        self.old(children={"a": {"folder": str(child), "stage": "BUILD"}})
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 2 tasks", self.run_import())
        os.chdir(api)
        return api, child

    def later(self, folder, **more):
        self.old(folder, registered=False, **more)
        for path in folder.iterdir():
            os.utime(path, (time.time() + 60,) * 2)
        return folder

    def test_later_old_files_in_a_checkout_a_link_led_to_are_only_warned_of(self):
        api, child = self.linked()
        for folder in (self.later(child, next="by the older one"), self.later(api / ".tempo" / "T-009")):
            with self.subTest(folder.name):
                before = self.files(folder)
                for _ in range(2):
                    lines, warning = tempo_import.start(child, ["tasks"])
                    self.assertEqual(lines, [])
                    self.assertIn("WARN: OLD FILES: ", warning or "")
                self.assertEqual(self.files(folder), before)
        self.assertEqual(len(self.rows("tasks")), 2)
        self.assertIn("IMPORTED: 1 task", self.run_import())  # asked for, it is imported

    def test_what_was_there_before_is_imported_without_the_later_files(self):
        api, child = self.linked()
        beside = self.old(api / ".tempo" / "T-003", registered=False)
        later = self.later(api / ".tempo" / "T-009")
        before = self.files(later)
        lines, warning = tempo_import.start(child, ["tasks"])
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertEqual(self.read(beside)["task"], "T-003")
        self.assertIn("WARN: OLD FILES: ", warning or "")
        lines, warning = tempo_import.start(child, ["tasks"])
        self.assertEqual((lines, self.files(later)), ([], before))
        self.assertIn(str(later), warning or "")

    def test_a_second_link_does_not_make_later_files_old_ones(self):
        api, child = self.linked()
        later = self.later(api / ".tempo" / "T-009")
        second = self.later(api / ".tempo" / "T-010")
        third = self.checkout("third")
        self.old(third / ".tempo" / "T-001", registered=False, parent=str(second))
        real = time.time
        with mock.patch.object(tempo_state.time, "time", lambda: real() + 3600):
            os.chdir(third)
            self.assertIn("IMPORTED: 2 tasks", self.run_import())
        before = self.files(later)
        os.chdir(api)
        lines, warning = tempo_import.start(child, ["tasks"])
        self.assertEqual((lines, self.files(later)), ([], before))
        self.assertIn(str(later), warning or "")

    def data_checkout(self):
        """A checkout whose .tempo is a link to a data folder, with two tasks that 0.53.1 registered by real path."""
        data = self.tmp / "tempo-data"
        data.mkdir()
        os.symlink(data, self.repo / ".tempo")
        self.old(data / "T-001", children={"s": {"folder": str(data / "T-002"), "stage": "BUILD"}})
        self.old(data / "T-002", parent=str(data / "T-001"))
        self.session(self.ended_pid(), [data / "T-001"])
        return data

    def test_records_of_a_linked_tempo_folder_are_tasks_of_its_checkout(self):
        self.data_checkout()
        os.chdir(self.repo)
        lines, _ = tempo_import.start(self.task, list(tempo_import.GROUPS))
        self.assertIn("IMPORTED: 2 tasks, 1 session", lines)
        self.assertFalse([x for x in lines if x.startswith("IMPORTED OUTSIDE")], lines)
        self.assertEqual([str(f) for f, _ in tempo_state.tasks(self.repo)],
                         [str(self.repo / ".tempo" / x) for x in ("T-001", "T-002")])
        self.assertEqual(self.read()["children"]["s"]["folder"], str(self.repo / ".tempo" / "T-002"))
        self.assertEqual(len(self.rows("session_tasks")), 1)

    def test_a_task_stored_by_its_real_path_goes_to_its_checkout(self):
        data = self.data_checkout()
        self.assertIn("IMPORTED: 2 tasks, 1 session", self.run_import())  # run where nothing leads to the checkout
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")), ["T-001", "T-002"])
        self.assertEqual(len(tempo_state.tasks(self.repo)), 2)
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")), [".tempo/T-001", ".tempo/T-002"])
        self.read(data / "T-001")  # and stays there, however it is named
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")), [".tempo/T-001", ".tempo/T-002"])

    def test_nothing_is_written_through_a_link_at_a_temporary_name(self):
        self.old()
        victim = self.write(self.tmp / "victim.txt", "precious")
        for name in (f"..task.{os.getpid()}.tmp", "..task.5.tmp"):
            os.symlink(victim, self.task / name)
        with mock.patch.object(tempo_state.tempo_os.os, "urandom", side_effect=[(5).to_bytes(6, "big"), b"\1" * 6]):
            tempo_state.tempo_os.replace_text(self.task / ".task", "x\n")
        (self.task / ".task").unlink()
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertEqual(victim.read_text(), "precious")
        self.assertFalse((self.task / ".task").is_symlink())

    def test_what_names_a_folder_that_is_left_stays(self):
        api, child = self.linked()
        self.old(api / ".tempo" / "T-003", registered=False)
        later = self.later(api / ".tempo" / "T-009")
        kept = [self.register(later), self.session(self.ended_pid(), [later])]
        lines, _ = tempo_import.start(child, ["tasks"])
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertTrue(all(p.is_file() for p in kept), lines)
        os.chdir(self.repo)
        self.assertIn(str(later), tempo_import.old_files_warning() or "")
        self.assertTrue(any(x.startswith("IMPORTED: 1 task") for x in self.run_import()))

    def test_an_import_in_one_checkout_leaves_the_later_files_of_another(self):
        self.old()
        self.run_import()
        later = self.old(self.repo / ".tempo" / "T-009")
        before = self.files(later)
        other = self.checkout("other")
        folder = self.old(other / ".tempo" / "T-001")
        os.chdir(other)
        lines, warning = tempo_import.start(folder, ["tasks"])
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertEqual(self.files(later), before)
        self.assertIn(str(later), warning or "")

    def test_a_renamed_checkout_keeps_when_a_link_led_to_it(self):
        api, _ = self.linked()
        os.chdir(self.tmp)
        moved = api.rename(self.tmp / "api2")
        later = self.later(moved / ".tempo" / "T-009")
        before = self.files(later)
        os.chdir(moved)
        lines, warning = tempo_import.start(moved / ".tempo" / "T-002", ["tasks"])
        self.assertEqual((lines, self.files(later)), ([], before))
        self.assertIn(str(later), warning or "")

    def test_a_folder_of_another_checkout_is_told_with_where_to_import_it(self):
        api, _ = self.linked()
        later = self.later(api / ".tempo" / "T-009")
        for here, said in ((self.repo, f": in {api} run "), (api, ": run ")):
            os.chdir(here)
            with self.assertRaises(tempo_state.NotImported) as raised:
                self.read(later)
            self.assertIn(said, str(raised.exception))

    def test_a_folder_the_machines_own_registry_names_is_not_called_never_taken(self):
        self.scope()
        kept = self.old(self.tmp / "disk" / "T-001", registered=False)
        self.task.parent.mkdir()
        os.symlink(kept, self.task)
        self.assertIn("folder itself", tempo_import.never_taken(self.task) or "")
        home = Path(os.environ["HOME"]) / ".cache" / "tempo" / "tasks"
        for content in ({"dir": str(kept), "task": "T-001"}, "{"):
            self.write(home / "a.json", content)
            self.assertIsNone(tempo_import.never_taken(self.task), content)

    def test_a_link_that_loops_and_an_unknown_user_stop_no_import(self):
        os.symlink("loop", self.repo / "loop")
        self.old(parent=str(self.repo / "loop" / "x"))
        self.write(self.cache / "fleet" / "k.json", {"key": "k", "task_dir": "~no-such-user-here/x"})
        self.assertTrue(any(x.startswith("IMPORTED: 1 task") for x in self.run_import()))

    def test_no_run_takes_what_a_link_did_not_name_from_its_checkout(self):
        api = self.checkout("api")
        child = self.old(api / ".tempo" / "T-002", registered=False)
        unnamed = self.old(api / ".tempo" / "T-003", registered=False)
        foreign = api / ".tempo" / "cache"
        self.write(foreign / "state.json", {"name": "not TEMPO's"})
        self.write(foreign / "events.jsonl", '{"a": 1}\n')
        self.write(api / ".tempo" / ".claim.lock", "")
        self.old(children={"a": {"folder": str(child), "stage": "BUILD"}, "b": {"folder": str(foreign)}})
        os.chdir(self.repo)
        left = [unnamed, foreign, api / ".tempo" / ".claim.lock"]
        before = {**self.files(unnamed, foreign), str(left[2]): sha(left[2])}
        for said in ("IMPORTED: 2 tasks", "IMPORTED: nothing"):
            lines = self.run_import()
            self.assertIn(said, lines, lines)
            self.assertEqual({**self.files(unnamed, foreign), str(left[2]): sha(left[2])}, before, said)
            self.assertFalse((unnamed / ".task").exists() or (foreign / ".task").exists(), said)

    def test_a_checkout_a_link_led_to_is_imported_by_the_first_command_in_it(self):
        api = self.checkout("api")
        child = self.old(api / ".tempo" / "T-002", registered=False)
        beside = self.old(api / ".tempo" / "T-003", registered=False)
        self.old(children={"a": {"folder": str(child), "stage": "BUILD"}})
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 2 tasks", self.run_import())
        tempo_state.register(child, os.getpid())  # its checkout is one a warning looks at now
        self.assertIsNone(tempo_import.old_files_warning())  # T-003 was never imported: not written after the import
        os.chdir(api)
        lines, warning = tempo_import.start(child, ["tasks"])
        self.assertIn("IMPORTED: 1 task", lines, (lines, warning))
        self.assertIsNone(warning)
        self.assertEqual(self.read(beside)["task"], "T-003")

    def test_the_warning_names_the_folder_in_which_a_repaired_file_is_imported(self):
        api = self.checkout("api")
        self.old(api / ".tempo" / "T-001")
        broken = self.write(api / ".tempo" / "T-002" / "state.json", "{")
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.write(broken, state("T-002"))
        with tempo_import._naming(api / ".tempo" / "T-001"):
            warning = tempo_import.old_files_warning()
        self.assertIn(f"then in {api} run ", warning or "")
        os.chdir(api)
        self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_a_linked_task_folder_with_no_record_is_named_and_sends_nowhere(self):
        kept = self.old(self.tmp / "disk" / "T-001", registered=False)
        self.task.parent.mkdir()
        os.symlink(kept, self.task)
        os.chdir(self.repo)
        lines, _ = tempo_import.start(self.task, list(tempo_import.GROUPS))
        self.assertTrue(any(x.startswith(f"SKIPPED: {self.task}: ") and "folder itself" in x for x in lines), lines)
        with self.assertRaises(tempo_state.NotImported) as raised:
            self.read()
        self.assertNotIn("import-files", str(raised.exception))
        self.assertIn("folder itself", str(raised.exception))
        unreadable = []
        tempo_state.tasks(self.repo, unreadable=unreadable)
        self.assertEqual([("import-files" in str(e), "folder itself" in str(e)) for _, e in unreadable],
                         [(False, True)])

    def test_a_checkout_no_record_names_is_found_from_inside_it(self):
        self.old(registered=False)
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_ended_sessions_are_ended_rows(self):
        self.old()
        self.session(self.ended_pid(), [self.task])
        self.assertIn("IMPORTED: 1 task, 1 session", self.run_import())
        [row] = self.rows("sessions")
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual((row["level"], len(self.rows("session_tasks"))), (0, 1))
        self.assertEqual(tempo_state.sessions(), [])

    def test_nothing_to_import_makes_no_store(self):
        self.assertEqual(self.run_import(), ["IMPORTED: nothing"])
        self.assertFalse(self.store.exists())


class Markers(Case):
    def test_each_marker_is_recorded_as_written(self):
        self.old()
        self.old(self.repo / ".tempo" / "T-002")
        self.run_import()
        for row in self.rows("tasks"):
            self.assertIsNotNone(row["marked_at"])
            self.assertEqual((self.repo / row["folder"] / ".task").read_text().strip(), row["uid"])

    def test_a_marker_a_kill_left_out_is_written_by_the_next_run(self):
        self.old()
        with self.at("committed", self.kill), self.assertRaises(Kill):
            self.run_import()
        self.assertFalse((self.task / ".task").exists())
        self.run_import()
        self.assertTrue((self.task / ".task").is_file())

    def kill(self):
        raise Kill()


class References(Case):
    def test_a_parent_read_before_its_child_names_it(self):
        child = self.repo / ".tempo" / "T-002"
        self.old(children={"a": {"folder": str(child), "stage": "BUILD"}})
        self.old(child, parent=str(self.task))
        self.run_import()
        by = {r["folder"]: r for r in self.rows("tasks")}
        self.assertEqual(by[".tempo/T-002"]["parent_uid"], by[".tempo/T-001"]["uid"])
        [item] = [r for r in self.rows("task_items") if r["kind"] == "children"]
        self.assertEqual(json.loads(item["value"])["folder"], {"$task": by[".tempo/T-002"]["uid"]})
        self.assertAlmostEqual(tempo_db.epoch_seconds(item["updated_at"]), WRITTEN, places=4)


class Waits(Case):
    def test_a_live_session_stops_the_import(self):
        self.old()
        with self.claude() as pid:
            self.session(pid, [self.task])
            before = self.files()
            stop = self.stopped()
            self.assertIsInstance(stop, tempo_import.ImportWaits)
            self.assertEqual(stop.code, 4)
            [line] = stop.lines
            self.assertTrue(line.startswith(f"IMPORT WAITS: session pid {pid} "), line)
            self.assertIn(str(self.task), line)
            self.assertIn("close it", line)
            self.assertEqual(self.files(), before)
            self.assertFalse(self.store.exists())
        self.assertIn("IMPORTED: 1 task, 1 session", self.run_import())

    def test_a_session_file_older_than_the_process_is_no_session(self):
        self.old()
        with self.claude() as pid:
            self.session(pid, [self.task], at=time.time() - 3600)
            self.assertIn("IMPORTED: 1 task, 1 session", self.run_import())

    def test_a_process_that_is_no_claude_is_no_session(self):
        self.old()
        self.session(os.getpid(), [self.task])
        with mock.patch.object(tempo_procs, "is_claude", lambda *a: False):
            self.assertIn("IMPORTED: 1 task, 1 session", self.run_import())


    def unlisted(self):
        """The two ways a process listing that fails shows: an empty table, and the error of the Windows branch."""
        yield "an empty table", mock.patch.object(tempo_procs, "snapshot", lambda *a, **k: {})
        yield "an error", mock.patch.object(tempo_procs, "snapshot", side_effect=RuntimeError("no process table"))

    def test_processes_that_cannot_be_listed_refuse_the_import(self):
        self.old()
        self.session(self.ended_pid(), [self.task])
        before = self.files()
        for name, patch in self.unlisted():
            with self.subTest(name), patch:
                with self.assertRaisesRegex(tempo_db.StoreError, "processes cannot be listed") as raised:
                    self.run_import()
                self.assertNotIsInstance(raised.exception, tempo_import.ImportWaits)
                self.assertEqual(self.files(), before)
                self.assertFalse(self.store.exists())
                lines = self.run_import(dry_run=True)
                self.assertTrue(any("processes cannot be listed" in x for x in lines), lines)
                self.assertIn(f"DELETE: {self.task / 'state.json'}", lines)

    def test_without_a_session_file_no_listing_is_needed(self):
        self.old()
        with mock.patch.object(tempo_procs, "snapshot", lambda *a, **k: {}):
            self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_status_still_answers_when_processes_cannot_be_listed(self):
        self.old()
        self.run_import()
        self.write(self.task / "state.json", state(next="newer"))
        self.session(self.ended_pid(), [self.task])
        with mock.patch.object(tempo_procs, "snapshot", lambda *a, **k: {}):
            self.assertTrue(any(x.startswith("WARN: OLD FILES: ") for x in tempo_import.status_lines()))

    def test_a_session_that_starts_before_the_transaction_stops_the_import(self):
        self.old()
        before = self.files(self.repo / ".tempo")
        with self.claude() as pid:
            with self.at("hashed", lambda: self.session(pid, [self.task])):
                stop = self.stopped()
            self.assertIsInstance(stop, tempo_import.ImportWaits)
            self.assertEqual(stop.code, 4)
            self.assertTrue(stop.lines[-1].startswith(f"IMPORT WAITS: session pid {pid} "), stop.lines)
            self.assertEqual(self.files(self.repo / ".tempo"), before)
            self.assertEqual((self.rows("tasks"), self.rows("imported_files"), self.backups()), ([], [], []))


class Verify(Case):
    def patched(self, change):
        rebuild = tempo_import._rebuild

        def differs(db, uid):
            built = rebuild(db, uid)
            change(built)
            return built

        return mock.patch.object(tempo_import, "_rebuild", differs)

    def test_a_mismatch_rolls_back_and_deletes_nothing(self):
        self.old(next="go")
        before = self.files()
        with self.patched(lambda b: b["state"].update(next="other")):
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        [line] = stop.lines
        self.assertIn(f"{self.task / 'state.json'}: next", line)
        self.assertIn(f"db import-files --skip {self.task / 'state.json'}", line)
        self.assertEqual(self.files(), before)
        self.assertEqual((self.rows("tasks"), self.backups()), ([], []))

    def test_events_process_rows_and_claims_are_compared(self):
        claimed = self.repo / ".tempo" / "T-002"
        self.old(procs=[{"label": "db", "pid": 0}])
        self.write(claimed / ".claim", {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 5})
        self.register(claimed)
        before = self.files()
        changes = {
            "events.jsonl": lambda b: b["events"] and b["events"][0].update(ev="other"),
            "procs.json": lambda b: b["procs"] and b["procs"].pop(),
            ".claim": lambda b: b["claim"] and b["claim"].update(owner=6),
        }
        for name, change in changes.items():
            with self.subTest(name), self.patched(change):
                stop = self.stopped()
                folder = claimed if name == ".claim" else self.task
                self.assertIn(f"REFUSED: {folder / name}: ", "\n".join(stop.lines))
                self.assertEqual(self.files(), before)
                self.assertEqual((self.rows("tasks"), self.backups()), ([], []))

    def test_a_mismatch_in_the_groups_own_transaction_rolls_it_back(self):
        self.old(next="go")
        before = self.files(self.repo / ".tempo", self.cache)
        rebuild, calls = tempo_import._rebuild, []

        def differs(db, uid):
            built = rebuild(db, uid)
            calls.append(uid)
            if len(calls) > 1:  # the first comparison, in the copy of the store, finds nothing
                built["state"]["next"] = "other"
            return built

        with mock.patch.object(tempo_import, "_rebuild", differs):
            stop = self.stopped()
        self.assertEqual((stop.code, len(calls)), (5, 2))
        self.assertIn(f"{self.task / 'state.json'}: next", "\n".join(stop.lines))
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), before)
        self.assertEqual((self.rows("tasks"), self.rows("imported_files"), self.backups()), ([], [], []))

    def test_other_offsets_are_equal(self):
        self.old()

        def shift(built):
            built["events"][0]["at"] = "2026-12-01T08:00:00+00:00"

        with self.patched(shift):
            self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_skip_gets_past_a_mismatch(self):
        self.old()
        second = self.old(self.repo / ".tempo" / "T-002", next="go")

        def change(built):
            if built["state"]["task"] == "T-002":
                built["state"]["next"] = "other"

        with self.patched(change):
            self.stopped()
            lines = self.run_import(skip=[str(second / "state.json")])
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertTrue(any(x.startswith(f"SKIPPED: {second / 'state.json'}: skipped by --skip") for x in lines), lines)
        self.assertTrue((second / "state.json").is_file())
        self.assertTrue((second / "events.jsonl").is_file())
        self.assertFalse((self.task / "state.json").exists())

    def test_a_linked_path_is_the_same_folder(self):
        os.symlink(self.repo, self.tmp / "link")
        child = self.old(self.repo / ".tempo" / "T-002")
        self.old(children={"a": {"folder": str(self.tmp / "link" / ".tempo" / "T-002")}})
        self.run_import()
        self.assertEqual(self.read()["children"]["a"]["folder"], str(child))


    def test_the_printed_skip_gets_past_a_record_that_differs(self):
        self.old(registered=False)
        record = self.register(self.task)
        self.write(record, {"dir": str(self.task), "task": "T-999"})
        session = self.session(self.ended_pid(), [self.task])
        [line] = self.stopped().lines
        self.assertIn(f"{record}: task", line)
        self.assertIn(f"db import-files --skip {record}", line)
        lines = self.run_import(skip=[str(record)])
        self.assertIn("IMPORTED: 1 task, 1 session", lines)
        self.assertIn(f"SKIPPED: {record}: skipped by --skip", lines)
        self.assertTrue(record.is_file())
        self.assertFalse(session.exists())
        self.assertIn(f"SKIPPED: {record}: skipped by --skip", tempo_import.status_lines())

    def test_a_session_file_can_be_skipped(self):
        self.old()
        session = self.session(self.ended_pid(), [self.task])
        self.assertIn("IMPORTED: 1 task", self.run_import(skip=[str(session)]))
        self.assertTrue(session.is_file())
        self.assertEqual(self.rows("sessions"), [])
        self.assertIn(f"SKIPPED: {session}: skipped by --skip", tempo_import.status_lines())

    def test_a_record_that_names_a_linked_task_folder_matches(self):
        moved = self.tmp / "moved" / "T-001-big"
        self.old(moved, registered=False)
        self.task.parent.mkdir(parents=True)
        os.symlink(moved, self.task)
        self.write(self.cache / "tasks" / "a.json", {"dir": str(self.task), "task": "T-001"})
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertEqual([r["label"] for r in self.rows("tasks")], ["T-001"])


class Crash(Case):
    """A kill at each point: the next run ends with every record once, and no file is gone that no Backup holds."""

    def crash(self, point):
        self.old(procs=[{"label": "db", "pid": 0}])
        self.old(self.repo / ".tempo" / "T-002")
        self.session(self.ended_pid(), [self.task])
        before = self.files(self.repo / ".tempo", self.cache)

        def kill():
            raise Kill()

        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()
        self.assert_gone(before)
        self.run_import()
        self.assertEqual(sorted(r["folder"] for r in self.rows("tasks")), [".tempo/T-001", ".tempo/T-002"])
        self.assertEqual((len(self.rows("sessions")), len(self.rows("events")), len(self.rows("procs"))), (1, 2, 1))
        self.assertEqual(sorted(self.files(self.repo / ".tempo", self.cache)),
                         [str(self.task / ".task"), str(self.repo / ".tempo" / "T-002" / ".task")])
        self.assert_gone(before)
        self.assertEqual(list(self.store.parent.glob("*.part")), [])
        self.assertEqual({r["state"] for r in self.rows("imported_files")}, {"deleted"})

    def test_after_the_list(self):
        self.crash("listed")

    def test_after_the_hashes(self):
        self.crash("hashed")

    def test_inside_the_transaction(self):
        self.crash("inserted")

    def test_while_the_backup_is_written(self):
        self.crash("backup-writing")

    def test_after_the_backup(self):
        self.crash("backed-up")

    def test_after_the_commit(self):
        self.crash("committed")

    def test_after_a_part_of_the_markers(self):
        self.crash("marker")

    def test_after_the_flush(self):
        self.crash("flushed")

    def test_between_two_deletes_of_one_folder(self):
        self.crash("deleted-one")


class Skips(Case):
    def test_a_file_that_cannot_be_parsed_keeps_its_folder(self):
        second = self.old(self.repo / ".tempo" / "T-002")
        self.old()
        whole = (second / "state.json").read_text()
        self.write(second / "state.json", whole[:len(whole) // 2])
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertTrue(any(x.startswith(f"SKIPPED: {second / 'state.json'}: it is no JSON") for x in lines), lines)
        self.assertEqual(sorted(p.name for p in second.iterdir()),
                         [".claim", ".state.lock", "events.jsonl", "state.json", "state.md"])
        self.assertTrue(any(x.startswith(f"SKIPPED: {second / 'state.json'}: it is no JSON")
                            for x in tempo_import.status_lines()))
        self.write(second / "state.json", whole)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertFalse((second / "state.json").exists())
        self.assertFalse(any(x.startswith("SKIPPED") for x in tempo_import.status_lines()))

    def test_a_file_changed_after_the_commit_is_kept(self):
        self.old()

        def append():
            with open(self.task / "events.jsonl", "a") as f:
                f.write('{"ev": "late"}\n')

        with self.at("committed", append):
            lines = self.run_import()
        self.assertIn(f"SKIPPED: {self.task / 'events.jsonl'}: it changed after it was read", lines)
        self.assertIn("late", (self.task / "events.jsonl").read_text())
        self.assertFalse((self.task / "state.json").exists())

    def test_a_line_written_while_the_folder_is_deleted_is_kept(self):
        self.old()

        def append():
            with open(self.task / "events.jsonl", "a") as f:
                f.write('{"ev": "late"}\n')

        with self.at("deleted-one", append):
            self.run_import()
        self.assertIn("late", (self.task / "events.jsonl").read_text())

    def test_an_unknown_file_and_a_record_that_names_nothing_stay(self):
        self.old()
        stray = self.write(self.task / "notes.bin", "x")
        other = self.write(self.cache / "tasks" / "zz.txt", "x")
        odd = self.write(self.cache / "sessions" / "read.me", "x")
        bad = self.write(self.cache / "tasks" / "bad.json", [1])
        waits = self.write(self.cache / "notify" / "waits" / "w.txt", {"dir": str(self.task)})
        lines = self.run_import()
        self.assertTrue(any(x.startswith(f"SKIPPED: {bad}: it is no object") for x in lines), lines)
        self.assertTrue(any(x.startswith(f"SKIPPED: {bad}: it is no object") for x in tempo_import.status_lines()))
        for path in (stray, other, odd, bad, waits):
            self.assertTrue(path.exists(), path)


    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user cannot enter")
    def test_a_session_that_names_a_folder_below_a_closed_one_stops_nothing_else(self):
        self.old()
        closed = self.old(self.checkout("other") / ".tempo" / "T-001", registered=False)
        session = self.session(self.ended_pid(), [closed])
        os.chmod(closed.parent, 0)
        self.addCleanup(os.chmod, closed.parent, 0o700)
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertTrue(any(x.startswith(f"SKIPPED: {closed}: the folder may not be entered") for x in lines), lines)
        self.assertTrue(session.is_file())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user cannot enter")
    def test_a_session_that_alone_names_a_closed_folder_is_kept(self):
        folder = self.old(registered=False)
        session = self.session(self.ended_pid(), [folder])
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, 0o700)
        for turn in (1, 2):
            with self.subTest(turn=turn):
                lines = self.run_import()
                self.assertTrue(any(x.startswith(f"SKIPPED: {folder}: the folder may not be entered") for x in lines),
                                lines)
                self.assertTrue(session.is_file())
        os.chmod(folder, 0o700)
        self.assertIn("IMPORTED: 1 task, 1 session", self.run_import())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user cannot enter")
    def test_a_parent_or_child_below_a_closed_folder_is_kept_as_written(self):
        for n, closed_at in enumerate(("the checkout", "its .tempo", "the task folder")):
            with self.subTest(closed_at):
                other = self.checkout(f"other-{n}")
                far = self.old(other / ".tempo" / "T-007", registered=False)
                self.write(far / ".task", "f" * 32 + "\n")  # the Marker of a task: it is not to be taken over
                task = self.old(self.repo / ".tempo" / f"T-1{n}", parent=str(far),
                                children={"a": {"folder": str(far), "stage": "BUILD"}})
                closed = {"the checkout": other, "its .tempo": other / ".tempo", "the task folder": far}[closed_at]
                os.chmod(closed, 0)
                self.addCleanup(lambda path=closed: path.exists() and os.chmod(path, 0o700))
                lines = self.run_import()
                self.assertIn("IMPORTED: 1 task", lines, lines)
                read = self.read(task)
                self.assertEqual((read["parent"], read["children"]["a"]["folder"]), (str(far), str(far)))
                self.assertIsNone(next(r for r in self.rows("tasks") if r["label"] == task.name)["parent_uid"])
                os.chmod(closed, 0o700)
                self.assertFalse(any(r["label"] == "T-007" for r in self.rows("tasks")))
                shutil.rmtree(other)


class Deletes(Case):
    def test_exactly_the_old_files_of_tasks_go(self):
        self.old(procs=[])
        self.write(self.task / ".procs.lock", "")
        self.write(self.repo / ".tempo" / ".claim.lock", "")
        self.session(self.ended_pid(), [self.task])
        for name in ("task.md", "spec.md", "ticket.json", "decisions.md"):
            self.write(self.task / name, "kept")
        for path in ("notify/runner.json", "logs/a.log", "reports/r.md", "locks/heavy-0.lock"):
            self.write(self.cache / path, "{}")
        before = self.files()
        planned = {line.split(" ", 1)[1] for line in self.run_import(dry_run=True) if line.startswith("DELETE: ")}
        self.run_import()
        after = self.files()
        self.assertEqual({p for p in before if p not in after}, planned)
        self.assertEqual({Path(p).relative_to(self.repo).as_posix() for p in planned if str(self.repo) in p},
                         {".tempo/.claim.lock", *(f".tempo/T-001/{n}" for n in (
                             "state.json", "state.md", "events.jsonl", "procs.json", ".claim", ".state.lock",
                             ".procs.lock"))})
        self.assertEqual(sum(1 for p in planned if str(self.cache) in p), 2)
        runner = str(self.cache / "notify" / "runner.json")  # the import points it to this version
        self.assertEqual({p: h for p, h in before.items() if p in after and p != runner},
                         {p: h for p, h in after.items() if p in before and p != runner})
        self.assertNotEqual(after[runner], before[runner])
        self.assertEqual([p for p in after if p not in before and Path(p).parent != self.tmp / "machine"],
                         [str(self.task / ".task")])


class DryRun(Case):
    def listing(self):
        return {str(p): sha(p) if p.is_file() else None for p in self.tmp.rglob("*") if p.name != "claude"}

    def test_reports_a_mismatch_and_changes_nothing(self):
        self.old(next="go")
        before = self.listing()
        rebuild = tempo_import._rebuild

        def differs(db, uid):
            built = rebuild(db, uid)
            built["state"]["next"] = "other"
            return built

        with mock.patch.object(tempo_import, "_rebuild", differs):
            stop = self.stopped(dry_run=True)
        self.assertEqual(stop.code, 5)
        self.assertTrue(any(f"{self.task / 'state.json'}: next" in x for x in stop.lines), stop.lines)
        self.assertTrue(any(x == f"DELETE: {self.task / 'state.json'}" for x in stop.lines), stop.lines)
        self.assertEqual(self.listing(), before)

    def test_names_live_sessions_and_goes_on(self):
        self.old()
        with self.claude() as pid:
            self.session(pid, [self.task])
            before = self.listing()
            lines = self.run_import(dry_run=True)
            self.assertTrue(any(x.startswith(f"IMPORT WAITS: session pid {pid} ") for x in lines), lines)
            self.assertIn(f"DELETE: {self.task / 'state.json'}", lines)
            self.assertEqual(self.listing(), before)

    def test_an_older_store_is_only_read(self):
        self.old()
        self.run_import()
        self.old(self.repo / ".tempo" / "T-002")
        with contextlib.closing(sqlite3.connect(self.store)) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("UPDATE tasks SET label = 'T-001'")
            con.commit()
            before = (sha(self.store), sha(f"{self.store}-wal"))
            later = tempo_db.Migration(2, ("ALTER TABLE tasks ADD COLUMN owner TEXT NOT NULL DEFAULT ''",), False)
            with mock.patch.multiple(tempo_db, MIGRATIONS=[*tempo_db.MIGRATIONS, later], SCHEMA=2):
                self.assertTrue(any(x.startswith("DELETE: ") for x in self.run_import(dry_run=True)))
            self.assertEqual((sha(self.store), sha(f"{self.store}-wal")), before)

    def test_runs_from_a_checkout(self):
        self.old()
        os.environ.pop("TEMPO_CHECKOUT_STORE")
        before = self.listing()
        with mock.patch.object(tempo_state.tempo_db.tempo_python, "checkout", lambda leases=False: self.tmp):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(tempo_state.main(["db", "import-files", "--dry-run"]), 0)
        self.assertIn("DELETE: ", out.getvalue())
        self.assertEqual(self.listing(), before)

    def campaign_record(self, cid, **more):
        rec = {"id": cid, "nodes": {}, **more}
        return rec, self.write(self.cache / "campaigns" / cid / "campaign.json", rec)

    def test_a_campaign_is_listed_and_nothing_changes(self):
        _, record = self.campaign_record("c-1", state="PAUSED")
        data = [record, self.write(self.cache / "campaigns" / "watcher.state", {"seen": {}}),
                self.write(self.cache / "campaigns" / "watch.lock", "")]
        before = self.files(self.cache)
        lines = self.run_import(dry_run=True)
        self.assertEqual({x for x in lines if x.startswith("DELETE: ")}, {f"DELETE: {p}" for p in data})
        self.assertEqual(self.files(self.cache), before)
        self.assertEqual((self.backups(), self.store.exists()), ([], False))

    def test_a_finished_campaign_delivered_as_a_stack_stays_as_it_is(self):
        rec, path = self.campaign_record("s-1", state="DONE", ended=1.0, settings={"delivery": "stack"},
                                         plan={"nodes": []})
        self.assertIn(f"DELETE: {path}", self.run_import(dry_run=True))
        self.run_import()
        self.assertEqual(tempo_state.record("campaign", "s-1"), rec)


class Command(Case):
    """`db import-files` as the command line gives it, with the exit codes."""

    scoped = True

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tempo_state.main(["db", *args])
        return code, out.getvalue() + err.getvalue()

    def test_the_exit_codes_and_the_status(self):
        self.old()
        with self.claude() as pid:
            self.session(pid, [self.task])
            code, out = self.main("import-files")
            self.assertEqual((code, out.startswith("IMPORT WAITS: ")), (4, True), out)
        code, out = self.main("import-files")
        self.assertEqual(code, 0, out)
        self.assertIn("IMPORTED: 1 task", out)
        code, out = self.main("status")
        self.assertEqual(code, 0, out)
        self.assertIn("IMPORTED GROUPS: tasks at ", out)
        [backup] = self.backups()
        self.assertIn(f"BACKUP: {backup}: group tasks", out)


class Isolation(Case):
    scoped = True

    def test_only_the_cache_and_the_folders_it_names_are_read(self):
        self.old()
        other = self.old(self.repo / ".tempo" / "T-002", registered=False)
        before = self.files(other)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertEqual(self.files(other), before)

    def test_a_live_session_of_the_machine_that_lists_a_folder_is_waited_for(self):
        self.old()
        home = Path(os.environ["HOME"]) / ".cache" / "tempo" / "sessions"
        with self.claude() as pid:
            self.write(home / f"{pid}.json", [str(self.task)], time.time())
            self.assertIsInstance(self.stopped(), tempo_import.ImportWaits)

    def test_a_session_of_the_machine_is_waited_for_through_a_linked_folder(self):
        self.old(registered=False)
        os.symlink(self.repo, self.tmp / "link")
        linked = self.tmp / "link" / ".tempo" / "T-001"
        self.write(self.cache / "tasks" / "a.json", {"dir": str(linked), "task": "T-001"})
        home = Path(os.environ["HOME"]) / ".cache" / "tempo" / "sessions"
        with self.claude() as pid:
            self.write(home / f"{pid}.json", [str(self.task)], time.time())
            self.assertIsInstance(self.stopped(), tempo_import.ImportWaits)
        self.assertTrue((self.task / "state.json").is_file())

    def test_no_folder_is_taken_when_the_machine_s_own_tasks_cannot_be_told(self):
        home = Path(os.environ["HOME"]) / ".cache" / "tempo" / "tasks"
        for name in ("the registry", "one record"):
            with self.subTest(name):
                self.old()
                record = self.write(home / "a.json", {"dir": str(self.task), "task": "T-001"})
                closed = home if name == "the registry" else record
                before = self.files(self.task)
                os.chmod(closed, 0)
                try:
                    lines = self.run_import()
                finally:
                    os.chmod(closed, 0o700)
                self.assertTrue([x for x in lines if x.startswith(f"SKIPPED: {closed}: ")], lines)
                self.assertTrue([x for x in lines if x.startswith(f"SKIPPED: {self.task}: ")], lines)
                self.assertEqual(self.files(self.task), before)
                self.assertNotIn(self.task.name, [r["label"] for r in self.rows("tasks")])
                record.unlink()
                self.assertIn("IMPORTED: 1 task", "\n".join(self.run_import()))  # with the registry readable again
                self.task = self.repo / ".tempo" / "T-002"

    def test_what_a_killed_import_left_waits_for_a_session_of_the_machine(self):
        def kill():
            raise Kill()

        self.old()
        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()
        home, before = Path(os.environ["HOME"]) / ".cache" / "tempo", self.files(self.task)
        (home / "tasks").mkdir(parents=True)
        os.chmod(home / "tasks", 0)
        self.addCleanup(os.chmod, home / "tasks", 0o700)
        with self.claude() as pid:
            self.write(home / "sessions" / f"{pid}.json", [str(self.task)], time.time())
            self.assertIsInstance(self.stopped(), tempo_import.ImportWaits)
            self.assertTrue([x for x in self.run_import(dry_run=True) if x.startswith("IMPORT WAITS:")])
        self.assertEqual(self.files(self.task), before)

    def test_a_checkout_is_refused(self):
        self.old()
        os.environ.pop("TEMPO_CACHE")
        before = self.files()
        with mock.patch.object(tempo_db.tempo_python, "checkout", lambda leases=False: self.tmp):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(tempo_state.main(["db", "import-files"]), 5)
        self.assertIn(str(self.tmp), err.getvalue())
        self.assertIn("git checkout", err.getvalue())
        self.assertEqual(self.files(), before)


class Race(Case):
    def test_two_first_runs(self):
        self.old()
        self.old(self.repo / ".tempo" / "T-002")
        meet = threading.Barrier(2)
        seen = threading.local()

        def hit(point):
            if point == "hashed" and not getattr(seen, "met", False):
                seen.met = True
                meet.wait(30)

        out = []

        def first():
            try:
                out.append(self.run_import())
            except BaseException as e:  # shown by the assertion below
                out.append(e)

        with mock.patch.object(tempo_import, "_at", hit):
            threads = [threading.Thread(target=first) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(120)
        self.assertEqual([type(x) for x in out], [list, list], out)
        self.assertEqual(len(self.rows("tasks")), 2)
        self.assertEqual(len(self.rows("events")), 2)
        self.assertEqual(self.files(self.repo / ".tempo").keys(),
                         {str(self.task / ".task"), str(self.repo / ".tempo" / "T-002" / ".task")})

    def test_the_import_waits_longer_than_an_ordinary_write(self):
        self.old()
        limits, real = [], tempo_db.open_backend

        def opened(settings, limit=30.0):
            limits.append(limit)
            return real(settings, limit)

        with mock.patch.object(tempo_db, "open_backend", opened):
            self.run_import()
        self.assertEqual(limits[0], 300)


class OldPluginLater(Case):
    def test_new_tasks_are_added_and_known_ones_stay_as_the_store_has_them(self):
        self.old(next="from the start")
        self.run_import()
        self.assertIsNone(tempo_import.old_files_warning())
        later = self.old(self.repo / ".tempo" / "T-009")
        self.write(self.task / "state.json", state(next="written by the older plugin"))
        with self.claude() as pid:
            self.session(pid, [self.task])
            warning = tempo_import.old_files_warning()
            self.assertTrue(warning.startswith("WARN: OLD FILES: "), warning)
            self.assertIn(f"close the session with pid {pid}", warning)
            self.assertIn("db import-files", warning)
            self.assertEqual(self.read()["next"], "from the start")
        lines = self.run_import()
        self.assertIn(f"CONFLICT: {self.task}", lines)
        self.assertTrue(any(x.startswith("IMPORTED: 1 task") for x in lines), lines)
        self.assertEqual(self.read()["next"], "from the start")
        self.assertTrue((self.task / "state.json").is_file())
        self.assertEqual(self.read(later)["task"], "T-009")
        self.assertFalse((later / "state.json").exists())
        self.assertIsNone(tempo_import.old_files_warning())


RENDERED = """# Task State: T-007
Flow: BUG · Lane: M · Mode: FULL · Autopilot: ON · Critical · Owner: orchestrator
Rendered by tempo_state.py from state.json. Do not edit.

## 1 Task
- The total is wrong
- Started: 2026-12-01 09:00
- Base branch: develop at abc1234
- Task branch: tempo/total
- Parent: NIL
- Draft PR: yes (no CI-WAIT; GATE-PR waits on Jorge)
- Pull request: https://example.test/acme/widgets/pull/4
- Pull request (also): https://example.test/acme/api/pull/9 | repo acme/api | base develop | OPEN | depends on https://example.test/acme/widgets/pull/4
- Follow-up F-1 [OPEN] after https://example.test/acme/widgets/pull/4 merges: tidy the test
- Follow-up F-2 [DROPPED]: rename it (dropped: not needed)
- Ticket sync: start at 2026-12-01 09:05

## 2 Stage
- Current: BUILD
- Status: WAITING-ON-JORGE

## 3 Stage log
- 2026-12-01 09:00 → 09:30 (30 min) | TRIAGE | task.md | PASS
- 2026-12-01 09:40 | SPEC | spec.md | PASS
- 2026-12-01 09:45 | SPEC | GATE GATE-SPEC | Jorge: go on

## 4 Loop counters
- Review rounds: 1 of 3. Extensions: 1
- QA rounds: 1 of 3
- Document re-issues: 1
- CI rounds: 1 of 2

## 5 Work orders
- WO-01 | /w/wt | tempo/total-wo-01 | DONE

## 6 Waiting on Jorge
- state.md

## 7 Next action
- wait for the answer

## 8 Agents in flight
- a1 | builder | /w/out.log | NIL | started 2026-12-01 10:00

## 9 Child tasks
- api | /w/api/.tempo/T-002 | BUILD | RUNNING | NIL
- web | /w/web/.tempo/T-003 | DROPPED | TBD | NIL
"""

BEFORE_0_3 = """TASK STATE T-008
FLOW: FEATURE
1.1 Show the saved total.
1.2 Started: 2026-01-02 10:00.
1.3 Base branch: main at abc1234.
LANE: S
Current: BUILD
Status: RUNNING
4.1 2026-01-02 11:00 | TRIAGE | task.md | PASS
Review rounds: 1 of 3
Extensions: 2
QA rounds: 0 of 3
6.1 WO-01 | /w/wt | tempo/x | DONE
7.1 NIL
8.1 build the rest
"""


class FromStateMd(Case):
    def test_the_layout_0_53_1_renders(self):
        folder = self.repo / ".tempo" / "T-007"
        self.write(folder / "state.md", RENDERED)
        self.register(folder)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        got = self.read(folder)
        self.assertEqual((got["task"], got["flow"], got["lane"], got["stage"], got["status"], got["next"]),
                         ("T-007", "BUG", "M", "BUILD", "WAITING-ON-JORGE", "wait for the answer"))
        self.assertEqual(got["waiting"], "task.md")
        self.assertEqual(got["log"], [["2026-12-01 09:00", "2026-12-01 09:30", "TRIAGE", "task.md", "PASS"],
                                      ["2026-12-01 09:40", "SPEC", "spec.md", "PASS"]])
        self.assertEqual(got["gates"][0]["gate"], "GATE-SPEC")
        self.assertEqual((got["counters"]["review"], got["counters"]["qa"], got["counters"]["reissue"],
                          got["counters"]["ci_limit"]), (1, 1, 1, 2))
        self.assertEqual(got["work_orders"]["WO-01"]["status"], "DONE")
        self.assertEqual(got["agents"]["a1"]["output"], "/w/out.log")
        self.assertEqual([got["children"][k].get("dropped", False) for k in ("api", "web")], [False, True])
        self.assertEqual([p["url"][-1] for p in got["prs"]], ["4", "9"])
        self.assertEqual([(f["id"], f["status"]) for f in got["followups"]], [("F-1", "OPEN"), ("F-2", "DROPPED")])
        again = tempo_state.render(dict(got))
        # `show` names no state file any more, which the header 0.53.1 rendered did
        self.assertEqual(again.replace("- task.md", "- state.md"), RENDERED.replace(" from state.json", ""))
        self.assertFalse((folder / "state.md").exists())

    def test_the_layout_before_0_3_0(self):
        self.write(self.task / "state.md", BEFORE_0_3)
        self.register(self.task)
        self.run_import()
        got = self.read()
        self.assertEqual((got["task"], got["stage"], got["status"], got["next"], got["lane"]),
                         ("T-008", "BUILD", "RUNNING", "build the rest", "S"))
        self.assertEqual(got["log"], [["2026-01-02 11:00", "TRIAGE", "task.md", "PASS"]])
        self.assertEqual(got["work_orders"]["WO-01"]["branch"], "tempo/x")

    def test_a_state_md_tempo_did_not_write_is_left_alone(self):
        path = self.write(self.task / "state.md", "# Notes\n")
        self.register(self.task)
        lines = self.run_import()
        self.assertTrue(any(x.startswith(f"SKIPPED: {path}: it is no state.md") for x in lines), lines)
        self.assertEqual(path.read_text(), "# Notes\n")
        self.assertEqual(self.rows("tasks"), [])


class Backup(Case):
    def setUp(self):
        super().setUp()
        self.old(procs=[{"label": "db", "pid": 0}])
        self.session(self.ended_pid(), [self.task])
        self.before = self.files(self.repo / ".tempo", self.cache)

    def test_under_tempo_cache(self):
        self.scope()
        self.old(self.repo / ".tempo" / "T-002")  # T-001 is this machine's own task, and so is skipped
        self.run_import()
        [backup] = self.backups()
        self.assertEqual(backup.parent, self.cache)
        self.assertTrue(any(f"BACKUP: {backup}: " in x for x in tempo_import.status_lines()))

    def test_holds_every_deleted_file(self):
        self.assertEqual({str(p) for p in tempo_import.old_files("tasks")}, set(self.before))
        self.assertTrue(tempo_import.pending("tasks"))
        self.run_import()
        self.assertEqual((tempo_import.old_files("tasks"), tempo_import.pending("tasks")), ([], False))
        self.assertEqual(self.members(), {arc(p): h for p, h in self.before.items()})
        [backup] = self.backups()
        self.assertRegex(backup.name, r"\Atempo\.db\.import-tasks-\d{8}-[0-9a-f]{12}\.tar\.gz\Z")

    def test_mode_and_flush_before_the_first_delete(self):
        calls = []
        flush, unlink = tempo_os.flush, tempo_import._unlink_old

        def flushed(fd):
            calls.append(("flush", os.fstat(fd).st_ino))
            flush(fd)

        def deleted(path, hash_):
            calls.append(("delete", path))
            return unlink(path, hash_)

        with mock.patch.object(tempo_os, "flush", flushed), mock.patch.object(tempo_import, "_unlink_old", deleted):
            self.run_import()
        [backup] = self.backups()
        if os.name != "nt":
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        first = next(i for i, c in enumerate(calls) if c[0] == "delete")
        before = {c[1] for c in calls[:first]}
        for path in (backup, self.task / ".task", self.store):
            self.assertIn(path.stat().st_ino, before, path)

    def fails(self, patch):
        with patch:
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        self.assertTrue(stop.lines[-1].startswith("BACKUP FAILED: "), stop.lines)
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), self.before)
        self.assertEqual((self.rows("tasks"), self.rows("imported_files"), self.backups()), ([], [], []))
        self.assertEqual(list(self.store.parent.glob("*.part")), [])

    def test_a_failed_write_changes_nothing(self):
        self.fails(mock.patch.object(tarfile.TarFile, "addfile", side_effect=OSError(28, "No space left on device")))

    def test_a_failed_flush_changes_nothing(self):
        self.fails(mock.patch.object(tempo_os, "flush", side_effect=OSError(5, "I/O error")))

    def test_a_damaged_copy_changes_nothing(self):
        def damage():
            [part] = self.store.parent.glob("*.part")
            part.write_bytes(part.read_bytes()[:40])

        holds = tempo_import._holds_exactly

        def damaged(path, files):
            if str(path).endswith(".part"):
                damage()
            return holds(path, files)

        self.fails(mock.patch.object(tempo_import, "_holds_exactly", damaged))

    def killed(self, point):
        def kill():
            raise Kill()

        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()
        self.assert_gone(self.before)
        self.run_import()
        self.assert_gone(self.before)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(list(self.store.parent.glob("*.part")), [])
        self.assertFalse((self.task / "state.json").exists())

    def test_killed_while_it_writes_the_backup(self):
        self.killed("backup-writing")

    def test_killed_after_the_backup_and_before_the_commit(self):
        self.killed("backed-up")

    def test_killed_between_commit_and_deletion(self):
        self.killed("committed")

    def test_killed_during_the_deletion(self):
        self.killed("deleted-one")

    def test_a_dry_run_lists_what_an_unfinished_import_still_deletes(self):
        self.interrupted()
        lines = self.run_import(dry_run=True)
        self.assertEqual({x[len("DELETE: "):] for x in lines if x.startswith("DELETE: ")}, set(self.before))

    def interrupted(self):
        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()

    def test_a_lost_backup_is_made_again_before_deleting(self):
        for damage in (os.remove, lambda p: Path(p).write_bytes(b"not a tar")):
            with self.subTest(damage=damage):
                self.setUp()
                self.interrupted()
                [backup] = self.backups()
                damage(backup)
                self.run_import()
                self.assertFalse((self.task / "state.json").exists())
                sound = [b for b in self.backups() if b.stat().st_size > 20]
                self.assertEqual(len(sound), 1)
                with tarfile.open(sound[0]) as tar:
                    self.assertEqual(sorted(tar.getnames()), sorted(map(arc, self.before)))

    def test_no_backup_again_means_no_deletion(self):
        self.interrupted()
        [backup] = self.backups()
        backup.unlink()
        with mock.patch.object(tarfile.TarFile, "addfile", side_effect=OSError(28, "No space left on device")):
            lines = self.run_import()
        self.assertTrue(any(x.startswith(f"WARN: BACKUP: {backup}: ") for x in lines), lines)
        self.assertEqual({p: h for p, h in self.files(self.repo / ".tempo", self.cache).items()
                          if not p.endswith(".task")}, self.before)
        self.run_import()
        self.assertFalse((self.task / "state.json").exists())
        self.assert_gone(self.before)

    def test_a_second_run_makes_none(self):
        self.run_import()
        made = self.backups()
        self.assertEqual(self.run_import(), ["IMPORTED: nothing"])
        self.assertEqual(self.backups(), made)

    def test_status_names_them(self):
        self.run_import()
        [backup] = self.backups()
        stray = backup.with_name("tempo.db.import-tasks-20260101-000000000000.tar.gz")
        shutil.copy(backup, stray)
        lines = [x for x in tempo_import.status_lines() if x.startswith("BACKUP: ")]
        self.assertEqual(len(lines), 2, lines)
        self.assertIn(f"BACKUP: {backup}: group tasks, ", lines[0])
        self.assertIn(f"{backup.stat().st_size} bytes, {len(self.before)} files", lines[0])
        self.assertIn("recorded by no import", lines[1])
        backup.unlink()
        self.assertTrue(any(str(backup) in x and x.endswith(", gone") for x in tempo_import.status_lines()))

    def test_extracted_files_change_no_row(self):
        self.run_import()
        rows = self.rows("tasks")
        [backup] = self.backups()
        with tarfile.open(backup) as tar:
            self.assertTrue(all(("/" + n).startswith(str(self.tmp)) for n in tar.getnames()))
            tar.extractall("/")
        for path, hash_ in self.before.items():
            self.assertEqual(sha(path), hash_)
        self.assertTrue(tempo_import.old_files_warning().startswith("WARN: OLD FILES: "))
        self.assertEqual(self.rows("tasks"), rows)
        self.assertIn(f"CONFLICT: {self.task}", self.run_import())
        self.assertEqual(self.rows("tasks"), rows)
        self.assertTrue(backup.is_file())


    def killed_after_the_commit(self):
        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()

    def test_a_checkout_that_is_away_after_the_commit_is_finished_when_it_is_back(self):
        self.old()
        self.killed_after_the_commit()
        away = self.tmp / "unplugged"
        os.rename(self.repo, away)
        self.run_import()
        self.assertEqual({r["state"] for r in self.rows("imported_files")
                          if r["path"].startswith(str(self.repo))}, {"imported"})
        os.rename(away, self.repo)
        self.run_import()
        self.assertEqual([p.name for p in self.task.iterdir()], [".task"])
        self.assertEqual({r["state"] for r in self.rows("imported_files")}, {"deleted"})

    def test_a_store_that_cannot_be_flushed_keeps_every_file(self):
        self.old()
        before = self.files(self.repo / ".tempo", self.cache)
        flush = tempo_os.flush

        def failing(fd):
            if self.store.exists() and os.fstat(fd).st_ino == self.store.stat().st_ino:
                raise OSError(5, "I/O error")
            flush(fd)

        with mock.patch.object(tempo_os, "flush", failing):
            lines = self.run_import()
        self.assertTrue(any(x.startswith(f"WARN: {self.store}: the store cannot be flushed") for x in lines), lines)
        self.assertEqual({p: h for p, h in self.files(self.repo / ".tempo", self.cache).items()
                          if not p.endswith(".task")}, before)
        self.run_import()
        self.assertFalse((self.task / "state.json").exists())

    def test_the_files_are_deleted_only_under_the_folders_locks(self):
        holder = ("import os, sys, time; sys.path.insert(0, sys.argv[1]); import tempo_os; "
                  "f = open(sys.argv[2], 'a+'); tempo_os.lock(f); print('held', flush=True); time.sleep(3); "
                  "print(os.path.exists(sys.argv[3]), flush=True)")
        for lock in (".state.lock", ".procs.lock"):
            with self.subTest(lock):
                self.setUp()
                self.old(procs=[])
                self.write(self.task / ".procs.lock", "")
                started = []

                def hold():
                    process = subprocess.Popen([sys.executable, "-c", holder, str(SCRIPTS), str(self.task / lock),
                                                str(self.task / "state.json")], stdout=subprocess.PIPE, text=True)
                    self.assertEqual(process.stdout.readline().strip(), "held")
                    started.append(process)

                with self.at("flushed", hold):
                    self.run_import()
                out, _ = started[0].communicate(timeout=30)
                self.assertEqual(out.strip(), "True", "deleted while the lock was held")
                self.assertFalse((self.task / "state.json").exists())

class Reloaded(Case):
    """An import into a store that was damaged, saved in part and loaded again."""

    def db(self, *args, code=0):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            got = tempo_state.main(["db", *map(str, args)])
        self.assertEqual(got, code, said.getvalue())
        return said.getvalue()

    def sql(self, *statements):
        with contextlib.closing(sqlite3.connect(str(self.store))) as con:
            with con:
                for statement in statements:
                    con.execute(statement)
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def killed_after_commit(self):
        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()

    def saved(self, *statements):
        """Damage the store, save what can be read and put an empty store in its place. Returns the export."""
        self.sql(*statements)
        out = self.tmp / "p.jsonl"
        self.db("export", "--partial", out, code=1)
        self.db("new")
        return out

    LOSE_TASK = "UPDATE tasks SET label = CAST(x'ff' AS TEXT) WHERE folder = '.tempo/T-001'"
    LOSE_EVENT = "UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE position = 1"

    def test_a_load_passes_what_an_import_made_meanwhile_recorded(self):
        for name in ("a skipped file", "a task in the same checkout"):
            with self.subTest(name):
                self.repo = self.checkout(name.replace(" ", "-"))
                self.task = self.repo / ".tempo" / "T-001"
                self.old()
                broken = self.write(self.repo / ".tempo" / "T-005" / "state.json", "{")
                self.register(broken.parent)
                self.run_import()
                out = self.saved("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE position = 0")
                if name == "a task in the same checkout":
                    self.old(self.repo / ".tempo" / "T-009")
                self.run_import()
                stored = {r["path"]: r for r in self.rows("imported_files")}
                self.db("load", out)
                self.assertIn("T-001", [r["label"] for r in self.rows("tasks")])
                self.assertEqual(self.read()["task"], "T-001")
                rows = {table: self.rows(table) for table in tempo_db.TABLES}
                self.assertEqual(stored, {r["path"]: r for r in rows["imported_files"] if r["path"] in stored})
                self.assertEqual(len([r for r in rows["checkouts"] if r["path"] == str(self.repo)]), 1)
                self.assertIn("LOADED: 0 rows", self.db("load", out))
                self.assertEqual({table: self.rows(table) for table in tempo_db.TABLES}, rows)
                for file in (*self.store.parent.glob("tempo.db*"), self.tmp / "machine" / "machine.json"):
                    file.unlink()

    @staticmethod
    def child(folder):
        return {"api": {"folder": str(folder), "stage": None, "status": None, "pr": None}}

    def together(self, *others):
        """T-001 with the child T-009 comes back by a load, into a store that has T-009 with the parent T-001. Returns the
        export and T-009's folder."""
        child = self.task.with_name("T-009")
        self.old(children=self.child(child))
        self.run_import()
        out = self.saved("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE position = 0")
        self.old(child, parent=str(self.task))
        for name in others:
            self.old(self.task.with_name(name))
        self.run_import()
        self.db("load", out)
        return out, child

    def kid(self, folder=None):
        return self.read(folder)["children"]["api"]["folder"]

    def test_a_link_follows_a_task_that_a_load_brought_together_with_it(self):
        out, child = self.together()
        rows = {table: self.rows(table) for table in tempo_db.TABLES}
        self.assertNotIn("$place", json.dumps(rows))
        self.assertIn("LOADED: 0 rows", self.db("load", out))
        self.assertEqual({table: self.rows(table) for table in tempo_db.TABLES}, rows)
        moved, parent = child.with_name("T-009-new"), self.task.with_name("T-001-new")
        child.rename(moved)
        self.read(moved)
        self.assertEqual(self.kid(), str(moved))
        self.task.rename(parent)
        self.read(parent)
        self.assertEqual(self.read(moved)["parent"], str(parent))

    def test_a_loaded_link_does_not_go_to_the_task_that_takes_the_place(self):
        for name in ("another task", "a new task"):
            with self.subTest(name):
                self.repo = self.checkout(name.replace(" ", "-"))
                self.task = self.repo / ".tempo" / "T-001"
                _, child = self.together("T-010")
                moved = child.with_name("old9")
                child.rename(moved)
                if name == "another task":
                    child.with_name("T-010").rename(child)
                    self.read(child)
                else:
                    child.mkdir()
                    tempo_state.create(child, state("T-009", title="new"), event={"ev": "init"})
                self.read(moved)
                self.assertEqual(self.kid(), str(moved))
                for file in (*self.store.parent.glob("tempo.db*"), self.tmp / "machine" / "machine.json"):
                    file.unlink()

    def test_a_link_to_a_folder_made_again_stays_there(self):
        other, archived = self.task.with_name("T-002"), self.task.parent / "archive" / "T-001"
        self.old()
        self.old(other)
        self.run_import()
        self.read()
        archived.parent.mkdir()
        self.task.rename(archived)
        self.task.mkdir()
        tempo_state.change(other, lambda s: s["children"].update(self.child(self.task)))
        self.read(archived)
        self.assertEqual(self.kid(other), str(self.task))
        out = self.tmp / "whole.jsonl"
        self.db("export", out)
        self.assertIn("LOADED: 0 rows", self.db("load", out))
        tempo_state.create(self.task, state("T-001", title="new"), event={"ev": "init"})
        self.assertEqual(self.kid(other), str(self.task))

    def test_a_lost_row_keeps_its_file_after_a_load(self):
        self.old(events=[{"n": i} for i in range(3)])
        self.killed_after_commit()
        before = self.files(self.task)
        said = self.db("load", self.saved(self.LOSE_EVENT))
        self.assertIn("JUDGED AGAIN:", said)
        self.assertNotIn("imported", [r["state"] for r in self.rows("imported_files")])
        lines = self.run_import()
        self.assertTrue([x for x in lines if x.startswith("CONFLICT:")], lines)
        self.assertEqual(self.files(self.task), before)

    @unittest.skipUnless(os.path.exists("/dev/stdin"), "no /dev/stdin")
    def test_an_export_on_stdin_names_what_it_records_as_imported(self):
        self.old(events=[{"n": i} for i in range(3)])
        self.killed_after_commit()
        out = self.saved(self.LOSE_EVENT)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), "db", "load", "/dev/stdin"],
                           input=out.read_bytes(), capture_output=True, timeout=120)
        said = (r.stdout + r.stderr).decode()
        self.assertEqual(r.returncode, 0, said)
        self.assertIn("JUDGED AGAIN:", said)

    def test_a_task_whose_row_was_lost_is_imported_from_its_files(self):
        other = self.repo / ".tempo" / "T-002"
        self.old()
        self.old(other)
        self.killed_after_commit()
        kept = self.files(other)
        self.db("load", self.saved(self.LOSE_TASK))
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task", "\n".join(lines))
        self.assertIn(f"CONFLICT: {other}", lines)
        self.assertEqual(self.read()["task"], "T-001")
        self.assertFalse((self.task / "state.json").exists())
        self.assertEqual(self.files(other), kept)

    def test_rows_left_under_a_lost_tasks_uid_go_when_it_is_imported_again(self):
        self.old(procs=[{"label": "web", "pid": 1}])
        self.run_import()
        [uid] = [r["uid"] for r in self.rows("tasks")]
        out = self.saved(self.LOSE_TASK)
        self.db("load", out)
        self.assertEqual(len(self.rows("procs")), 1)
        other = self.repo / ".tempo" / "T-002"
        self.sql(f"INSERT INTO attrs (owner_uid, name, value, machine_id, updated_at, revision) "
                 f"VALUES ('{uid}', 'left', '1', 'm', '2026-12-01T09:00:00.000000Z', 1)")
        [backup] = self.backups()
        with tarfile.open(backup, "r:gz") as tar:
            for member in tar:
                path = Path("/") / member.name
                self.assertIn(self.tmp, path.parents)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(tar.extractfile(member).read())
        self.old(other)
        lines = self.run_import()
        self.assertIn("IMPORTED: 2 tasks", "\n".join(lines))
        self.assertEqual(len([r for r in self.rows("procs") if r["task_uid"] == uid]), 1)
        self.assertNotIn("left", [r["name"] for r in self.rows("attrs")])

    def test_a_load_merges_the_record_of_an_import_made_meanwhile(self):
        self.old()
        self.run_import()
        out = self.saved("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE position = 0")
        other = self.checkout("zother")
        self.old(other / ".tempo" / "T-009")
        self.run_import()
        later = self.rows("imports")[0]["imported_at"]
        self.db("load", out)
        [row] = self.rows("imports")
        self.assertLess(row["imported_at"], later)
        self.assertEqual(len(tempo_import.backups()), 2)
        self.assertEqual({b["state"] for b in tempo_import.backups()}, {"ok"})
        self.assertEqual(sorted(r["label"] for r in self.rows("tasks")), ["T-001", "T-009"])
        rows = {table: self.rows(table) for table in tempo_db.TABLES}
        self.assertIn("LOADED: 0 rows", self.db("load", out))
        self.assertEqual({table: self.rows(table) for table in tempo_db.TABLES}, rows)


class Closed(Case):
    """A file or folder that cannot be read holds back itself only, and is named."""

    def closed(self, path):
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o700)

    def test_a_live_session_whose_file_cannot_be_read_is_waited_for(self):
        self.scope()
        self.old()
        home = self.tmp / "home" / ".cache" / "tempo" / "sessions"
        with self.claude() as pid:
            for name, spoil in (("no permission", lambda f: os.chmod(f, 0)),
                                ("not JSON", lambda f: f.write_text("[", encoding="utf-8")),
                                ("no list", lambda f: f.write_text("{}", encoding="utf-8"))):
                with self.subTest(name):
                    file = self.write(home / f"{pid}.json", [str(self.task)], time.time())
                    spoil(file)
                    before = self.files(self.task)
                    stopped = self.stopped()
                    self.assertIsInstance(stopped, tempo_import.ImportWaits)
                    self.assertIn(f"{file} cannot be read", str(stopped))
                    self.assertEqual(self.files(self.task), before)
                    os.chmod(file, 0o600)

    def test_a_sessions_folder_that_cannot_be_listed_refuses_the_import(self):
        for name in ("the cache in use", "the machine's, under TEMPO_CACHE"):
            with self.subTest(name), self.claude() as pid:
                if name != "the cache in use":
                    self.scope()
                folder = self.cache / "sessions" if name == "the cache in use" else \
                    self.tmp / "home" / ".cache" / "tempo" / "sessions"
                self.old()
                self.write(folder / f"{pid}.json", [str(self.task)], time.time())
                os.chmod(folder, 0)
                self.addCleanup(os.chmod, folder, 0o700)
                os.chmod(folder, 0o700)
                before = self.files(self.task)
                os.chmod(folder, 0)
                with self.assertRaisesRegex(tempo_db.StoreError, re.escape(str(folder))):
                    self.run_import()
                lines = self.run_import(dry_run=True)
                self.assertTrue([x for x in lines if x.startswith("REFUSED:") and str(folder) in x], lines)
                self.assertEqual(self.files(self.task), before)
                self.assertEqual(self.rows("tasks"), [])
                os.chmod(folder, 0o700)

    def test_a_folder_of_the_cache_that_cannot_be_listed_is_named(self):
        for name in ("tasks", "fleet", "notify/waits", "campaigns", "campaigns/C-1"):
            with self.subTest(name):
                task = self.old(self.repo / ".tempo" / f"T-{len(name)}{name[0]}", registered=False)
                self.session(self.ended_pid(), [task])
                folder = self.cache / name
                folder.mkdir(parents=True, exist_ok=True)
                os.chmod(folder, 0)
                try:
                    lines = "\n".join(self.run_import())
                finally:
                    if folder.exists():  # an empty registry goes with its import
                        os.chmod(folder, 0o700)
                self.assertIn(f"SKIPPED: {folder}", lines)
                self.assertIn("IMPORTED: 1 task", lines)

    def test_a_parent_whose_marker_cannot_be_read_holds_itself_only(self):
        for name in ("a folder", "no permission"):
            with self.subTest(name):
                parent = self.old(self.repo / ".tempo" / f"P-{len(name)}")
                if name == "a folder":
                    (parent / ".task").mkdir()
                else:
                    self.closed(self.write(parent / ".task", "0" * 32))
                child = self.old(self.repo / ".tempo" / f"C-{len(name)}", parent=str(parent))
                lines = "\n".join(self.run_import())
                self.assertIn("IMPORTED: 1 task", lines)
                self.assertIn(f"SKIPPED: {parent}", lines)
                self.assertTrue((parent / "state.json").exists())
                self.assertEqual(self.read(child)["parent"], str(parent))

    def test_a_link_into_a_closed_folder_hides_no_other_task(self):
        (self.tmp / "closed" / "x").mkdir(parents=True)
        self.old(registered=False)
        link = self.repo / ".tempo" / "A-link"
        os.symlink(self.tmp / "closed" / "x", link)
        self.closed(self.tmp / "closed")
        os.chdir(self.repo)
        lines = "\n".join(self.run_import())
        self.assertIn("IMPORTED: 1 task", lines)
        self.assertIn(f"SKIPPED: {link}: ", lines)

    def test_a_folder_closed_after_the_commit_waits_like_a_disk_that_is_away(self):
        self.old()

        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()
        before = self.files(self.task)
        other = self.checkout("zz")
        self.old(other / ".tempo" / "T-009")
        os.chmod(self.repo / ".tempo", 0)
        self.addCleanup(os.chmod, self.repo / ".tempo", 0o700)
        lines = self.run_import()
        self.assertEqual(len([x for x in lines if x.startswith("WARN:") and str(self.task) in x]), 1, lines)
        self.assertIn("IMPORTED: 1 task", "\n".join(lines))
        self.assertFalse((other / ".tempo" / "T-009" / "state.json").exists())
        mine = [r for r in self.rows("imported_files") if r["path"].startswith(str(self.task))]
        self.assertEqual({r["state"] for r in mine}, {"imported"})
        os.chmod(self.repo / ".tempo", 0o700)
        self.assertEqual(self.files(self.task), before)
        self.run_import()
        self.assertFalse((self.task / "state.json").exists())

    def test_a_folder_that_closes_before_its_deletion_is_not_recorded_as_deleted(self):
        self.old()
        with self.at("flushed", lambda: os.chmod(self.task, 0)):
            self.addCleanup(os.chmod, self.task, 0o700)
            lines = self.run_import()
        self.assertTrue([x for x in lines if x.startswith("WARN:")], lines)
        self.assertNotIn("deleted", [r["state"] for r in self.rows("imported_files")
                                     if r["path"].startswith(str(self.task) + os.sep)])
        os.chmod(self.task, 0o700)
        self.assertTrue((self.task / "state.json").exists())

    def test_a_claim_lock_that_cannot_be_asked_for_stops_nothing(self):
        (self.tmp / "closed").mkdir()
        self.old()
        os.symlink(self.tmp / "closed" / "lock", self.repo / ".tempo" / ".claim.lock")
        self.closed(self.tmp / "closed")
        self.assertIn("IMPORTED: 1 task", "\n".join(self.run_import()))


class AllGroups(Case):
    """A second group of the test's own stands for a later one."""

    def second(self, plan):
        self.patch(tempo_import, "GROUPS", ("tasks", "extra"))
        patch = mock.patch.dict(tempo_import._PLANS, {"extra": plan})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_mismatch_in_a_later_group_changes_nothing(self):
        self.old()

        def plan(db, world, keys, held):
            result = tempo_import._Result()
            result.mismatches.append((self.tmp / "extra.json", "status"))
            return result

        self.second(plan)
        before = self.files()
        stop = self.stopped()
        self.assertIn(f"{self.tmp / 'extra.json'}: status", "\n".join(stop.lines))
        self.assertEqual(self.files(), before)
        self.assertEqual((self.rows("tasks"), self.backups()), ([], []))
        self.assertFalse((self.task / ".task").exists())

    def test_a_file_changed_after_the_comparison(self):
        self.old()
        compared = []
        compare = tempo_import._compare

        def counted(groups, skip):
            compared.append(groups)
            return compare(groups, skip)

        self.patch(tempo_import, "_compare", counted)
        with self.at("compared", lambda: self.write(self.task / "state.json", state(next="newer"))):
            self.run_import()
        self.assertEqual(len(compared), 2)
        self.assertEqual(self.read()["next"], "newer")

    def test_a_file_changed_before_a_later_groups_transaction_is_kept(self):
        self.old()
        self.second(lambda db, world, keys, held: tempo_import._Result())
        calls = []

        def change():
            calls.append(1)
            if len(calls) == 2:
                self.write(self.task / "state.json", state(next="newer"))

        with self.at("before-group", change, times=2):
            self.run_import()
        self.assertEqual(len(calls), 2)
        self.assertIn("newer", (self.task / "state.json").read_text())

    def test_a_second_first_run_starts_over(self):
        self.old()
        plan = tempo_import._PLANS["tasks"]
        inside = []

        def overtaken(db, world, keys, held):
            if not inside:
                inside.append(1)
                thread = threading.Thread(target=self.run_import)
                thread.start()
                thread.join(60)
                result = plan(db, world, keys, held)
                result.mismatches.append((self.task / "state.json", "next"))
                return result
            return plan(db, world, keys, held)

        patch = mock.patch.dict(tempo_import._PLANS, {"tasks": overtaken})
        patch.start()
        self.addCleanup(patch.stop)
        self.assertEqual(self.run_import(), ["IMPORTED: nothing"])
        self.assertEqual(len(self.rows("tasks")), 1)


class Safe(Case):
    def test_a_folder_is_one_unit(self):
        for name in ("state.json", "events.jsonl", "procs.json"):
            with self.subTest(name):
                self.setUp()
                self.old(procs=[])
                good = (self.task / name).read_bytes()
                (self.task / name).write_bytes(b'[{"label"' if name == "procs.json" else b"\xff{")
                before = self.files(self.task)
                lines = self.run_import()
                if name == "events.jsonl":  # a broken line, not a broken file
                    self.assertIn("IMPORTED: 1 task", lines)
                    continue
                self.assertEqual(self.files(self.task), before)
                self.assertEqual(self.rows("tasks"), [])
                self.assertEqual(sum(1 for x in lines if x.startswith(f"SKIPPED: {self.task}")), len(before) - 1)
                (self.task / name).write_bytes(good)
                self.assertIn("IMPORTED: 1 task", self.run_import())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a file this user cannot read")
    def test_an_event_file_that_cannot_be_read_keeps_the_folder(self):
        self.old()
        os.chmod(self.task / "events.jsonl", 0)
        self.addCleanup(lambda: (self.task / "events.jsonl").exists() and os.chmod(self.task / "events.jsonl", 0o600))
        self.run_import()
        self.assertEqual(self.rows("tasks"), [])
        self.assertTrue((self.task / "state.json").is_file())

    def test_skip_of_events_or_procs(self):
        for name in ("events.jsonl", "procs.json"):
            with self.subTest(name):
                self.setUp()
                self.old(procs=[])
                (self.task / name).write_bytes(b"\xff" if name == "procs.json" else b'{"n": 1e999}\n')
                self.assertEqual(self.run_import()[-1], "IMPORTED: nothing")
                lines = self.run_import(skip=[str(self.task / name)])
                self.assertIn("IMPORTED: 1 task", lines)
                self.assertEqual(sorted(p.name for p in self.task.iterdir()), [".task", name])
                self.assertTrue(any(x.startswith(f"SKIPPED: {self.task / name}: ")
                                    for x in tempo_import.status_lines()))

    def test_a_skipped_claim_or_state_md_that_is_all_there_is_holds_the_folder(self):
        claim = {"claimed": "2026-12-01 09:00", "pid": 1, "owner": 5}
        for name, content in ((".claim", claim), ("state.md", tempo_state.render(state()))):
            with self.subTest(name):
                self.setUp()
                self.write(self.task / ".claim", claim)
                self.write(self.task / name, content)
                self.register(self.task)
                before = self.files(self.task)
                lines = self.run_import(skip=[str(self.task / name)])
                self.assertEqual(lines[-1], "IMPORTED: nothing")
                self.assertIn(f"SKIPPED: {self.task / name}: skipped by --skip", lines)
                self.assertEqual((self.files(self.task), self.rows("tasks")), (before, []))
                self.run_import()
                self.assertEqual(len(self.rows("tasks")), 1)
                self.assertFalse((self.task / name).exists())

    def test_a_line_that_is_no_event(self):
        self.old()
        self.write(self.task / "events.jsonl", '{"ev": "a"}\nnot json\n[1]\n\n{"ev": "b"}\n')
        whole = sha(self.task / "events.jsonl")
        lines = self.run_import()
        for number in (2, 3):
            self.assertTrue(any(f"line {number} is no JSON object" in x for x in lines), lines)
        self.assertEqual([e["ev"] for e in tempo_state.events(self.task)], ["a", "b"])
        self.assertEqual(self.members()[arc(self.task / "events.jsonl")], whole)

    def test_a_worktrees_own_task(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        self.old()
        self.run_import()
        tree = self.tmp / "tree"
        git(self.repo, "worktree", "add", "-q", str(tree))
        own = self.old(tree / ".tempo" / "T-001", registered=False, next="the worktree's")
        with self.assertRaises(tempo_state.NotImported):  # its own old files: not the main checkout's task
            tempo_state.read(own)
        with self.assertRaises(tempo_state.NotImported):
            tempo_state.change(own, lambda s: s.update(next="x"))
        self.assertEqual(self.read()["next"], None)
        self.register(own)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertEqual((tempo_state.read(own)["next"], self.read()["next"]), ("the worktree's", None))

    def test_no_marker_no_deletion(self):
        self.old()
        with mock.patch.object(tempo_state, "_write_marker", side_effect=tempo_db.StoreError("disk full")):
            lines = self.run_import()
        self.assertEqual(sum(1 for x in lines if x.startswith(f"WARN: {self.task}: its Marker")), 1, lines)
        self.assertTrue((self.task / "state.json").is_file())
        self.run_import()
        self.assertEqual([p.name for p in self.task.iterdir()], [".task"])
        self.assertEqual(len(self.rows("tasks")), 1)

    def test_a_folder_that_is_gone(self):
        gone = self.repo / ".tempo" / "T-002"
        away = self.tmp / "disk" / "repo" / ".tempo" / "T-003"
        records = [self.register(gone), self.register(away)]
        self.old()
        lines = self.run_import(dry_run=True)
        self.assertTrue(any(x.startswith(f"SKIPPED: {gone}: the task folder is gone") for x in lines), lines)
        self.assertTrue(any(x.startswith(f"SKIPPED: {away}: its checkout or disk is not there") for x in lines), lines)
        lines = self.run_import()
        self.assertIn("SKIPPED: 1 record of a task folder that is gone: db import-files --dry-run and the Backup name it", lines)
        self.assertEqual([x for x in lines if "no task is made" in x],
                         [f"SKIPPED: {away}: its checkout or disk is not there; no task is made for it"])
        self.assertEqual([r["folder"] for r in self.rows("tasks")], [".tempo/T-001"])
        for record in records:
            self.assertFalse(record.exists())
            self.assertIn(arc(record), self.members())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user cannot enter")
    def test_a_folder_that_may_not_be_entered(self):
        folder = self.old()
        record = next((self.cache / "tasks").glob("*.json"))
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, 0o700)
        lines = self.run_import()
        os.chmod(folder, 0o700)
        self.assertTrue(any(x.startswith(f"SKIPPED: {folder}: the folder may not be entered") for x in lines), lines)
        self.assertEqual(self.rows("tasks"), [])
        self.assertTrue(record.is_file())
        self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_values_the_store_cannot_hold(self):
        cases = {"surrogate": '{"next": "\\ud800"}', "integer": '{"wait_seq": 18446744073709551616}',
                 "infinite": '{"next": NaN}', "nul": '{"parent": "a\\u0000b"}', "deep": "[" * 100000}
        for name, text in cases.items():
            with self.subTest(name):
                self.setUp()
                self.old()
                self.write(self.task / "state.json", text)
                before = self.files(self.task)
                lines = self.run_import()
                self.assertTrue(any(x.startswith(f"SKIPPED: {self.task / 'state.json'}: ") for x in lines), lines)
                self.assertEqual((self.files(self.task), self.rows("tasks")), (before, []))

    def test_files_changed_before_the_commit(self):
        self.old()
        with self.at("backed-up", lambda: self.write(self.task / "state.json", state(next="newer"))):
            self.run_import()
        self.assertEqual(self.read()["next"], "newer")
        self.assertEqual(len(self.rows("tasks")), 1)

    def test_a_file_that_keeps_changing_is_skipped(self):
        self.old()
        self.old(self.repo / ".tempo" / "T-002")
        count = []

        def change():
            count.append(1)
            self.write(self.task / "state.json", state(next=f"n{len(count)}"))

        with self.at("backed-up", change, times=99):
            lines = self.run_import()
        self.assertEqual(len(count), 5)
        self.assertTrue(any(x.startswith(f"SKIPPED: {self.task / 'state.json'}: it changed") for x in lines), lines)
        self.assertEqual([r["folder"] for r in self.rows("tasks")], [".tempo/T-002"])
        self.assertTrue((self.task / "state.json").is_file())

    def test_a_folder_that_gets_a_new_file_while_it_is_held_ends_the_run(self):
        self.old()
        self.write(self.task / "state.json", "{")
        self.old(self.repo / ".tempo" / "T-002")
        with self.at("backed-up", lambda: self.write(self.task / "procs.json", []), times=99):
            self.assertIn("IMPORTED: 1 task", self.run_import())

    def test_a_linked_tempo_folder_stays_in_its_checkout(self):
        kept = self.tmp / "elsewhere"
        kept.mkdir()
        os.symlink(kept, self.repo / ".tempo")
        self.old(registered=False)
        os.chdir(self.repo)
        self.assertIn("IMPORTED: 1 task", self.run_import())
        self.assertEqual([r["folder"] for r in self.rows("tasks")], [".tempo/T-001"])
        self.assertEqual(self.read()["task"], "T-001")

    def test_a_store_that_cannot_take_the_rows_changes_nothing(self):
        self.old()
        before = self.files()
        with mock.patch.object(tempo_state, "_claim_refs", side_effect=tempo_db.StoreError("database is full")):
            with self.assertRaises(tempo_db.StoreError):
                self.run_import()
        self.assertEqual(self.files(), before)

    def test_the_machines_task_under_a_cache(self):
        self.scope()
        self.old()
        home = Path(os.environ["HOME"]) / ".cache" / "tempo" / "tasks"
        self.write(home / "a.json", {"dir": str(self.task), "task": "T-001"})
        record = next((self.cache / "tasks").glob("*.json"))
        before = self.files(self.task)
        lines = self.run_import()
        self.assertTrue(any(x.startswith(f"SKIPPED: {self.task}: ") and "without TEMPO_CACHE" in x for x in lines), lines)
        self.assertEqual((self.files(self.task), self.rows("tasks")), (before, []))
        self.assertTrue(record.is_file())


class Fleet(Case):
    """The `fleet` group as shipped: its records, cost, ledger, watcher memory and usage readings."""

    def setUp(self):
        super().setUp()

    def fleet(self):
        cache = self.cache
        data = [self.write(cache / "fleet" / "K-1.json", {"key": "K-1", "status": "DONE", "repo": str(self.repo)}),
                self.write(cache / "fleet" / "usd" / "K-1.json", {"sessions": {"s1": 1.5}}),
                self.write(cache / "fleet" / "ledger.tsv", "ended\tkey\tstatus\n2026-12-01 10:00\tK-1\tDONE\n"),
                self.write(cache / "fleet" / "watcher.state", {"seen": {}}),
                self.write(cache / "usage.json", {"version": 1, "dirs": {"/x": {"five_hour": {"used_pct": 1.0, "at": 1.0}}}})]
        return data + [self.write(cache / "fleet" / "K-1.lock", "")]

    def test_the_shipped_lists_hold_the_group(self):
        self.assertEqual(tempo_import.GROUPS[:2], ("tasks", "fleet"))

    def test_a_mismatch_leaves_every_task_file(self):
        self.old(next="go")
        self.fleet()
        before = self.files(self.repo / ".tempo", self.cache)
        real = tempo_state._load_own

        def other(db, kind, uid):
            return {**real(db, kind, uid), "status": "RUNNING"}

        with mock.patch.object(tempo_state, "_load_own", other):
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        self.assertIn(f"{self.cache / 'fleet' / 'K-1.json'}: status", "\n".join(stop.lines))
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), before)
        self.assertEqual((self.rows("tasks"), self.rows("fleets"), self.backups()), ([], [], []))
        self.assertFalse((self.task / ".task").exists())

    def crash(self, point):
        data = self.fleet()
        before = self.files(self.cache)

        def kill():
            raise Kill()

        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()
        self.assert_gone(before)
        self.run_import()
        self.assertEqual([p for p in data if p.exists()], [])
        self.assertEqual((len(self.rows("fleets")), len(self.rows("fleet_ledger"))), (1, 1))
        self.assert_gone(before)
        self.assertEqual(list(self.store.parent.glob("*.part")), [])
        self.assertEqual(len(self.backups()), 1)

    def test_a_kill_while_the_backup_is_written(self):
        self.crash("backup-writing")

    def test_a_kill_after_the_backup(self):
        self.crash("backed-up")

    def test_a_kill_after_the_commit(self):
        self.crash("committed")

    def test_a_kill_during_the_deletion(self):
        self.crash("deleted-one")

    def test_the_backup_holds_every_deleted_file(self):
        data = self.fleet()
        before = self.files(self.cache)
        self.run_import()
        [backup] = self.backups()
        self.assertTrue(backup.name.startswith("tempo.db.import-fleet-"), backup.name)
        if not tempo_os.WINDOWS:
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(self.members().values()), sorted(before.values()))
        self.assertEqual([p for p in data if p.exists()], [])
        self.run_import()
        self.assertEqual(len(self.backups()), 1)

    def test_the_dry_run_lists_and_changes_nothing(self):
        data = self.fleet()
        before = self.files(self.cache)
        lines = self.run_import(dry_run=True)
        self.assertEqual({x for x in lines if x.startswith("DELETE: ")}, {f"DELETE: {p}" for p in data})
        self.assertEqual(self.files(self.cache), before)
        self.assertEqual((self.backups(), self.store.exists()), ([], False))


class Campaign(Case):
    """The `campaign` group as shipped: the campaign records with their nodes, and the watchers' memories."""

    def setUp(self):
        super().setUp()
        self.campaigns = self.cache / "campaigns"

    def record(self, cid="c-1", at=WRITTEN, nodes=None, **more):
        nodes = nodes or {"A": {"status": "DONE", "moves": 2, "task_dir": str(self.task)},
                          "B": {"status": "READY"}, "C": {"status": "PENDING", "task_dir": str(self.tmp / "away")}}
        rec = {"id": cid, "state": "PAUSED", "moves": 3, "nodes": nodes, **more}
        return self.write(self.campaigns / cid / "campaign.json", rec, at)

    def campaign(self):
        """One file of each kind of the group, a lock of each, and what stays."""
        data = [self.record(), self.write(self.campaigns / "watcher.state", {"seen": {}}),
                self.write(self.campaigns / "watcher.c-1.state", {"seen": {}, "since": 1.0})]
        locks = [self.write(self.campaigns / name, "") for name in ("c-1/campaign.lock", "c-1/stop.lock",
                                                                    "watch.lock", "watch.c-1.lock")]
        stays = [self.write(self.campaigns / "c-1" / name, "x") for name in
                 ("supervisor.log", "summary.md", "claims.ab.json", "claims.ab.lock")]
        return data, locks, stays

    def test_the_shipped_lists_hold_the_group(self):
        self.assertEqual(tempo_import.GROUPS[:3], ("tasks", "fleet", "campaign"))

    def test_the_files_are_imported_and_deleted_and_the_rest_stays(self):
        self.old()
        data, locks, stays = self.campaign()
        self.assertEqual(tempo_import.waiting("campaign"), len(data))
        self.assertEqual(set(tempo_import.old_files("campaign")), set(data + locks))
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task, 3 campaign records", lines)
        self.assertEqual([p for p in data + locks if p.exists()], [])
        self.assertEqual([p for p in stays if not p.exists()], [])
        rec = tempo_state.record("campaign", "c-1")
        self.assertEqual((rec["state"], rec["moves"], rec["nodes"]["A"]["moves"]), ("PAUSED", 3, 2))
        self.assertEqual(rec["nodes"]["A"]["task_dir"], str(self.task))
        self.assertEqual(rec["nodes"]["C"]["task_dir"], str(self.tmp / "away"))
        self.assertEqual(tempo_state.record("watcher", "campaign"), {"seen": {}})
        self.assertEqual(tempo_state.record("watcher", "campaign:c-1"), {"seen": {}, "since": 1.0})
        rows = {r["node_key"]: r for r in self.rows("campaign_nodes")}
        self.assertEqual(sorted(rows), ["A", "B", "C"])
        self.assertEqual(rows["A"]["task_uid"], self.rows("tasks")[0]["uid"])
        [backup] = [b for b in self.backups() if "import-campaign-" in b.name]
        with tarfile.open(backup, "r:gz") as tar:
            self.assertEqual(sorted(m.name for m in tar), sorted(arc(p) for p in data + locks))

    def test_claims_and_lock_files_alone_make_nothing_wait(self):
        for name in ("c-1/campaign.lock", "c-1/claims.ab.json", "watch.lock"):
            self.write(self.campaigns / name, "")
        self.assertFalse(tempo_import.pending("campaign"))
        tempo_state.require_import("campaign")

    def test_a_file_that_cannot_be_parsed_stays_and_keeps_its_id(self):
        broken = self.write(self.campaigns / "c-2" / "campaign.json", "{")
        other = self.write(self.campaigns / "c-3" / "campaign.json", '{"id": "c-3", "nodes": {"A": {"task_dir": "\\u0000"}}}')
        self.record()
        lines = self.run_import()
        self.assertEqual(len([x for x in lines if x.startswith("SKIPPED: ")]), 2, lines)
        self.assertTrue(broken.is_file() and other.is_file())
        with self.assertRaises(tempo_state.NotImported):
            tempo_state.record("campaign", "c-2")
        unread = []
        self.assertEqual(list(tempo_state.records("campaign", unreadable=unread)), ["c-1"])
        self.assertEqual([k for k, _ in unread], ["c-2", "c-3"])

    def test_a_mismatch_leaves_every_task_file(self):
        self.old(next="go")
        self.campaign()
        before = self.files(self.repo / ".tempo", self.cache)
        real = tempo_state._load_own

        def other(db, kind, uid):
            got = real(db, kind, uid)
            return {**got, "state": "RUNNING"} if kind == "campaign" else got

        with mock.patch.object(tempo_state, "_load_own", other):
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        self.assertIn(f"{self.campaigns / 'c-1' / 'campaign.json'}: state", "\n".join(stop.lines))
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), before)
        self.assertEqual((self.rows("tasks"), self.rows("campaigns"), self.backups()), ([], [], []))
        self.assertFalse((self.task / ".task").exists())

    def crash(self, point):
        data, _, _ = self.campaign()
        before = self.files(self.cache)

        def kill():
            raise Kill()

        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()
        self.assert_gone(before)
        self.run_import()
        self.assertEqual([p for p in data if p.exists()], [])
        self.assertEqual((len(self.rows("campaigns")), len(self.rows("campaign_nodes"))), (1, 3))
        self.assert_gone(before)
        self.assertEqual(list(self.store.parent.glob("*.part")), [])
        self.assertEqual(len(self.backups()), 1)

    def test_a_kill_while_the_backup_is_written(self):
        self.crash("backup-writing")

    def test_a_kill_after_the_backup(self):
        self.crash("backed-up")

    def test_a_kill_after_the_commit(self):
        self.crash("committed")

    def test_a_kill_during_the_deletion(self):
        self.crash("deleted-one")

    def test_an_older_supervisor_and_watcher_hold_the_import_back(self):
        fake = self.tmp / "bin" / "tempo_campaign.py"
        self.write(fake, "import time\ntime.sleep(60)\n")
        supervisor = subprocess.Popen([sys.executable, str(fake), "_supervise", "c-1"])
        watcher = subprocess.Popen([sys.executable, str(fake), "status", "--watch"])
        try:
            self.record(supervisor_pid=supervisor.pid)
            self.write(self.campaigns / "watcher.state", {"pid": watcher.pid, "beat": time.time()})
            before = self.files(self.cache)
            stop = self.stopped()
            self.assertEqual(stop.code, 4)
            end = "taskkill /PID {} /F" if tempo_os.WINDOWS else "kill {}"
            self.assertEqual(sorted(stop.lines), sorted([
                f"IMPORT WAITS: campaign supervisor of c-1 pid {supervisor.pid}: {end.format(supervisor.pid)}, then "
                f"`tempo_campaign.py repair c-1`",
                f"IMPORT WAITS: campaign watcher (watcher.state) pid {watcher.pid}: {end.format(watcher.pid)}"]))
            self.assertEqual(self.files(self.cache), before)
            lines = self.run_import(dry_run=True)
            self.assertEqual([x for x in lines if x.startswith("IMPORT WAITS: ")], stop.lines)
        finally:
            for process in (supervisor, watcher):
                process.kill()
                process.wait()
        self.assertIn("IMPORTED: 2 campaign records", self.run_import())

    def test_a_pid_that_is_no_supervisor_of_it_and_a_stale_watcher_hold_nothing_back(self):
        self.record(supervisor_pid=os.getpid())
        self.write(self.campaigns / "watcher.state", {"pid": os.getpid(), "beat": 1.0})
        self.assertIn("IMPORTED: 2 campaign records", self.run_import())

    def test_a_supervisor_of_another_id_holds_nothing_back(self):
        fake = self.tmp / "bin" / "tempo_campaign.py"
        self.write(fake, "import time\ntime.sleep(60)\n")
        other = subprocess.Popen([sys.executable, str(fake), "_supervise", "c-10"])
        try:
            self.record(supervisor_pid=other.pid)
            self.assertIn("IMPORTED: 1 campaign record", self.run_import())
        finally:
            other.kill()
            other.wait()

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "needs a folder that is closed")
    def test_a_folder_that_cannot_be_listed_is_named_and_nothing_of_the_group_is_marked(self):
        self.record()
        closed = self.campaigns / "c-9"
        closed.mkdir(parents=True)
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        lines = self.run_import()
        self.assertTrue(any(x.startswith("SKIPPED: ") and "c-9" in x for x in lines), lines)
        self.assertNotIn("campaign", {r["import_group"] for r in self.rows("imports")})

    def test_the_lock_files_of_others_stay(self):
        self.record()
        other = self.write(self.campaigns / "other.lock", "")
        self.run_import()
        self.assertTrue(other.is_file())

    def test_a_folder_of_a_node_with_a_nul_is_said_to_be_one(self):
        path = self.write(self.campaigns / "c-3" / "campaign.json", '{"id": "c-3", "nodes": {"A": {"task_dir": "\\u0000"}}}')
        self.assertIn(f"SKIPPED: {path}: it names a folder with a NUL character", self.run_import())

    def test_a_replanned_campaign_reads_back_as_it_was(self):
        nodes = {"C": {"status": "PENDING", "moves": 0}, "A": {"status": "DONE", "moves": 4, "usd": 1.5},
                 "D": {"status": "READY", "moves": 0, "retries": 1}}
        plan = {"version": 1, "id": "c-1", "nodes": [{"id": "D", "key": "K-4"}, {"id": "A", "key": "K-1"},
                                                     {"id": "C", "key": "K-3"}],
                "edges": [{"from": "A", "to": "C", "kind": "stack"}]}
        record = self.record(nodes=nodes, plan=plan, replans=2, replanning=None, est={"A": 1.0, "C": 2.0, "D": 3.0})
        before = json.loads(record.read_text(encoding="utf-8"))
        self.run_import()
        self.assertEqual(tempo_state.record("campaign", "c-1"), before)
        import tempo_campaign
        self.assertEqual(list(tempo_campaign.load("c-1")["nodes"]), ["A", "C", "D"])

    def test_a_file_written_later_is_warned_of_and_added_or_conflicts(self):
        self.record()
        self.run_import()
        new = self.record("c-2")
        other = self.record("c-1", state="RUNNING")
        self.assertIn("2 old files", tempo_import.old_files_warning(scan=False))
        lines = self.run_import()
        self.assertIn(f"CONFLICT: {other}", lines)
        self.assertFalse(new.exists())
        self.assertTrue(other.exists())
        self.assertEqual(tempo_state.record("campaign", "c-1")["state"], "PAUSED")
        self.assertEqual(tempo_state.record("campaign", "c-2")["state"], "PAUSED")


class Notify(Case):
    """The `notify` group as shipped: the wait ledgers, the held events and the digest claims."""

    def setUp(self):
        super().setUp()
        self.notify_dir = self.cache / "notify"
        self.waits = self.notify_dir / "waits"

    def ledger(self, folder=None, name=None, at=WRITTEN, **more):
        """A wait ledger as 0.53.1 writes it, of the alert sent for wait 1."""
        folder = folder or self.task
        rec = {"seq": 1, "task": folder.name, "steps": {"alert": {"pushover": {"state": "sent", "at": 1.0, "attempts": 1,
                                                                                "reason": ""}}},
               "dismissed": False, "receipt": None, "cancels": [], "logged": False,
               "owner": {"task": folder.name, "started": "2026-12-01 09:00"}, **more}
        return self.write(self.waits / f"{name or tempo_procs.tag(folder)}.json", rec, at)

    def digest(self, at=WRITTEN, **more):
        return self.write(self.notify_dir / "digest.json",
                          {"2026-12-19": {"pushover": {"state": "sent", "at": 1.0, "attempts": 1, "reason": ""}}, **more},
                          at)

    def held(self, *keys, at=WRITTEN):
        return self.write(self.notify_dir / "held.json",
                          [{"at": "2026-12-18 23:30", "key": k, "status": "FAILED", "text": "x", "repo": str(self.repo),
                            "listed": []} for k in keys], at)

    def everything(self):
        """One file of each kind of the group, its lock files, and what stays."""
        data = [self.ledger(dir=str(self.task)), self.digest(), self.held("QA-1", "QA-1")]
        locks = [self.write(self.waits / "abc.lock", ""), self.write(self.waits / "abc.1.hold", ""),
                 self.write(self.notify_dir / "digest.lock", "")]
        stays = [self.write(self.notify_dir / "tick.log", "x\n"), self.write(self.notify_dir / "tick.py", "x\n")]
        return data, locks, stays

    def wait_of(self, folder=None):
        return tempo_state.record("wait", str(folder or self.task))

    def test_the_shipped_lists_hold_the_group(self):
        self.assertEqual(tempo_import.GROUPS, ("tasks", "fleet", "campaign", "notify", "run"))

    def test_the_files_are_imported_and_deleted_and_the_rest_stays(self):
        self.old()
        data, locks, stays = self.everything()
        self.assertEqual(tempo_import.waiting("notify"), len(data))
        self.assertEqual(set(tempo_import.old_files("notify")), set(data + locks))
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 task, 4 notify records", lines)
        self.assertEqual([p for p in data + locks if p.exists()], [])
        self.assertEqual([p for p in stays if not p.exists()], [])
        self.assertEqual(self.wait_of()["steps"]["alert"]["pushover"]["state"], "sent")
        self.assertEqual([e["key"] for e in tempo_state.records("held").values()], ["QA-1", "QA-1"])
        self.assertEqual(tempo_state.record("digest", "2026-12-19/pushover")["state"], "sent")
        [row] = self.rows("waits")
        self.assertEqual((row["task_uid"], row["wait_seq"]), (self.rows("tasks")[0]["uid"], 1))
        self.assertTrue(row["uid"])
        [backup] = [b for b in self.backups() if "import-notify-" in b.name]
        with tarfile.open(backup, "r:gz") as tar:
            self.assertEqual(sorted(m.name for m in tar), sorted(arc(p) for p in data + locks))

    def test_a_wait_without_a_folder_is_matched_by_its_tag(self):
        self.old()
        self.ledger()
        self.run_import()
        self.assertEqual(self.wait_of()["seq"], 1)

    def test_a_wait_of_no_task_is_imported_and_shown_by_no_list(self):
        self.old()
        self.ledger(self.repo / ".tempo" / "T-050", dir=str(self.repo / ".tempo" / "T-050"))
        self.ledger(name="0123456789ab")
        self.assertIn("IMPORTED: 1 task, 2 notify records", self.run_import())
        self.assertEqual([r["task_uid"] for r in self.rows("waits")], [None, None])
        self.assertEqual(tempo_state.records("wait"), {})

    def test_a_wait_whose_checkout_is_away_comes_back_with_it(self):
        self.old()
        away = self.checkout("away")
        folder = self.old(away / ".tempo" / "T-007")
        self.ledger(folder, dir=str(folder))
        away.rename(self.tmp / "gone")
        self.run_import()
        self.assertEqual(tempo_state.records("wait"), {})
        (self.tmp / "gone").rename(away)
        os.chdir(away)
        self.run_import()
        self.assertEqual(self.wait_of(folder)["seq"], 1)
        self.assertEqual(list(tempo_state.records("wait")), [str(folder)])

    def test_a_mismatch_leaves_every_task_file(self):
        self.old(next="go")
        self.everything()
        before = self.files(self.repo / ".tempo", self.cache)
        with mock.patch.object(tempo_import, "_built_wait",
                               lambda db, uid, real=tempo_import._built_wait: {**real(db, uid), "seq": 9}):
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        self.assertIn(f"{self.waits / (tempo_procs.tag(self.task) + '.json')}: seq", "\n".join(stop.lines))
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), before)
        self.assertEqual((self.rows("tasks"), self.rows("waits"), self.backups()), ([], [], []))
        self.assertFalse((self.task / ".task").exists())

    def test_a_file_that_cannot_be_parsed_stays(self):
        self.old()
        broken = self.write(self.waits / f"{tempo_procs.tag(self.task)}.json", "{")
        bad = self.write(self.notify_dir / "held.json", "{}")
        lines = self.run_import()
        self.assertEqual(len([x for x in lines if x.startswith("SKIPPED: ")]), 2, lines)
        self.assertTrue(broken.is_file() and bad.is_file())
        with self.assertRaises(tempo_state.NotImported):
            self.wait_of()

    def test_later_files(self):
        self.old()
        other = self.old(self.repo / ".tempo" / "T-002")
        self.ledger(dir=str(self.task))
        self.digest()
        self.held("QA-1")
        self.run_import()
        new = self.ledger(other, dir=str(other))
        changed = self.ledger(dir=str(self.task), dismissed=True)
        held = self.held("QA-1", "QA-2")
        self.assertIn("3 old files", tempo_import.old_files_warning(scan=False))
        lines = self.run_import()
        self.assertIn(f"CONFLICT: {changed}", lines)
        self.assertEqual((new.exists(), held.exists(), changed.exists()), (False, False, True))
        self.assertFalse(self.wait_of()["dismissed"])
        self.assertEqual(self.wait_of(other)["seq"], 1)
        self.assertEqual([e["key"] for e in tempo_state.records("held").values()], ["QA-1", "QA-2"])

    def crash(self, point):
        self.old()
        data, _, _ = self.everything()
        before = self.files(self.cache)

        def kill():
            raise Kill()

        self.run_import(groups=["tasks"])  # so that the point is one of this group
        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()
        self.assert_gone({k: v for k, v in before.items() if "notify" in k})
        self.run_import()
        self.assertEqual([p for p in data if p.exists()], [])
        self.assertEqual((len(self.rows("waits")), len(self.rows("held_events")), len(self.rows("digests"))), (1, 2, 1))
        self.assert_gone({k: v for k, v in before.items() if "notify" in k})
        self.assertEqual(list(self.store.parent.glob("*.part")), [])
        self.assertEqual(len([b for b in self.backups() if "import-notify-" in b.name]), 1)

    def test_a_kill_while_the_backup_is_written(self):
        self.crash("backup-writing")

    def test_a_kill_after_the_backup(self):
        self.crash("backed-up")

    def test_a_kill_after_the_commit(self):
        self.crash("committed")

    def test_a_kill_during_the_deletion(self):
        self.crash("deleted-one")

    def test_a_hold_timer_holds_the_import_back(self):
        self.old()
        self.ledger(dir=str(self.task))
        fake = self.tmp / "bin" / "tempo_notify.py"
        self.write(fake, "import time\ntime.sleep(60)\n")
        timer = subprocess.Popen([sys.executable, str(fake), "hold", str(self.task), "--seq", "1"])
        try:
            self.write(self.waits / f"{tempo_procs.tag(self.task)}.1.hold", "")
            before = self.files(self.cache)
            stop = self.stopped()
            self.assertEqual(stop.code, 4)
            end = "taskkill /PID {} /F" if tempo_os.WINDOWS else "kill {}"
            self.assertEqual(stop.lines, [f"IMPORT WAITS: hold timer of {self.task} pid {timer.pid}: "
                                          f"{end.format(timer.pid)}"])
            self.assertEqual(self.files(self.cache), before)
            lines = self.run_import(dry_run=True)
            self.assertEqual([x for x in lines if x.startswith("IMPORT WAITS: ")], stop.lines)
        finally:
            timer.kill()
            timer.wait()
        self.assertIn("IMPORTED: 1 task, 1 notify record", self.run_import())

    def test_a_timer_of_another_cache_holds_nothing_back(self):
        self.old()
        self.ledger(dir=str(self.task))
        with other_process("tempo_notify.py", "hold", str(self.task), "--seq", "1"):
            self.assertIn("IMPORTED: 1 task, 1 notify record", self.run_import())

    def test_a_dry_run_lists_the_files_and_changes_nothing(self):
        self.old()
        data, locks, _ = self.everything()
        before = self.files(self.repo / ".tempo", self.cache)
        lines = self.run_import(dry_run=True)
        self.assertLessEqual({f"DELETE: {p}" for p in data + locks}, set(lines))
        self.assertEqual(self.files(self.repo / ".tempo", self.cache), before)
        self.assertEqual((self.backups(), self.store.exists()), ([], False))


class Run(Case):
    """The `run` group: the claims files of the fleet and the campaigns, and the lock files of an older tempo_run.py."""

    def setUp(self):
        super().setUp()
        os.environ["TEMPO_LOCK_DIR"] = str(self.cache / "locks")

    def claims(self):
        return [self.write(self.cache / "fleet" / "claims" / "K-1.abc.json", {"7": {"item": "K-1"}}),
                self.write(self.cache / "campaigns" / "c-1" / "claims.def.json", {"9": {"item": "a"}})]

    def test_the_claims_are_imported_and_their_files_and_the_locks_deleted(self):
        self.old()
        files = self.claims() + [self.write(self.cache / "locks" / "heavy-0.lock", ""),
                                 self.write(self.cache / "fleet" / "claims" / "K-1.abc.json.lock", "")]
        self.assertIn("IMPORTED: 1 task, 2 run records", self.run_import())
        self.assertEqual([p for p in files if p.exists()], [])
        self.assertEqual(tempo_state.records("claims"), {"campaign:c-1.def/9": {"item": "a"},
                                                        "fleet:K-1.abc/7": {"item": "K-1"}})

    def test_a_run_of_an_older_version_holds_the_import_back(self):
        self.old()
        files = self.claims()
        lock = self.write(self.cache / "locks" / "heavy-0.lock", "")
        with open(lock, "r+") as old:
            tempo_os.lock(old)
            stop = self.stopped()
        self.assertEqual(stop.code, 4)
        self.assertIn(str(lock), "\n".join(stop.lines))
        self.assertTrue(all(p.exists() for p in files))


class CacheCase(Case):
    """A group that lives only in the cache: `fleet`, its cases with the lists set here."""

    def setUp(self):
        super().setUp()
        self.patch(tempo_import, "GROUPS", ("tasks", "fleet"))
        self.fleet_dir = self.cache / "fleet"

    def record(self, key="K-1", at=WRITTEN, **more):
        rec = {"key": key, "status": "DONE", "repo": str(self.repo), **more}
        return self.write(self.fleet_dir / f"{key}.json", rec, at)

    def usd(self, key="K-1", usd=1.5, at=WRITTEN):
        return self.write(self.fleet_dir / "usd" / f"{key}.json", {"sessions": {"s1": usd}}, at)

    def ledger(self, *keys, at=WRITTEN):
        head = "ended\tkey\tstatus\n"
        return self.write(self.fleet_dir / "ledger.tsv",
                          head + "".join(f"2026-12-01 10:00\t{k}\tDONE\n" for k in keys), at)

    def watcher(self, name="watcher.state", at=WRITTEN, **memory):
        return self.write(self.fleet_dir / name, {"seen": {}, **memory}, at)

    def usage(self, pct=10.0):
        return self.write(self.cache / "usage.json", {"version": 1, "dirs": {"/x/.claude": {
            "five_hour": {"used_pct": pct, "at": 1.0}}}})

    def everything(self):
        """One file of each kind of the group, and its two lock files."""
        self.record()
        self.usd()
        self.ledger("K-1")
        self.watcher()
        self.usage()
        data = [self.fleet_dir / "K-1.json", self.fleet_dir / "usd" / "K-1.json", self.fleet_dir / "ledger.tsv",
                self.fleet_dir / "watcher.state", self.cache / "usage.json"]
        locks = [self.write(self.fleet_dir / "K-1.lock", ""), self.write(self.cache / "usage.lock", "")]
        return data, locks

    def marked(self):
        return {r["import_group"] for r in self.rows("imports")}


class CacheGroups(CacheCase):
    def test_the_files_are_counted_everywhere(self):
        data, locks = self.everything()
        groups = ["tasks", "fleet"]
        self.assertTrue(tempo_import.pending("fleet"))
        self.assertEqual(tempo_import.waiting("fleet"), len(data))
        self.assertEqual(set(tempo_import.old_files("fleet")), set(data + locks))
        lines = self.run_import(dry_run=True)
        self.assertEqual({x for x in lines if x.startswith("DELETE: ")}, {f"DELETE: {p}" for p in data + locks})
        with tempo_import._store().write():  # a store is there, so that an empty group would be marked
            pass
        with mock.patch.object(tempo_import, "run", lambda *a, **k: []):
            tempo_import.start(self.repo, groups)
        self.assertEqual(self.marked(), {"tasks"})
        lines, _ = tempo_import.start(self.repo, groups)
        self.assertIn("IMPORTED: 5 fleet records", lines)
        self.assertIn("fleet", self.marked())
        self.assertEqual([p for p in data + locks if p.exists()], [])
        self.assertFalse(tempo_import.pending("fleet"))
        self.assertEqual(tempo_state.record("fleet", "K-1")["status"], "DONE")
        self.assertEqual(tempo_state.record("usd", "K-1"), {"sessions": {"s1": 1.5}})
        self.assertEqual(tempo_state.records("ledger")["1"]["key"], "K-1")
        self.assertEqual(tempo_state.record("watcher", "fleet"), {"seen": {}})
        self.assertEqual(tempo_state.record("usage", "/x/.claude")["five_hour"]["used_pct"], 10.0)
        [row] = self.rows("fleet_ledger")
        self.assertEqual(row["fleet_uid"], self.rows("fleets")[0]["uid"])
        self.assertEqual(self.rows("fleets")[0]["updated_at"], tempo_db.utc_text(WRITTEN))

    def test_waiting_scans_no_checkout(self):
        self.old()
        self.record()
        with mock.patch.object(tempo_import, "_scan", side_effect=AssertionError("a scan")):
            self.assertEqual(tempo_import.waiting("fleet"), 1)
            self.assertTrue(tempo_import.pending("fleet"))
            with self.assertRaises(tempo_state.NotImported) as raised:
                tempo_state.require_import("fleet")
        self.assertRegex(str(raised.exception), r"\Afleet, 1 old files: run .* db import-files\Z")
        with self.assertRaisesRegex(tempo_state.NotImported, r"\Atasks, "):
            tempo_state.require_import()

    def test_a_file_changed_after_the_comparison(self):
        self.record()
        compared, compare = [], tempo_import._compare

        def counted(groups, skip):
            compared.append(groups)
            return compare(groups, skip)

        self.patch(tempo_import, "_compare", counted)
        with self.at("compared", lambda: self.record(status="FAILED")):
            self.run_import()
        self.assertEqual(len(compared), 2)
        self.assertEqual(tempo_state.record("fleet", "K-1")["status"], "FAILED")

    def test_a_broken_file_is_skipped_alone(self):
        self.record()
        broken = self.write(self.fleet_dir / "K-2.json", "{")
        usd = self.write(self.fleet_dir / "usd" / "K-1.json", "[1]")
        lines = self.run_import()
        self.assertIn("IMPORTED: 1 fleet record", lines)
        for path in (broken, usd):
            self.assertTrue(any(x.startswith(f"SKIPPED: {path}: ") for x in lines), lines)
            self.assertTrue(path.exists())
        self.assertFalse((self.fleet_dir / "K-1.json").exists())
        self.assertIn("fleet", self.marked())

    def test_a_mismatch_changes_nothing(self):
        self.old()
        self.everything()
        before = self.files()
        with mock.patch.object(tempo_state, "_load_own", lambda *a: {"key": "other"}):
            stop = self.stopped()
        self.assertEqual(stop.code, 5)
        self.assertIn(str(self.fleet_dir / "K-1.json"), "\n".join(stop.lines))
        self.assertEqual(self.files(), before)
        self.assertEqual((self.rows("tasks"), self.rows("fleets"), self.backups()), ([], [], []))

    def test_the_backup_holds_the_files(self):
        data, locks = self.everything()
        before = self.files(self.cache)
        self.run_import()
        self.assert_gone(before)
        self.assertEqual(set(self.members()), {arc(p) for p in data + locks})

    def test_only_these_files_go(self):
        data, locks = self.everything()
        others = [self.write(self.cache / name, "{}") for name in (
            "fleet/claims/K-1.abc.json", "fleet/logs/K-1.jsonl", "fleet/K-1.log", "fleet/.K-1.json.7.tmp",
            "fleet/watcher.tmp7", "notify/held.json", "campaigns/c/campaign.json", "notify/runner.json.bak")]
        before = self.files(self.cache)
        self.run_import()
        after = self.files(self.cache)
        self.assertEqual(set(before) - set(after), {str(p) for p in data + locks})
        self.assertTrue(all(p.exists() for p in others))

    def test_a_lock_file_alone_waits_for_nothing(self):
        locks = [self.write(self.fleet_dir / "K-1.lock", ""), self.write(self.cache / "usage.lock", "")]
        self.assertFalse(tempo_import.pending("fleet"))
        self.assertEqual(tempo_import.start(self.repo, ["tasks", "fleet"]), ([], None))
        self.assertEqual(self.run_import(), ["IMPORTED: nothing"])
        self.assertTrue(all(p.exists() for p in locks))

    def test_a_live_supervisor_and_watcher_wait(self):
        self.old()
        with other_process("_supervise", "K-1") as sup, other_process("watch") as watch:
            self.record(supervisor_pid=sup, status="RUNNING")
            self.watcher("watcher.ab.cd.state", pid=watch, beat=time.time())
            before = self.files()
            stop = self.stopped()
            self.assertEqual(stop.code, 4)
            self.assertEqual(len(stop.lines), 2, stop.lines)
            [first] = [x for x in stop.lines if f"pid {sup}" in x]
            [second] = [x for x in stop.lines if f"pid {watch}" in x]
            self.assertTrue(first.startswith("IMPORT WAITS: ") and second.startswith("IMPORT WAITS: "), stop.lines)
            end = f"taskkill /PID {sup} /F" if tempo_os.WINDOWS else f"kill {sup}"
            self.assertIn(end, first)
            self.assertIn("then `tempo_fleet.py repair`", first)
            self.assertIn("K-1", first)
            self.assertNotIn("repair", second)
            self.assertEqual(self.files(), before)
            self.assertEqual(self.rows("tasks"), [])
            dry = self.run_import(dry_run=True)
            self.assertEqual([x for x in dry if x.startswith("IMPORT WAITS: ")], stop.lines)
            with mock.patch.object(tempo_procs, "snapshot", lambda *a, **k: {}):
                with self.assertRaisesRegex(tempo_db.StoreError, "processes cannot be listed"):
                    self.run_import()
        self.assertIn("IMPORTED: 1 task, 2 fleet records", self.run_import())

    def test_a_pid_used_again_is_no_supervisor(self):
        with other_process("_supervise", "K-10") as other, other_process("watch") as watch:
            self.record(supervisor_pid=other)  # the process is the supervisor of another KEY
            self.watcher(pid=watch, beat=time.time() - 3600)
            self.assertIn("IMPORTED: 2 fleet records", self.run_import())

    def test_a_folder_that_is_away_comes_back(self):
        far = self.checkout("far")
        task = far / ".tempo" / "T-002"
        self.old(task)
        self.record(task_dir=str(task), task="T-002")
        far.rename(self.tmp / "away")
        self.run_import()
        self.assertEqual(tempo_state.record("fleet", "K-1")["task_dir"], str(task))
        (self.tmp / "away").rename(far)
        self.run_import()
        self.assertEqual(tempo_state.record("fleet", "K-1")["task_dir"], str(task))
        [value] = [r["value"] for r in self.rows("attrs") if r["name"] == "task_dir"]
        self.assertEqual(json.loads(value), {"$task": self.rows("tasks")[0]["uid"]})

    def test_an_imported_watcher_has_level_0(self):
        self.watcher(pid=1, start="x")
        self.run_import()
        [row] = self.rows("watchers")
        self.assertEqual((row["name"], row["level"], row["pid"], row["start_token"]), ("fleet", 0, 1, "x"))

    def test_later_files(self):
        self.record()
        self.usd()
        self.ledger("K-1")
        self.run_import()
        groups = ["tasks", "fleet"]
        self.assertEqual(tempo_import.start(self.repo, groups), ([], None))
        later = WRITTEN + 1000
        added = self.record("K-2", at=later)
        known = self.record(at=later)
        other = self.usd(usd=9.0, at=later)
        ledger = self.ledger("K-1", "K-1", at=later)
        warning = tempo_import.old_files_warning()
        self.assertTrue(warning.startswith("WARN: OLD FILES: 4 old files"), warning)
        _, warned = tempo_import.start(self.repo, groups)
        self.assertEqual(warned, warning)
        self.assertEqual(tempo_state.record("usd", "K-1"), {"sessions": {"s1": 1.5}})
        lines = self.run_import()
        self.assertIn(f"CONFLICT: {other}", lines)
        self.assertIn("IMPORTED: 2 fleet records", lines)
        self.assertEqual([p for p in (added, known, ledger, other) if p.exists()], [other])
        self.assertEqual(sorted(tempo_state.records("fleet")), ["K-1", "K-2"])
        self.assertEqual(list(tempo_state.records("ledger")), ["1", "2"])
        self.assertEqual(tempo_state.record("usd", "K-1"), {"sessions": {"s1": 1.5}})
        self.assertIsNone(tempo_import.old_files_warning())
        self.assertEqual(tempo_import.start(self.repo, groups), ([], None))
        self.usd(usd=10.0, at=later + 1)  # changed: it is named again
        self.assertTrue(tempo_import.old_files_warning().startswith("WARN: OLD FILES: 1 old files"))


class LaterTasks(CacheCase):
    """`tasks` is imported, `fleet` is not: old task files are later files, whatever fleet has."""

    def commands(self):
        """Three commands, as a person runs them one after the other: the lines and warnings of each."""
        return [tempo_import.start(self.repo, ["tasks", "fleet"]) for _ in range(3)]

    def imported_tasks(self):
        self.old()
        self.run_import(groups=["tasks"])

    def assert_warned(self, results):
        for lines, warning in results:
            self.assertEqual(lines, [])
            self.assertEqual(warning.count("WARN: OLD FILES: "), 1, warning)
        self.assertEqual(self.marked(), {"tasks", "fleet"})

    def later(self):
        added = self.old(self.repo / ".tempo" / "T-009")
        self.write(self.task / "state.json", state(next="written by the older plugin"))
        return added

    def test_later_task_files_are_only_warned_of(self):
        self.imported_tasks()
        added = self.later()
        self.assert_warned(self.commands())
        self.assertTrue((added / "state.json").is_file())
        self.assertEqual(len(self.rows("tasks")), 1)

    def test_an_older_session_does_not_hold_them_back(self):
        self.imported_tasks()
        self.later()
        with self.claude() as pid:
            self.session(pid, [self.task])
            self.assert_warned(self.commands())

    def test_a_kept_unreadable_file_is_no_work(self):
        self.old()
        broken = self.write(self.repo / ".tempo" / "T-002" / "state.json", "{")
        self.run_import(groups=["tasks"])
        self.assertEqual(self.commands(), [([], None)] * 3)
        self.assertTrue(broken.is_file())
        self.assertEqual(self.marked(), {"tasks", "fleet"})

    def test_a_fleet_file_does_not_bring_the_later_tasks_in(self):
        self.imported_tasks()
        added = self.later()
        self.record()
        lines, warning = tempo_import.start(self.repo, ["tasks", "fleet"])
        self.assertIn("IMPORTED: 1 fleet record", lines)
        self.assertEqual([x for x in lines if x.startswith("CONFLICT: ")], [])
        self.assertIn("WARN: OLD FILES: ", warning)
        self.assertTrue((added / "state.json").is_file())

    def test_a_cut_short_import_is_finished_on_the_way(self):
        self.old()

        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import(groups=["tasks"])
        self.assertTrue((self.task / "state.json").is_file())
        tempo_import.start(self.repo, ["tasks", "fleet"])
        self.assertFalse((self.task / "state.json").exists())
        self.assertEqual(self.marked(), {"tasks", "fleet"})

    def test_an_older_process_holds_back_the_end_of_a_cut_short_import(self):
        self.old()

        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import(groups=["tasks"])
        with other_process("_supervise", "K-1") as pid:
            self.record(supervisor_pid=pid)
            _, warning = tempo_import.start(self.repo, ["tasks"])
            self.assertIn("the import is not finished: IMPORT WAITS: ", warning)
            self.assertIn(f"pid {pid}", warning)
            self.assertTrue((self.task / "state.json").is_file())


class CacheSafety(CacheCase):
    """What keeps a file of the cache from being lost or imported twice."""

    def kill_at(self, point):
        def kill():
            raise Kill()

        with self.at(point, kill), self.assertRaises(Kill):
            self.run_import()

    def test_a_kill_at_each_step(self):
        for point in ("inserted", "backup-writing", "backup-written", "backed-up", "committed", "flushed",
                      "deleted-one"):
            with self.subTest(point):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                data, locks = self.everything()
                self.ledger("K-1", "K-1")
                before = self.files(self.cache)
                self.kill_at(point)
                tempo_import.start(self.repo, ["tasks", "fleet"])
                self.assertEqual([p for p in data + locks if p.exists()], [])
                self.assert_gone(before)
                self.assertEqual((len(self.rows("fleets")), len(self.rows("fleet_ledger"))), (1, 2))

    def test_an_older_supervisor_that_starts_before_the_transaction(self):
        self.record()
        with other_process("_supervise", "K-1") as pid:
            with self.at("hashed", lambda: self.record(supervisor_pid=pid)):
                stop = self.stopped()
            self.assertEqual(stop.code, 4)
            self.assertIn(f"pid {pid}", stop.lines[-1])
            self.assertEqual((self.rows("fleets"), self.backups()), ([], []))

    def test_a_file_changed_after_the_commit_is_kept_and_warned_of(self):
        path = self.record()
        with self.at("committed", lambda: self.record(status="FAILED")):
            lines = self.run_import()
        self.assertIn(f"SKIPPED: {path}: {tempo_import.CHANGED}", lines)
        self.assertTrue(path.is_file())
        self.assertTrue(tempo_import.old_files_warning().startswith("WARN: OLD FILES: 1 "))

    def test_a_file_that_changes_at_each_read_waits_alone(self):
        path, other = self.record(), self.record("K-2")
        count = []

        def change():
            count.append(1)
            self.record(n=len(count))

        with self.at("inserted", change, times=20):
            lines = self.run_import()
        self.assertIn(f"SKIPPED: {path}: it changed while it was read", lines)
        self.assertEqual((path.exists(), other.exists()), (True, False))

    def test_skip_keeps_a_file_of_the_cache(self):
        path, other = self.record(), self.record("K-2")
        lines = self.run_import(skip=[str(path)])
        self.assertIn(f"SKIPPED: {path}: skipped by --skip", lines)
        self.assertEqual((path.exists(), other.exists()), (True, False))

    def test_a_folder_that_cannot_be_listed(self):
        self.record()
        names = tempo_import._names

        def closed(folder):
            if folder == self.fleet_dir:
                raise PermissionError(13, "Permission denied", str(folder))
            return names(folder)

        with mock.patch.object(tempo_import, "_names", closed):
            self.assertEqual(tempo_import.waiting("fleet"), 1)
            lines, _ = tempo_import.start(self.repo, ["tasks", "fleet"])
            self.assertTrue(any(x.startswith(f"SKIPPED: {self.fleet_dir}: it cannot be read") for x in lines), lines)
            self.assertNotIn("fleet", self.marked())
            self.assertFalse(tempo_import._has_later(["fleet"]))

    def test_the_stored_rows_of_a_ledger_are_read_once_per_plan(self):
        self.ledger(*["K-1"] * 6)
        whole, rows_of = [], tempo_state._rows_of

        def counted(db, kind, where=None, unreadable=None):
            if kind == "ledger" and where is None:
                whole.append(1)
            return rows_of(db, kind, where, unreadable)

        with mock.patch.object(tempo_state, "_rows_of", counted):
            self.run_import()
        self.assertEqual(len(whole), 2)  # the comparison and the import
        self.assertEqual(len(self.rows("fleet_ledger")), 6)

    def test_a_stored_row_that_cannot_be_read_stops_its_file_alone(self):
        self.record()
        self.ledger("K-1")
        self.run_import()
        with tempo_state._backend().write() as db:
            db.run("UPDATE fleet_ledger SET value = ?", ("{",))
            db.run("UPDATE attrs SET value = ? WHERE name = ?", ("{", "status"))
        broken = self.record(at=WRITTEN + 9)
        added = self.record("K-2", at=WRITTEN + 9)
        ledger = self.ledger("K-1", at=WRITTEN + 9)
        lines = self.run_import()
        self.assertTrue(any(x.startswith(f"SKIPPED: {broken}: the store's record of it cannot be read") for x in lines),
                        lines)
        self.assertEqual((broken.exists(), added.exists(), ledger.exists()), (True, False, False))
        self.assertEqual([r["position"] for r in self.rows("fleet_ledger")], [1, 2])

    def test_a_usage_file_is_warned_of_once(self):
        self.usage()
        self.run_import()
        groups = ["tasks", "fleet"]
        self.usage(20.0)
        with mock.patch.object(tempo_import, "_scan", wraps=tempo_import._scan) as scan:
            tempo_import.start(self.repo, groups)  # `tasks` has nothing yet and is marked here
            scan.reset_mock()
            self.usage(30.0)
            self.assertEqual(tempo_import.start(self.repo, groups), ([], None))
            self.record(at=WRITTEN + 9)
            _, warning = tempo_import.start(self.repo, groups)
            self.assertTrue(warning.startswith("WARN: OLD FILES: 1 old files"), warning)
            self.assertEqual(scan.call_count, 0)
        self.assertIn("WARN: OLD FILES: 2 ", tempo_import.old_files_warning())  # db status names both
        self.run_import()  # a conflict: said there, and no warning follows
        self.usage(40.0)
        self.assertEqual(tempo_import.start(self.repo, groups), ([], None))

    def test_a_later_usage_file_that_is_imported_is_warned_of_again(self):
        self.usage()
        self.run_import()
        groups = ["tasks", "fleet"]
        tempo_import.start(self.repo, groups)  # `tasks` has nothing and is marked here

        def later(**dirs):
            entry = {"five_hour": {"used_pct": 10.0, "at": 1.0}}
            return self.write(self.cache / "usage.json",
                              {"version": 1, "dirs": {"/x/.claude": entry, **dirs}})

        path = later(**{"/y/.claude": {"five_hour": {"used_pct": 5.0, "at": 2.0}}})
        _, warning = tempo_import.start(self.repo, groups)
        self.assertTrue(warning.startswith("WARN: OLD FILES: 1 old files"), warning)
        self.assertEqual(tempo_import.start(self.repo, groups), ([], None))  # warned of once
        lines = self.run_import()
        self.assertFalse(path.exists(), lines)
        later(**{"/z/.claude": {"five_hour": {"used_pct": 6.0, "at": 3.0}}})
        _, warning = tempo_import.start(self.repo, groups)
        self.assertTrue((warning or "").startswith("WARN: OLD FILES: 1 old files"), warning)

    def test_a_start_with_a_folder_that_cannot_be_listed_marks_no_group(self):
        self.fleet_dir.mkdir(parents=True)
        with tempo_import._store().write():  # a store is there, so that an empty group would be marked
            pass
        names = tempo_import._names

        def closed(folder):
            if folder == self.fleet_dir:
                raise PermissionError(13, "Permission denied", str(folder))
            return names(folder)

        with mock.patch.object(tempo_import, "_names", closed):
            tempo_import.start(self.repo, ["tasks", "fleet"])
        self.assertEqual(self.marked(), set())
        tempo_import.start(self.repo, ["tasks", "fleet"])  # listed again: both have nothing
        self.assertEqual(self.marked(), {"tasks", "fleet"})

    def test_the_first_warning_of_a_usage_file(self):
        self.record()
        self.run_import()
        self.usage()
        _, warning = tempo_import.start(self.repo, ["tasks", "fleet"])
        self.assertTrue(warning.startswith("WARN: OLD FILES: 1 old files"), warning)
        self.assertEqual(tempo_import.start(self.repo, ["tasks", "fleet"]), ([], None))


class CommandLine(Case):
    """The commands of a person, each in a process of its own with the scratch folders of the test."""

    def cli(self, *args, code=0, script="tempo_state.py", cwd=None, **env):
        r = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], cwd=str(cwd or self.tmp),
                           env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def old_files(self):
        return self.files(self.repo / ".tempo", self.cache)

    def next_of(self, folder):
        return json.loads(self.cli("show", folder, "--json").stdout)["next"]


class DbCommands(CommandLine):
    def test_a_dry_run_starts_no_import(self):
        self.old()
        before = self.old_files()
        out = self.cli("db", "import-files", "--dry-run").stdout
        self.assertIn(f"DELETE: {self.task / 'state.json'}", out)
        self.cli("db", "status")
        self.assertEqual(self.old_files(), before)
        self.assertFalse(self.store.exists())

    def test_skip_gets_past_a_mismatch(self):
        self.old()
        second = self.old(self.repo / ".tempo" / "T-002")
        record = self.register(self.task)
        self.write(record, {"dir": str(self.task), "task": "T-999"})
        before = self.old_files()
        r = self.cli("db", "import-files", code=5)
        self.assertIn("--skip", r.stderr)
        self.assertEqual(self.old_files(), before)
        self.assertIn("IMPORTED: 2 tasks", self.cli("db", "import-files", "--skip", record).stdout)
        self.assertTrue(record.is_file())
        self.assertFalse((self.task / "state.json").exists() or (second / "state.json").exists())

    def test_new_and_load_wait(self):
        self.old()
        before = self.old_files()
        for args in (["db", "new"], ["db", "load", self.tmp / "none.jsonl"]):
            with self.subTest(args[1]):
                self.assertTrue(self.cli(*args, code=4).stderr.startswith("NOT IMPORTED: "))
        self.assertEqual(self.old_files(), before)
        self.assertFalse(self.store.exists())

    def test_load_of_an_unknown_users_path_waits(self):
        self.old()
        r = self.cli("db", "load", "~no-such-user-here/a.jsonl", code=4)
        self.assertTrue(r.stderr.startswith("NOT IMPORTED: "), r.stderr)

    def test_a_lost_store_does_not_wait(self):
        self.old()
        self.cli("show", self.task)
        self.old(self.repo / ".tempo" / "T-002")
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.store}{suffix}").unlink(missing_ok=True)
        before = self.old_files()
        self.cli("db", "new")
        self.assertEqual(self.old_files(), before)

    def test_export_waits(self):
        self.old()
        before = self.old_files()
        out = self.tmp / "out.jsonl"
        self.assertTrue(self.cli("db", "export", out, code=4).stderr.startswith("NOT IMPORTED: "))
        self.assertFalse(out.exists() or self.store.exists())
        self.assertEqual(self.old_files(), before)

    def test_use_leaves_the_old_files(self):
        self.old()
        before = self.old_files()
        self.cli("db", "use", "--repo", self.repo, code=0)
        self.assertEqual(self.old_files(), before)

    def test_no_import_answers_and_changes_nothing(self):
        self.old()
        before = self.old_files()
        r = self.cli("--no-import", "show", self.task, code=4)
        self.assertTrue(r.stderr.startswith("NOT IMPORTED: "), r.stderr)
        self.assertEqual(self.old_files(), before)


class FirstCommand(CommandLine):
    def test_it_imports_and_goes_on(self):
        self.old(next="as it was")
        r = self.cli("set", self.task, "--next", "go on")
        self.assertIn("IMPORTED: 1 task", r.stdout)
        self.assertFalse((self.task / "state.json").exists())
        self.assertEqual(self.next_of(self.task), "go on")

    def starts_it(self, script):
        self.old()
        self.assertIn("IMPORTED: 1 task", self.cli("status", script=script).stdout)
        self.assertFalse((self.task / "state.json").exists())

    def test_a_fleet_command_starts_it_too(self):
        self.starts_it("tempo_fleet.py")

    def test_a_campaign_command_starts_it_too(self):
        self.starts_it("tempo_campaign.py")

    def test_the_commands_that_start_none(self):
        self.old()
        before = self.files(self.repo / ".tempo")
        with mock.patch.object(tempo_state, "start_import", side_effect=AssertionError("it imports")), \
                mock.patch.object(tempo_state, "watch", return_value=0):
            self.assertEqual(tempo_state.main(["watch", str(self.task), "--file", str(self.tmp / "agent.out")]), 0)
        self.cli("status", script="tempo_fleet.py", TEMPO_NO_IMPORT="1")
        self.cli("status", script="tempo_campaign.py", TEMPO_NO_IMPORT="1")
        self.cli("_supervise", "none", script="tempo_fleet.py", code=1)
        import tempo_campaign
        with mock.patch.object(tempo_state, "start_import", side_effect=AssertionError("it imports")), \
                mock.patch.object(tempo_campaign, "supervise", return_value=0):
            self.assertEqual(tempo_campaign.main(["_supervise", "none"]), 0)
        self.assertEqual(self.files(self.repo / ".tempo"), before)

    def test_a_live_older_session_ends_the_command_with_4(self):
        self.old()
        with self.claude() as pid:
            self.session(pid, [self.task])
            before = self.old_files()
            for script, args in (("tempo_state.py", ["show", self.task]), ("tempo_fleet.py", ["status"]),
                                 ("tempo_campaign.py", ["status"])):
                with self.subTest(script):
                    r = self.cli(*args, script=script, code=4)
                    self.assertIn(f"IMPORT WAITS: session pid {pid}", r.stderr)
                    self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(self.old_files(), before)

    def test_a_mismatch_ends_the_command_with_5(self):
        self.old()
        self.write(self.register(self.task), {"dir": str(self.task), "task": "T-999"})
        before = self.old_files()
        self.assertIn("--skip", self.cli("show", self.task, code=5).stderr)
        self.assertEqual(self.old_files(), before)

    def test_a_checkout_no_record_names_is_imported_by_the_first_command_in_it(self):
        self.old()
        self.cli("show", self.task)
        folder = self.old(self.checkout("other") / ".tempo" / "T-001", registered=False, next="from the other")
        r = self.cli("show", folder)
        self.assertIn("IMPORTED: 1 task", r.stdout)
        self.assertFalse((folder / "state.json").exists())

    def test_the_checkout_a_command_names_is_looked_at_before_the_first_import(self):
        folder = self.old(self.checkout("other") / ".tempo" / "T-001", registered=False)
        self.assertIn("IMPORTED: 1 task", self.cli("show", folder).stdout)
        self.assertFalse((folder / "state.json").exists())

    def test_the_checkout_of_the_working_folder_counts_too(self):
        self.old()
        self.cli("show", self.task)
        other = self.checkout("other")
        folder = self.old(other / ".tempo" / "T-001", registered=False)
        self.assertIn("IMPORTED: 1 task", self.cli("status", script="tempo_fleet.py", cwd=other).stdout)
        self.assertFalse((folder / "state.json").exists())

    def test_a_command_that_finds_nothing_makes_no_store(self):
        folder = self.repo / ".tempo" / "T-001"
        folder.mkdir(parents=True)
        self.cli("show", folder, code=1)
        self.cli("status", script="tempo_fleet.py")
        self.assertFalse(self.store.exists())

    def test_later_old_files_in_a_known_checkout_are_only_warned_about(self):
        self.old()
        self.cli("show", self.task)
        later = self.old(self.repo / ".tempo" / "T-009")
        before = self.files(later)
        r = self.cli("show", self.task, "--json")
        self.assertEqual(json.loads(r.stdout)["task"], "T-001")
        self.assertEqual([x.startswith("WARN: OLD FILES: ") for x in r.stderr.splitlines()], [True], r.stderr)
        self.assertEqual(self.files(later), before)

    def test_nothing_to_import_marks_the_group_and_the_next_access_scans_nothing(self):
        folder = self.repo / ".tempo" / "T-001"
        folder.mkdir(parents=True)
        out = io.StringIO()
        tempo_db.make(tempo_db.location())
        with contextlib.redirect_stdout(out):
            tempo_state.start_import(self.repo)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(sorted(r["import_group"] for r in self.rows("imports")), sorted(tempo_import.GROUPS))
        with mock.patch.object(tempo_import, "_scan", side_effect=AssertionError("it looked")):
            tempo_state.start_import(folder)
            self.assertIsNone(tempo_state.read(folder))
            self.assertEqual(tempo_state.tasks(), [])


class SkippedOnly(CommandLine):
    """A skipped file blocks neither the machine nor the commands of its checkout."""

    def broken(self):
        self.old()
        self.write(self.task / "state.json", "{")
        return self.task

    def new_task(self):
        folder = self.checkout("other") / ".tempo" / "T-001"
        self.cli("init", folder, "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch", "develop",
                 "--base-commit", "abc")
        return folder

    def test_the_only_task_broken_blocks_no_other_folder(self):
        self.broken()
        before = self.files(self.task)
        r = self.cli("show", self.task, code=4)
        self.assertIn(f"SKIPPED: {self.task / 'state.json'}", r.stdout)
        self.new_task()
        self.assertEqual(self.files(self.task).items() >= before.items(), True)
        self.assertIn(f"SKIPPED: {self.task / 'state.json'}", self.cli("db", "status").stdout)

    def test_the_only_task_left_out_by_skip_blocks_no_other_folder(self):
        self.old()
        self.cli("db", "import-files", "--skip", self.task / "state.json")
        self.new_task()
        self.assertTrue((self.task / "state.json").is_file())

    def test_a_checkout_of_skipped_files_is_not_imported_again(self):
        self.broken()
        self.cli("show", self.task, code=4)
        r = self.cli("show", self.task, code=4)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.cli("status", script="tempo_fleet.py", cwd=self.repo).stdout.count("SKIPPED"), 0)

    def test_a_repaired_file_and_a_new_one_are_imported_by_the_next_command(self):
        self.broken()
        self.cli("show", self.task, code=4)
        self.write(self.task / "state.json", state(next="repaired"))
        self.assertIn("IMPORTED: 1 task", self.cli("show", self.task).stdout)
        self.assertFalse((self.task / "state.json").exists())


class Unfinished(CommandLine):
    """A command finishes an import that was cut short after its commit."""

    def setUp(self):
        super().setUp()
        self.old(next="as it was")
        self.runner = self.write(self.cache / "notify" / "runner.json", {"script": "/older/tempo_notify.py"})

        def kill():
            raise Kill()

        with self.at("committed", kill), self.assertRaises(Kill):
            self.run_import()
        self.left = self.files(self.task)

    def test_the_next_command_deletes_what_was_left(self):
        r = self.cli("show", self.task, "--json")
        self.assertEqual(json.loads(r.stdout)["next"], "as it was")
        self.assertEqual(sorted(p.name for p in self.task.iterdir()), [".task"])
        self.assertIn(str(SCRIPTS / "tempo_notify.py"), self.runner.read_text(encoding="utf-8"))

    def test_a_file_changed_since_stays_and_is_warned_about(self):
        changed = self.write(self.task / "state.json", state(next="written since"))
        for _ in range(2):
            r = self.cli("show", self.task, "--json")
        self.assertEqual(json.loads(r.stdout)["next"], "as it was")
        self.assertIn("written since", changed.read_text(encoding="utf-8"))
        self.assertIn("WARN: OLD FILES: ", r.stderr)
        self.assertFalse((self.task / "events.jsonl").exists())

    def test_a_live_older_session_keeps_the_files_and_is_named(self):
        with self.claude() as pid:
            self.session(pid, [self.task])
            for _ in range(2):
                r = self.cli("show", self.task, "--json")
                self.assertIn(f"IMPORT WAITS: session pid {pid}", r.stderr)
            self.assertEqual(self.files(self.task).items() >= self.left.items(), True)
        self.cli("show", self.task)
        self.assertFalse((self.task / "state.json").exists())

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "needs a folder it may not write")
    def test_the_warning_is_given_again_while_the_end_cannot_be_done(self):
        self.runner.parent.chmod(0o500)
        self.addCleanup(self.runner.parent.chmod, 0o700)
        for _ in range(2):
            r = self.cli("show", self.task)
            self.assertIn("runner.json", r.stderr)
        self.assertEqual(self.files(self.task).items() >= self.left.items(), True)

    def test_a_busy_store_is_not_waited_for(self):
        def kill():
            raise Kill()

        with self.at("flushed", kill), self.assertRaises(Kill):  # cut again, with every Marker written
            self.run_import()
        with tempo_db.open_backend(tempo_db.location()).write():
            started = time.monotonic()
            r = self.cli("show", self.task)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn("WARN: OLD FILES: ", r.stderr)
        self.assertEqual(self.files(self.task).items() >= self.left.items(), True)

    def test_a_read_does_not_wait_to_record_a_marker(self):
        """Killed before the Markers: the rows have no `marked_at`, which a read records only when the store is
        free."""
        with tempo_db.open_backend(tempo_db.location()).write():
            for script, args in (("tempo_state.py", ["show", self.task, "--json"]),
                                 ("tempo_dash.py", ["list", "--json", "--hours", "0", "--only-roots",
                                                    "--root", self.repo])):
                with self.subTest(script):
                    started = time.monotonic()
                    body = json.loads(self.cli(*args, script=script).stdout)
                    self.assertLess(time.monotonic() - started, 15)
                    if script == "tempo_dash.py":
                        self.assertEqual(body["unreadable"], [])
                        self.assertEqual([t["state"]["next"] for t in body["tasks"]], ["as it was"])
                    else:
                        self.assertEqual(body["next"], "as it was")
        self.assertIsNone(self.rows("tasks")[0]["marked_at"])
        self.cli("show", self.task)
        self.assertIsNotNone(self.rows("tasks")[0]["marked_at"])

    def test_a_file_another_command_deleted_counts_as_deleted(self):
        real = tempo_import._unlink_old
        for when in ("before it is read", "before it is removed"):
            with self.subTest(when):
                def other(path, hash_):
                    if os.path.basename(path) != "events.jsonl":
                        return real(path, hash_)
                    if when == "before it is read":
                        os.remove(path)
                        return real(path, hash_)
                    os.remove(path)
                    raise FileNotFoundError(path)

                with mock.patch.object(tempo_import, "_unlink_old", other):
                    lines = tempo_import.start(self.task, {"tasks"})
                self.assertNotIn("events.jsonl", str(lines))
                self.assertEqual(sorted(p.name for p in self.task.iterdir()), [".task"])
                self.assertEqual({r["state"] for r in self.rows("imported_files")
                                  if r["path"].startswith(str(self.task))}, {"deleted"})
            self.doCleanups()
            self.setUp()

    def test_with_nothing_left_a_command_runs_no_end(self):
        self.cli("show", self.task)
        with mock.patch.object(tempo_import, "_finish", side_effect=AssertionError("it finishes")), \
                mock.patch.object(tempo_import, "_scan", side_effect=AssertionError("it looked")):
            tempo_state.start_import(self.task)


class NoTaskFolder(CommandLine):
    """A folder with no state.json and no .claim holds no task, whatever else lies there."""

    def setUp(self):
        super().setUp()
        self.old()
        self.stray = self.repo / ".tempo" / "init"
        self.write(self.stray / "procs.json", [{"label": "db", "pid": 0}])
        self.write(self.stray / "events.jsonl", '{"ev": "x"}\n')
        self.write(self.stray / ".procs.lock", "")
        self.kept = self.files(self.stray)
        self.assertIn("IMPORTED: 1 task", self.cli("show", self.task).stdout)

    def test_it_is_in_no_list_and_starts_no_import(self):
        unreadable = []
        self.assertEqual([folder for folder, _ in tempo_state.tasks(unreadable=unreadable)], [self.task])
        self.assertEqual(unreadable, [])
        for _ in range(2):
            r = self.cli("show", self.task)
            self.assertNotIn("IMPORT", r.stdout)
        r = self.cli("show", self.stray, code=1)
        self.assertNotIn("NOT IMPORTED", r.stderr)
        self.assertEqual(self.files(self.stray), self.kept)
        self.assertIn(f"SKIPPED: {self.stray / 'procs.json'}", self.cli("db", "status").stdout)

    def test_a_later_write_there_is_not_warned_about(self):
        self.write(self.stray / "procs.json", [{"label": "db", "pid": 1}])
        self.assertEqual(self.cli("show", self.task).stderr, "")
        self.assertNotIn("WARN", self.cli("db", "status").stdout)

    def test_it_refuses_no_init(self):
        self.cli("init", self.stray, "--task", "init", "--flow", "FEATURE", "--title", "t", "--base-branch", "develop",
                 "--base-commit", "abc")
        self.assertEqual({p: h for p, h in self.files(self.stray).items() if p in self.kept}, self.kept)
        self.assertEqual(self.cli("show", self.task).stderr, "")

    def test_a_checkout_of_only_such_folders_starts_no_import(self):
        other = self.checkout("other")
        self.write(other / ".tempo" / "init" / "procs.json", [])
        r = self.cli("status", script="tempo_fleet.py", cwd=other)
        self.assertNotIn("IMPORT", r.stdout)
        self.assertTrue((other / ".tempo" / "init" / "procs.json").is_file())


class StateMdIsATask(CommandLine):
    """A state.md makes a folder a task's, as a state.json and a .claim do, also once the tasks are imported."""

    def setUp(self):
        super().setUp()
        self.old()
        self.cli("show", self.task)
        self.other = self.checkout("other")
        self.folder = self.other / ".tempo" / "T-001"
        text = tempo_state.render(state("T-001", next="from state.md"))
        self.md = self.write(self.folder / "state.md", text)

    def test_before_a_command_runs_there_it_is_named_and_nothing_is_made_in_it(self):
        unreadable = []
        self.assertEqual(tempo_state.tasks(checkout=self.other, unreadable=unreadable), [])
        self.assertEqual([folder for folder, _ in unreadable], [self.folder])
        self.assertEqual(tempo_state.claim(self.other / ".tempo", "T-001"), ("T-001", False))
        with self.assertRaises(tempo_state.NotImported):
            tempo_state.create(self.folder, state("T-001"))
        with self.assertRaises(tempo_state.NotImported):
            tempo_state.read(self.folder)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["state.md"])

    def test_the_first_command_of_its_checkout_imports_it(self):
        self.assertIn("IMPORTED: 1 task", self.cli("status", script="tempo_fleet.py", cwd=self.other).stdout)
        self.assertFalse(self.md.exists())
        self.assertEqual(self.next_of(self.folder), "from state.md")

    def test_one_written_after_the_import_in_a_known_checkout_is_warned_about(self):
        self.write(self.repo / ".tempo" / "T-002" / "state.md", self.md.read_text(encoding="utf-8"))
        self.assertIn("WARN: OLD FILES: ", self.cli("show", self.task).stderr)

    def test_a_skipped_one_is_named_and_starts_no_import_again(self):
        self.write(self.md, "notes of a person\n")
        self.assertIn(f"SKIPPED: {self.md}", self.cli("status", script="tempo_fleet.py", cwd=self.other).stdout)
        self.assertEqual(self.cli("status", script="tempo_fleet.py", cwd=self.other).stdout.count("SKIPPED"), 0)
        unreadable = []
        tempo_state.tasks(checkout=self.other, unreadable=unreadable)
        self.assertEqual([folder for folder, _ in unreadable], [self.folder])
        self.cli("init", self.folder, "--task", "T-001", "--flow", "FEATURE", "--title", "t", "--base-branch",
                 "develop", "--base-commit", "abc", code=4)
        self.assertEqual(self.md.read_text(encoding="utf-8"), "notes of a person\n")


class SkippedStateStaysATask(CommandLine):
    """A state.json or a .claim that was skipped is reported, and its folder is never taken for no task."""

    def check(self, name, text):
        self.old()
        folder = self.repo / ".tempo" / "T-002"
        self.write(folder / name, text)
        self.write(folder / "procs.json", [])
        before = self.files(folder)
        self.assertIn(f"SKIPPED: {folder / name}", self.cli("show", self.task).stdout)
        unreadable = []
        tempo_state.tasks(unreadable=unreadable)
        self.assertEqual([f for f, _ in unreadable], [folder])
        self.assertTrue(tempo_state.is_task(folder))
        self.assertTrue(self.cli("show", folder, code=4).stderr.startswith("NOT IMPORTED: "))
        self.cli("init", folder, "--task", "T-002", "--flow", "FEATURE", "--title", "t", "--base-branch", "develop",
                 "--base-commit", "abc", code=4)
        self.assertEqual(self.files(folder), before)

    def test_a_broken_state_json(self):
        self.check("state.json", "{")

    def test_a_broken_claim(self):
        self.check(".claim", "{")

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "needs a folder it may not enter")
    def test_a_folder_that_may_not_be_entered(self):
        folder = self.repo / ".tempo" / "T-002"
        folder.mkdir(parents=True)
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        self.assertTrue(tempo_import.holds_task(folder))


class GoneRecords(CommandLine):
    """Records of task folders that are gone from a checkout that is there are counted in one line, and a checkout
    that is not there is named; a dry run names each."""

    LINE = "SKIPPED: 2 records of task folders that are gone: db import-files --dry-run and the Backup name them"

    def setUp(self):
        super().setUp()
        self.old()
        self.gone = [self.repo / ".tempo" / "T-008", self.tmp / "deleted" / ".tempo" / "T-001"]
        for folder in self.gone:
            self.register(folder)
        self.session(self.ended_pid(), [self.task, self.gone[0]])
        self.session(self.ended_pid(), [self.gone[1]])
        self.broken = self.write(self.cache / "tasks" / "broken.json", "{")

    def test_a_dry_run_names_each(self):
        out = self.cli("db", "import-files", "--dry-run").stdout
        for folder in self.gone:
            self.assertIn(f"SKIPPED: {folder}: ", out)
        self.assertNotIn("records of task folders", out)
        self.assertIn(f"SKIPPED: {self.broken}", out)

    def named(self, out):
        return [line for line in out.splitlines() if "no task is made" in line]

    def test_an_import_counts_them(self):
        out = self.cli("show", self.task).stdout
        self.assertIn(self.LINE, out.splitlines())
        self.assertEqual(self.named(out),
                         [f"SKIPPED: {self.gone[1]}: its checkout or disk is not there; no task is made for it"])
        self.assertIn(f"SKIPPED: {self.broken}", out)

    def test_db_import_files_counts_them_too(self):
        out = self.cli("db", "import-files").stdout
        self.assertIn(self.LINE, out.splitlines())
        self.assertEqual(len(self.named(out)), 1)

    def test_the_tasks_of_a_missing_checkout_come_in_once_it_is_back(self):
        self.cli("show", self.task)
        folder = self.old(self.checkout("deleted") / ".tempo" / "T-001", registered=False)
        self.assertIn("IMPORTED: 1 task", self.cli("show", folder).stdout)
        self.assertFalse((folder / "state.json").exists())

    def linked(self, **link):
        """Import `repo`, whose task names a task on a disk that is away, then run a command on that one once the disk
        is back."""
        folder = self.old(self.checkout("disk") / ".tempo" / "T-001")
        away = self.tmp / "away"
        (self.tmp / "disk").rename(away)
        self.old(**{name: value(folder) for name, value in link.items()})
        self.cli("show", self.task)
        away.rename(self.tmp / "disk")
        r = self.cli("show", folder)
        self.assertIn("IMPORTED: 1 task", r.stdout)
        self.assertNotIn("WARN: OLD FILES", r.stderr)
        self.assertFalse((folder / "state.json").exists())

    def test_a_child_link_to_a_missing_checkout_does_not_keep_its_tasks_out(self):
        self.linked(children=lambda folder: {"api": {"folder": str(folder), "stage": "BUILD", "status": "RUNNING",
                                                     "pr": None}})

    def test_a_parent_link_to_a_missing_checkout_does_not_keep_its_tasks_out(self):
        self.linked(parent=str)


class Runner(CommandLine):
    """notify/runner.json moves to this version with the import of the tasks, and not before it."""

    def setUp(self):
        super().setUp()
        self.old()
        self.runner = self.write(self.cache / "notify" / "runner.json",
                                 {"script": "/older/tempo_notify.py", "python": "/usr/bin/python3"})
        self.was = self.runner.read_bytes()

    def script(self):
        return json.loads(self.runner.read_text(encoding="utf-8"))["script"]

    def test_it_points_here_before_the_first_delete(self):
        seen, unlink = [], tempo_import._unlink_old

        def deleted(path, hash_):
            seen.append(self.script())
            return unlink(path, hash_)

        with mock.patch.object(tempo_import, "_unlink_old", deleted):
            self.run_import()
        self.assertEqual(set(seen), {str(SCRIPTS / "tempo_notify.py")})

    def test_the_backup_holds_it_as_it_was(self):
        self.run_import()
        self.assertEqual(self.members()[arc(self.runner)], hashlib.sha256(self.was).hexdigest())
        self.assertTrue(self.runner.is_file())

    def test_the_notifier_leaves_it_before_the_import(self):
        self.cli("list", script="tempo_notify.py", code=4)
        self.assertEqual(self.runner.read_bytes(), self.was)
        self.cli("db", "import-files")
        self.assertEqual(self.script(), str(SCRIPTS / "tempo_notify.py"))
        self.write(self.runner, self.was.decode())
        self.cli("list", script="tempo_notify.py")
        self.assertEqual(self.script(), str(SCRIPTS / "tempo_notify.py"))

    def test_one_that_cannot_be_written_keeps_the_old_files(self):
        before = self.files(self.repo / ".tempo")
        with mock.patch.object(tempo_procs, "_write", side_effect=OSError("disk full")):
            lines = self.run_import()
        self.assertTrue(any(x.startswith("WARN: ") and "runner.json" in x for x in lines), lines)
        self.assertEqual(self.files(self.repo / ".tempo").items() >= before.items(), True)
        self.run_import()
        self.assertFalse((self.task / "state.json").exists())

    def test_none_is_made_where_there_is_none(self):
        self.runner.unlink()
        self.run_import()
        self.assertFalse(self.runner.exists())


def under_tempo(folder):
    """The folders above `folder`, itself among them, from which an import without TEMPO_CACHE would read `.tempo/`."""
    folder = Path(folder).resolve()
    return [p for p in (folder, *folder.parents) if (p / ".tempo").is_dir()]


class NothingOutside(unittest.TestCase):
    """A test that starts an import deletes old files: neither a job of the runner nor the fixture may reach a `.tempo`
    folder outside its own scratch folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-outside-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_job_of_the_runner_starts_in_its_scratch_folder(self):
        import run_tests
        seen = {}

        class Job:
            pid, returncode = 1, 0

            def __init__(self, args, **kw):
                seen.update(kw)

            def wait(self, timeout=None):
                return 0

        outside = {"XDG_CONFIG_HOME": "/elsewhere/config", "TEMPO_CHECKOUT_STORE": "1", "TEMPO_NOTIFY": "1",
                   "TEMPO_MACHINE_FILE": "/elsewhere/machine.json", "TEMPO_CACHE": "/elsewhere/cache"}
        with mock.patch.dict(os.environ, outside), mock.patch.object(run_tests.subprocess, "Popen", Job), \
                mock.patch.object(run_tests, "sweep", lambda folder: None):
            run_tests.run_job(("test_import", 0, 1), self.tmp, {}, 5, set(), threading.Event(), False)
        job, env = self.tmp / "import-0", seen["env"]
        cwd = Path(seen["cwd"])
        self.assertEqual(cwd.parent, job)
        self.assertNotIn(cwd, [Path(env["TMPDIR"]), *Path(env["TMPDIR"]).parents])  # `which` skips what lies under it
        for name in ("HOME", "TEMPO_CACHE", "TEMPO_LOCK_DIR", "TEMPO_MACHINE_FILE", "TMPDIR"):
            self.assertIn(job, Path(env[name]).parents, name)
        self.assertEqual(env["TEMPO_NOTIFY"], "0")
        self.assertEqual([n for n in ("XDG_CONFIG_HOME", "TEMPO_CHECKOUT_STORE") if n in env], [])
        self.assertEqual(under_tempo(cwd), [])

    def test_this_job_runs_outside_every_tempo_folder(self):
        if not any(name.startswith("TEMPO_TEST_JOB_") for name in os.environ):
            self.skipTest("not a job of run_tests.py")
        self.assertEqual(under_tempo(os.getcwd()), [])

    def test_the_runner_refuses_a_temp_folder_below_a_tempo_folder(self):
        import run_tests
        (self.tmp / "repo" / ".tempo").mkdir(parents=True)
        inside = self.tmp / "repo" / "tmp"
        inside.mkdir()
        with mock.patch.object(run_tests.tempfile, "gettempdir", return_value=str(inside)), \
                mock.patch.object(run_tests.tempfile, "tempdir", str(inside)), \
                mock.patch.object(run_tests.subprocess, "Popen") as popen, \
                contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")) as out:
            self.assertEqual(run_tests.main(["test_import"]), 2)
        popen.assert_not_called()
        out.seek(0)
        self.assertIn(".tempo", out.read())
        self.assertEqual(list(inside.iterdir()), [])

    def test_the_fixture_refuses_a_folder_below_a_tempo_folder(self):
        (self.tmp / "repo" / ".tempo").mkdir(parents=True)
        fixture = PLUGIN / "tests" / "state_fixture.py"
        env = {**os.environ, "HOME": str(self.tmp / "home"), "TEMPO_CACHE": str(self.tmp / "cache"),
               "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_NOTIFY": "0",
               "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json")}
        for args in (["make", str(self.tmp / "repo" / "F")], ["clones", str(self.tmp / "repo" / "a" / "F")]):
            with self.subTest(args[0]):
                r = subprocess.run([sys.executable, str(fixture), *args], cwd=str(self.tmp), env=env,
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(".tempo", r.stderr)
                self.assertFalse(Path(args[1]).exists())


class Idle(CommandLine):
    def test_stale_and_distill_count_the_same_days_after_an_import(self):
        self.old(status="FAILED", stage="BUILD", procs=[{"label": "db", "pid": 0, "stop": "true"}])
        then = time.time() - 40 * 86400 - 60
        for path in [*self.task.rglob("*"), self.task]:
            os.utime(path, (then, then))
        self.run_import()
        self.assertFalse((self.task / "state.json").exists())
        now = time.time()
        self.assertGreater(os.stat(self.task).st_mtime, now - 3600)  # the import wrote and deleted files there
        self.assertGreater(os.stat(self.task / ".task").st_mtime, now - 3600)
        out = self.cli("scan", "--root", self.repo, "--offline", script="tempo_stale.py").stdout
        self.assertIn("idle 40 days", out)
        out = self.cli("list", "--repo", self.repo, "--abandoned-after", "1",
                       script="../../distill/scripts/tempo_distill.py").stdout
        self.assertIn("idle 40 days", out)


class Snapshots(Case):
    """A report's snapshot names its files as old ones are named. It lies in the cache, where nothing looks for them."""

    def test_an_import_neither_imports_warns_of_nor_deletes_one(self):
        folder = self.cache / "reports" / "20261201-090000" / "T-009"
        kept = [self.write(folder / "state.json", state("T-009")), self.write(folder / "events.jsonl", "{}\n")]
        hashes = [sha(p) for p in kept]
        self.old()
        lines = self.run_import()
        self.assertEqual([x for x in lines if "reports" in x or "T-009" in x or x.startswith("WARN")], [])
        self.assertEqual([sha(p) for p in kept], hashes)
        self.assertEqual([r["label"] for r in self.rows("tasks")], ["T-001"])
        self.assertIsNone(tempo_import.old_files_warning())
        self.assertFalse(tempo_import.pending("tasks"))
        self.assertFalse([p for p in tempo_import.old_files("tasks") if "reports" in str(p)])


class ScopedSnapshots(Snapshots):
    scoped = True


class HomeFolder(Case):
    """The home folder is itself a repo: its tasks lie in ~/.tempo beside the store."""

    def test_an_import_takes_them_and_leaves_the_store(self):
        home = self.tmp / "home"
        home.mkdir()
        git(home, "init", "-q")
        task = home / ".tempo" / "T-001"
        self.old(task)
        os.chdir(home)
        self.run_import()
        self.assertEqual(tempo_state.read(task)["task"], "T-001")
        self.assertFalse((task / "state.json").exists())
        self.assertTrue(self.store.is_file())
        self.assertEqual(self.store.parent, home / ".tempo")
        self.assertEqual(tempo_state.claim(home / ".tempo"), ("T-002", True))

if __name__ == "__main__":
    unittest.main()
