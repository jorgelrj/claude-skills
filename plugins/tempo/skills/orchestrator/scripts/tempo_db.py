"""The store of TEMPO's control state: the backend, the schema, its migrations and its refusals. Standard library only.

A private part of the access module: callers get the control state from its functions, not from here.
"""
import contextlib
import itertools
import json
import os
import re
import stat
import sys
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import tempo_os
import tempo_procs
import tempo_python

sqlite3 = tempo_python.sqlite3  # imported when a store is opened, not when this module is

SCHEMA = 3  # the newest schema this plugin knows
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
    and no foreign key that stops an older plugin's delete. No schema adds a blob: one in the file is damage."""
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

# One row per agent of a task, from its transcript (tempo_usage.py): numbers and names, never text of a prompt or reply.
# Tokens are null while no transcript was read; `ended_at` is null until the agent ended; `read_bytes` is the size of the
# transcript at the last look.
_SCHEMA_2 = (
    _table("agent_runs", "task_uid TEXT NOT NULL REFERENCES tasks (uid) ON DELETE CASCADE", "agent_id TEXT NOT NULL",
           "role TEXT", "stage TEXT", "lane TEXT", "model TEXT", "input_tokens INTEGER", "output_tokens INTEGER",
           "cache_read_tokens INTEGER", "cache_write_tokens INTEGER", "started_at TEXT", "ended_at TEXT", "result TEXT",
           "read_bytes INTEGER", "PRIMARY KEY (task_uid, agent_id)"),
)

# One row per thing that waits on a person or on the session that runs the work: a task's wait, a need of a campaign or a
# fleet worker, a finished task's PR, a question a session asked itself, and later kinds. `source_key` says which thing
# it is, so that the same one keeps its row; `number` is the n of its name, A-n; `value` is what the list shows and what
# was sent for it. A closed row stays.
_SCHEMA_3 = (
    _table("asks", "uid TEXT PRIMARY KEY", "number INTEGER NOT NULL", "source_key TEXT NOT NULL", "source TEXT NOT NULL",
           "kind TEXT", "state TEXT NOT NULL", "task_uid TEXT", "wait_seq INTEGER", "asked_at TEXT NOT NULL",
           "closed_at TEXT", "value TEXT NOT NULL", "UNIQUE (machine_id, source_key)"),
    "CREATE INDEX asks_task ON asks (task_uid)",
)

# Schema 1 is not additive: it is the lowest schema a plugin must know to use a store at all. Every later one only adds.
MIGRATIONS = [Migration(1, _SCHEMA_1, False), Migration(2, _SCHEMA_2, True), Migration(3, _SCHEMA_3, True)]


class Table(NamedTuple):
    key: tuple  # the columns of its primary key
    unique: tuple = ()  # (columns, the column that is null in the rows it covers or None) of each other unique index


# every table that holds data of the store's users: `leases` lives only as long as its holders, and `schema_info`
# describes the file itself. In an order in which a row's references are there before it.
TABLES = {
    "machines": Table(("uid",)),
    "repos": Table(("uid",), ((("repo_key",), None),)),
    "checkouts": Table(("uid",), ((("machine_id", "path"), None),)),
    "tasks": Table(("uid",), ((("checkout_uid", "folder"), "replaced_at"),)),
    "task_items": Table(("task_uid", "kind", "item_key")),
    "events": Table(("task_uid", "position")),
    "agent_runs": Table(("task_uid", "agent_id")),
    "asks": Table(("uid",), ((("machine_id", "source_key"), None),)),
    "fleets": Table(("uid",), ((("machine_id", "name"), "replaced_at"),)),
    "campaigns": Table(("uid",), ((("machine_id", "label"), "replaced_at"),)),
    "campaign_nodes": Table(("campaign_uid", "node_key")),
    "attrs": Table(("owner_uid", "name")),
    "sessions": Table(("uid",)),
    "session_tasks": Table(("session_uid", "task_uid")),
    "procs": Table(("uid",)),
    "claims": Table(("uid",), ((("machine_id", "record", "claim_key"), None),)),
    "waits": Table(("uid",), ((("task_uid", "wait_seq"), None),)),
    "held_events": Table(("uid",), ((("machine_id", "position"), None),)),
    "digests": Table(("uid",), ((("machine_id", "scope"), None),)),
    "usage": Table(("uid",), ((("machine_id", "config_dir"), None),)),
    "worker_usd": Table(("uid",), ((("machine_id", "fleet_name"), None),)),
    "fleet_ledger": Table(("uid",), ((("machine_id", "position"), None),)),
    "watchers": Table(("uid",), ((("machine_id", "name"), None),)),
    "imports": Table(("uid",), ((("machine_id", "import_group"), None),)),
    "imported_files": Table(("uid",), ((("machine_id", "path"), None),)),
}


def columns(table):
    """The columns of a table as this plugin's schema has them."""
    return SqliteBackend._columns()[table]


class StoreError(tempo_os.Unreadable):
    """The store was refused or could not be read or written: never the same as one that is gone."""


class NotImported(StoreError):
    """Old control files are not imported into the store yet."""


class Damaged(StoreError):
    """The file is no store that can be read: only then may a new one take its place, the file moved aside."""


class Lost(StoreError):
    """The store the machine file names, or one that moved there, is not there."""


class Refused(Exception):
    """A move that may not be made. Nothing was changed."""


# The columns of the schema_info row that the store reads or a move needs, with the kinds SQLite may hold in each; None
# for a column that a write sets anew or counts on, whatever it holds.
_ROW = {"version": ("integer",), "min_plugin": ("integer",), "store_uid": ("text",), "copied_from": ("text", "null"),
        "moved_to": ("text", "null"), "machine_id": ("text",), "updated_at": None, "revision": None}


# the most problems the full check is asked for; with this many there may be more
_PROBLEMS = 100000


def _busy(error):
    """Whether SQLite failed because another process holds the file: that says nothing of damage."""
    return any(word in str(error) for word in ("locked", "busy"))


def _damaged(path, why):
    error = Damaged(f"{path}: the store is damaged or is no database ({why}): run `db new` to move it aside and start "
                    "an empty one, then `db load <export>` to bring an export back")
    error.why = why  # for a file that is not the store, where those commands are no way on
    return error


def shown(text):
    """A text that comes out of the store, as a line can show it: each character that cannot be printed as `?`. A space
    of any width and a joiner stay: a path differs from another by them, and they reorder nothing."""
    return "".join(c if c.isprintable() or c in "\u200c\u200d" or unicodedata.category(c) == "Zs" else "?"
                   for c in str(text))


def _check_place(path):
    """What is at a place. Walks the way to it from the top, each link followed, to the first thing that is missing, is
    no folder, or may not be entered or written, and refuses with what to do about it. Returns when a store can be used
    or made there."""
    def refused(why, way, here_only=""):
        error = StoreError(f"{path}: {why}: {way}{here_only}")
        error.told = f"{why}: {way}"  # for a place that is not the store's: `db load` and `db new` never act there
        return error

    made_again = " (a store that has to be made again takes `db load <export>`, or `db new` for an empty one)"

    def no_access(at):
        return refused(f"TEMPO may not write {at}, or may not read or enter it",
                       f"give read and write access to {at} and run the command again", made_again)

    def read_link(link):
        try:
            return os.readlink(link)
        except OSError as e:  # it went away, or something else took its name
            raise refused(f"{link} changed while it was read", "run the command again") from e

    def in_the_way(at, link):
        """The refusal for `at`, which is no folder. A database is never to be moved, and neither is what the way the
        machine file names leads through: there the machine file is what is wrong."""
        why = f"{link} is a link that leads to {at}, which" if link else at
        if _is_named(path):
            way = (f"correct state_db in {tempo_procs.machine_file()}, which names a place below it, or take state_db "
                   "out of it for the default place, and run the command again")
        elif _is_named(at) or os.path.lexists(f"{at}.making"):  # not opened: that would drop a lock held on it
            way = "it is a database, so leave it where it is"
        else:
            way = f"move {link or at} away and run the command again"
        kind = " but a file" if os.path.isfile(at) else ""
        return refused(f"{why} is no folder{kind}, so no store can be in it", way)

    # links: those whose own way the walk is still on, the innermost last, each with how much of `left` is not of it
    at, left, links, followed = Path(path.anchor), list(reversed(path.parts[1:])), [], 0
    while left:
        if at.is_dir():
            if not os.access(at, os.X_OK):
                raise no_access(at)
        elif os.path.lexists(at):
            error = in_the_way(at, links[-1][0] if links else None)
            error.file = at  # a move asks whether it is one of the store it moves
            raise error
        here = at / left.pop()
        while links and len(left) < links[-1][1]:
            del links[-1]
        linked = os.path.islink(here)
        if not os.path.lexists(here) or (linked and followed == 40):  # 40: links that lead round in a circle
            link = links[-1][0] if links else None
            if not link:
                if os.access(at, os.W_OK):
                    return  # the rest of the way can be made
                if not left:  # only the file is not there: with access, what a lost store is told applies
                    if _is_named(path):
                        raise refused(f"the store is not in {at}, and TEMPO may not write there",
                                      "an empty folder like this is often what is left of a disk that is not "
                                      f"connected: connect that disk first. Else give read and write access to {at}, "
                                      "and run the command again", made_again)
                    raise no_access(at)
            if link:
                why = f"{link} is a link to {read_link(link)}, where nothing can be found"
                way = "bring that back first, such as a disk that is not connected"
            else:
                why = f"{here} is not there, and TEMPO may not write {at} to make it"
                way = f"bring it back first, such as a disk that is not connected, or give write access to {at}"
            way, here_only = f"{way}, and run the command again", ""
            if link and os.access(link.parent, os.W_OK):
                way += ". Only when it is gone for good, remove the link and run the command again"
                here_only = ": where that says the store is gone, do as it says, and then `db load <export>` or `db new` works"
            elif _is_named(path):
                way += (f". Only when it is gone for good, take state_db out of {tempo_procs.machine_file()}: then "
                        "`db load <export>` or `db new` works")
            raise refused(why, way, here_only)
        if linked:
            links.append((here, len(left)))
            followed += 1
            to = Path(read_link(here))
            if to.is_absolute():
                at, to = Path(to.anchor), to.relative_to(to.anchor)
            left += reversed(to.parts)
        else:
            at = here
    if at.is_file() and not os.access(at, os.R_OK | os.W_OK):
        raise no_access(at)
    # TEMPO writes beside a link to the store, and SQLite beside the file it opens there
    for folder in (path.parent, at.parent) if at.is_file() else (path.parent,):
        if not os.access(folder, os.W_OK | os.X_OK):
            raise no_access(folder)


def _folder_away(path):
    """Whether `path` is the machine's named store and its folder is not there. The default place's ~/.tempo and the
    place under TEMPO_CACHE are made again instead."""
    cache = os.environ.get("TEMPO_CACHE")
    if not _is_named(path) or _in_home_folder(path) \
            or (cache and _same_place(path, Path(cache).expanduser() / "tempo.db")):
        return False
    try:
        os.stat(path.parent)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def refuse_missing_folder(location):
    """Refuse to make a store anew where the folder of the lost one is not there: its disk may come back."""
    path = _path(location)
    if _folder_away(path):
        raise _lost(path)


def _lost(path):
    if _folder_away(path):
        return Lost(f"{path}: the store is gone, and its folder {path.parent} is not there, as when a disk is not "
                    "connected: bring that back and run the command again. Only when it is gone for good, make that "
                    f"folder by hand, or take state_db out of {tempo_procs.machine_file()}: then `db load <export>` "
                    "brings an export back, or `db new` makes an empty store")
    return Lost(f"{path}: the store is gone: where the disk or folder it lies on is not there now, bring that back "
                "first. Else run `db load <export>` to bring an export back, or `db new` for an empty store")


# What says that the file is damaged, as the start of SQLite's text, and TEMPO's own words for it: SQLite's text quotes
# the file.
_DAMAGES = (("file is not a database", "it is no database"),
            ("database disk image is malformed", "a page of it is malformed"),
            ("malformed database schema", "the text of its tables is damaged"),
            ("unsupported file format", "unsupported file format"),
            ("Could not decode to UTF-8", "a text in it is no UTF-8"),
            ("no such column", "not a TEMPO store: no such column"),
            ("no such table", "a table of TEMPO is missing"))


def _failed(path, error):
    """The StoreError of an error of SQLite or of a text that cannot be decoded, and the one judge of which is damage."""
    said = str(error)
    why = next((ours for start, ours in _DAMAGES if said.startswith(start)), None)
    if isinstance(error, UnicodeDecodeError):  # also SQLite's own words about a damaged text, which quote its bytes
        why = "a text in it is no UTF-8"
    elif why is None and type(error) is sqlite3.DatabaseError:  # raised bare only for a file it cannot make sense of
        why = "SQLite cannot read it"
    if why:
        return _damaged(path, why)
    journal = f"{os.path.realpath(path)}-journal"  # SQLite looks beside the file a link leads to
    if os.path.lexists(journal) and said.startswith(("attempt to write a readonly", "disk I/O", "unable to open")):
        # TEMPO's stores keep none: a first write that was killed left it, or another database. Or it is this store's own,
        # when another program was killed in a change of it: then only that journal undoes the half of the change. Never
        # opened for writing here to be rid of it: SQLite would play one of another database into the store
        return StoreError(f"{path}: {shown(said)}: {journal} is in the way, a file that a killed command or another "
                          "database left. If another program was changing this store, open the store with that program "
                          "once and run the command again. Else, unless a store is in it, move it to another folder and "
                          "run the command again. Do not delete it but keep it: it may be needed to repair the store")
    return StoreError(f"{path}: {shown(said)}")


@contextlib.contextmanager
def _judged(path):
    """Around a use of a connection to the file, never around a caller's block: what SQLite or the decoding raises
    comes out as the store's error."""
    try:
        yield
    except (sqlite3.Error, UnicodeDecodeError) as e:
        raise _failed(path, e) from e


def _values(path, values):
    """The values as they are. A blob is damage: no table of TEMPO holds one."""
    if any(isinstance(value, bytes) for value in values):
        raise _damaged(path, "it holds a blob, which no table of TEMPO does")
    return values


def _quoted(table):
    """The name of a table as SQL takes it, whatever the file calls it."""
    return '"' + table.replace('"', '""') + '"'


def _is_place(text):
    """Whether a text can name the place of a store: an absolute path without a control character."""
    return os.path.isabs(text) and not any(unicodedata.category(c) == "Cc" for c in text)


class _Replaced(Exception):
    """The file at the path is not the one this open looked at: it starts again."""


def _path(location):
    return Path(os.path.abspath(os.path.expanduser(location)))


def _changing(path):
    return StoreError(f"{path}: the store file kept changing: run the command again")


def _same_place(a, b):
    return os.path.normcase(os.path.realpath(_path(a))) == os.path.normcase(os.path.realpath(_path(b)))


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


def _is_named(path):
    """Whether the machine file names this place as its store: one that is not there then is lost, not merely missing."""
    named = _read_machine_file().get("state_db")
    return isinstance(named, dict) and bool(named.get("location")) and _same_place(named["location"], path)


def _name_store(path, password_env=None):
    """Make `path` the store the machine file names. Every other key of the file stays."""
    _write_machine_file({**_read_machine_file(), "state_db": {**_settings(path), "password_env": password_env}})


def _write_machine_file(data):
    target = tempo_procs.machine_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        part.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tempo_os.replace(part, target)
    except OSError as e:
        raise StoreError(f"{target}: {e}") from e


def _follow_machine_file(old, new):
    """After a move, name `new` where the machine file still means `old`. A file that cannot be written now is corrected
    by a later open."""
    named = _read_machine_file().get("state_db")
    current = named.get("location") if isinstance(named, dict) else _default_location()
    if current and _same_place(current, old):
        with contextlib.suppress(StoreError):
            _name_store(new, named.get("password_env") if isinstance(named, dict) else None)


def _in_home_folder(path):
    return _same_place(path.parent, _default_location().parent)


def _make_folder(path):
    """The folder of a store at `path`. The home store's folder is made for its owner alone; one that is there keeps its
    mode."""
    folder = path.parent
    _check_place(path)
    if folder.is_dir():
        return
    folder.mkdir(parents=True, exist_ok=True)
    if _in_home_folder(path):
        os.chmod(folder, 0o700)


def _make_private(path):
    """The file of a database that is being made or adopted, for its owner alone: made empty when there is none, and one
    that is there gets mode 600, with its -wal and -shm. SQLite gives a new -wal and -shm the file's mode."""
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        if not tempo_os.WINDOWS:
            linked = [file for file in _sidecars(path) if os.path.islink(file)]  # what they point to is not ours
            for file in (path, *_sidecars(path)):
                if file not in linked:
                    with contextlib.suppress(FileNotFoundError):
                        os.chmod(file, 0o600)


def _ignore_store(path):
    """Keep a store in ~/.tempo out of git, also when the home folder is a repo. A .gitignore that is there stays. It
    is written under a name it ignores itself and linked into place whole, so a kill never leaves an empty one."""
    target = path.parent / ".gitignore"
    if not _in_home_folder(path) or os.path.lexists(target):
        return
    part = path.parent / f"tempo.db.ignore-{os.getpid()}-{threading.get_ident()}"
    try:
        try:
            with open(part, "w", encoding="utf-8", newline="\n") as f:
                f.write("/tempo.db*\n/.gitignore\n")
            _at("ignore-written")
            try:
                os.link(part, target)
            except FileExistsError:
                pass
            except OSError:  # a file system without hard links
                if not os.path.lexists(target):
                    os.rename(part, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(part)
    except OSError as e:
        raise StoreError(f"{target}: {e}") from e


# ---------- one maker at a place ----------

_making_held = threading.local()  # per thread: the real paths of the places this thread makes a store at


@contextlib.contextmanager
def _making(path, limit=30.0):
    """Hold the lock of `<store>.making`: whoever makes, sets aside or replaces the file at a place holds it, and looks at
    the place again under it. The lock file stays. An open of a finished store leaves it alone."""
    if not hasattr(_making_held, "places"):
        _making_held.places = set()
    key = os.path.realpath(path)
    if key in _making_held.places:
        yield
        return
    try:
        _make_folder(path)
        _ignore_store(path)
        fd = os.open(f"{path}.making", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        raise StoreError(f"{path}: {e}") from e
    with open(fd, "r+") as f:
        deadline, waiting = time.monotonic() + limit, False
        while True:
            try:
                tempo_os.lock(f, block=False)
                break
            except OSError as e:
                if not waiting:
                    waiting = True
                    _at("making-waits")
                if time.monotonic() >= deadline:
                    raise StoreError(f"{path}: another process is making or replacing the store here: run the command "
                                     "again when it has ended") from e
                time.sleep(0.02)
        _making_held.places.add(key)
        try:
            yield
        finally:
            _making_held.places.discard(key)


@contextlib.contextmanager
def _locked(backend):
    """Hold the lock of the place the store is at now, and give what `_current()` finds there under it. A place found
    before a lock is a first guess: it is looked for again under the lock, and another one starts over."""
    deadline, start = time.monotonic() + backend._limit, backend._path
    while True:
        backend._path = start  # both looks take the same way: a verdict may hang on how a place was reached
        backend._current()
        path = backend._path
        with _making(path, backend._limit):
            backend._path = start
            found = backend._current()
            if _same_place(backend._path, path):
                yield found
                return
        if time.monotonic() >= deadline:
            raise _changing(backend._path)


def _write_lock(path, limit, damaged=False):
    """A connection that holds SQLite's write lock of the file, or None when SQLite cannot make sense of the file, and
    for one that is judged `damaged` already when it cannot lock it. A store another process keeps writing is refused."""
    connection = None
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=limit, isolation_level=None)
        connection.execute("BEGIN IMMEDIATE")
        return connection
    except (sqlite3.Error, UnicodeDecodeError) as e:
        if connection is not None:
            connection.close()
        error = _failed(path, e)
        if isinstance(error, Damaged) or (damaged and not any(word in str(e) for word in ("locked", "busy"))):
            return None
        raise error from e


def _machines_default(path):
    """Whether this is the default place of the machine's own store: a store under TEMPO_CACHE is never that."""
    cache = os.environ.get("TEMPO_CACHE")
    return _same_place(path, _default_location()) \
        and not (cache and _same_place(path, Path(cache).expanduser() / "tempo.db"))


def _elsewhere(path):
    """The other place the machine file names when `path` is the default one, else None: no store is made there then."""
    if not _machines_default(path):
        return None
    named = _read_machine_file().get("state_db")
    location = named.get("location") if isinstance(named, dict) else None
    return _path(location) if location and not _same_place(location, path) else None


def _name_default(path):
    """Name the store at the default place in the machine file when it names none, so that one that goes missing is
    told from a machine that never had one. A store under TEMPO_CACHE is never named. Whether it was named now."""
    if not _machines_default(path) or _read_machine_file().get("state_db") is not None:
        return False
    _name_store(path)
    return True


def _unname():
    data = _read_machine_file()
    data.pop("state_db", None)
    _write_machine_file(data)


_BESIDE = ("-wal", "-shm", "-journal")


def _sidecars(path):
    """The files SQLite takes for its own beside a database. It plays a -journal it finds there into the database, also
    when that is left from another one."""
    return [Path(f"{path}{suffix}") for suffix in _BESIDE]


def _not_a_file(path):
    """Whether a folder or a link is at `path`: SQLite and TEMPO make none, and one may lead to a store."""
    return os.path.islink(path) or os.path.isdir(path)


# What SQLite and TEMPO name beside a store: after its name, nothing, the sidecars of the store, of its copy and of a
# store that is being built, the lock of a maker and the ignore file in the making
_KEPT = re.compile(r"(\.part|\.new-\d+)?(-wal|-shm|-journal)?|\.making|\.ignore-\d+-\d+")


def _folded(name):
    return unicodedata.normalize("NFC", str(name)).casefold()


def _same(a, b):
    """Whether two paths name one thing: by what is there, else by name, in any case."""
    with contextlib.suppress(OSError):
        if os.path.samefile(a, b):
            return True
    return _folded(os.path.realpath(a)) == _folded(os.path.realpath(b))


# why a name is refused that SQLite gives its own files beside a database
SQLITE_NAMES = "SQLite keeps names that end like that for itself"


def kept_by_sqlite(place):
    """Whether `place`, or what it is a link to, has a name SQLite takes for its own file beside a database, whether or
    not that database is there: it may be an old place of a store, which is opened again."""
    return any(_folded(os.path.basename(p)).endswith(_BESIDE) for p in (place, os.path.realpath(place)))


def _belongs(place, store):
    """Whether `place` is the store at `store` or a file that SQLite or TEMPO keeps for it, by name, in any case, or by
    the file that is there. SQLite keeps its own beside the file a link leads to, TEMPO its own also beside the link."""
    def same_file(a, b):
        with contextlib.suppress(OSError):
            return os.path.samefile(a, b)
        return False

    place = Path(os.path.realpath(place))
    for own in (Path(os.path.realpath(store)), _path(store)):
        name, kept = _folded(place.name), _folded(own.name)
        if name.startswith(kept) and _KEPT.fullmatch(name[len(kept):]) and _same(place.parent, own.parent):
            return True
        if any(same_file(place, f"{own}{end}") for end in ("", *_BESIDE, ".making", ".part")):
            return True
    return False


def _holds(folder, path):
    """Whether the file at `path` lies in the folder at `folder`, at any depth: moving the folder would move it."""
    return any(_same(folder, above) for above in (*Path(os.path.realpath(path)).parents, *_path(path).parents))


def machine_file_met(place):
    """What `place` has to do with the machine file, which leads to the store in use, or with a file TEMPO keeps beside
    it: None when nothing."""
    machine = tempo_procs.machine_file()
    for name in ("machine.json", "machine-id", "python.json"):
        file = machine if name == "machine.json" else machine.with_name(name)
        forms = (Path(os.path.realpath(file)), _path(file))
        if any(_same(place, form) for form in forms):
            return f"it is TEMPO's {name}"
        if _holds(place, file):
            return f"TEMPO's {name} lies in it"
        if any(_same(above, form) for above in Path(os.path.realpath(place)).parents for form in forms):
            return f"it lies below TEMPO's {name}"
    return None


def _remove(path):
    for file in (path, *_sidecars(path)):
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            os.remove(file)


def _free_name(path, word):
    """A new name for a file that is kept beside the store: <path>.<word>-<UTC time>."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name, n = f"{path}.{word}-{stamp}", 1
    while any(os.path.lexists(f"{name}{suffix}") for suffix in ("", *_BESIDE)):
        n += 1
        name = f"{path}.{word}-{stamp}-{n}"
    return name


def _refuse_beside(path):
    """Refuse a place with a folder or a link at a name SQLite uses beside it: another store may be in it."""
    met = next(filter(_not_a_file, _sidecars(path)), None)
    if met:
        raise StoreError(f"{met} is a folder or a link, and SQLite needs that name for a file of its own. TEMPO leaves "
                         "it alone: look at what is in it and, unless a store is in it, give it another name and run the "
                         "command again")


def _rename_aside(path):
    """Rename what is at `path`, with its -wal, -shm and -journal, and give the new name. Nothing is deleted."""
    _refuse_beside(path)
    name = _free_name(path, "broken")
    try:
        for suffix in ("", *_BESIDE):
            if os.path.lexists(f"{path}{suffix}"):
                os.rename(f"{path}{suffix}", f"{name}{suffix}")
    except OSError as e:
        raise StoreError(f"{path}: not moved aside: {e}") from e
    return name


def _files_of(name):
    """The files that are there under `name` and its -wal, -shm and -journal."""
    return [f"{name}{suffix}" for suffix in ("", *_BESIDE) if os.path.lexists(f"{name}{suffix}")]


def _unfinished_copy(part, uid):
    """Whether the file at `part` is the copy a killed move of the store with `uid` left: a store stamped as its copy,
    that has not moved on."""
    if os.path.islink(part) or not os.path.isfile(part):  # no move makes a link, and a pipe would hold the read up
        return False
    try:
        found = SqliteBackend(part)._inspect()
    except (OSError, StoreError):
        return False
    return found["copied_from"] == uid and not found["moved_to"]


def _clear_part(part, uid=None):
    """Make room at the name a store is copied or built under. What is there is removed only when it is surely TEMPO's
    own, the unfinished copy of the store with `uid`: anything else may be a person's file, and is moved aside. Gives
    the new names of what was moved."""
    if not any(os.path.lexists(file) for file in (part, *_sidecars(part))):
        return []
    if _not_a_file(part):
        raise StoreError(f"{part} is a folder or a link, and a store is built under that name. TEMPO leaves it alone: "
                         "run the command again")
    if uid and _unfinished_copy(part, uid):
        _remove(part)
        return []
    return _files_of(_rename_aside(part))


def set_aside(location, limit=30.0):
    """Rename a damaged store and give its new name, or None when there is no file by now. It is judged again under the
    lock of the place: one that is readable by now raises Refused."""
    backend = SqliteBackend(location, limit)
    _at("aside")
    with _locked(backend) as found:  # the verdict of the way there, then of every page
        if found is None or isinstance(found, Lost):
            return None
        if not isinstance(found, Damaged):
            try:
                backend._check()
            except Damaged:
                pass
            else:
                raise Refused(f"{backend._path}: there is a readable store here by now")
        _at("aside-judged")
        # held over the renames where SQLite can still lock the file. Not on Windows: an open file cannot be renamed
        # there, and the close would move a -wal into the file that is only to be renamed
        # a folder, a pipe or a link to one has no lock to take
        connection = None if tempo_os.WINDOWS or not os.path.isfile(backend._path) \
            else _write_lock(backend._path, limit, damaged=True)
        try:
            return _rename_aside(backend._path)
        finally:
            if connection is not None:
                connection.close()


def _flush_folder(folder):
    if os.name == "nt":  # a folder cannot be flushed there
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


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
        with _judged(self._path), self._guard(self._connection), \
                contextlib.closing(self._connection.execute(sql, args)) as cursor:
            return result(cursor)

    def _row_dict(self, row):
        _values(self._path, tuple(row))
        return dict(row)

    def one(self, sql, args=()):
        def first(cursor):
            row = cursor.fetchone()
            return None if row is None else self._row_dict(row)

        return self._do(sql, args, first)

    def all(self, sql, args=()):
        return self._do(sql, args, lambda cursor: [self._row_dict(row) for row in cursor.fetchall()])

    def run(self, sql, args=()):
        return self._do(sql, args, lambda cursor: cursor.rowcount)


_held = threading.local()  # per thread: {real path: (connection, writing)} of the open outer transactions


class SqliteBackend(Backend):
    """The store in a SQLite file, in WAL mode. Each outer transaction has a short-lived connection of its own, and a
    block inside another one of the same thread joins it. The schema numbers are checked at each open, before anything
    is written, and no open goes past a SQLite with the WAL-reset bug."""

    def __init__(self, location, limit=30.0):
        self._path = _path(location)
        self._limit = limit
        self._part = False  # a file that is being built: its maker settles it once it is in place
        self._scratch = False  # a store thrown away after one use: nothing about this machine is recorded for it
        self._identity = None  # (device, inode) of the file the last open looked at
        self._refuse_affected()

    def read(self):
        return self._transaction(writing=False)

    def write(self):
        return self._transaction(writing=True)

    def version(self):
        found = self._follow()
        return found[0] if found else 0

    def min_plugin(self):
        found = self._follow()
        return found[1] if found else 0

    def migrate(self):
        self._connect(writing=True).close()

    def status(self):
        found = self._follow()
        try:
            wal_size = os.path.getsize(f"{self._path}-wal")  # before our own connection, whose close empties it
        except OSError:
            wal_size = 0
        if found:
            self._check()
            tempo_python.note_running()
        version, min_plugin, journal_mode = found[:3] if found else (0, 0, None)
        return {"location": str(self._path), "exists": found is not None, "version": version, "min_plugin": min_plugin,
                "journal_mode": journal_mode, "interpreter": sys.executable, "sqlite": sqlite3.sqlite_version,
                "wal_size": wal_size}

    def copy_to(self, location):
        if self._follow() is None:
            raise StoreError(f"{self._path}: there is no store to copy")
        target = _path(location)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError as e:
            raise StoreError(f"{self._path}: not copied to {target}: {e}") from e
        done = False
        try:
            # connections of their own: a backup cannot read through one that holds a write transaction
            with _judged(f"{self._path}: not copied to {target}"), \
                    contextlib.closing(self._connect(writing=False)) as source, \
                    contextlib.closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True,
                                                       timeout=self._limit)) as copy:
                copy.execute("PRAGMA synchronous=FULL")
                copy.execute("PRAGMA foreign_keys=ON")
                source.backup(copy)
            done = True
        finally:
            if not done:  # only what this call made
                for suffix in ("", *_BESIDE):
                    with contextlib.suppress(OSError):
                        os.remove(f"{target}{suffix}")

    @staticmethod
    def _columns():
        """{table: its columns} of this plugin's schema."""
        with contextlib.closing(sqlite3.connect(":memory:")) as con:
            for migration in MIGRATIONS:
                if migration.version <= SCHEMA:
                    for statement in migration.sql:
                        con.execute(statement)
            tables = [row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            return {table: tuple(c[0] for c in con.execute(f"SELECT * FROM {table} LIMIT 0").description)
                    for table in tables}

    def _tables(self, connection):
        found = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return sorted(_values(self._path, [row[0] for row in found]))

    def _check_copy(self, location):
        """Refuse a copy that is damaged or differs from this store in a table, one this plugin does not know
        included."""
        copy = SqliteBackend(location, self._limit)
        copy._check()
        with _judged(location), self._open_file() as mine, copy._open_file() as theirs:
            same = self._tables(mine) == copy._tables(theirs)
            for table in self._tables(mine) if same else ():
                query = f"SELECT * FROM {_quoted(table)}"
                same = same and sorted(map(repr, mine.execute(query))) == sorted(map(repr, theirs.execute(query)))
        if not same:
            raise StoreError(f"{location}: the copy differs from {self._path}")

    def _inspect(self):
        """What a move needs of a file that is where the store should go: its `copied_from` and `moved_to`, and
        whether it holds rows of its users."""
        with _judged(self._path), self._open_file() as con:
            row = self._row(con)
            if row is None:
                return {"tables": False, "copied_from": None, "moved_to": None, "rows": False}
            rows = any(con.execute(f"SELECT 1 FROM {_quoted(table)} LIMIT 1").fetchone() for table in self._tables(con)
                       if table not in ("schema_info", "machines", "leases"))
        return {"tables": True, "copied_from": row["copied_from"], "moved_to": row["moved_to"], "rows": rows}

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

    def _row(self, connection):
        """The schema_info row of an open database as {column: value}, None when the database holds nothing. It is judged
        here, whole, before anything trusts it: a database that is no store, or whose row the store cannot use, is
        Damaged. A store that needs a newer plugin is refused, also when it has other columns."""
        tables = self._tables(connection)
        if not tables:
            return None
        if "schema_info" not in tables:
            raise _damaged(self._path, "not a TEMPO store")

        def held(column):
            """(kind, value) of one column. Text is read as its bytes, so that one that is no UTF-8 is told apart."""
            found = connection.execute(f"SELECT typeof({column}), CAST({column} AS BLOB) FROM schema_info "
                                       "WHERE id = 1").fetchone()
            if found is None:
                raise _damaged(self._path, "not a TEMPO store")
            kind, value = found[0], found[1]
            try:
                if kind == "text":
                    value = value.decode("utf-8")
                elif kind == "integer":
                    value = int(value)
            except ValueError as e:
                raise _damaged(self._path, f"{column} of schema_info cannot be read") from e
            return kind, value

        kind, needed = held("min_plugin")
        if kind == "integer" and needed > SCHEMA:
            raise StoreError(f"{self._path}: this store needs schema {needed} or later and this TEMPO knows schema "
                             f"{SCHEMA}: update TEMPO")
        row = {}
        for column, kinds in _ROW.items():
            kind, value = held(column)
            if (kinds and kind not in kinds) or (kind == "integer" and kinds == ("integer",) and value < 1) \
                    or (column == "copied_from" and kind == "text" and "\0" in value) \
                    or (column == "moved_to" and kind == "text" and not _is_place(value)):
                raise _damaged(self._path, f"{column} of schema_info holds no value TEMPO writes there")
            row[column] = value
        return row

    def _open_file(self):
        """A connection to the file that only reads. Apple's SQLite cannot open a WAL store read-only when no -wal lies
        beside it: that one is opened for writing, with every change refused. With no -wal, closing it moves nothing into
        the file. Never with a -journal there, which a writing open would play into the file."""
        def connect(mode):
            return sqlite3.connect(f"{self._path.as_uri()}?mode={mode}", uri=True, timeout=self._limit,
                                   isolation_level=None)

        connection = connect("ro")
        try:
            connection.execute("PRAGMA schema_version")
        except sqlite3.Error as e:
            real = os.path.realpath(self._path)  # SQLite looks beside the file a link leads to
            if str(e).startswith("unable to open") \
                    and not any(os.path.lexists(f"{real}{suffix}") for suffix in ("-wal", "-journal")):
                connection.close()
                connection = connect("rw")
                connection.execute("PRAGMA query_only=ON")
            # any other error: the caller's own query meets it again and judges it
        return contextlib.closing(connection)

    def _peek(self):
        """(version, min_plugin, journal mode, moved_to) of the file, None when there is none. It reads through a
        read-only connection, so that a refused store keeps every byte: closing a writing one would move the WAL into
        the file. A store that is lost, damaged or in a place TEMPO may not write is refused."""
        self._refuse_affected()
        try:
            try:
                found = os.stat(self._path)
            except (FileNotFoundError, NotADirectoryError):
                # a link may only be out of reach. Else looked at again: a store is named once it is made, so one made
                # just now is not lost
                if not os.path.islink(self._path) and not _is_named(self._path):
                    return None
                found = os.stat(self._path)
        except OSError as e:
            _check_place(self._path)  # first: neither way back makes a store in a place it refuses
            if isinstance(e, (FileNotFoundError, NotADirectoryError)):
                raise _lost(self._path) from e
            raise StoreError(f"{self._path}: {e}") from e
        self._identity = (found.st_dev, found.st_ino)
        if not stat.S_ISREG(found.st_mode):
            raise _damaged(self._path, "it is not a file")
        _check_place(self._path)
        _refuse_beside(Path(os.path.realpath(self._path)))  # first: SQLite's own error says nothing about it
        with _judged(self._path), self._open_file() as con:
            con.execute("BEGIN")
            row = self._row(con)
            if row is None and _is_named(self._path):
                con.execute("COMMIT")
                con.execute("BEGIN")  # again, for the same reason: what is named has been committed
                row = self._row(con)
                if row is None:
                    raise _damaged(self._path, "it holds nothing")
            version, min_plugin, moved = (row["version"], row["min_plugin"], row["moved_to"]) if row else (0, 0, None)
            return version, min_plugin, con.execute("PRAGMA journal_mode").fetchone()[0], moved

    def _follow(self):
        """_peek() of the store in use: a store that moved sends every open to its new place. The machine file is
        corrected only once the chain has ended at a finished store. One that ends anywhere else is damage of the file
        it started from."""
        found, start = self._peek(), self._path
        passed, seen = [], {start}
        while found and found[3]:
            old, self._path, moved = self._path, _path(found[3]), found[3]
            found = None
            if self._path not in seen:
                seen.add(self._path)
                with contextlib.suppress(Lost, Damaged):
                    found = self._peek()
            if not (found and found[0]):
                self._path = start
                who = "it says it" if old == start else f"it says it moved to {old}, and that file says it"
                error = _damaged(start, f"{who} moved to {moved}, where no store can be read: put the store back there "
                                        "first if you can")
                error.moved_from = start
                raise error
            passed.append(old)
        if found and found[0] and not self._part:  # a finished store: a read goes on when it cannot be named
            with contextlib.suppress(StoreError):
                for old in passed:
                    _follow_machine_file(old, self._path)
                _name_default(self._path)
        return found

    def _current(self):
        """The place in use now: the end of the chain of moved stores and, with nothing or no tables there, the place the
        machine file names. Gives what _peek() gives there, None, or a Lost or Damaged as a value."""
        try:
            found = self._follow()
            if found is None or not found[0]:
                other = _elsewhere(self._path)
                if other:
                    self._path = other
                    found = self._follow()
        except (Lost, Damaged) as e:
            return e
        return found

    def _where_it_is(self):
        """What _peek() gives for the store in use, found without a write: a moved store is followed, and nothing is
        named or corrected. None when there is no store."""
        part, self._part = self._part, True
        try:
            found = self._current()
        finally:
            self._part = part
        if isinstance(found, Exception):
            raise found
        if found is None or not found[0]:
            return None
        if found[0] > SCHEMA:
            raise StoreError(f"{self._path}: the store is at schema {found[0]} and this TEMPO knows schema {SCHEMA}: "
                             "update TEMPO")
        return found

    def salvage(self):
        """The rows of each table of TABLES that can be read, in the order of the table's key, and what was left out,
        each {"table", "key", "why"}; `key` is None for an unknown number of rows. The file is opened for reading
        only."""
        found = self._where_it_is()
        if found is None:
            raise StoreError(f"{self._path}: there is no store to read")
        current = found[0] >= SCHEMA  # an older store lacks what a later migration adds: that is no loss
        rows, left = {table: [] for table in TABLES}, []
        with _judged(self._path), self._open_file() as con:
            con.execute("BEGIN")
            self._row(con)
            present = set(self._tables(con))
            for table in TABLES:
                if table not in present:
                    if current:
                        left.append({"table": table, "key": None, "why": "the table is not there"})
                    continue
                named = [column[0] for column in con.execute(f"SELECT * FROM {table} LIMIT 0").description]
                if current and set(columns(table)) - set(named):
                    left.append({"table": table, "key": None, "why": "a column of it is not there"})
                    continue
                self._salvage_table(con, table, [c for c in columns(table) if c in named], rows[table], left)
            self._unknown_losses(con, left)
        self._leave_out_referring(rows, left)
        return rows, left

    def _unknown_losses(self, con, left):
        """SQLite can read a damaged page as sound, with fewer rows. So `left` gets an unknown number of rows, unless
        each problem of the full check is surely one of an index. It names the tables the check tells of."""
        def doubt(tables):
            known = {entry["table"] for entry in left if entry["key"] is None}
            if not (tables or known):
                tables = ["the store"]
            left.extend({"table": table, "key": None, "why": "the full check found damage that may have cost rows"}
                        for table in dict.fromkeys(tables) if table not in known)

        try:
            said = [str(row[0]) for row in con.execute(f"PRAGMA integrity_check({_PROBLEMS})")]
            if said == ["ok"]:
                return
            found = con.execute("SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master").fetchall()
        except (sqlite3.Error, UnicodeDecodeError) as e:
            if _busy(e):
                raise
            return doubt([])
        indexes = {name: (table, sql) for kind, name, table, _, sql in found if kind == "index"}
        roots = {root: table for _, _, table, root, _ in found if root}
        lines = [line for text in said for line in text.split("\n") if line and not line.startswith("*** ")]
        sure, told, whole = len(said) < _PROBLEMS, [], {}
        for line in lines:
            index = re.fullmatch(r"(?:row \d+ missing from|wrong # of entries in|non-unique entry in) index (.+)", line)
            if index and index[1] in indexes:
                table, sql = indexes[index[1]]
                if index[1] not in whole:
                    whole[index[1]] = self._gives_all_of(con, table, index[1], sql)
                if not whole[index[1]]:
                    sure = False
                    told.append(table)
                continue
            sure = False
            root = re.search(r"\b[Tt]ree (?:page )?(\d+) ", line)
            column = re.fullmatch(r"(?:NULL value in|CHECK constraint failed in) (\w+)(?:\.\w+)?", line)
            if root and int(root[1]) in roots:
                told.append(roots[int(root[1])])
            elif column:
                told.append(column[1])
        if not sure:
            doubt(told)

    @staticmethod
    def _gives_all_of(con, table, index, sql):
        """Whether the table itself gives every row that the index holds; False when that cannot be told."""
        _, partial, where = (sql or "").partition(" WHERE ")
        try:
            held = con.execute(f"SELECT rowid FROM {_quoted(table)} INDEXED BY {_quoted(index)}{partial}{where}")
            held = {row[0] for row in held}
            return held <= {row[0] for row in con.execute(f"SELECT rowid FROM {_quoted(table)} NOT INDEXED")}
        except (sqlite3.Error, UnicodeDecodeError) as e:
            if _busy(e):
                raise
            return False

    def _salvage_table(self, con, table, names, rows, left):
        """Read one table in its own order, without an index, and go on behind a page that cannot be read."""
        # a text comes as its bytes, so that one that is no UTF-8 costs its own row and no other
        asked = ", ".join(f"typeof({c}), CASE typeof({c}) WHEN 'text' THEN CAST({c} AS BLOB) ELSE {c} END"
                          for c in names)
        # one row for each statement: a statement that goes on reads ahead, and what fails there would take the row
        # before it along
        query = f"SELECT rowid, {asked} FROM {table} NOT INDEXED WHERE rowid >= ? ORDER BY rowid LIMIT 1"
        at, unread = -2 ** 63, False
        while at is not None:
            try:
                found = con.execute(query, (at,)).fetchone()
                if found is None:
                    break
                if found[0] < at:  # a damaged page can give what was read already
                    raise sqlite3.DatabaseError("a row out of its order")
                row, why = self._decoded(names, found[1:])
                row = {**dict.fromkeys(columns(table)), **row}
                if why:
                    key = "/".join(str(row[c]) for c in TABLES[table].key)
                    left.append({"table": table, "key": key, "why": why})
                else:
                    rows.append(row)
                if found[0] == 2 ** 63 - 1:
                    break
                at = found[0] + 1
            except (sqlite3.Error, UnicodeDecodeError) as e:
                if _busy(e):
                    raise
                unread, at = True, self._behind(con, table, max(at, 0))
        if unread:
            left.append({"table": table, "key": None, "why": "a page of it cannot be read"})
        rows.sort(key=lambda row: [(row[c] is not None, isinstance(row[c], str), 0 if row[c] is None else row[c])
                                   for c in TABLES[table].key])

    @staticmethod
    def _decoded(names, found):
        """One row from its (kind, value) pairs, and why it cannot be kept, or None."""
        row, why = {}, None
        for name, kind, value in zip(names, found[::2], found[1::2]):
            if kind == "blob":
                why = why or f"{name} holds a blob"
                value = value.decode("utf-8", "replace")
            elif kind == "text":
                try:
                    value = value.decode("utf-8")
                except UnicodeDecodeError:
                    why = why or f"{name} holds a text that is no UTF-8"
                    value = value.decode("utf-8", "replace")
            row[name] = value
        return row, why

    @staticmethod
    def _behind(con, table, bad):
        """The first rowid after `bad` from which SQLite reads on, None when there is none."""
        def reads(at):
            try:
                found = con.execute(f"SELECT rowid FROM {table} NOT INDEXED WHERE rowid >= ? ORDER BY rowid LIMIT 1",
                                    (at,)).fetchone()
            except (sqlite3.Error, UnicodeDecodeError) as e:
                if _busy(e):
                    raise
                return False
            return found is None or found[0] >= at

        at, step = bad, 1
        for tries in itertools.count():
            at += step
            if at >= 2 ** 63:
                return None
            if reads(at):
                break
            if tries >= 10000:  # far more rows than a page holds: go on in wider steps
                step *= 2
        low = at - step
        while at - low > 1:
            middle = (low + at) // 2
            if reads(middle):
                at = middle
            else:
                low = middle
        return at

    @staticmethod
    def _references():
        """{table: [(column, the table it refers to, the column there)]} of this plugin's schema."""
        with contextlib.closing(sqlite3.connect(":memory:")) as con:
            for migration in MIGRATIONS:
                if migration.version <= SCHEMA:
                    for statement in migration.sql:
                        con.execute(statement)
            return {table: [(row[3], row[2], row[4]) for row in con.execute(f"PRAGMA foreign_key_list({table})")]
                    for table in TABLES}

    def _leave_out_referring(self, rows, left):
        """Leave out each row that refers to one that is left out: by a foreign key, or as the owner of an attribute."""
        def leave_out(table, keep, why):
            for row in rows[table]:
                if not keep(row):
                    key = "/".join(str(row[c]) for c in TABLES[table].key)
                    left.append({"table": table, "key": key, "why": why})
            rows[table] = [row for row in rows[table] if keep(row)]

        references = self._references()
        for table in TABLES:  # a row's references come before it
            for column, parent, target in references[table]:
                there = {row[target] for row in rows[parent]}
                leave_out(table, lambda row: row[column] in there, f"its {parent} row is not in the file")
        owners = [table for table, spec in TABLES.items() if spec.key == ("uid",)]
        there = {row["uid"] for table in owners for row in rows[table]}
        lost = {entry["key"] for entry in left if entry["table"] in owners}
        # with an unknown number of rows lost, an owner that is not there may be one of them
        leave_out("attrs", lambda row: row["owner_uid"] in there
                  or not (row["owner_uid"] in lost or None in lost), "its owner is not in the file")

    def _check(self):
        """Read everything a later command could meet: every page and index, the tables and columns of this schema by
        name, and every value of every table as text. An ordinary open does not: a command that reads other rows goes
        on."""
        with _judged(self._path), self._open_file() as con:
            con.execute("BEGIN")
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise _damaged(self._path, "its full check failed")
            row, tables = self._row(con), self._tables(con)
            if row and row["version"] >= SCHEMA:
                for table, columns in self._columns().items():
                    if table not in tables:
                        raise _damaged(self._path, "a table of TEMPO is missing")
                    named = con.execute(f"SELECT * FROM {_quoted(table)} LIMIT 0").description
                    if set(columns) - {column[0] for column in named}:
                        raise _damaged(self._path, "a column of TEMPO is missing")
            for table in ["sqlite_master", *tables]:
                for values in con.execute(f"SELECT * FROM {_quoted(table)}"):
                    if not table.startswith("sqlite_"):
                        _values(self._path, values)

    def _connect(self, writing):
        """A connection to a store of this plugin's schema or a newer compatible one. Only a write makes the file: a
        read of a missing store gets an empty one in memory. An open that makes the store holds the lock of the place."""
        deadline = time.monotonic() + self._limit
        while True:
            found = self._follow()
            _at("peeked")
            other = _elsewhere(self._path) if found is None and not self._part else None
            if other:  # nothing here and the machine's store is elsewhere: go to it, with no lock of a place to take
                self._path = other
                continue
            try:
                if self._part or (found is None and not writing) or (found and found[0]):
                    return self._open(writing, found)
                with _locked(self) as found:
                    if isinstance(found, Exception):
                        raise found
                    return self._open(writing, found)
            except _Replaced:
                if time.monotonic() >= deadline:
                    raise _changing(self._path)

    def _open(self, writing, found):
        """The connection of _connect, for what _follow() found."""
        missing = found is None and not writing
        first = not self._part and not missing and (found is None or not found[0])
        connection = None
        try:
            if found is None and writing:
                if self._part:
                    _make_folder(self._path)
                elif any(os.path.lexists(file) for file in _sidecars(self._path)):
                    _rename_aside(self._path)  # left by a lost store: SQLite would take them for the new file's own
            if first or (found is None and writing):  # a file that was there, without tables, too
                _make_private(self._path)
                made = os.stat(self._path)
                self._identity = (made.st_dev, made.st_ino)
                if first:
                    _at("first-file")
            connection = sqlite3.connect(":memory:" if missing else self._path.as_uri() + "?mode=rw", uri=True,
                                         timeout=self._limit, isolation_level=None)
            connection.row_factory = sqlite3.Row
            if not missing:
                self._use_wal(connection)
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
            if found is None or found[0] < SCHEMA:
                self._migrate(connection, missing)  # the schema alone: no row of a person before the store is named
            if not missing and not self._part:
                if first:
                    _at("first-schema")
                try:
                    named = _name_default(self._path)
                except StoreError:
                    if writing:  # no row is committed to a default store that the machine file does not name
                        raise
                else:
                    if first and named:
                        _at("first-named")
            if not missing and not self._scratch:
                tempo_python.note_running()
            return connection
        except BaseException as e:
            if connection is not None:
                connection.close()
            if isinstance(e, (sqlite3.Error, UnicodeDecodeError)):
                if not missing and not os.path.lexists(self._path):
                    raise _Replaced from e  # it went away: mode=rw makes no file in its place
                raise _failed(self._path, e) from e
            if isinstance(e, OSError):
                raise StoreError(f"{self._path}: {e}") from e
            raise

    def _same_file(self):
        """Asked once SQLite's write lock is held: the path still names the file this open looked at. With os.stat alone:
        to open and close the file a second time would drop SQLite's locks."""
        try:
            found = os.stat(self._path)
        except OSError as e:
            raise _Replaced from e
        if (found.st_dev, found.st_ino) != self._identity:
            raise _Replaced

    def _use_wal(self, connection):
        deadline = time.monotonic() + self._limit
        while True:
            try:
                mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                break
            except (sqlite3.OperationalError, UnicodeDecodeError) as e:  # the change of mode does not wait by itself
                if not any(word in str(e) for word in ("locked", "busy")) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        if mode != "wal":
            raise StoreError(f"{self._path}: WAL mode cannot be turned on here")

    def _migrate(self, connection, in_memory):
        connection.execute("BEGIN IMMEDIATE")  # the caller closes the connection on a failure, which rolls back
        if not in_memory:
            self._same_file()
        row = self._row(connection)  # another process may have migrated by now
        version, min_plugin = (row["version"], row["min_plugin"]) if row else (0, 0)
        missing = [m for m in MIGRATIONS if version < m.version <= SCHEMA]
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
                                   (uuid.uuid4().hex, "" if in_memory else
                                    uuid.uuid4().hex if self._scratch else machine_id(), now))
            connection.execute("UPDATE schema_info SET version = ?, min_plugin = ?, updated_at = ?, "
                               "revision = revision + 1 WHERE id = 1", (missing[-1].version, min_plugin, now))
        connection.execute("COMMIT")

    @contextlib.contextmanager
    def _transaction(self, writing):
        self._refuse_affected()
        if not hasattr(_held, "open"):
            _held.open = {}
        deadline, again = time.monotonic() + self._limit, False
        while True:
            if again and time.monotonic() >= deadline:
                raise _changing(self._path)
            again = True
            self._follow()  # first: the block that is joined is the one of the store in use
            key = os.path.realpath(self._path)
            if key in _held.open:
                connection, outer_writes = _held.open[key]
                if writing and not outer_writes:
                    raise StoreError(f"{self._path}: a write cannot start inside a read")
                with self._joined(connection, writing) as handle:
                    yield handle
                return
            path = self._path
            connection = self._connect(writing)
            if self._path != path:  # it went on to another place: the block is that one's
                key = os.path.realpath(self._path)
                if key in _held.open:
                    connection.close()  # this thread holds that one: the next round joins it
                    continue
            if writing:
                _at("connected")
            try:
                with _judged(self._path):
                    connection.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
                    if writing:
                        self._same_file()  # a write goes to the file that is in place
                    row = self._row(connection)  # fixes the read snapshot, and refuses a store upgraded meanwhile
                if row is None:
                    raise _damaged(self._path, "it holds nothing")
                moved = row["moved_to"]
            except _Replaced:
                connection.close()
                continue
            except BaseException:
                connection.close()
                raise
            if not moved:
                break
            connection.close()  # it moved while this open waited for it
        try:
            handle = self._handle(connection, writing)
            _held.open[key] = connection, writing
            try:
                yield handle
            finally:
                handle._connection = None
                del _held.open[key]
            if not connection.in_transaction:
                raise StoreError(f"{self._path}: SQLite dropped the transaction, nothing is written")
            with _judged(self._path):
                connection.execute("COMMIT")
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


def header(store):
    """`location` and `exists` of the store in use and, of one that is there, its `version` and `machine_id`: read as
    salvage() reads, also from a damaged store."""
    if store._where_it_is() is None:
        return {"location": str(store._path), "exists": False}
    with _judged(store._path), store._open_file() as con:
        row = store._row(con)
    return {"location": str(store._path), "exists": True, "version": row["version"], "machine_id": row["machine_id"]}


def damage(store):
    """Why the full check refuses the store as damaged, None when it does not."""
    try:
        store._check()
    except Damaged as e:
        return e.why
    return None


def open_scratch(location, limit=30.0):
    """The backend of a store that is thrown away after one use, at `location` in a folder of its own: it takes no lock
    of a place, names no store, and records neither a Python nor a machine id."""
    backend = SqliteBackend(location, limit)
    backend._part = backend._scratch = True
    return backend


def snapshot(target):
    """Copy the active store to `target`, rows still in its -wal file included, for a look that changes nothing: the
    source is opened for reading only, and it is never migrated, written or corrected, and neither is the machine file.
    It also copies from a plugin checkout. False when no store was ever made. StoreError for one that is lost, damaged,
    needs a newer plugin or cannot be opened on this SQLite."""
    cache = os.environ.get("TEMPO_CACHE")
    settings = _settings(Path(cache).expanduser() / "tempo.db") if cache else _machine_store()
    store = open_backend(settings)
    store._part = True  # follow a moved store, and correct nothing
    found = store._current()
    if isinstance(found, Exception):
        raise found
    if found is None or not found[0]:
        return False
    target = Path(target)
    try:
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError as e:
        raise StoreError(f"{target}: {e}") from e
    with _judged(store._path), store._open_file() as source, \
            contextlib.closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True)) as copy:
        source.backup(copy)
    return True


# ---------- making and moving the store ----------

def make(settings, fill=None):
    """Make an empty store where there is none, and give its path. `fill(handle)` writes into it before it is in place:
    when it raises, nothing is made. A file that is at the place by the time it is put there is left alone, with its -wal
    and -shm. A -wal, -shm or -journal with no file beside it is moved aside first."""
    backend = open_backend(settings)
    backend._current()
    path = backend._path
    part, ours = Path(f"{path}.new-{os.getpid()}"), False
    try:
        _make_folder(path)
        _ignore_store(path)  # before any file of the store, the built one included
        _clear_part(part)
        ours = True
        new = open_backend({**settings, "location": str(part)})
        new._part = True
        with new.write() as db:
            if fill:
                fill(db)
        _at("make-built")
        with _making(path, backend._limit):
            backend._current()
            if not _same_place(backend._path, path):
                raise StoreError(f"{path}: the machine's store is at {backend._path} by now: run the command again")
            if os.path.lexists(path):
                raise StoreError(f"{path}: a store was made here meanwhile")
            _complete(part)
            if any(os.path.lexists(file) for file in _sidecars(path)):
                _rename_aside(path)  # SQLite would take them for the new file's own
            _put_in_place(part, path)
    except OSError as e:
        raise StoreError(f"{path}: not made: {e}") from e
    finally:
        if ours:
            _remove(part)
    return str(path)


def _complete(part):
    """Refuse a built file whose rows are partly in a -wal beside it: putting the file alone in place would lose them."""
    wal = f"{part}-wal"
    if os.path.lexists(wal) and os.path.getsize(wal):
        raise StoreError(f"{wal}: the built store is not complete, so it is not put in place")


def _put_in_place(part, path):
    """Name the built store and link it into its place, under the lock of the place."""
    # named before it is in place, because it may hold rows already: a kill in between leaves a store that is lost,
    # which the same command makes again
    named = _name_default(path)
    _at("make-named")
    try:
        try:
            os.link(part, path)  # unlike a rename, it never replaces a file that another process made meanwhile
        except FileExistsError:
            raise StoreError(f"{path}: a store was made here meanwhile")
        except OSError:  # a file system without hard links
            if os.path.lexists(path):
                raise StoreError(f"{path}: a store was made here meanwhile")
            os.rename(part, path)
    except BaseException:
        if named and not os.path.lexists(path):
            _unname()
        raise
    _at("make-placed")
    _flush_folder(path.parent)


def _at(point):
    """A step of a move, of a first write or of `make` is done. The tests of a kill end the process here."""


def _printable(line):
    """A command line for a POSIX shell with each character that cannot be printed, which only a word in single quotes
    holds, as a `printf` of its bytes: sh, zsh, dash and fish read the same word back."""
    def octal(c):
        return "".join(f"\\{byte:03o}" for byte in os.fsencode(c))
    # a line break stays: the quotes hold it, and "$(...)" would drop it
    return "".join(c if c.isprintable() or c == "\n" else f"'\"$(printf '{octal(c)}')\"'" for c in line)


def _way_back(renames, again):
    """How to get the target out of the way and run the move again, as a person can paste it into the shell of this
    platform: `renames` are (from, to) paths, `again` is the command's words. No line needs another, so none are joined."""
    blocks = []
    for shell, run_again in tempo_os.command_lines(list(again)):
        if shell == "PowerShell":
            words = [["Move-Item", "-LiteralPath", a, "-Destination", b] for a, b in renames]
        else:
            words = [["move" if shell == "cmd.exe" else "mv", a, b] for a, b in renames]
        lines = [f"  {dict(tempo_os.command_lines(w))[shell]}" for w in words]
        if shell == "POSIX":
            lines, run_again = [_printable(line) for line in lines], _printable(run_again)
        title = "Rename it:" if shell == "POSIX" else f"In {shell}, rename it:"
        blocks += [title, *lines, "and run the same command again:", f"  {run_again}"]
    return "\n".join(blocks)


# the end of a refusal of the target of a move: `db new` and `db load` act on the machine's store, never on the target
_OTHER_PLACE = ("Move it away or put that right, or name another place in state.db.location, and run the same command "
                "again")


def _check_target(target, source, uid, again):
    """Refuse a place a move may not take. A file that is replaced there is an unfinished copy of this store, or a store
    with nothing in it."""
    if not os.path.lexists(target):
        return
    try:
        if os.path.exists(target) and not os.path.isfile(target):  # before its size is asked: a pipe has none
            raise _damaged(target, "it is not a file")
        if not os.path.getsize(target):
            return
        found = SqliteBackend(target)._inspect()
    except (OSError, StoreError) as e:
        raise Refused(f"{target}: the target already holds what is no TEMPO store this one can read: "
                      f"{getattr(e, 'why', e)}. {_OTHER_PLACE}") from e
    if uid and found["copied_from"] == uid and not found["moved_to"]:
        return
    if not found["rows"] and not found["moved_to"]:
        return
    at, seen = found["moved_to"], set()
    while at and source and at not in seen:
        if _same_place(at, source):
            kept = _free_name(target, "moved")
            renames = [(f"{target}{s}", kept + s) for s in ("", *_BESIDE) if os.path.lexists(f"{target}{s}")]
            raise Refused(f"{target}: the target already holds rows: it is where this store was before it moved on to "
                          f"{source}, as it was then. It is not touched.\n{_way_back(renames, again)}")
        seen.add(at)
        try:
            at = SqliteBackend(at)._inspect()["moved_to"] if os.path.isfile(at) else None
        except StoreError:
            break
    raise Refused(f"{target}: the target already holds rows. {_OTHER_PLACE}")


def given_up(error):
    """Whether `error` is about the file at the default place that says it moved to where no store can be read, while
    the machine file names no store: a load may then move that file aside itself."""
    start = getattr(error, "moved_from", None)
    return start is not None and _machines_default(start) and _read_machine_file().get("state_db") is None


def move(settings, target, password_env=None, refuse=None, again=("tempo_state.py", "db", "use"), kept=None):
    """Move the store of `settings` to `target` and name it in the machine file. Gives what happened and the place it
    happened from: ("moved", the old place), ("made", where there was none) for a store never made, which is made at
    `target`, or ("found", `target`) when it is there already. `refuse(handle)` gives the reason why it may not move now,
    asked under the write lock. `again` is the words of the command a person runs again. `kept` is a list that gets the
    new name of each file of a person that is moved aside at the target. Raises Refused."""
    kept = [] if kept is None else kept
    target = _path(target)
    if not _is_place(str(target)):
        raise Refused(f"{shown(target)}: a path with a control character names no place for the store: name another "
                      "place in state.db.location")
    deadline = None
    while True:
        source = open_backend(settings)
        if deadline is None:
            deadline = time.monotonic() + source._limit
        elif time.monotonic() >= deadline:
            raise _changing(source._path)
        found = source._current()
        if isinstance(found, Exception):
            raise found
        path = source._path
        if _same_place(path, target):
            return "found", path
        # before anything is locked, made or read there; a folder a move would make must not take such a name either
        made = [folder for folder in Path(os.path.realpath(target)).parents if not os.path.lexists(folder)]
        if any(_belongs(place, path) for place in (target, *made)) or _belongs(path, target):
            why = "it belongs to the store in use"
        elif _holds(target, path):
            why = "the store in use lies in it"
        else:
            why = machine_file_met(target) or (SQLITE_NAMES if any(map(kept_by_sqlite, (target, *made))) else None)
        # the names a move clears: TEMPO and SQLite make no folder or link there, and one may lead to the store in use
        part = Path(f"{target}.part")
        met = next(filter(_not_a_file, (part, *_sidecars(part), *_sidecars(target))), None)
        if met and not why:
            why = f"{met} is a folder or a link, and the move needs that name"
        if why:
            raise Refused(f"{target}: the store was not moved there: {why}: name another place in state.db.location, "
                          "and run the same command again")
        if found is None:
            _at("use-looked")
            with _locked(source) as there:  # the lock of the place too, first: no first write is left behind there
                _at("use-locked")
                if there is not None or not _same_place(source._path, path):
                    continue  # there is a store by now, or the place is another one
                with _making_target(target, source._limit, path):
                    _new_at(settings, target, again, kept)
                    _name_store(target, password_env)
                    _at("switched")
            return "made", path
        with source.write() as db:
            if source._path != path:
                continue  # it moved meanwhile
            why = refuse(db) if refuse else None
            if why:
                raise Refused(why)
            uid = db.one("SELECT store_uid FROM schema_info WHERE id = 1")["store_uid"]
            with _making_target(target, source._limit, path):
                _check_target(target, path, uid, again)
                _at("target-checked")
                _copy_over(source, target, uid, lambda: _check_target(target, path, uid, again), kept)
            _at("renamed")
            db.run("UPDATE schema_info SET moved_to = ?, updated_at = ?, revision = revision + 1 WHERE id = 1",
                   (str(target), utc_text(time.time())))
            _at("marked")
        _at("committed")
        break
    _name_store(target, password_env)
    _at("switched")
    return "moved", path


@contextlib.contextmanager
def _making_target(target, limit, source):
    """_making() for the place a move of the store at `source` goes to: one that cannot be locked is a refusal of the
    move."""
    lock = _making(target, limit)
    try:
        lock.__enter__()
    except StoreError as e:
        told, file = getattr(e, "told", None), getattr(e, "file", None)
        again = "name another place in state.db.location, and run the same command again"
        if file and _belongs(file, source):
            way = f"{file} belongs to the store in use, so no store can be in it: {again}"
        else:  # what is at the place has its own way on, which may not be to move it away
            way = f"{told}. Or {again}" if told else f"{e}. {_OTHER_PLACE}"
        raise Refused(f"{target}: the store was not moved there: {way}") from e
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _new_at(settings, target, again, kept):
    """An empty store at `target` for a move of a store that was never made. A store without rows that is there stays; a
    file without tables is made anew."""
    def check():
        _check_target(target, None, None, again)

    check()
    try:
        if os.path.lexists(target):
            if os.path.getsize(target) and SqliteBackend(target)._inspect()["tables"]:
                _make_private(target)  # an adopted store is for its owner alone, as one that TEMPO makes
                return
            _remove_replaced(target, check, kept)
        make({**settings, "location": str(target)})
    except (OSError, StoreError) as e:  # a refusal of the target, as for a store that is moved there
        raise Refused(f"{target}: no store was made there: {getattr(e, 'why', e)}. {_OTHER_PLACE}") from e


def _remove_replaced(target, check, kept, limit=30.0):
    """Remove the file a move replaces: locked for writing and checked again, then the store file before the files
    beside it, so that a kill in between leaves no store that lost them. An empty file with a -journal is moved aside
    instead: SQLite deletes that journal as soon as it opens the file."""
    if os.path.lexists(f"{target}-journal") and os.path.isfile(target) and not os.path.getsize(target):
        check()
        kept += _files_of(_rename_aside(target))
        return
    connection = _write_lock(target, limit)  # None for a file SQLite cannot make sense of: check() judges that
    try:
        check()
        if tempo_os.WINDOWS and connection is not None:  # an open file cannot be removed there
            connection.close()
            connection = None
        for file, point in zip((target, *_sidecars(target)), ("replace-store", "replace-wal", "replace-shm",
                                                                 "replace-journal")):
            with contextlib.suppress(FileNotFoundError):
                os.remove(file)
            _at(point)
    finally:
        if connection is not None:
            connection.close()


def _copy_over(source, target, uid, check, kept):
    """Put a checked copy of `source`, whose write lock the caller holds, at `target`: built beside it, then renamed."""
    part, ours = Path(f"{target}.part"), False
    try:
        kept += _clear_part(part, uid)  # of a move that was killed, or a person's
        ours = True
        _at("locked")
        source.copy_to(part)
        _at("copied")
        source._check_copy(part)
        copy = SqliteBackend(part)
        copy._part = True
        with copy.write() as db:  # turns WAL on where the store is to live, or refuses
            db.run("UPDATE schema_info SET store_uid = ?, copied_from = ?, updated_at = ?, revision = revision + 1 "
                   "WHERE id = 1", (uuid.uuid4().hex, uid, utc_text(time.time())))
        _at("stamped")
        _complete(part)
        if os.path.lexists(target):
            _remove_replaced(target, check, kept)
        elif any(os.path.lexists(file) for file in _sidecars(target)):
            kept += _files_of(_rename_aside(target))  # SQLite would take them for the copy's own
        os.replace(part, target)
        _flush_folder(target.parent)
    except (OSError, StoreError) as e:
        raise Refused(f"{target}: the store was not moved there: {getattr(e, 'why', e)}. {_OTHER_PLACE}") from e
    finally:
        if ours:
            _remove(part)
