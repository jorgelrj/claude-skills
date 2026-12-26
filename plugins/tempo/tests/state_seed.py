"""Seeds control state for tests, on the side each group uses now, so that no test writes a control file by hand.

Every function takes `cache`, the TEMPO_CACHE to write to (a test that runs the scripts with its own environment keeps
it there, not in os.environ); None is the one tempo_procs holds. Where the access functions cannot make what a test
needs (a session's list as given, a removed record, rewritten events, a write time), this module does it, and it is the
one place that changes when a group moves to the store.
"""
import contextlib
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_db  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402


@contextlib.contextmanager
def _in(cache):
    if cache is None:
        yield
        return
    cache = Path(cache)
    with mock.patch.object(tempo_procs, "HOME_CACHE", cache), \
            mock.patch.dict(os.environ, {"TEMPO_CACHE": str(cache)}):  # the store lies there too
        yield


def use(case, cache):
    """For the length of the test `case`, this process, its seeds and its reads use the TEMPO_CACHE `cache`, as the
    scripts the test starts do."""
    patch = _in(cache)
    patch.__enter__()
    case.addCleanup(patch.__exit__, None, None, None)


def _store():
    return tempo_state._backend()


def _task(db, dir):
    """The uid of the task in `dir`."""
    holder, folder, _ = tempo_state._place(dir)
    return tempo_state._row_at(db, holder, folder)["uid"]


def _replace(state):
    def fn(held):
        held.clear()
        held.update(state)
    return fn


def seed_task(root, label, state, events=(), procs=(), cache=None):
    """The folder <root>/<label> with `state`; a task that is there gets the whole state replaced and the events added."""
    d = Path(root) / label
    with _in(cache):
        if tempo_state.create(d, state) is None:
            tempo_state.change(d, _replace(state))
        for event in events:
            tempo_state.add_event(d, **event)
        if procs:
            tempo_state.change_procs(d, lambda rows: rows.__setitem__(slice(None), [dict(r) for r in procs]))
    return d


def seed_session(pid, dirs, start=None, cache=None):
    """The session `pid` lists exactly the tasks in `dirs`; a folder that is no task is left out. `start`: its start
    token, else that of the process `pid` now, else none."""
    with _in(cache):
        if start is None:
            start = tempo_procs.start_table([pid]).get(pid, {}).get("start")
        with _store().write() as db:
            for row in db.all("SELECT uid FROM sessions WHERE pid = ?", (pid,)):
                tempo_state._delete(db, "session_tasks", {"session_uid": row["uid"]})
                tempo_state._delete(db, "sessions", {"uid": row["uid"]})
        for d in dirs:
            tempo_state.register(d, pid)
        with _store().write() as db:
            tempo_state._update(db, "sessions", {"pid": pid}, {"start_token": start})


def seed_claim(root, label, owner, start=None, cache=None):
    """The folder <root>/<label>, claimed and with no state, by the session `owner`. `start`: its start token, else that
    of the process `owner` now."""
    d = Path(root) / label
    with _in(cache):
        d.mkdir(parents=True, exist_ok=True)
        tempo_state._claim_task(d, owner)
        if start is not None:
            with _store().write() as db:
                uid = _task(db, d)
                note = tempo_state._attrs(db, uid)["claim"]
                tempo_state._set_attr(db, uid, "claim", {**note, "start": start})
    return d


def seed_record(kind, key, rec, cache=None):
    """Replace the record; `ledger` and `held` add one and ignore `key`."""
    with _in(cache):
        if kind in ("ledger", "held"):
            tempo_state.add_record(kind, rec)
        elif kind in ("fleet", "campaign"):
            tempo_state.new_record(kind, key, rec)
        else:
            tempo_state.change_record(kind, key, _replace(rec))


def drop_record(kind, key=None, cache=None):
    """The record is gone, as after an unlink; without `key`, every record of the kind."""
    with _in(cache):
        spec = tempo_state.KINDS[kind]
        sides = [spec.group] if spec.group else ["fleet", "campaign"]
        if sides[0] in tempo_state.STORE_GROUPS:
            with _store().write() as db:
                if key is None:
                    db.run(f"DELETE FROM {spec.table}")
                else:
                    tempo_state._delete(db, spec.table, tempo_state._where(kind, key))
            return
        if kind == "ledger":
            (tempo_procs.HOME_CACHE / "fleet" / "ledger.tsv").unlink(missing_ok=True)
            return
        keys = [key] if key is not None else [k for side in sides for k, _ in tempo_state._record_keys(kind, side)]
        for k in keys:
            tempo_state._record_path(kind, k).unlink(missing_ok=True)


def read_record(kind, key, cache=None):
    with _in(cache):
        return tempo_state.record(kind, key)


def read_records(kind, cache=None):
    with _in(cache):
        return tempo_state.records(kind)


def mark_imported(cache=None, group="tasks"):
    """The store is that of a machine whose old files of `group` are imported; with `tasks`, the importer looks at no
    checkout any more."""
    with _in(cache):
        with _store().write() as db:
            tempo_state._insert(db, "imports", {"uid": tempo_state._uid(), "import_group": group,
                                                "imported_at": tempo_state._stamp()})


def break_state(dir, cache=None):
    """One stored value of the task's state cannot be read."""
    with _in(cache):
        with _store().write() as db:
            tempo_state._insert(db, "attrs", {"owner_uid": _task(db, dir), "name": "broken", "value": "{"})


def mend_state(dir, cache=None):
    """The value break_state spoilt is gone."""
    with _in(cache):
        with _store().write() as db:
            tempo_state._delete(db, "attrs", {"owner_uid": _task(db, dir), "name": "broken"})


def break_record(kind, key, cache=None):
    """A record that is there cannot be read, on the side its group uses now: a file with bad text, or a row whose
    value is no JSON."""
    with _in(cache):
        spec = tempo_state.KINDS[kind]
        group = spec.group or key.split(":", 1)[0]
        if group not in tempo_state.STORE_GROUPS:
            tempo_state._data_file(kind, key).write_bytes(b"\xff{")
            return
        with _store().write() as db:
            where = tempo_state._where(kind, key)
            [(_, uid, _)] = tempo_state._rows_of(db, kind, where)
            if kind in ("fleet", "campaign"):
                tempo_state._insert(db, "attrs", {"owner_uid": uid, "name": "broken", "value": "{"})
            else:
                tempo_state._update(db, spec.table, {"uid": uid}, {"value": "{"})


def set_events(dir, events, cache=None):
    """Replace the task's events with `events`."""
    with _in(cache):
        with _store().write() as db:
            tempo_state._delete(db, "events", {"task_uid": _task(db, dir)})
        for event in events:
            tempo_state.add_event(dir, **event)


def set_status(dir, status, cache=None):
    """Write a status: a write of the state also when it is the one the task has."""
    with _in(cache):
        tempo_state.change(dir, lambda st: st.__setitem__("status", status), written=True)


def set_written(dir, at, events=False, cache=None):
    """Set the write time of the state, with `events` also of its events."""
    with _in(cache):
        with _store().write() as db:
            uid = _task(db, dir)
            db.run("UPDATE tasks SET written_at = ? WHERE uid = ?", (tempo_db.utc_text(at), uid))
            if events:
                db.run("UPDATE events SET updated_at = ? WHERE task_uid = ?", (tempo_db.utc_text(at), uid))
