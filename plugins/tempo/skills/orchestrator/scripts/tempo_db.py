"""The store of TEMPO's control state: the backend, schema 1, its migrations and its refusals. Standard library only.

A private part of the access module: callers get the control state from its functions, not from here.
"""
import contextlib
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import tempo_os
import tempo_procs
import tempo_python

sqlite3 = tempo_python.sqlite3  # imported when a store is opened, not when this module is

SCHEMA = 1  # the newest schema this plugin knows
_EPOCH = datetime(1970, 1, 1)


def utc_text(seconds):
    """Epoch seconds as the text a time column holds: UTC, always 27 characters, so that text order is time order."""
    return (_EPOCH + timedelta(seconds=seconds)).isoformat(timespec="microseconds") + "Z"


def epoch_seconds(text):
    """The epoch seconds of a time column's text."""
    return (datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ") - _EPOCH).total_seconds()


class Migration(NamedTuple):
    """One step of the schema. `additive` promises that an older plugin can go on beside it: it only makes a table, adds
    a nullable column without a default, or makes an index (UNIQUE only on a table it makes itself), and has no trigger
    and no foreign key that stops an older plugin's delete."""
    version: int
    sql: tuple
    additive: bool


def _table(name, *parts):
    """The statement that makes a table, with the three columns every table has."""
    return "CREATE TABLE %s (%s)" % (name, ", ".join(
        [p for p in parts if not p.startswith(("PRIMARY KEY", "UNIQUE"))]
        + ["machine_id TEXT NOT NULL", "updated_at TEXT NOT NULL", "revision INTEGER NOT NULL"]
        + [p for p in parts if p.startswith(("PRIMARY KEY", "UNIQUE"))]))


# Times are text as utc_text() gives it, JSON is text, booleans are integers. Every statement names its columns, and a
# changed row is updated in place, so that an older plugin can write beside newer columns. A key that two machines of one
# shared database could both use for different facts is unique only together with machine_id.
_SCHEMA_1 = (
    # one row; its machine_id is the store's maker's, which every row written into the store carries
    "CREATE TABLE schema_info (id INTEGER PRIMARY KEY, version INTEGER NOT NULL, min_plugin INTEGER NOT NULL, "
    "store_uid TEXT NOT NULL, copied_from TEXT, moved_to TEXT, machine_id TEXT, "
    "updated_at TEXT NOT NULL, revision INTEGER NOT NULL)",
    _table("machines", "uid TEXT PRIMARY KEY", "name TEXT"),
    _table("repos", "uid TEXT PRIMARY KEY", "repo_key TEXT NOT NULL UNIQUE"),
    _table("checkouts", "uid TEXT PRIMARY KEY", "repo_uid TEXT NOT NULL REFERENCES repos (uid)", "path TEXT NOT NULL",
           "UNIQUE (machine_id, path)"),
    _table("tasks", "uid TEXT PRIMARY KEY", "checkout_uid TEXT NOT NULL REFERENCES checkouts (uid)",
           "folder TEXT NOT NULL", "label TEXT NOT NULL", "flow TEXT", "stage TEXT", "status TEXT", "fleet_uid TEXT",
           "parent_uid TEXT", "wait_seq INTEGER", "written_at TEXT", "replaced_at TEXT",
           "marked_at TEXT"),  # when the folder's Marker was first seen written
    _table("task_items", "task_uid TEXT NOT NULL REFERENCES tasks (uid) ON DELETE CASCADE", "kind TEXT NOT NULL",
           "item_key TEXT NOT NULL", "position INTEGER NOT NULL", "value TEXT NOT NULL",
           "PRIMARY KEY (task_uid, kind, item_key)"),
    _table("events", "task_uid TEXT NOT NULL REFERENCES tasks (uid) ON DELETE CASCADE", "position INTEGER NOT NULL",
           "value TEXT NOT NULL", "PRIMARY KEY (task_uid, position)"),
    _table("fleets", "uid TEXT PRIMARY KEY", "checkout_uid TEXT", "name TEXT NOT NULL", "status TEXT",
           "replaced_at TEXT"),
    _table("campaigns", "uid TEXT PRIMARY KEY", "checkout_uid TEXT", "label TEXT NOT NULL", "status TEXT",
           "replaced_at TEXT"),
    _table("campaign_nodes", "campaign_uid TEXT NOT NULL REFERENCES campaigns (uid) ON DELETE CASCADE",
           "node_key TEXT NOT NULL", "position INTEGER NOT NULL", "status TEXT", "task_uid TEXT", "value TEXT NOT NULL",
           "PRIMARY KEY (campaign_uid, node_key)"),
    _table("attrs", "owner_uid TEXT NOT NULL", "name TEXT NOT NULL", "value TEXT NOT NULL",
           "PRIMARY KEY (owner_uid, name)"),
    _table("sessions", "uid TEXT PRIMARY KEY", "pid INTEGER NOT NULL", "start_token TEXT", "plugin_version TEXT",
           "level INTEGER NOT NULL", "ended_at TEXT"),
    _table("session_tasks", "session_uid TEXT NOT NULL REFERENCES sessions (uid) ON DELETE CASCADE",
           "task_uid TEXT NOT NULL", "PRIMARY KEY (session_uid, task_uid)"),
    _table("procs", "uid TEXT PRIMARY KEY", "task_uid TEXT", "label TEXT", "pid INTEGER NOT NULL", "start_token TEXT",
           "position INTEGER NOT NULL", "value TEXT NOT NULL"),
    _table("claims", "uid TEXT PRIMARY KEY", "record TEXT NOT NULL", "claim_key TEXT NOT NULL", "value TEXT",
           "UNIQUE (machine_id, record, claim_key)"),
    _table("waits", "uid TEXT PRIMARY KEY", "task_uid TEXT", "wait_seq INTEGER", "value TEXT",
           "UNIQUE (task_uid, wait_seq)"),
    _table("held_events", "uid TEXT PRIMARY KEY", "position INTEGER NOT NULL", "value TEXT NOT NULL",
           "UNIQUE (machine_id, position)"),
    _table("digests", "uid TEXT PRIMARY KEY", "scope TEXT NOT NULL", "value TEXT NOT NULL",
           "UNIQUE (machine_id, scope)"),
    _table("usage", "uid TEXT PRIMARY KEY", "config_dir TEXT NOT NULL", "value TEXT NOT NULL",
           "UNIQUE (machine_id, config_dir)"),
    # by the name of the fleet record: a cost file can outlive its record, and a start clears it
    _table("worker_usd", "uid TEXT PRIMARY KEY", "fleet_name TEXT NOT NULL", "value TEXT NOT NULL",
           "UNIQUE (machine_id, fleet_name)"),
    # fleet_uid is null for a row whose record is gone
    _table("fleet_ledger", "uid TEXT PRIMARY KEY", "fleet_uid TEXT", "position INTEGER NOT NULL",
           "value TEXT NOT NULL", "UNIQUE (machine_id, position)"),
    _table("watchers", "uid TEXT PRIMARY KEY", "name TEXT NOT NULL", "pid INTEGER", "start_token TEXT",
           "level INTEGER NOT NULL", "value TEXT", "UNIQUE (machine_id, name)"),
    _table("leases", "uid TEXT PRIMARY KEY", "name TEXT NOT NULL", "pid INTEGER NOT NULL", "start_token TEXT",
           "value TEXT", "UNIQUE (machine_id, name)"),
    _table("imports", "uid TEXT PRIMARY KEY", "import_group TEXT NOT NULL", "imported_at TEXT NOT NULL",
           "UNIQUE (machine_id, import_group)"),
    _table("imported_files", "uid TEXT PRIMARY KEY", "path TEXT NOT NULL", "import_group TEXT NOT NULL", "hash TEXT",
           "state TEXT NOT NULL", "backup_path TEXT", "backup_hash TEXT", "UNIQUE (machine_id, path)"),
    # a folder, a KEY or a campaign id used again gets a new row; the old one stays, marked replaced
    "CREATE UNIQUE INDEX tasks_place ON tasks (checkout_uid, folder) WHERE replaced_at IS NULL",
    "CREATE UNIQUE INDEX fleets_name ON fleets (machine_id, name) WHERE replaced_at IS NULL",
    "CREATE UNIQUE INDEX campaigns_label ON campaigns (machine_id, label) WHERE replaced_at IS NULL",
    "CREATE INDEX tasks_label ON tasks (label)",
    "CREATE INDEX tasks_fleet ON tasks (fleet_uid)",
    "CREATE INDEX tasks_parent ON tasks (parent_uid)",
)

# Schema 1 is not additive: it is the lowest schema a plugin must know to use a store at all.
MIGRATIONS = [Migration(1, _SCHEMA_1, False)]


class StoreError(tempo_os.Unreadable):
    """The store was refused or could not be read or written: never the same as one that is gone."""


class NotImported(StoreError):
    """Old control files are not imported into the store yet."""


# ---------- the place of the store and the machine's id ----------

def _default_location():
    return Path.home() / ".tempo" / "tempo.db"


def _read_machine_file():
    """The machine file as a dict, {} when there is none. One that cannot be read is never taken for none."""
    path = tempo_procs.machine_file()
    try:
        data = json.loads(tempo_os.read_text(path) or "{}")
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (tempo_os.Unreadable, ValueError) as e:
        raise StoreError(f"{path}: {e}") from e
    return data


def _settings(location):
    return {"backend": "sqlite", "location": str(location), "password_env": None}


def _machine_store():
    named = _read_machine_file().get("state_db")
    if named is None:
        return _settings(_default_location())
    if not isinstance(named, dict) or not named.get("location"):
        raise StoreError(f"{tempo_procs.machine_file()}: state_db names no location")
    return {"backend": named.get("backend"), "location": named["location"],
            "password_env": named.get("password_env")}


def location(leases=False):
    """The settings of the active store: the one under TEMPO_CACHE, else the one the machine file names, else
    ~/.tempo/tempo.db. With `leases`, the place of the run leases: under TEMPO_LOCK_DIR, else a checkout's own cache,
    else the machine's store, also under TEMPO_CACHE. A plugin checkout is refused the machine's store."""
    cache = os.environ.get("TEMPO_CACHE")
    if leases and os.environ.get("TEMPO_LOCK_DIR"):
        return _settings(Path(os.environ["TEMPO_LOCK_DIR"]).expanduser() / "tempo.db")
    refused = tempo_python.checkout(leases=leases)
    if cache and (refused is not None or not leases):
        return _settings(Path(cache).expanduser() / "tempo.db")
    if refused is not None:
        raise StoreError(f"{refused}: this TEMPO is a git checkout and does not use this machine's store: set "
                         "TEMPO_CACHE=<scratch folder>, or TEMPO_CHECKOUT_STORE=1 to use it")
    return _machine_store()


def machine_id():
    """This machine's uid, in `machine-id` beside the machine file. Made once."""
    path = tempo_procs.machine_file().with_name("machine-id")
    try:
        found = tempo_os.read_text(path)
        if found is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            part.write_text(uuid.uuid4().hex + "\n", encoding="utf-8")
            try:
                os.link(part, path)  # unlike a rename, it never replaces one that another process made meanwhile
            except FileExistsError:
                pass
            finally:
                part.unlink()
            found = tempo_os.read_text(path)
    except (OSError, tempo_os.Unreadable) as e:
        raise StoreError(f"{path}: {e}") from e
    if not (found or "").strip():
        raise StoreError(f"{path}: holds no machine id")
    return found.strip()


def _remember_store(path):
    """Name a newly made default store in the machine file, so that one that goes missing is told from a machine that
    never had one. Every other key of the file stays."""
    if os.path.realpath(path) != os.path.realpath(_default_location()):
        return
    data = _read_machine_file()
    if data.get("state_db") is not None:
        return
    data["state_db"] = _settings(path)
    target = tempo_procs.machine_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        part.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tempo_os.replace(part, target)
    except OSError as e:
        raise StoreError(f"{target}: {e}") from e


class Backend:
    """What a store can do. The database engine is hidden behind it: all SQL uses `?` placeholders."""

    def read(self):
        """A context manager: one snapshot, as a handle with one(sql, args), all(sql, args) and run(sql, args)."""
        raise NotImplementedError

    def write(self):
        """A context manager: one transaction, committed when the block ends and rolled back when it raises."""
        raise NotImplementedError

    def version(self):
        """The store's schema, 0 when there is no store."""
        raise NotImplementedError

    def min_plugin(self):
        """The lowest schema a plugin must know to use the store, 0 when there is no store."""
        raise NotImplementedError

    def migrate(self):
        """Make the store, or apply the migrations it misses, in one transaction."""
        raise NotImplementedError

    def status(self):
        raise NotImplementedError

    def copy_to(self, location):
        """Copy the whole store to `location`, where no file may be yet."""
        raise NotImplementedError


class _Handle:
    """The statements of one read or write block. Rows are dicts; run() gives the number of rows it changed. `guard`
    makes a context for each statement, inside which the block of a read cannot write."""

    def __init__(self, connection, path, guard):
        self._connection = connection
        self._path = path
        self._guard = guard

    def _do(self, sql, args, result):
        # outside a transaction a statement would commit on its own: the block is over, or SQLite dropped it
        if self._connection is None or not self._connection.in_transaction:
            raise StoreError(f"{self._path}: the transaction of this handle is over")
        try:
            with self._guard(self._connection), contextlib.closing(self._connection.execute(sql, args)) as cursor:
                return result(cursor)
        except sqlite3.Error as e:
            raise StoreError(f"{self._path}: {e}") from e

    def one(self, sql, args=()):
        def first(cursor):
            row = cursor.fetchone()
            return None if row is None else dict(row)

        return self._do(sql, args, first)

    def all(self, sql, args=()):
        return self._do(sql, args, lambda cursor: [dict(row) for row in cursor.fetchall()])

    def run(self, sql, args=()):
        return self._do(sql, args, lambda cursor: cursor.rowcount)


_held = threading.local()  # per thread: {real path: (connection, writing)} of the open outer transactions


class SqliteBackend(Backend):
    """The store in a SQLite file, in WAL mode. Each outer transaction has a short-lived connection of its own, and a
    block inside another one of the same thread joins it. The schema numbers are checked at each open, before anything
    is written, and no open goes past a SQLite with the WAL-reset bug."""

    def __init__(self, location, limit=30.0):
        self._path = Path(os.path.abspath(os.path.expanduser(location)))
        self._limit = limit
        self._refuse_affected()

    def read(self):
        return self._transaction(writing=False)

    def write(self):
        return self._transaction(writing=True)

    def version(self):
        found = self._peek()
        return found[0] if found else 0

    def min_plugin(self):
        found = self._peek()
        return found[1] if found else 0

    def migrate(self):
        self._connect(writing=True).close()

    def status(self):
        self._refuse_affected()
        try:
            wal_size = os.path.getsize(f"{self._path}-wal")  # before our own connection, whose close empties it
        except OSError:
            wal_size = 0
        found = self._peek()
        version, min_plugin, journal_mode = found or (0, 0, None)
        return {"location": str(self._path), "exists": found is not None, "version": version, "min_plugin": min_plugin,
                "journal_mode": journal_mode, "interpreter": sys.executable, "sqlite": sqlite3.sqlite_version,
                "wal_size": wal_size}

    def copy_to(self, location):
        if self._peek() is None:
            raise StoreError(f"{self._path}: there is no store to copy")
        target = Path(os.path.abspath(os.path.expanduser(location)))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError as e:
            raise StoreError(f"{self._path}: not copied to {target}: {e}") from e
        done = False
        try:
            # connections of their own: a backup cannot read through one that holds a write transaction
            with contextlib.closing(self._connect(writing=False)) as source, \
                    contextlib.closing(sqlite3.connect(str(target), timeout=self._limit)) as copy:
                copy.execute("PRAGMA synchronous=FULL")
                copy.execute("PRAGMA foreign_keys=ON")
                source.backup(copy)
            done = True
        except sqlite3.Error as e:
            raise StoreError(f"{self._path}: not copied to {target}: {e}") from e
        finally:
            if not done:  # only what this call made
                for suffix in ("", "-wal", "-shm"):
                    with contextlib.suppress(OSError):
                        os.remove(f"{target}{suffix}")

    def _handle(self, connection, writing):
        return _Handle(connection, self._path, contextlib.nullcontext if writing else self._no_writes)

    @staticmethod
    @contextlib.contextmanager
    def _no_writes(connection):
        """Refuse every change for one statement. Per statement, because a read can share its connection with the write
        it joined, which goes on writing."""
        connection.execute("PRAGMA query_only=ON")
        try:
            yield
        finally:
            connection.execute("PRAGMA query_only=OFF")

    def _refuse_affected(self):
        try:
            version = sqlite3.sqlite_version_info
        except ImportError as e:
            raise StoreError(f"{self._path}: not opened: {sys.executable} has no sqlite3 module") from e
        if tempo_python.affected(version):
            raise StoreError(f"{self._path}: not opened: SQLite {'.'.join(map(str, version))} of {sys.executable} "
                             "has the WAL-reset bug")

    def _numbers(self, connection):
        """(version, min_plugin) of an open database, (0, 0) when it holds nothing. Refuses a database that is not a
        store, and a store that needs a newer plugin."""
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not tables:
            return 0, 0
        row = None
        if "schema_info" in tables:
            row = connection.execute("SELECT version, min_plugin FROM schema_info WHERE id = 1").fetchone()
        if row is None:
            raise StoreError(f"{self._path}: not a TEMPO store")
        if row[1] > SCHEMA:
            raise StoreError(f"{self._path}: this store needs schema {row[1]} or later and this TEMPO knows schema "
                             f"{SCHEMA}: update TEMPO")
        return row[0], row[1]

    def _peek(self):
        """(version, min_plugin, journal mode) of the file, None when there is none. It reads through a read-only
        connection, so that a refused store keeps every byte: closing a writing one would move the WAL into the file."""
        self._refuse_affected()
        try:
            os.stat(self._path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as e:
            raise StoreError(f"{self._path}: {e}") from e
        try:
            uri = self._path.as_uri() + "?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=self._limit, isolation_level=None)) as con:
                con.execute("BEGIN")
                return (*self._numbers(con), con.execute("PRAGMA journal_mode").fetchone()[0])
        except sqlite3.Error as e:
            raise StoreError(f"{self._path}: {e}") from e

    def _connect(self, writing):
        """A connection to a store of this plugin's schema or a newer compatible one. Only a write makes the file: a
        read of a missing store gets an empty one in memory."""
        found = self._peek()
        missing = found is None and not writing
        connection = None
        try:
            if found is None and writing:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(":memory:" if missing else str(self._path), timeout=self._limit,
                                         isolation_level=None)
            connection.row_factory = sqlite3.Row
            if not missing:
                self._use_wal(connection)
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
            if found is None or found[0] < SCHEMA:
                self._migrate(connection, missing)
            if not missing:
                tempo_python.note_running()
            return connection
        except BaseException as e:
            if connection is not None:
                connection.close()
            if isinstance(e, (OSError, sqlite3.Error)):
                raise StoreError(f"{self._path}: {e}") from e
            raise

    def _use_wal(self, connection):
        deadline = time.monotonic() + self._limit
        while True:
            try:
                mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                break
            except sqlite3.OperationalError as e:  # the change of mode does not wait by itself for another opener
                if not any(word in str(e) for word in ("locked", "busy")) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        if mode != "wal":
            raise StoreError(f"{self._path}: WAL mode cannot be turned on here")

    def _migrate(self, connection, in_memory):
        connection.execute("BEGIN IMMEDIATE")  # the caller closes the connection on a failure, which rolls back
        version, min_plugin = self._numbers(connection)  # another process may have migrated by now
        missing = [m for m in MIGRATIONS if version < m.version <= SCHEMA]
        made = not version and not in_memory
        if missing:
            for migration in missing:
                for statement in migration.sql:
                    connection.execute(statement)
                if not migration.additive:
                    min_plugin = migration.version
            now = utc_text(time.time())
            if not version:
                # a store that is read before it is made lives in memory: it makes no machine id
                connection.execute("INSERT INTO schema_info (id, version, min_plugin, store_uid, machine_id, "
                                   "updated_at, revision) VALUES (1, 0, 0, ?, ?, ?, 0)",
                                   (uuid.uuid4().hex, "" if in_memory else machine_id(), now))
            connection.execute("UPDATE schema_info SET version = ?, min_plugin = ?, updated_at = ?, "
                               "revision = revision + 1 WHERE id = 1", (missing[-1].version, min_plugin, now))
        connection.execute("COMMIT")
        if made:
            _remember_store(self._path)

    @contextlib.contextmanager
    def _transaction(self, writing):
        self._refuse_affected()
        if not hasattr(_held, "open"):
            _held.open = {}
        key = os.path.realpath(self._path)
        if key in _held.open:
            connection, outer_writes = _held.open[key]
            if writing and not outer_writes:
                raise StoreError(f"{self._path}: a write cannot start inside a read")
            with self._joined(connection, writing) as handle:
                yield handle
            return
        connection = self._connect(writing)
        try:
            try:
                connection.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
                self._numbers(connection)  # fixes the read snapshot, and refuses a store that was upgraded meanwhile
            except sqlite3.Error as e:
                raise StoreError(f"{self._path}: {e}") from e
            handle = self._handle(connection, writing)
            _held.open[key] = connection, writing
            try:
                yield handle
            finally:
                handle._connection = None
                del _held.open[key]
            if not connection.in_transaction:
                raise StoreError(f"{self._path}: SQLite dropped the transaction, nothing is written")
            try:
                connection.execute("COMMIT")
            except sqlite3.Error as e:
                raise StoreError(f"{self._path}: {e}") from e
        finally:
            connection.close()  # rolls back what was not committed

    @contextlib.contextmanager
    def _joined(self, connection, writing):
        """A block inside an open transaction. A write that raises takes its own changes back, also when the outer
        block catches the error."""
        handle = self._handle(connection, writing)
        if writing:
            handle.run("SAVEPOINT joined")
        try:
            yield handle
        except BaseException:
            if writing and connection.in_transaction:
                handle.run("ROLLBACK TO joined")
                handle.run("RELEASE joined")
            raise
        else:
            if writing:
                handle.run("RELEASE joined")
        finally:
            handle._connection = None


def open_backend(settings, limit=30.0):
    """The backend that `settings` (keys `backend`, `location`, `password_env`) names. `limit` is the seconds it waits
    for a busy store. SQLite takes no password."""
    kind, location = settings.get("backend"), settings.get("location")
    if kind != "sqlite":
        raise StoreError(f"{location}: unknown store backend {kind!r}")
    if not location:
        raise StoreError("no location is given for the store")
    return SqliteBackend(location, limit)
