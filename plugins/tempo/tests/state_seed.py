"""Seeds control state for tests, on the side each group uses now, so that no test writes a control file by hand.

Every function takes `cache`, the TEMPO_CACHE to write to (a test that runs the scripts with its own environment keeps
it there, not in os.environ); None is the one tempo_procs holds. Where the access functions cannot make what a test
needs on the old files (a session's list as given, a removed record, rewritten events, a write time), this module does
it, and it is the one place that changes when a group moves to the store.
"""
import contextlib
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402


@contextlib.contextmanager
def _in(cache):
    if cache is None:
        yield
        return
    cache = Path(cache)
    with mock.patch.multiple(tempo_procs, HOME_CACHE=cache, REGISTRY=cache / "tasks", SESSIONS=cache / "sessions"):
        yield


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
            try:
                tempo_state.change(d, _replace(state))
            except tempo_state.BadState:  # a file a test broke before
                (d / "state.json").unlink()
                tempo_state.create(d, state)
        for event in events:
            tempo_state.add_event(d, **event)
        if procs:
            tempo_state.change_procs(d, lambda rows: rows.__setitem__(slice(None), [dict(r) for r in procs]))
    return d


def seed_session(pid, dirs, start=None, cache=None):
    """The session `pid` lists exactly the folders `dirs`, spelt as given. The old file holds no start token."""
    with _in(cache):
        if "tasks" in tempo_state.STORE_GROUPS:
            for d in dirs:
                tempo_state.register(d, pid)
            return
        tempo_procs.SESSIONS.mkdir(parents=True, exist_ok=True)
        (tempo_procs.SESSIONS / f"{pid}.json").write_text(json.dumps([str(d) for d in dirs]), encoding="utf-8")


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
        if kind == "ledger":
            (tempo_procs.HOME_CACHE / "fleet" / "ledger.tsv").unlink(missing_ok=True)
            return
        if key is not None:
            keys = [key]
        else:
            sides = [kind] if kind != "watcher" else ["fleet", "campaign"]
            keys = [k for side in sides for k, _ in tempo_state._record_keys(kind, side)]
        for k in keys:
            tempo_state._record_path(kind, k).unlink(missing_ok=True)


def set_events(dir, events, cache=None):
    """Replace the task's events with `events`."""
    with _in(cache):
        (Path(dir) / "events.jsonl").unlink(missing_ok=True)
        for event in events:
            tempo_state.add_event(dir, **event)


def set_status(dir, status, cache=None):
    with _in(cache):
        tempo_state.change(dir, lambda st: st.__setitem__("status", status))


def set_written(dir, at, events=False, cache=None):
    """Set the write time of the state, with `events` also of its events."""
    for name in ("state.json", "events.jsonl") if events else ("state.json",):
        if (Path(dir) / name).exists():
            os.utime(Path(dir) / name, (at, at))
