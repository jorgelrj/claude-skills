"""Tests for tempo_db.py: the SQLite backend, its schema, its migrations and its refusals.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_db  # noqa: E402
import tempo_os  # noqa: E402
import tempo_python  # noqa: E402

TABLES = {"schema_info", "machines", "repos", "checkouts", "tasks", "task_items", "events", "fleets", "campaigns",
          "campaign_nodes", "attrs", "sessions", "session_tasks", "procs", "claims", "waits", "held_events",
          "digests", "usage", "worker_usd", "fleet_ledger", "watchers", "leases", "imports", "imported_files", "agent_runs", "asks"}
# Schema 1 is in every store there is: an edit of it reaches none of them. A change is a migration of its own.
SCHEMA_1 = "e0e484177a982a4a7fd62babbee534236cda0fbc69601cd0dd12a5ddedbbd4b9"
TASK = "INSERT INTO repos (uid, repo_key, machine_id, updated_at, revision) VALUES ('r', 'host/p', 'm', '2026-12-23T14:26:40.000000Z', 1)", \
    "INSERT INTO checkouts (uid, repo_uid, path, machine_id, updated_at, revision) VALUES ('c', 'r', '/x', 'm', '2026-12-23T14:26:40.000000Z', 1)", \
    "INSERT INTO tasks (uid, checkout_uid, folder, label, status, machine_id, updated_at, revision) " \
    "VALUES ('t', 'c', '.tempo/T-001', 'T-001', 'RUNNING', 'm', '2026-12-23T14:26:40.000000Z', 1)"
UTC = r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z"
NEWER_TABLE = tempo_db.Migration(tempo_db.SCHEMA + 1, ("CREATE TABLE later (uid TEXT PRIMARY KEY, note TEXT)",
                                     "ALTER TABLE tasks ADD COLUMN extra TEXT"), True)
BREAKING = tempo_db.Migration(tempo_db.SCHEMA + 1, ("ALTER TABLE tasks ADD COLUMN owner TEXT NOT NULL DEFAULT ''",), False)


def setUpModule():
    """A store that is opened records the running Python beside the machine file: never this machine's."""
    folder = tempfile.mkdtemp(prefix="tempo-db-machine-")
    patch = mock.patch.dict(os.environ, {"TEMPO_MACHINE_FILE": str(Path(folder) / "machine.json")})
    patch.start()
    unittest.addModuleCleanup(shutil.rmtree, folder, True)
    unittest.addModuleCleanup(patch.stop)


def plugin(*later):
    """Be a plugin that also has the migrations `later`."""
    every = [*tempo_db.MIGRATIONS, *later]
    return mock.patch.multiple(tempo_db, MIGRATIONS=every, SCHEMA=every[-1].version)


def sqlite_is(version):
    return mock.patch.object(tempo_db.sqlite3, "sqlite_version_info", version)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tempo-db-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "tempo.db"

    def open(self, path=None, **kw):
        return tempo_db.open_backend({"backend": "sqlite", "location": str(path or self.path), "password_env": None}, **kw)

    def seed(self):
        store = self.open()
        with store.write() as db:
            for sql in TASK:
                db.run(sql)
        return store

    def raw(self, sql, path=None):
        con = sqlite3.connect(str(path or self.path))
        try:
            rows = con.execute(sql).fetchall()
            con.commit()
            return rows
        finally:
            con.close()

    def listing(self):
        return {p.name: digest(p) for p in self.dir.iterdir()}


class NoWalFile(Case):
    """Apple's SQLite cannot open a WAL store read-only when no -wal lies beside it (#387). It is stood in for here."""

    class Refuses:
        def execute(self, *args):
            raise sqlite3.OperationalError("unable to open database file")

        def close(self):
            pass

    def apple(self):
        real = sqlite3.connect

        def connect(database, *args, **kw):
            if str(database).endswith("?mode=ro") and not os.path.lexists(f"{self.path}-wal"):
                return self.Refuses()
            return real(database, *args, **kw)

        return mock.patch.object(tempo_db.sqlite3, "connect", connect)

    def closed_store(self):
        store = self.seed()
        for suffix in ("-wal", "-shm"):
            Path(f"{self.path}{suffix}").unlink(missing_ok=True)
        return store

    def test_it_opens_and_no_byte_of_the_store_changes(self):
        store = self.closed_store()
        before = digest(self.path)
        with self.apple():
            self.assertEqual(store.version(), tempo_db.SCHEMA)
        self.assertEqual(digest(self.path), before)

    def test_the_connection_refuses_a_change(self):
        store = self.closed_store()
        with self.apple(), store._open_file() as con:
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                con.execute("DELETE FROM tasks")

    def test_with_a_journal_beside_it_the_store_is_not_opened_for_writing(self):
        store = self.closed_store()
        journal = Path(f"{self.path}-journal")
        journal.write_text("a journal", encoding="utf-8")
        before = self.listing()
        with self.apple(), self.assertRaisesRegex(tempo_db.StoreError, "is in the way"):
            store.version()
        self.assertEqual(self.listing(), before)


class AffectedVersions(Case):
    FIXED = ((3, 44, 6), (3, 44, 99), (3, 50, 7), (3, 50, 99), (3, 51, 3), (3, 54, 1), (4, 0, 0))
    AFFECTED = ((3, 6, 23), (3, 7, 0), (3, 44, 5), (3, 45, 0), (3, 50, 6), (3, 51, 0), (3, 51, 2), (3, 51), ())

    def test_both_ends_of_each_range(self):
        for version in self.FIXED:
            self.assertFalse(tempo_python.affected(version), version)
        for version in self.AFFECTED:
            self.assertTrue(tempo_python.affected(version), version)

    def test_every_open_is_refused_before_the_file_is_touched(self):
        store = self.seed()
        before = self.listing()
        with sqlite_is((3, 51, 0)), mock.patch.dict(os.environ, {"TEMPO_CHECKOUT_STORE": "1", "TEMPO_CACHE": str(self.dir)}):
            tries = {"open": self.open, "read": lambda: store.read().__enter__(),
                     "write": lambda: store.write().__enter__(), "version": store.version,
                     "min_plugin": store.min_plugin, "migrate": store.migrate, "status": store.status,
                     "copy_to": lambda: store.copy_to(str(self.dir / "copy.db"))}
            for name, call in tries.items():
                with self.subTest(name), self.assertRaisesRegex(tempo_db.StoreError, r"3\.51\.0"):
                    call()
        self.assertEqual(self.listing(), before)

    def test_a_missing_store_is_not_made(self):
        with sqlite_is((3, 51, 0)), self.assertRaises(tempo_db.StoreError):
            self.open(self.dir / "sub" / "tempo.db").migrate()
        self.assertEqual(self.listing(), {})


class Connection(Case):
    def test_every_connection_uses_wal_full_and_foreign_keys(self):
        store = self.seed()
        for mode in (store.write, store.read):
            with mode() as db:
                self.assertEqual(db.one("PRAGMA journal_mode"), {"journal_mode": "wal"})
                self.assertEqual(db.one("PRAGMA synchronous"), {"synchronous": 2})
                self.assertEqual(db.one("PRAGMA foreign_keys"), {"foreign_keys": 1})
        with self.assertRaises(tempo_db.StoreError), store.write() as db:
            db.run("INSERT INTO checkouts (uid, repo_uid, path, machine_id, updated_at, revision) "
                   "VALUES ('d', 'no-such', '/y', 'm', '2026-12-23T14:26:40.000000Z', 1)")

    def test_the_handle_gives_dicts_and_row_counts(self):
        store = self.seed()
        with store.write() as db:
            self.assertEqual(db.run("UPDATE tasks SET status = ? WHERE uid = ?", ("DONE", "t")), 1)
            self.assertEqual(db.run("UPDATE tasks SET status = ? WHERE uid = ?", ("DONE", "no")), 0)
        with store.read() as db:
            self.assertEqual(db.one("SELECT uid, status FROM tasks"), {"uid": "t", "status": "DONE"})
            self.assertEqual(db.all("SELECT uid FROM tasks"), [{"uid": "t"}])
            self.assertIsNone(db.one("SELECT uid FROM tasks WHERE uid = ?", ("no",)))
            self.assertEqual(db.all("SELECT task_uid FROM events"), [])
        with self.assertRaises(tempo_db.StoreError):
            db.all("SELECT uid FROM tasks")

    def test_a_read_handle_refuses_every_write(self):
        store = self.seed()
        writes = (("run", "UPDATE tasks SET status = 'DONE'"), ("one", "DELETE FROM tasks"),
                  ("all", "INSERT INTO claims (uid, record, claim_key, machine_id, updated_at, revision) "
                          "VALUES ('u', 'r', 'k', 'm', '2026-12-23T14:26:40.000000Z', 1)"))
        for call, sql in writes:
            with self.subTest(call), store.read() as db:
                with self.assertRaisesRegex(tempo_db.StoreError, "readonly"):
                    getattr(db, call)(sql)
                self.assertEqual(db.one("SELECT status FROM tasks"), {"status": "RUNNING"})
        self.assertEqual(self.raw("SELECT status FROM tasks"), [("RUNNING",)])
        self.assertEqual(self.raw("SELECT COUNT(*) FROM claims"), [(0,)])

    def test_a_read_that_joins_a_write_refuses_writes_and_the_write_goes_on(self):
        store = self.seed()
        with store.write() as db:
            with store.read() as inner:
                with self.assertRaisesRegex(tempo_db.StoreError, "readonly"):
                    inner.run("UPDATE tasks SET label = 'T-002'")
                self.assertEqual(db.run("UPDATE tasks SET status = 'DONE'"), 1)
                self.assertEqual(inner.one("SELECT status, label FROM tasks"), {"status": "DONE", "label": "T-001"})
            self.assertEqual(db.run("UPDATE tasks SET stage = 'BUILD'"), 1)
        self.assertEqual(self.raw("SELECT status, stage, label FROM tasks"), [("DONE", "BUILD", "T-001")])

    def test_an_error_in_the_block_rolls_back_and_passes(self):
        store = self.seed()
        with self.assertRaises(KeyError), store.write() as db:
            db.run("UPDATE tasks SET status = 'DONE'")
            raise KeyError("x")
        self.assertEqual(self.raw("SELECT status FROM tasks"), [("RUNNING",)])

    def test_a_write_inside_a_write_joins_it(self):
        store = self.seed()
        with self.assertRaises(KeyError), store.write():
            with self.open().write() as inner:
                inner.run("UPDATE tasks SET status = 'DONE'")
            with store.read() as db:
                self.assertEqual(db.one("SELECT status FROM tasks"), {"status": "DONE"})
            self.assertEqual(self.raw("SELECT status FROM tasks"), [("RUNNING",)])
            raise KeyError("x")
        self.assertEqual(self.raw("SELECT status FROM tasks"), [("RUNNING",)])

    def test_a_caught_inner_failure_leaves_none_of_its_writes(self):
        store = self.seed()
        with store.write() as db:
            db.run("UPDATE tasks SET status = 'DONE'")
            with self.assertRaises(KeyError), store.write() as inner:
                inner.run("UPDATE tasks SET label = 'T-002'")
                raise KeyError("x")
        self.assertEqual(self.raw("SELECT status, label FROM tasks"), [("DONE", "T-001")])

    def test_a_write_inside_a_read_is_refused(self):
        store = self.seed()
        with store.read():
            with store.read() as db:
                self.assertEqual(db.one("SELECT uid FROM tasks"), {"uid": "t"})
            with self.assertRaises(tempo_db.StoreError), store.write():
                pass
        with store.write():
            pass

    def test_a_read_is_one_snapshot_and_threads_do_not_share_it(self):
        store = self.seed()

        def change():
            with store.write() as db:
                db.run("UPDATE tasks SET status = 'DONE'")

        with store.read() as db:
            first = db.one("SELECT status FROM tasks")
            t = threading.Thread(target=change)
            t.start()
            t.join(30)
            self.assertEqual(db.one("SELECT status FROM tasks"), first)
        self.assertEqual(self.raw("SELECT status FROM tasks"), [("DONE",)])

    def test_a_busy_store_is_an_error_and_not_gone(self):
        self.seed()
        holder = sqlite3.connect(str(self.path), isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")
        with self.assertRaisesRegex(tempo_db.StoreError, "locked|busy"), self.open(limit=0.1).write():
            pass

    def test_processes_that_make_the_store_at_once_all_succeed(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import tempo_db\n" \
               "s = tempo_db.open_backend({'backend': 'sqlite', 'location': sys.argv[2]})\n" \
               "with s.write() as db: db.run(\"INSERT INTO claims (uid, record, claim_key, machine_id, updated_at, revision)" \
               " VALUES (?1, 'r', ?1, 'm', '2026-12-23T14:26:40.000000Z', 1)\", (sys.argv[3],))"
        procs = [subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS), str(self.path), str(i)],
                                  stderr=subprocess.PIPE, text=True) for i in range(8)]
        for p in procs:
            err = p.communicate(timeout=60)[1]
            self.assertEqual(p.returncode, 0, err)
        self.assertEqual(self.raw("SELECT COUNT(*) FROM claims"), [(8,)])
        self.assertEqual(self.raw("SELECT version FROM schema_info"), [(tempo_db.SCHEMA,)])

    def test_a_missing_store_reads_as_empty_and_is_not_made(self):
        store = self.open(self.dir / "sub" / "tempo.db")
        with store.read() as db:
            self.assertEqual(db.all("SELECT uid FROM tasks"), [])
            with self.assertRaises(tempo_db.StoreError):
                db.run("DELETE FROM tasks")
        self.assertEqual((store.version(), store.min_plugin()), (0, 0))
        self.assertFalse(store.status()["exists"])
        self.assertEqual(self.listing(), {})

    def test_the_first_write_makes_the_store_and_its_folder(self):
        path = self.dir / "a b #?%" / "tempo.db"
        with self.open(path).write():
            pass
        self.assertTrue(path.is_file())
        self.assertEqual((self.open(path).version(), self.open(path).min_plugin()), (tempo_db.SCHEMA, 1))

    def test_an_empty_file_is_made_into_a_store(self):
        self.path.touch()
        self.assertEqual(self.open().version(), 0)
        self.open().migrate()
        self.assertEqual(self.open().version(), tempo_db.SCHEMA)

    def test_a_damaged_file_and_another_database_are_refused_unchanged(self):
        for name, make in (("damaged", lambda: self.path.write_bytes(b"not a database " * 100)),
                           ("other", lambda: self.raw("CREATE TABLE theirs (a)"))):
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                make()
                before = self.listing()
                for call in (self.open().version, self.open().migrate, self.open().status):
                    with self.assertRaisesRegex(tempo_db.StoreError, "tempo.db"):
                        call()
                self.assertEqual(self.listing(), before)

    def test_status_names_the_interpreter_and_the_wal_size(self):
        store = self.seed()
        keep = sqlite3.connect(str(self.path))  # while one connection is open the WAL file stays
        self.addCleanup(keep.close)
        keep.execute("SELECT uid FROM tasks").fetchall()
        with store.write() as db:
            db.run("UPDATE tasks SET status = 'DONE'")
        status = store.status()
        self.assertEqual(status, {"location": str(self.path), "exists": True, "version": tempo_db.SCHEMA, "min_plugin": 1,
                                  "journal_mode": "wal", "interpreter": sys.executable,
                                  "sqlite": sqlite3.sqlite_version, "wal_size": status["wal_size"]})
        self.assertGreater(status["wal_size"], 0)

    def test_a_copy_holds_every_row_and_overwrites_nothing(self):
        store = self.seed()
        target = self.dir / "other" / "copy.db"
        with store.write():
            store.copy_to(str(target))
        self.assertEqual(self.raw("SELECT uid FROM tasks", target), [("t",)])
        if not tempo_os.WINDOWS:
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        before = digest(target)
        for existing in (target, self.path):
            with self.assertRaises(tempo_db.StoreError):
                store.copy_to(str(existing))
        self.assertEqual(digest(target), before)

    def test_a_missing_store_is_not_copied(self):
        with self.assertRaises(tempo_db.StoreError):
            self.open().copy_to(str(self.dir / "copy.db"))
        self.assertEqual(self.listing(), {})

    def test_settings_that_name_no_store_are_refused(self):
        for settings in ({"backend": "postgres", "location": str(self.path)}, {"backend": "sqlite", "location": None},
                         {"backend": "sqlite", "location": ""}, {}):
            with self.subTest(settings=settings), self.assertRaises(tempo_db.StoreError):
                tempo_db.open_backend(settings)

    def test_cannot_read_is_never_gone(self):
        self.assertTrue(issubclass(tempo_db.StoreError, tempo_os.Unreadable))
        self.assertTrue(issubclass(tempo_db.NotImported, tempo_db.StoreError))
        self.assertFalse(issubclass(tempo_db.StoreError, OSError))
        blocked = self.dir / "file"
        blocked.write_text("x", encoding="utf-8")
        with self.assertRaises(tempo_db.StoreError):
            self.open(blocked / "tempo.db").migrate()


class Snapshot(Case):
    """The copy of the active store that a look which changes nothing works on."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"TEMPO_CACHE": str(self.dir),
                                             "TEMPO_MACHINE_FILE": str(self.dir / "machine" / "machine.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.copy = self.dir / "copy.db"

    def test_a_row_still_in_the_wal_file_is_in_the_copy(self):
        store = self.seed()
        with store.read() as db:  # keeps the writer's close from folding the -wal file into the store
            db.one("SELECT 1 AS x FROM schema_info")
            with contextlib.closing(sqlite3.connect(str(self.path))) as con:
                con.execute("UPDATE tasks SET status = 'DONE'")
                con.commit()
                self.assertGreater(os.path.getsize(f"{self.path}-wal"), 0)
                self.assertTrue(tempo_db.snapshot(self.copy))
        self.assertEqual(self.raw("SELECT status FROM tasks", self.copy), [("DONE",)])

    def test_no_store_gives_false_and_makes_nothing(self):
        self.assertFalse(tempo_db.snapshot(self.copy))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_damaged_store_is_refused(self):
        self.path.write_bytes(b"not a database\n" * 300)
        with self.assertRaises(tempo_db.StoreError):
            tempo_db.snapshot(self.copy)
        self.assertFalse(self.copy.exists())

    def test_a_scratch_store_records_nothing_about_this_machine(self):
        with mock.patch.object(tempo_db, "machine_id", side_effect=AssertionError("made a machine id")), \
                mock.patch.object(tempo_python, "note_running", side_effect=AssertionError("recorded a Python")):
            with tempo_db.open_scratch(str(self.copy)).write() as db:
                self.assertTrue(db.one("SELECT machine_id FROM schema_info WHERE id = 1")["machine_id"])
        self.assertFalse((self.dir / "machine").exists())


class Partial(Case):
    """What can still be read of a damaged store, without a byte of it changed."""

    AT = "2026-12-23T14:26:40.000000Z"

    def filled(self, events=3):
        self.seed()
        with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
            con.execute("INSERT INTO tasks (uid, checkout_uid, folder, label, machine_id, updated_at, revision) "
                        "VALUES ('u', 'c', '.tempo/T-002', 'T-002', 'm', ?, 1)", (self.AT,))
            for task in ("t", "u"):
                con.executemany("INSERT INTO events (task_uid, position, value, machine_id, updated_at, revision) "
                                "VALUES (?, ?, ?, 'm', ?, 1)",
                                [(task, n, '{"ev": "%s-%d-%s"}' % (task, n, "x" * 100), self.AT)
                                 for n in range(events)])
                con.execute("INSERT INTO attrs (owner_uid, name, value, machine_id, updated_at, revision) "
                            "VALUES (?, 'next', '1', 'm', ?, 1)", (task, self.AT))
        self.truncate()

    def truncate(self):
        with contextlib.closing(sqlite3.connect(str(self.path))) as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def spoiled(self, sql):
        self.raw(sql)
        self.truncate()

    def files(self):
        return {p.name: digest(p) for p in self.dir.iterdir() if not p.name.endswith(("-shm", ".making"))
                and not (p.name.endswith("-wal") and not p.stat().st_size)}

    def salvage(self):
        before = self.files()
        rows, left = self.open().salvage()
        self.assertEqual(self.files(), before)
        self.assertEqual(set(rows), set(tempo_db.TABLES))
        return rows, left

    def keys(self, rows, table):
        return [tuple(r[c] for c in tempo_db.TABLES[table].key) for r in rows[table]]

    def every_event(self, count, tasks=("t", "u")):
        return [(task, n) for task in tasks for n in range(count)]

    def test_a_sound_store_gives_every_row_in_the_order_of_the_keys(self):
        self.filled()
        rows, left = self.salvage()
        self.assertEqual(left, [])
        self.assertEqual(self.keys(rows, "events"), self.every_event(3))
        self.assertEqual(self.keys(rows, "tasks"), [("t",), ("u",)])
        self.assertEqual(set(rows["events"][0]), set(tempo_db.columns("events")))
        self.assertEqual((rows["events"][0]["position"], rows["tasks"][1]["status"]), (0, None))

    def test_a_value_that_cannot_be_decoded_costs_its_row_only(self):
        for name, value in (("no UTF-8", "CAST(x'ff' AS TEXT)"), ("a blob", "x'00ff'")):
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                self.filled()
                self.spoiled(f"UPDATE events SET value = {value} WHERE task_uid = 't' AND position = 1")
                rows, left = self.salvage()
                self.assertEqual(self.keys(rows, "events"), [k for k in self.every_event(3) if k != ("t", 1)])
                [gone] = left
                self.assertEqual((gone["table"], gone["key"]), ("events", "t/1"))
                self.assertIn("value", gone["why"])

    def test_the_rows_that_refer_to_a_row_left_out_go_with_it(self):
        self.filled()
        self.spoiled("UPDATE tasks SET label = CAST(x'ff' AS TEXT) WHERE uid = 't'")
        rows, left = self.salvage()
        self.assertEqual(self.keys(rows, "tasks"), [("u",)])
        self.assertEqual(self.keys(rows, "events"), self.every_event(3, ("u",)))
        self.assertEqual(self.keys(rows, "attrs"), [("u", "next")])
        self.assertEqual(sorted((g["table"], g["key"]) for g in left),
                         [("attrs", "t/next"), ("events", "t/0"), ("events", "t/1"), ("events", "t/2"),
                          ("tasks", "t")])

    def test_an_owner_of_attrs_that_was_never_a_row_stays(self):
        self.filled()
        self.spoiled("UPDATE attrs SET owner_uid = 'nobody' WHERE owner_uid = 'u'")
        self.spoiled("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE task_uid = 't' AND position = 1")
        rows, _ = self.salvage()
        self.assertIn(("nobody", "next"), self.keys(rows, "attrs"))

    def test_an_index_that_does_not_fit_its_table_costs_no_row(self):
        self.filled()
        with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
            con.execute("PRAGMA writable_schema=ON")
            con.execute("UPDATE sqlite_master SET sql = 'CREATE INDEX tasks_label ON tasks (folder)' "
                        "WHERE name = 'tasks_label'")
        self.truncate()
        with self.assertRaises(tempo_db.StoreError):
            self.open().status()
        rows, left = self.salvage()
        self.assertEqual((left, self.keys(rows, "tasks")), ([], [("t",), ("u",)]))

    def test_a_table_that_is_gone(self):
        self.filled()
        self.spoiled("DROP TABLE events")
        rows, left = self.salvage()
        self.assertEqual(rows["events"], [])
        self.assertEqual([(g["table"], g["key"]) for g in left], [("events", None)])
        self.assertEqual(self.keys(rows, "tasks"), [("t",), ("u",)])

    def test_what_a_later_schema_adds_is_no_loss_in_an_older_store(self):
        self.filled()
        with plugin(NEWER_TABLE):
            rows, left = self.open().salvage()
        self.assertEqual(left, [])
        self.assertEqual([row["extra"] for row in rows["tasks"]], [None, None])

    def test_a_key_that_is_empty_sorts_with_the_others(self):
        self.filled()
        self.spoiled("UPDATE attrs SET name = '' WHERE owner_uid = 'u'")
        self.spoiled("INSERT INTO attrs (owner_uid, name, value, machine_id, updated_at, revision) "
                     f"VALUES ('u', 'a', '1', 'm', '{self.AT}', 1)")
        rows, _ = self.salvage()
        self.assertEqual(self.keys(rows, "attrs"), [("t", "next"), ("u", ""), ("u", "a")])

    def test_a_page_of_zeros_and_a_file_cut_short_are_not_taken_for_whole(self):
        for name in ("zeros", "cut short"):
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                self.filled(200)
                data = self.path.read_bytes()
                size = int.from_bytes(data[16:18], "big")
                page = data.rindex(b"u-150-") // size
                data = data[:page * size] + (bytes(size) + data[(page + 1) * size:] if name == "zeros" else b"")
                self.path.write_bytes(data)
                try:
                    rows, left = self.salvage()
                except tempo_db.StoreError:
                    continue  # refused: nothing is taken for the whole
                self.assertIn(("events", None), [(g["table"], g["key"]) for g in left])
                self.assertLess(len(rows["events"]), 400)

    def leaves(self, table):
        """[(page, [rowid, ...])] of the leaf pages of a table's tree, in the order of the tree. Each page is its
        offset in the file."""
        data = self.path.read_bytes()
        size = int.from_bytes(data[16:18], "big")

        def varint(at):
            value = 0
            while True:
                value, at = (value << 7) | (data[at] & 0x7f), at + 1
                if data[at - 1] < 0x80:
                    return value, at

        def walk(number):
            page = (number - 1) * size
            count = int.from_bytes(data[page + 3:page + 5], "big")
            inner = data[page] == 0x05
            cells = [page + int.from_bytes(data[at:at + 2], "big")
                     for at in range(page + (12 if inner else 8), page + (12 if inner else 8) + 2 * count, 2)]
            if not inner:
                return [(page, [varint(varint(cell)[1])[0] for cell in cells])]
            children = [int.from_bytes(data[cell:cell + 4], "big") for cell in cells]
            children.append(int.from_bytes(data[page + 8:page + 12], "big"))
            return [leaf for child in children for leaf in walk(child)]

        [(root,)] = self.raw(f"SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = '{table}'")
        return walk(root)

    def keys_of_rowids(self, table):
        names = ", ".join(tempo_db.TABLES[table].key)
        return {row[0]: row[1:] for row in self.raw(f"SELECT rowid, {names} FROM {table}")}

    def destroy(self, *pages):
        data = bytearray(self.path.read_bytes())
        size = int.from_bytes(data[16:18], "big")
        for page in pages:
            data[page:page + size] = b"\xab" * size
        self.path.write_bytes(bytes(data))

    def test_a_destroyed_page_costs_the_rows_it_held_and_no_other(self):
        every = self.every_event(200)
        for name, at in (("the first", [0]), ("in the middle", [3]), ("the last", [-1]), ("two apart", [2, -3])):
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                self.filled(200)
                leaves = self.leaves("events")
                self.assertGreater(len(leaves), 8)
                held = {self.keys_of_rowids("events")[rowid] for i in at for rowid in leaves[i][1]}
                self.assertTrue(held)
                self.destroy(*[leaves[i][0] for i in at])
                rows, left = self.salvage()
                self.assertEqual([(g["table"], g["key"]) for g in left], [("events", None)])
                self.assertEqual(self.keys(rows, "events"), [k for k in every if k not in held])
                self.assertEqual(len(rows["tasks"]), 2)

    def test_a_destroyed_page_of_events_and_one_of_tasks(self):
        self.filled(1)
        with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
            for n in range(300):
                uid = f"v{n:03}"
                con.execute("INSERT INTO tasks (uid, checkout_uid, folder, label, machine_id, updated_at, revision) "
                            "VALUES (?, 'c', ?, ?, 'm', ?, 1)", (uid, f".tempo/{uid}", "x" * 100, self.AT))
                con.execute("INSERT INTO events (task_uid, position, value, machine_id, updated_at, revision) "
                            "VALUES (?, 0, ?, 'm', ?, 1)", (uid, "y" * 100, self.AT))
                con.execute("INSERT INTO attrs (owner_uid, name, value, machine_id, updated_at, revision) "
                            "VALUES (?, 'next', '1', 'm', ?, 1)", (uid, self.AT))
        self.truncate()
        sound, _ = self.salvage()
        tasks, events = self.leaves("tasks"), self.leaves("events")
        self.assertGreater(min(len(tasks), len(events)), 4)
        gone_tasks = {self.keys_of_rowids("tasks")[rowid][0] for rowid in tasks[2][1]}
        gone_events = {self.keys_of_rowids("events")[rowid] for rowid in events[-2][1]}
        self.assertFalse(gone_tasks & {task for task, _ in gone_events})
        self.destroy(tasks[2][0], events[-2][0])
        rows, left = self.salvage()
        missing = {table: set(self.keys(sound, table)) - set(self.keys(rows, table)) for table in tempo_db.TABLES}
        events_of_gone = {(uid, 0) for uid in gone_tasks}
        self.assertEqual(missing.pop("tasks"), {(uid,) for uid in gone_tasks})
        self.assertEqual(missing.pop("events"), gone_events | events_of_gone)
        self.assertEqual(missing.pop("attrs"), {(uid, "next") for uid in gone_tasks})
        self.assertEqual({table: keys for table, keys in missing.items() if keys}, {})

    def hide_cells(self, page, count):
        """Lower the number of cells a leaf says it holds: SQLite reads it as sound, with fewer rows."""
        data = bytearray(self.path.read_bytes())
        data[page + 3:page + 5] = (int.from_bytes(data[page + 3:page + 5], "big") - count).to_bytes(2, "big")
        self.path.write_bytes(bytes(data))

    def test_rows_that_a_page_no_longer_counts_are_an_unknown_loss(self):
        for table in ("events", "held_events"):  # nothing refers to either
            with self.subTest(table):
                self.path.unlink(missing_ok=True)
                self.filled(200)
                with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
                    con.executemany("INSERT INTO held_events (uid, position, value, machine_id, updated_at, revision) "
                                    "VALUES (?, ?, ?, 'm', ?, 1)",
                                    [(f"h{n:03}", n, "x" * 100, self.AT) for n in range(300)])
                self.truncate()
                sound, _ = self.salvage()
                leaves = self.leaves(table)
                self.assertGreater(len(leaves), 4)
                self.hide_cells(leaves[2][0], 5)
                rows, left = self.salvage()
                self.assertEqual(len(rows[table]), len(sound[table]) - 5)
                self.assertEqual([(g["table"], g["key"]) for g in left], [(table, None)])

    def index_lacks_an_entry(self):
        """tasks_label without the entry of one task, the table whole."""
        def declare(where):
            with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
                con.execute("PRAGMA writable_schema=ON")
                con.execute("UPDATE sqlite_master SET sql = ? WHERE name = 'tasks_label'",
                            (f"CREATE INDEX tasks_label ON tasks (label){where}",))

        declare(" WHERE 0")
        self.spoiled("INSERT INTO tasks (uid, checkout_uid, folder, label, machine_id, updated_at, revision) "
                     f"VALUES ('w', 'c', '.tempo/T-009', 'T-009', 'm', '{self.AT}', 1)")
        declare("")
        self.truncate()

    def test_an_index_that_lost_an_entry_costs_no_row(self):
        self.filled()
        self.index_lacks_an_entry()
        with contextlib.closing(sqlite3.connect(str(self.path))) as con:
            said = "\n".join(row[0] for row in con.execute("PRAGMA integrity_check"))
        self.assertIn("wrong # of entries in index tasks_label", said)
        rows, left = self.salvage()
        self.assertEqual((left, self.keys(rows, "tasks")), ([], [("t",), ("u",), ("w",)]))

    def test_a_problem_that_is_not_one_of_an_index_is_an_unknown_loss(self):
        self.filled()
        with contextlib.closing(sqlite3.connect(str(self.path))) as con, con:
            con.execute("PRAGMA writable_schema=ON")
            con.execute("UPDATE sqlite_master SET sql = replace(sql, 'status TEXT', 'status TEXT NOT NULL') "
                        "WHERE name = 'tasks'")
        self.truncate()
        rows, left = self.salvage()
        self.assertEqual(len(rows["tasks"]), 2)
        self.assertEqual([(g["table"], g["key"]) for g in left], [("tasks", None)])

    def test_a_table_that_lacks_a_column_is_left_out_whole(self):
        self.filled()
        self.spoiled("ALTER TABLE events DROP COLUMN value")
        rows, left = self.salvage()
        self.assertEqual(rows["events"], [])
        self.assertEqual([(g["table"], g["key"], g["why"]) for g in left],
                         [("events", None, "a column of it is not there")])
        self.assertEqual(self.keys(rows, "tasks"), [("t",), ("u",)])

    def test_a_busy_store_is_not_taken_for_a_damaged_one(self):
        self.filled()
        real = tempo_db.SqliteBackend._open_file

        class Busy:
            def __init__(self, con, at):
                self.con, self.at = con, at

            def execute(self, sql, *args):
                if self.at in sql:
                    raise sqlite3.OperationalError("database is locked")
                return self.con.execute(sql, *args)

        for at in ("NOT INDEXED WHERE rowid", "integrity_check"):
            with self.subTest(at):
                @contextlib.contextmanager
                def opened(backend):
                    with real(backend) as con:
                        yield Busy(con, at)

                with mock.patch.object(tempo_db.SqliteBackend, "_open_file", opened), \
                        self.assertRaisesRegex(tempo_db.StoreError, "locked") as raised:
                    self.open().salvage()
                self.assertNotIsInstance(raised.exception, tempo_db.Damaged)

    def test_an_empty_target_with_a_journal_is_checked_before_it_is_moved(self):
        target, journal = self.dir / "other.db", self.dir / "other.db-journal"
        target.write_bytes(b"")
        journal.write_text("a journal", encoding="utf-8")

        def check():
            raise tempo_db.Refused("there is a store here by now")

        kept = []
        with self.assertRaisesRegex(tempo_db.Refused, "by now"):
            tempo_db._remove_replaced(target, check, kept)
        self.assertEqual((target.read_bytes(), journal.read_text(encoding="utf-8"), kept), (b"", "a journal", []))

    def test_a_store_that_moved_is_read_where_it_is(self):
        self.filled()
        moved = self.dir / "moved.db"
        shutil.copy(self.path, moved)
        self.raw("UPDATE events SET value = CAST(x'ff' AS TEXT) WHERE task_uid = 't' AND position = 1", moved)
        self.spoiled(f"UPDATE schema_info SET moved_to = '{moved}'")
        _, left = self.open().salvage()
        self.assertEqual([g["key"] for g in left], ["t/1"])

    def test_what_is_refused_as_before(self):
        for name, sql, said in (("newer", "UPDATE schema_info SET version = version + 1", "update TEMPO"),
                                ("its own row", "UPDATE schema_info SET store_uid = x'00'", "damaged")):
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                self.filled()
                self.spoiled(sql)
                with self.assertRaisesRegex(tempo_db.StoreError, said):
                    self.open().salvage()
        self.path.write_bytes(b"not a database\n" * 300)
        with self.assertRaises(tempo_db.StoreError):
            self.open().salvage()
        with self.assertRaisesRegex(tempo_db.StoreError, "no store"):
            self.open(self.dir / "none.db").salvage()
        self.assertFalse((self.dir / "none.db").exists())


class BackendContract(Case):
    OPERATIONS = {"read", "write", "version", "min_plugin", "migrate", "status", "copy_to"}

    def public(self, obj):
        return {n for n in dir(obj) if not n.startswith("_")}

    def test_the_backend_has_only_these_operations(self):
        self.assertEqual(self.public(tempo_db.Backend), self.OPERATIONS)
        sqlite_only = {"salvage"}  # reading around damage is a thing of the file
        self.assertEqual(self.public(tempo_db.SqliteBackend), self.OPERATIONS | sqlite_only)
        store = self.open()
        self.assertIsInstance(store, tempo_db.SqliteBackend)
        self.assertEqual(self.public(store), self.OPERATIONS | sqlite_only)

    def test_a_handle_has_only_one_all_and_run(self):
        store = self.seed()
        for mode in (store.read, store.write):
            with mode() as db:
                self.assertEqual(self.public(db), {"one", "all", "run"})
        with self.open(self.dir / "none.db").read() as db:
            self.assertEqual(self.public(db), {"one", "all", "run"})

    def test_an_upsert_updates_the_row_in_place(self):
        store = self.seed()
        upsert = "INSERT INTO attrs (owner_uid, name, value, machine_id, updated_at, revision) " \
                 "VALUES (?, ?, ?, 'm', '2026-12-23T14:26:40.000000Z', 1) ON CONFLICT (owner_uid, name) " \
                 "DO UPDATE SET value = excluded.value, revision = attrs.revision + 1"
        with store.write() as db:
            db.run(upsert, ("t", "a", "1"))
            db.run(upsert, ("t", "a", "2"))
            self.assertEqual(db.all("SELECT value, revision FROM attrs"), [{"value": "2", "revision": 2}])


class Schema(Case):
    def columns(self, table):
        return {r[1]: r for r in self.raw(f"PRAGMA table_info({table})")}

    def test_the_tables_of_the_schema(self):
        self.open().migrate()
        self.assertEqual([m.version for m in tempo_db.MIGRATIONS], list(range(1, tempo_db.SCHEMA + 1)))
        found = {r[0] for r in self.raw("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(found, TABLES)
        for table in TABLES:
            self.assertLessEqual({"machine_id", "updated_at", "revision"}, set(self.columns(table)), table)
        self.assertLessEqual({"uid", "checkout_uid", "folder", "label", "flow", "stage", "status", "fleet_uid",
                              "parent_uid", "wait_seq", "written_at"}, set(self.columns("tasks")))
        self.assertEqual(self.columns("sessions")["ended_at"][3], 0)  # nullable
        self.assertEqual(self.columns("waits")["uid"][5], 1)  # its own key
        self.assertLessEqual({"path", "import_group", "hash", "state", "backup_path", "backup_hash"},
                             set(self.columns("imported_files")))
        self.assertEqual(self.raw("SELECT version, min_plugin FROM schema_info"), [(tempo_db.SCHEMA, 1)])
        self.assertTrue(self.raw("SELECT store_uid FROM schema_info")[0][0])

    def test_every_table_has_the_shared_columns(self):
        self.open().migrate()
        for table in TABLES:
            columns = self.columns(table)
            self.assertLessEqual({"machine_id", "updated_at", "revision"}, set(columns), table)
            if table != "schema_info":
                self.assertEqual([columns[c][3] for c in ("machine_id", "updated_at", "revision")], [1, 1, 1], table)
        self.assertEqual(self.raw("SELECT machine_id FROM schema_info"), [(tempo_db.machine_id(),)])

    def test_a_place_a_name_and_an_id_are_unique_until_replaced(self):
        store = self.seed()
        for table, column in (("fleets", "name"), ("campaigns", "label")):
            sql = f"INSERT INTO {table} (uid, {column}, replaced_at, machine_id, updated_at, revision) " \
                  "VALUES (?, 'K', ?, ?, '2026-12-23T14:26:40.000000Z', 1)"
            with store.write() as db:
                for row in (("a", "t", "m"), ("b", None, "m"), ("c", "t", "m"), ("d", None, "n")):
                    db.run(sql, row)
            with self.assertRaisesRegex(tempo_db.StoreError, "UNIQUE"), store.write() as db:
                db.run(sql, ("e", None, "m"))
        again = "INSERT INTO tasks (uid, checkout_uid, folder, label, replaced_at, machine_id, updated_at, revision) " \
                "VALUES (?, 'c', '.tempo/T-001', 'T-001', ?, 'm', '2026-12-23T14:26:40.000000Z', 1)"
        with self.assertRaisesRegex(tempo_db.StoreError, "UNIQUE"), store.write() as db:
            db.run(again, ("u", None))
        with store.write() as db:
            db.run(again, ("u", "2026-12-23T14:26:40.000000Z"))

    def test_every_time_column_is_utc_text(self):
        self.open().migrate()
        times = {(table, name): column[2] for table in TABLES for name, column in self.columns(table).items()
                 if name.endswith("_at")}
        self.assertLessEqual({("schema_info", "updated_at"), ("tasks", "written_at"), ("sessions", "ended_at"),
                              ("imports", "imported_at")}, set(times))
        self.assertEqual(set(times.values()), {"TEXT"}, times)
        self.assertRegex(self.raw("SELECT updated_at FROM schema_info")[0][0], UTC)

    def test_epoch_seconds_and_utc_text(self):
        self.assertEqual(tempo_db.utc_text(1798036000.123456), "2026-12-23T14:26:40.123456Z")
        self.assertEqual(tempo_db.utc_text(1798036000), "2026-12-23T14:26:40.000000Z")
        self.assertEqual(tempo_db.utc_text(0), "1970-01-01T00:00:00.000000Z")
        self.assertEqual(tempo_db.epoch_seconds("2026-12-23T14:26:40.123456Z"), 1798036000.123456)
        times = [0, 999999999.999999, 1798036000, 1798036000.000001, 1798036000.5, 1798036001]
        texts = [tempo_db.utc_text(t) for t in times]
        self.assertEqual(sorted(texts), texts)
        self.assertEqual({len(t) for t in texts}, {27})
        for text in texts:
            self.assertRegex(text, UTC)
            self.assertEqual(tempo_db.utc_text(tempo_db.epoch_seconds(text)), text)

    def test_the_time_zone_of_the_machine_does_not_count(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import tempo_db\n" \
               "print(tempo_db.utc_text(0), tempo_db.epoch_seconds('1970-01-01T00:00:01.000000Z'))"
        r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], env={**os.environ, "TZ": "Pacific/Auckland"},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.split(), ["1970-01-01T00:00:00.000000Z", "1.0"], r.stderr)

    def test_two_machines_never_share_a_key(self):
        store = self.open()
        rows = {"imported_files": {"path": "/x/usage.json", "import_group": "fleet", "state": "imported"},
                "imports": {"import_group": "tasks", "imported_at": "2026-12-23T14:26:40.123456Z"},
                "leases": {"name": "heavy:0", "pid": 1},
                "watchers": {"name": "fleet-watch:a", "level": 1},
                "claims": {"record": "C-001", "claim_key": "12"}}

        def insert(table, uid, machine):
            row = {**rows[table], "uid": uid, "machine_id": machine, "updated_at": "x", "revision": 1}
            with store.write() as db:
                db.run(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values()))

        for table in rows:
            with self.subTest(table):
                insert(table, f"{table}-1", "one")
                insert(table, f"{table}-2", "two")
                with self.assertRaisesRegex(tempo_db.StoreError, "UNIQUE"):
                    insert(table, f"{table}-3", "one")
                self.assertEqual(self.columns(table)["uid"][5], 1)

    def test_a_wait_without_a_task(self):
        store = self.seed()
        sql = "INSERT INTO waits (uid, task_uid, wait_seq, machine_id, updated_at, revision) VALUES (?, ?, ?, 'm', '2026-12-23T14:26:40.000000Z', 1)"
        with store.write() as db:
            for row in (("a", None, None), ("b", None, None), ("c", "t", 1), ("d", "t", None), ("e", "t", None)):
                db.run(sql, row)
        with self.assertRaises(tempo_db.StoreError), store.write() as db:
            db.run(sql, ("f", "t", 1))

    def refused(self, path, store):
        for call in (store.version, store.min_plugin, store.migrate, store.status,
                     lambda: store.read().__enter__(), lambda: store.write().__enter__(),
                     lambda: store.copy_to(str(self.dir / "copy.db"))):
            with self.assertRaises(tempo_db.StoreError) as raised:
                call()
            line = str(raised.exception)
            for said in (str(path), f"schema {tempo_db.SCHEMA + 1}", f"schema {tempo_db.SCHEMA}", "update TEMPO"):
                self.assertIn(said, line)
            self.assertNotIn("\n", line)

    def test_a_breaking_newer_store_is_refused(self):
        with plugin(BREAKING):
            self.open().migrate()
        self.assertEqual(self.raw("SELECT version, min_plugin FROM schema_info"), [(tempo_db.SCHEMA + 1,) * 2])
        before = digest(self.path)
        self.refused(self.path, self.open())
        self.assertEqual(digest(self.path), before)  # a reader may leave an empty -wal and a -shm beside it
        self.assertFalse((self.dir / "copy.db").exists())

    def test_a_breaking_upgrade_still_in_the_wal_changes_no_byte(self):
        self.open().migrate()
        keep = sqlite3.connect(str(self.path))
        self.addCleanup(keep.close)
        keep.execute("SELECT version FROM schema_info").fetchall()
        with plugin(BREAKING):
            self.open().migrate()
        left = self.dir / "killed"  # what a killed newer plugin leaves: the file and its WAL
        left.mkdir()
        for suffix in ("", "-wal"):
            shutil.copy(f"{self.path}{suffix}", left / f"tempo.db{suffix}")
        before = {s: digest(left / f"tempo.db{s}") for s in ("", "-wal")}
        self.refused(left / "tempo.db", self.open(left / "tempo.db"))
        self.assertEqual({s: digest(left / f"tempo.db{s}") for s in before}, before)

    def test_a_process_running_during_a_breaking_upgrade_is_refused(self):
        store = self.seed()
        with plugin(BREAKING):
            self.open().migrate()
        self.refused(self.path, store)

    def test_an_additive_newer_store_still_opens(self):
        self.seed()
        with plugin(NEWER_TABLE):
            with self.open().write() as db:
                db.run("UPDATE tasks SET extra = 'kept'")
                db.run("INSERT INTO later (uid, note) VALUES ('l', 'kept')")
        with self.open().write() as db:
            self.assertEqual(db.run("UPDATE tasks SET status = 'DONE' WHERE uid = 't'"), 1)
        self.open().migrate()
        self.assertEqual((self.open().version(), self.open().min_plugin()), (tempo_db.SCHEMA + 1, 1))
        self.assertEqual(self.raw("SELECT status, extra FROM tasks"), [("DONE", "kept")])
        self.assertEqual(self.raw("SELECT uid, note FROM later"), [("l", "kept")])

    def test_the_schema_before_this_one_still_opens_the_store(self):
        self.seed()
        for schema in range(1, tempo_db.SCHEMA):  # 0.54.0 knows schema 2
            with self.subTest(schema), mock.patch.multiple(tempo_db, MIGRATIONS=tempo_db.MIGRATIONS[:schema], SCHEMA=schema):
                with self.open().write() as db:
                    self.assertEqual(db.run("UPDATE tasks SET status = 'DONE' WHERE uid = 't'"), 1)
                self.assertEqual(self.open().status()["version"], NEWER_TABLE.version - 1)

    def test_schema_1_is_never_edited(self):
        self.assertEqual(hashlib.sha256("\n".join(tempo_db.MIGRATIONS[0].sql).encode()).hexdigest(), SCHEMA_1)

    def test_every_later_migration_only_adds(self):
        for m in tempo_db.MIGRATIONS[1:]:
            self.assertTrue(m.additive, m.version)
            self.assertEqual(not_additive(m.sql), [], m.version)
        self.assertEqual(not_additive(NEWER_TABLE.sql), [])
        self.assertEqual(not_additive((
            "CREATE TABLE a (b TEXT UNIQUE, c TEXT REFERENCES tasks (uid) ON DELETE CASCADE)",
            "CREATE UNIQUE INDEX a_b ON a (b)", "CREATE INDEX tasks_label ON tasks (label)")), [])
        for bad in ("ALTER TABLE tasks ADD COLUMN a TEXT NOT NULL", "ALTER TABLE tasks ADD COLUMN a TEXT DEFAULT 'x'",
                    "ALTER TABLE tasks ADD COLUMN a TEXT UNIQUE", "ALTER TABLE tasks ADD COLUMN a TEXT PRIMARY KEY",
                    "ALTER TABLE tasks ADD COLUMN a TEXT CHECK (a <> '')",
                    "ALTER TABLE tasks ADD COLUMN a TEXT REFERENCES fleets (uid)",
                    "ALTER TABLE tasks RENAME COLUMN label TO name", "ALTER TABLE tasks DROP COLUMN label",
                    "CREATE UNIQUE INDEX tasks_label ON tasks (label)",
                    "CREATE TRIGGER t AFTER INSERT ON tasks BEGIN SELECT 1; END",
                    "CREATE TABLE a (b TEXT REFERENCES tasks (uid))", "CREATE TABLE a AS SELECT uid FROM tasks",
                    "DROP TABLE tasks", "UPDATE tasks SET label = ''"):
            with self.subTest(bad):
                self.assertEqual(not_additive((bad,)), [bad])

    def test_migrates_in_one_transaction(self):
        self.seed()
        last = NEWER_TABLE.version + 1
        later = (NEWER_TABLE, tempo_db.Migration(last, ("UPDATE tasks SET extra = 'moved'",), False))
        with plugin(*later):
            with self.open().read() as db:
                self.assertEqual(db.one("SELECT extra FROM tasks"), {"extra": "moved"})
                self.assertEqual(db.one("SELECT version, min_plugin FROM schema_info"), {"version": last, "min_plugin": last})
            self.open().migrate()
            self.assertEqual(self.open().version(), last)

    def test_a_failed_migration_changes_nothing(self):
        self.seed()
        before = self.raw("SELECT * FROM schema_info"), self.raw("SELECT * FROM tasks")
        failing = tempo_db.Migration(NEWER_TABLE.version + 1, ("UPDATE tasks SET label = 'x'", "CREATE TABLE tasks (a TEXT)"), False)
        with plugin(NEWER_TABLE, failing):
            for call in (self.open().migrate, lambda: self.open().read().__enter__()):
                with self.assertRaises(tempo_db.StoreError):
                    call()
        self.assertEqual((self.raw("SELECT * FROM schema_info"), self.raw("SELECT * FROM tasks")), before)
        self.assertEqual(self.raw("SELECT name FROM sqlite_master WHERE name = 'later'"), [])
        self.assertEqual(self.open().version(), tempo_db.SCHEMA)


def not_additive(statements):
    """The statements that are none of the forms an additive migration may hold."""
    made = {m.group(1) for s in statements if (m := re.match(r"\s*CREATE TABLE (\w+)\s*\(", s, re.I))}
    bad = []
    for s in statements:
        if re.match(r"\s*CREATE TABLE \w+\s*\(", s, re.I):
            ok = all(re.match(r"\s*ON DELETE (CASCADE|SET NULL)\b", s[m.end():], re.I)
                     for m in re.finditer(r"\bREFERENCES \w+\s*(\([^)]*\))?", s, re.I))
        elif m := re.match(r"\s*ALTER TABLE \w+ ADD COLUMN \w+(.*)$", s, re.I | re.S):
            ok = not re.search(r"\b(NOT NULL|DEFAULT|UNIQUE|PRIMARY KEY|CHECK|REFERENCES)\b", m.group(1), re.I)
        elif m := re.match(r"\s*CREATE (UNIQUE )?INDEX \w+ ON (\w+)\b", s, re.I):
            ok = not m.group(1) or m.group(2) in made
        else:
            ok = False
        if not ok:
            bad.append(s)
    return bad


if __name__ == "__main__":
    unittest.main()
