#!/usr/bin/env python3
"""Move control state from the old files into the store, once per import group. A private part of tempo_state.py.

One run: list the files, wait for older processes, compare every group that is not imported yet in a copy of the store,
then per group one transaction that inserts, compares, saves a Backup of the files and records each of them, and last
the deletion of exactly the files recorded that way, once their Backup is checked again. A kill at any point leaves what
the next run finishes.

This is the only code that deletes what a person's tasks were kept in. A file is deleted only by `_unlink_old`, only
when `imported_files` names it with the hash it still has, and only with a Backup that holds it.
"""
import contextlib
import csv
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import tempo_db
import tempo_os
import tempo_procs
import tempo_state
from tempo_db import StoreError

GROUPS = ("tasks", "fleet", "campaign", "notify", "run")  # the groups this version imports, in the order of the import
LIMIT = 300.0  # seconds an import waits for the store: a second first run waits for the whole of the first
TASK = ("state.json", "state.md", ".claim")  # the old files that make a folder a task's: 0.53.1 adopted a state.md
DATA = (*TASK[:2], "events.jsonl", "procs.json", TASK[2])  # what makes a folder one with old files
LOCKS = (".state.lock", ".procs.lock")
CLAIM_LOCK = ".claim.lock"
BACKUP_PREFIX = "tempo.db.import-"
SKIPPABLE = ("events.jsonl", "procs.json", "state.md", ".claim")  # a task can be imported without one of these
CHANGED = "it changed after it was read"  # why a file that was to be deleted stays: it is still warned about
GONE = "the task folder is gone"  # from a checkout that is there
_TIMED = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)")


class Stopped(StoreError):
    """The import ends without doing all of its work. `lines`: what to print; `code`: the exit code."""
    code = 5

    def __init__(self, lines):
        super().__init__("\n".join(lines))
        self.lines = list(lines)


class ImportWaits(Stopped):
    """An older process is running: nothing was changed."""
    code = 4


class _Changed(Exception):
    """A file of `folder` changed, came or went after it was read. None: the folder of no task. `file`: the one that
    did, when one is known."""

    def __init__(self, folder, file=None):
        super().__init__(folder)
        self.folder, self.file = folder, file


class _Unfit(Exception):
    """The store cannot take what a task folder holds."""

    def __init__(self, folder, why):
        super().__init__(why)
        self.folder, self.why = folder, why


def _at(point):
    """A step of an import is done. The tests of a kill, a change or a fault act here."""


def _shown(text):
    return tempo_db.shown(str(text))


def _command(*more):
    """`db import-files` as a person can paste it, with the arguments `more`."""
    python = sys.executable if tempo_os.WINDOWS else "python3"
    words = [python, str(Path(tempo_state.__file__).resolve()), "db", "import-files", *more]
    return " | ".join(line if not tempo_os.WINDOWS else f"{shell}: {line}"
                      for shell, line in tempo_os.command_lines(words))


# ---------- what is on disk ----------

def _cache():
    return Path(tempo_procs.HOME_CACHE)


def _home_cache():
    return Path.home() / ".cache" / "tempo"


def _scoped():
    return bool(os.environ.get("TEMPO_CACHE"))


_NAMED = []  # the checkouts a command names: looked at beside the ones the store knows
_AUTO = []  # [(seen, linked)] while a command runs the import by itself: the checkouts whose later files it leaves


@contextlib.contextmanager
def _naming(where):
    """While this lasts, a scan also looks at the checkout of `where`."""
    holder = where and _checkout_of(where)
    _NAMED.extend([str(holder)] if holder else [])
    try:
        yield
    finally:
        _NAMED.clear()


@contextlib.contextmanager
def _leaving(seen, linked):
    """While this lasts, a scan passes over the folders whose old files came after the import: those in a checkout of
    `seen`, and the late ones of `linked`, {checkout: since when}."""
    _AUTO.append((seen, linked))
    try:
        yield
    finally:
        _AUTO.clear()


def _passed(folder):
    """Whether the import that runs now leaves `folder` for `WARN: OLD FILES:`."""
    if not _AUTO or not holds_old(folder):
        return False
    seen, linked = _AUTO[0]
    holder = os.path.realpath(tempo_state._place(folder)[0])
    return holder in seen or _late(folder, linked.get(holder))


def _checkout_of(path):
    """The folder at or above `path` that holds `.tempo/`, None for none."""
    here = Path(os.path.abspath(os.path.expanduser(path)))
    return next((p for p in (here, *here.parents) if p.name != ".tempo" and _there(p / ".tempo")), None)


LEADS_OUT = ("it is a link that leads out of its .tempo/: nothing there is imported or deleted; to import it, put the "
             "folder itself in .tempo/")


def _links_out(folder):
    """Whether `folder` is an entry of a `.tempo/` or of its archive that a link leads out of that `.tempo/`, which may
    itself be a link."""
    top = Path(folder).parent
    top = top.parent if top.name == "archive" else top
    return top.name == ".tempo" and Path(os.path.realpath(top)) not in Path(os.path.realpath(folder)).parents


def _foreign(folder):
    """Why nothing of `folder` may be imported, written to or deleted: its old files do not read as TEMPO's. None when
    they do, and for a file that cannot be read, which holds its folder back where it is read. Where its `.tempo/` or
    archive is a link that leads outside the checkout, the folder is also called after its task: it may be a neighbour's,
    and a `.claim` alone names no task to tell by."""
    folder = Path(os.path.abspath(folder))
    name, what = next(((n, w) for n, w in (("state.json", ("task", "flow")), (".claim", ("claimed",)))
                       if not _gone(folder / n)), (None, None))
    if name != "state.json" and not _gone(folder / "state.md"):  # read by its layout, which only TEMPO writes
        value, why = _from_state_md(_File(folder / "state.md"), "") if _led_outside(folder) else (None, "not asked")
        return None if why else _not_called(folder, value["task"], "state.md")
    found = name and _File(folder / name)
    value, why = _json_file(found, dict, "object") if found and found.data is not None else (None, "unread")
    if why or _bad_path(value):  # held where it is read, by its file
        return None
    if not all(isinstance(value.get(k), str) and value[k] for k in what):
        return f"its {name} {NOT_OURS}: nothing there is imported or deleted; if it is no task, move it out of .tempo/"
    if not _led_outside(folder):
        return None
    if name == ".claim":
        return ("its .tempo/ is a link that leads outside the checkout and its .claim names no task: nothing there is "
                "imported or deleted")
    return _not_called(folder, value["task"], name)


NOT_OURS = "is not one TEMPO wrote"


def never_taken(folder):
    """Why no import takes a task from `folder`, else None: it is another program's or a neighbour's, or a link out of
    its `.tempo/`."""
    why = refused(folder)
    if why or not (_gone(folder / "state.json") and _gone(folder / ".claim")) or _gone(folder / "state.md"):
        return why
    why = _from_state_md(_File(folder / "state.md"), "")[1]
    return why if why == NO_STATE_MD else None


def not_tempos(folder):
    """Whether the old files of `folder` are another program's: it holds no task, so no list names it. A state.json with
    a field of TEMPO's may be a damaged one: it is named, so what belongs to that task is not cleared away."""
    if f" {NOT_OURS}:" not in (_foreign(folder) or ""):
        return False
    value = _json_file(_File(Path(folder) / "state.json"), dict, "object")[0] or {}
    return not value.keys() & {"task", "flow", "stage", "status"}


def _led_outside(folder):
    """Whether the `.tempo/` that holds `folder`, or its archive, is a link that leads outside the checkout."""
    top = folder.parent.parent if folder.parent.name == "archive" else folder.parent
    return top.name == ".tempo" \
        and Path(os.path.realpath(top.parent)) not in Path(os.path.realpath(folder.parent)).parents


def _not_called(folder, task, file):
    """Why a folder below a `.tempo/` that leads outside is not taken for the task `task` its `file` names, else None."""
    # an archive numbers the second folder of a name
    if task and (folder.name == task
                 or (folder.parent.name == "archive" and re.fullmatch(re.escape(task) + r"-\d+", folder.name))):
        return None
    return (f"its .tempo/ is a link that leads outside the checkout and it is not called after the task in its {file}: "
            "nothing there is imported or deleted")


def _old_folders(holder):
    """The folders in the checkout's `.tempo/`, archived ones too, whose old files a command has to look at."""
    for top in (holder / ".tempo", holder / ".tempo" / "archive"):
        try:
            names = os.listdir(top)
        except OSError:
            continue
        for name in names:
            if name != "archive" and _there(top / name) is not False and _tells(top / name) \
                    and not (_links_out(top / name) and _gone(top / name / tempo_state.MARKER)) \
                    and not _foreign(top / name):  # never taken
                yield top / name


def _new_old(holder, skipped):
    """The task folders of the checkout with an old file that no import skipped as it is now. `skipped`: {real path:
    hash}."""
    return [folder for folder in _old_folders(holder) if holds_task(folder)
            and any(not _gone(folder / name) and skipped.get(os.path.realpath(folder / name), "") != _hash(folder / name)
                    for name in DATA)]


def _late(folder, since):
    """Whether the old files of `folder` came after `since`, when a link first brought a task in from its checkout: that
    import took the folder, which its Marker tells, or each file was written later. `since` is None for a checkout that
    no link led to."""
    if since is None:
        return False
    if not _gone(Path(folder) / tempo_state.MARKER):
        return True
    times = []
    for name in DATA:
        try:
            times.append(os.lstat(Path(folder) / name).st_mtime)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:  # the import names what cannot be asked for
            return False
    return bool(times) and tempo_db.utc_text(min(times)) > since


def _tells(folder):
    """Whether the old files of a folder say something: a task in old files, or old files beside a task the store holds.
    Others are left as they are, and no command asks for their import or warns about them."""
    return holds_task(folder) or (holds_old(folder) and not _gone(Path(folder) / tempo_state.MARKER))


def holds_task(dir):
    """Whether the folder holds a task in old files: a state.json, a state.md or a .claim. A folder that may not be
    entered counts as one that does."""
    return _holds(dir, TASK)


def holds_old(dir):
    """Whether the folder holds old task files. A folder that may not be entered counts as one that does."""
    return _holds(dir, DATA)


def _holds(dir, names):
    for name in names:
        try:
            os.lstat(Path(dir) / name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
        return True
    return False


def _there(path):
    """Whether `path` is a folder; None when that cannot be told."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None


def _gone(path):
    """Whether nothing is at `path`. One that cannot be asked for is not gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


class _File:
    """One old file as it was read once: its bytes, hash and write time, or why it cannot be read."""

    def __init__(self, path):
        self.path = Path(path)
        self.data = self.hash = self.error = None
        self.mtime = 0.0
        try:
            fd, self.mtime = tempo_state._open_within(self.path, self.path.parent)
            with open(fd, "rb") as f:
                self.data = f.read()
            self.hash = hashlib.sha256(self.data).hexdigest()
        except OSError as e:
            self.error = f"it cannot be read: {e.strerror or e}"


def _hash(path):
    """The hash of a file as it is now, None when it is gone or cannot be read."""
    return _File(path).hash


def _unstorable(value):
    """Why the store cannot hold `value`, None when it can."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return "it holds half of a surrogate pair"
    elif isinstance(value, float):
        if not math.isfinite(value):
            return "it holds a number that is no finite one"
    elif isinstance(value, int):
        if not -2 ** 63 <= value < 2 ** 63:
            return "it holds an integer of more than 64 bits"
    elif isinstance(value, dict):
        return next(filter(None, (_unstorable(x) for pair in value.items() for x in pair)), None)
    elif isinstance(value, list):
        return next(filter(None, map(_unstorable, value)), None)
    return None


def _parsed(text):
    """(value, None) of a JSON text the store can hold, else (None, why)."""
    try:
        value = json.loads(text)
        why = _unstorable(value)
    except RecursionError:
        return None, "it is nested too deeply"
    except ValueError as e:
        return None, f"it is no JSON: {e}"
    return (None, why) if why else (value, None)


def _json_file(found, shape, what):
    """(value, None) of a file that holds JSON of the type `shape`, else (None, why)."""
    if found.error:
        return None, found.error
    try:
        text = found.data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "it is no UTF-8"
    value, why = _parsed(text)
    if not why and not isinstance(value, shape):
        why = f"it is no {what}"
    return (None, why) if why else (value, None)


def _local(seconds):
    return dt.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def _events(found):
    """(events, numbers of the lines that are none, why the whole file cannot be taken)."""
    if found.error:
        return [], [], found.error
    events, bad = [], []
    for number, line in enumerate(found.data.split(b"\n"), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            bad.append(number)
            continue
        if not isinstance(value, dict):
            bad.append(number)
            continue
        why = _unstorable(value)
        if why:
            return [], [], f"line {number}: {why}"
        events.append(value)
    return events, bad, None


def _procs(found):
    rows, why = _json_file(found, list, "list")
    if why:
        return [], why
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("label"), (str, type(None))):
            return [], "it holds a row that is no process"
    return rows, None


def _from_render(text, name, mtime):
    """The state of a state.md in the layout `render` writes."""
    lines = text.split("\n")
    title = re.match(r"# Task State: (.*)$", lines[0])
    sections, current = {}, None
    for line in lines[1:]:
        heading = re.match(r"## (\d+) ", line)
        if heading:
            current = sections.setdefault(int(heading.group(1)), [])
        elif current is None:
            sections.setdefault(0, []).append(line)
        elif line.startswith("- "):
            current.append(line[2:])
        elif current and line:
            current[-1] += "\n" + line

    def items(n):
        return [x for x in sections.get(n, []) if x != "NIL"]

    def value(n, pattern, default=None):
        for item in items(n):
            m = re.match(pattern, item, re.S)
            if m:
                return m.group(1).strip()
        return default

    def none(x):
        return None if x in (None, "NIL", "TBD") else x

    head = (sections.get(0) or [""])[0].split(" · ")
    flags = {part.split(": ", 1)[0]: (part.split(": ", 1) + [""])[1] for part in head}
    s = tempo_state.new_state(title.group(1).strip() if title else name, flags.get("Flow", "FEATURE"),
                              (items(1) or ["Task"])[0], "NIL", "NIL", mode=flags.get("Mode", "FULL"))
    s["lane"] = none(flags.get("Lane"))
    s["autopilot"] = "Autopilot" in flags
    for flag, key in (("Critical", "critical"), ("Pattern", "pattern"), ("Explain", "explain")):
        if flag in flags:
            s[key] = True
    s["started"] = value(1, r"Started: (.*)", _local(mtime))
    base = re.match(r"(.*) at (\S+)$", value(1, r"Base branch: (.*)", ""))
    if base:
        s["base_branch"], s["base_commit"] = base.group(1), base.group(2)
    s["task_branch"] = none(value(1, r"Task branch: (.*)"))
    s["parent"] = none(value(1, r"Parent: (.*)"))
    for key, pattern in (("pr_base", r"PR base: (.*)"), ("from", r"From: (.*)"), ("pr", r"Pull request: (.*)")):
        if value(1, pattern):
            s[key] = value(1, pattern)
    if value(1, r"(Draft PR: yes)"):
        s["draft"] = True
    s["prs"] = [{**tempo_state.pr_entry(s["pr"], base=s["base_branch"]), "main": True}] if s["pr"] else []
    for item in items(1):
        m = re.match(r"Pull request \(also\): (.*?) \| repo (.*?) \| base (.*?) \| (\S+)(?: \| depends on (.*))?$", item)
        if m:
            entry = tempo_state.pr_entry(m.group(1), base=none(m.group(3)), state=m.group(4),
                                         depends_on=m.group(5).split(", ") if m.group(5) else ())
            s["prs"].append(entry)
        m = re.match(r"Follow-up (\S+) \[(\S+)\](?: after (.*?) merges?)?: (.*?)(?: \(dropped: (.*)\))?$", item, re.S)
        if m:
            entry = {"id": m.group(1), "status": m.group(2), "text": m.group(4),
                     "after": m.group(3).split(", ") if m.group(3) else []}
            if m.group(5):
                entry["why"] = m.group(5)
            s["followups"].append(entry)
    if value(1, r"Ticket sync: (.*)"):
        s["synced"] = {k: {"at": at} for k, at in (part.split(" at ", 1) for part in
                                                  value(1, r"Ticket sync: (.*)").split(", ") if " at " in part)}
    s["stage"] = value(2, r"Current: (\S+)", "TRIAGE")
    s["status"] = value(2, r"Status: (\S+)", "RUNNING")
    if value(2, r"Dropped: (.*)"):
        s["dropped"] = {"why": value(2, r"Dropped: (.*)")}
    paused = re.match(r"(.*), asked by (.*)$", value(2, r"Paused: at (.*)", ""))
    if paused:
        by = "you" if paused.group(2) == "the user" else "campaign:" + paused.group(2).split(" ", 1)[-1]
        s["paused"] = {"at": paused.group(1), "by": by}
    s["stage_since"] = None
    gates = []
    for item in items(3):
        gate = re.match(r"(.*?) \| (.*?) \| GATE (.*?) \| Jorge: (.*)$", item, re.S)
        running = re.match(r"\S+ running since (.*)$", item)
        timed = re.match(r"(.{16}) → \d\d:\d\d \((\d+) min\) \| (.*?) \| (.*?) \| (.*)$", item)
        if gate:
            gates.append(dict(zip(("at", "stage", "gate", "answer"), gate.groups())))
        elif timed:
            start = timed.group(1)
            try:
                end = (dt.datetime.strptime(start, "%Y-%m-%d %H:%M")
                       + dt.timedelta(minutes=int(timed.group(2)))).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                end = start
            s["log"].append([start, end, *timed.groups()[2:]])
        elif running:
            s["stage_since"] = running.group(1)
        elif len(item.split(" | ")) == 4:  # an entry with the end time alone
            s["log"].append(item.split(" | "))
    if gates:
        s["gates"] = gates
    counters = s["counters"]
    for item in items(4):
        review = re.match(r"Review rounds: (\d+) of (\d+).*?\. Extensions: (\d+)(\. Round counted)?", item)
        qa = re.match(r"QA rounds: (\d+) of (\d+)", item)
        reissue = re.match(r"Document re-issues: (\d+)", item)
        ci = re.match(r"CI rounds: (\d+) of (\d+)", item)
        if review:
            counters.update(review=int(review.group(1)), review_limit=int(review.group(2)),
                            review_extensions=int(review.group(3)))
            if review.group(4):
                counters["review_held"] = True
        elif qa:
            counters.update(qa=int(qa.group(1)), qa_limit=int(qa.group(2)))
        elif reissue:
            counters["reissue"] = int(reissue.group(1))
        elif ci:
            counters.update(ci=int(ci.group(1)), ci_limit=int(ci.group(2)))
    for item in items(5):
        parts = item.split(" | ")
        if len(parts) >= 4:
            s["work_orders"][parts[0]] = {"worktree": none(parts[1]), "branch": none(parts[2]), "status": parts[3]}
    s["waiting"] = (items(6) or [None])[0]
    s["next"] = (items(7) or [None])[0]
    for item in items(8):
        parts = item.split(" | ")
        if len(parts) == 5:
            s["agents"][parts[0]] = {"label": parts[1], "output": parts[2], "prompt": none(parts[3]),
                                     "started": parts[4].replace("started ", "", 1)}
    for item in items(9):
        parts = item.split(" | ")
        if len(parts) >= 5:
            child = {"folder": parts[1], "stage": None if parts[2] == "DROPPED" else none(parts[2]),
                     "status": none(parts[3]), "pr": none(parts[4])}
            if parts[2] == "DROPPED":
                child["dropped"] = True
            s["children"][parts[0]] = child
    return s


NO_STATE_MD = "it is no state.md that TEMPO wrote, so the folder holds no task"


def _from_state_md(found, name):
    """(state, why) of a state.md, in either layout TEMPO has written."""
    if found.error:
        return None, found.error
    try:
        text = found.data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None, "it is no UTF-8"
    try:
        if text.startswith("# Task State:"):
            state = _from_render(text, name, found.mtime)
        elif re.search(r"^TASK STATE\b", text, re.M):
            state = tempo_state.adopted(text, name, _local(found.mtime))
        else:
            return None, NO_STATE_MD
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        return None, f"it cannot be read: {e}"
    why = _unstorable(state)
    return (None, why) if why else (state, None)


def _bad_path(state):
    """Why a folder field of the state cannot be a path."""
    if not isinstance(state, dict):
        return None
    children = state.get("children")
    named = [state.get("parent")]
    if isinstance(children, dict):
        named += [c.get("folder") for c in children.values() if isinstance(c, dict)]
    if any(isinstance(x, str) and "\0" in x for x in named):
        return "it names a folder with a NUL character"
    return None


class _Task:
    """The old files of one task folder, read and parsed."""

    def __init__(self, folder, skip):
        self.folder = Path(folder)
        self.holder, self.rel, _ = tempo_state._place(self.folder)
        self.files = {}
        for name in (*DATA, *LOCKS):
            try:
                os.lstat(self.folder / name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                pass
            self.files[name] = _File(self.folder / name)
        self.state = self.claim = self.source = None
        self.events, self.procs, self.bad_lines = [], [], []
        self.held = {}  # file name -> why the whole folder waits
        self.left = {}  # file name -> why that file alone stays
        for name, found in self.files.items():
            if os.path.realpath(found.path) in skip:
                (self.left if name in SKIPPABLE else self.held)[name] = "skipped by --skip"
        self._parse()

    def _take(self, name):
        return name in self.files and name not in self.left and name not in self.held

    def _parse(self):
        for name in LOCKS:
            if self._take(name) and self.files[name].error:
                self.held[name] = self.files[name].error
        if self._take("state.json"):
            self.source = "state.json"
            self.state, why = _json_file(self.files["state.json"], dict, "object")
            if not why:
                why = _bad_path(self.state)
            if why:
                self.held["state.json"] = why
        elif "state.json" not in self.files and self._take("state.md"):
            self.source = "state.md"
            self.state, why = _from_state_md(self.files["state.md"], self.folder.name)
            why = why or _bad_path(self.state)
            if why:
                self.held["state.md"] = why
        if self._take("events.jsonl"):
            self.events, self.bad_lines, why = _events(self.files["events.jsonl"])
            if why:
                self.held["events.jsonl"] = why
        if self._take("procs.json"):
            self.procs, why = _procs(self.files["procs.json"])
            if why:
                self.held["procs.json"] = why
        if self._take(".claim"):
            claim, why = _json_file(self.files[".claim"], dict, "object")
            if not why:
                self.claim = claim
            elif self.source:
                self.left[".claim"] = why
            else:
                self.held[".claim"] = why
        if not self.source:  # a skipped file that is all the folder would be made from: it waits as a whole
            for name in (".claim", "state.md"):
                if name in self.left:
                    self.held[name] = self.left.pop(name)
        if not self.source and not self.held and ".claim" not in self.files:
            for name in self.files:
                if name not in LOCKS:
                    self.held[name] = "the folder holds no state"

    def mtime(self, name):
        return self.files[name].mtime


class _Listed:
    """A registry record or a session file."""

    def __init__(self, path, value, found):
        self.path, self.value, self.file = Path(path), value, found


# ---------- the groups that live only in the cache ----------

class CacheGroup(NamedTuple):
    """What the import needs to know of a group whose old files lie under the cache alone."""
    files: "object"  # (cache) -> the data files, in the order they are imported; OSError for a folder not listed
    locks: "object"  # (cache) -> the lock files, deleted with them and never waited for
    rows: "object"  # (path, data) -> [(kind, key, record)] of one file; ValueError when it cannot be parsed
    holders: "object"  # (cache, table) -> [(pid or None, what it is, how to end it)] of the live older processes


_WATCHER = re.compile(r"watcher(?:\.(.+))?\.state")
FRESH = 60.0  # seconds after its last heartbeat in which a watcher of an older TEMPO runs: it beats every 15 s at most


def _is_file_there(path):
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _visible(folder, suffix):
    return [folder / name for name in _names(folder) if name.endswith(suffix) and not name.startswith(".")]


def _fleet_files(cache):
    fleet = cache / "fleet"
    records = _visible(fleet, ".json")
    usd = _visible(fleet / "usd", ".json")
    ledger = fleet / "ledger.tsv"
    watchers = [fleet / name for name in _names(fleet) if _WATCHER.fullmatch(name)]
    usage = cache / "usage.json"
    # the records first: a ledger row names the record of its worker
    return [*records, *usd, *([ledger] if _is_file_there(ledger) else []), *watchers,
            *([usage] if _is_file_there(usage) else [])]


def _fleet_locks(cache):
    usage = cache / "usage.lock"
    return [*_visible(cache / "fleet", ".lock"), *([usage] if _is_file_there(usage) else [])]


def _object(data, shape=dict, what="object"):
    """The JSON object, or `shape`, a file holds. ValueError when it holds none the store can take."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError("it is no UTF-8") from e
    value, why = _parsed(text)
    if not why and not isinstance(value, shape):
        why = f"it is no {what}"
    if why:
        raise ValueError(why)
    return value


def _ledger(data):
    """The rows of a ledger, each by the names of its header line."""
    try:
        rows = list(csv.DictReader(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"), delimiter="\t"))
    except UnicodeDecodeError as e:
        raise ValueError("it is no UTF-8") from e
    except csv.Error as e:
        raise ValueError(f"it is no table: {e}") from e
    if any(None in row for row in rows):
        raise ValueError("a row has more fields than its header line names")
    return rows


def _fleet_rows(path, data):
    if path.name == "ledger.tsv":
        return [("ledger", "", row) for row in _ledger(data)]
    watcher = _WATCHER.fullmatch(path.name)
    if watcher:
        key = f"fleet:{watcher.group(1)}" if watcher.group(1) else "fleet"
        return [("watcher", key, _object(data))]
    value = _object(data)
    if path == _cache() / "usage.json":
        dirs = value.get("dirs", {})
        if not isinstance(dirs, dict) or not all(isinstance(x, dict) for x in dirs.values()):
            raise ValueError("it holds a reading that is no object")
        return [("usage", key, entry) for key, entry in dirs.items()]
    if path.parent.name == "usd":
        return [("usd", path.stem, value)]
    if isinstance(value.get("task_dir"), str) and "\0" in value["task_dir"]:
        raise ValueError("it names a folder with a NUL character")
    return [("fleet", path.stem, value)]


def _kill(pid):
    return f"taskkill /PID {pid} /F" if tempo_os.WINDOWS else f"kill {pid}"


def _read_object(path):
    """The object a file holds, None when it cannot be read as one: such a file names no process."""
    found = _File(path)
    if found.data is None:
        return None
    try:
        return _object(found.data)
    except ValueError:
        return None


def _fleet_holders(cache, table):
    """The supervisors and watchers of an older fleet that run."""
    try:
        files = _fleet_files(cache)
    except OSError:  # the import does not run either: the folder is named where it is listed
        return []
    found = []
    for path in files:
        watcher = _WATCHER.fullmatch(path.name)
        if path.parent.name != "fleet" or not (watcher or path.suffix == ".json"):
            continue
        value = _read_object(path) or {}
        pid = value.get("pid" if watcher else "supervisor_pid")
        if type(pid) is not int or pid not in table:
            continue
        if watcher:
            beat = value.get("beat")
            if isinstance(beat, (int, float)) and time.time() - beat <= FRESH:
                found.append((pid, f"fleet watcher ({_shown(path.name)})", _kill(pid)))
        elif re.search(rf'_supervise"?\s+"?{re.escape(path.stem)}"?(?:\s|$)', table[pid]["command"]):
            found.append((pid, f"fleet supervisor of {_shown(path.stem)}",
                          f"{_kill(pid)}, then `tempo_fleet.py repair`"))
    return found


def _campaign_folders(cache):
    """The folders campaigns/<ID>/ of the cache: the watcher's files lie beside them."""
    top = cache / "campaigns"
    return [top / name for name in _names(top) if not name.startswith(".") and os.path.isdir(top / name)]


def _watchers(folder):
    return [folder / name for name in _names(folder) if _WATCHER.fullmatch(name)]


def _campaign_files(cache):
    records = [path for path in (folder / "campaign.json" for folder in _campaign_folders(cache))
               if _is_file_there(path)]
    return [*records, *_watchers(cache / "campaigns")]


def _campaign_locks(cache):
    """The locks of each campaign and of the watchers; a claims file's lock is not of this group."""
    locks = [path for folder in _campaign_folders(cache) for path in _visible(folder, ".lock")
             if not path.name.startswith("claims.")]
    return [*locks, *(p for p in _visible(cache / "campaigns", ".lock") if p.name.startswith("watch"))]


def _campaign_rows(path, data):
    watcher = _WATCHER.fullmatch(path.name)
    if watcher:
        return [("watcher", f"campaign:{watcher.group(1)}" if watcher.group(1) else "campaign", _object(data))]
    value = _object(data)
    nodes = value.get("nodes")
    for node in nodes.values() if isinstance(nodes, dict) else ():
        if isinstance(node, dict) and isinstance(node.get("task_dir"), str) and "\0" in node["task_dir"]:
            raise ValueError("it names a folder with a NUL character")
    return [("campaign", path.parent.name, value)]


def _campaign_holders(cache, table):
    """The supervisors and watchers of an older campaign that run."""
    try:
        files = _campaign_files(cache)
    except OSError:  # the import does not run either: the folder is named where it is listed
        return []
    found = []
    for path in files:
        watcher = _WATCHER.fullmatch(path.name)
        value = _read_object(path) or {}
        pid = value.get("pid" if watcher else "supervisor_pid")
        if type(pid) is not int or pid not in table:
            continue
        cid = path.parent.name
        if watcher:
            beat = value.get("beat")
            if isinstance(beat, (int, float)) and time.time() - beat <= FRESH:
                found.append((pid, f"campaign watcher ({_shown(path.name)})", _kill(pid)))
        elif re.search(rf'_supervise"?\s+"?{re.escape(cid)}"?(?:\s|$)', table[pid]["command"]):
            found.append((pid, f"campaign supervisor of {_shown(cid)}",
                          f"{_kill(pid)}, then `tempo_campaign.py repair {_shown(cid)}`"))
    return found


def _notify_files(cache):
    notify = cache / "notify"
    lists = [notify / "digest.json", notify / "held.json"]
    return [*_visible(notify / "waits", ".json"), *(path for path in lists if _is_file_there(path))]


def _notify_locks(cache):
    """The locks of the ledgers, of the hold timers and of the digest."""
    waits, digest = cache / "notify" / "waits", cache / "notify" / "digest.lock"
    return [*_visible(waits, ".lock"), *_visible(waits, ".hold"), *([digest] if _is_file_there(digest) else [])]


def _notify_rows(path, data):
    if path.name == "held.json":
        events = _object(data, list, "list")
        if not all(isinstance(e, dict) for e in events):
            raise ValueError("it holds an event that is no object")
        return [("held", "", e) for e in events]
    value = _object(data)
    if path.name == "digest.json" and path.parent.name == "notify":
        days = [(date, day) for date, day in value.items() if isinstance(day, dict)]
        claims = [("digest", f"{date}/{key}", entry) for date, day in days for key, entry in day.items()]
        if len(days) != len(value) or not all(isinstance(entry, dict) for _, _, entry in claims):
            raise ValueError("it holds a claim that is no object")
        return claims
    if isinstance(value.get("dir"), str) and "\0" in value["dir"]:
        raise ValueError("it names a folder with a NUL character")
    return [("wait", path.stem, value)]  # the folder's tag


_HOLD = re.compile(r'tempo_notify\.py"?\s+"?hold"?\s+"?(.+?)"?\s+--seq\s+(\d+)')


def _notify_holders(cache, table):
    """The hold timers of an older notifier that run on a wait of this cache: each holds its .hold file open."""
    found = []
    for pid, process in sorted(table.items()):
        timer = _HOLD.search(process["command"])
        if not timer:
            continue
        folder, seq = timer.groups()
        if _is_file_there(cache / "notify" / "waits" / f"{tempo_procs.tag(folder)}.{seq}.hold"):
            found.append((pid, f"hold timer of {_shown(folder)}", _kill(pid)))
    return found


# ---------- the run group: the claims files, and the locks of the heavy slots and named locks ----------

def _lock_folder():
    """Where an older tempo_run.py keeps its locks."""
    return Path(os.environ.get("TEMPO_LOCK_DIR") or Path.home() / ".cache" / "tempo" / "locks")


def _held(path):
    """Whether a process holds the lock file `path`, tried without waiting."""
    try:
        with open(path, "r+", encoding="utf-8") as f:
            try:
                tempo_os.lock(f, block=False)
            except OSError:
                return True
    except FileNotFoundError:
        return False
    except OSError as e:
        raise StoreError(f"{_shown(path)}: {e.strerror or e}") from e
    return False


def old_lock_held(name):
    """Whether a run of an older version holds the lock file of the lease `name`, `heavy:<i>` or `run:<name>`."""
    kind, _, rest = name.partition(":")
    return _held(_lock_folder() / (f"heavy-{rest}.lock" if kind == "heavy" else f"{rest}.lock"))


def _claims(cache, suffix):
    """The claims files of the fleet and of each campaign, or with `.lock` the files beside them."""
    return [*_visible(cache / "fleet" / "claims", suffix),
            *(folder / name for folder in _campaign_folders(cache) for name in _names(folder)
              if name.startswith("claims.") and name.endswith(suffix))]


def _run_files(cache):
    return _claims(cache, ".json")


def _run_locks(cache):
    return [*_visible(cache / "locks", ".lock"), *_claims(cache, ".lock")]


def _run_rows(path, data):
    cards = _object(data)
    if not all(isinstance(entry, dict) for entry in cards.values()):
        raise ValueError("it holds a claim that is no object")
    record = tempo_procs.claims_name(path)
    return [("claims", f"{record}/{card}", entry) for card, entry in cards.items()]


_WORKER = re.compile(r'tempo_run\.py"?\s+"?--worker"?\s+"?(.+?)"?\s*$')
_SLOT_PID = re.compile(r"\| pid (\d+) \|")


def _lock_holder(path, table):
    """The pid of the older run that holds `path`, or None: a heavy slot's file names it, a named lock's run is found
    by the options of the workers that run."""
    if re.fullmatch(r"heavy-\d+\.lock", path.name):
        found = _File(path)
        named = _SLOT_PID.search((found.data or b"").decode("utf-8", "replace"))
        return int(named.group(1)) if named and int(named.group(1)) in table else None
    for pid, process in sorted(table.items()):
        worker = _WORKER.search(process["command"])
        options = worker and _read_object(Path(worker.group(1)) / "opts.json")
        if options and options.get("lock") == path.stem:
            return pid
    return None


def _run_holders(cache, table):
    """The runs of an older tempo_run.py that hold a lock of this cache."""
    try:
        locks = _visible(cache / "locks", ".lock")
    except OSError:  # the import does not run either: the folder is named where it is listed
        return []
    found = []
    for path in locks:
        if not _held(path):
            continue
        pid = _lock_holder(path, table)
        if pid is None:
            found.append((None, f"run that holds {_shown(path)}", "wait for it, or end that process"))
        else:
            found.append((pid, f"run that holds {_shown(path.name)}", f"wait for it, or `{_kill(pid)}`"))
    return found


CACHE_GROUPS = {"fleet": CacheGroup(_fleet_files, _fleet_locks, _fleet_rows, _fleet_holders),
                "campaign": CacheGroup(_campaign_files, _campaign_locks, _campaign_rows, _campaign_holders),
                "notify": CacheGroup(_notify_files, _notify_locks, _notify_rows, _notify_holders),
                "run": CacheGroup(_run_files, _run_locks, _run_rows, _run_holders)}


def records_in(kind, path, record=""):
    """[(key, record)] of a file of many records, None when it cannot be read. `record`: a claims file's."""
    found = _File(path)
    if found.data is None:
        return None
    try:
        if kind in ("usage", "ledger", "digest"):
            group = "notify" if kind == "digest" else "fleet"
            return [(key, rec) for _, key, rec in CACHE_GROUPS[group].rows(path, found.data)]
        value = json.loads(found.data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if kind == "held":  # its rows have no key
        return [("", e) for e in value if isinstance(e, dict)] if isinstance(value, list) else None
    return [(f"{record}/{card}", e) for card, e in value.items()] if isinstance(value, dict) else None


def _unimported(imported):
    """The groups of the cache that are not imported yet: an older process of one of them holds the import back."""
    return [g for g in GROUPS if g in CACHE_GROUPS and g not in imported]


def _read_group(world, group, entry, unread):
    """The files of a group of the cache: each with its records, or why it cannot be taken."""
    cache, found = _cache(), []
    for kind, listing in (("data", entry.files), ("locks", entry.locks)):
        try:
            paths = listing(cache)
        except OSError as e:
            unread(Path(e.filename or cache), e)
            world.unlisted.add(group)
            continue
        for path in paths:
            read = _File(path)
            if kind == "locks":
                if read.hash is not None:
                    world.locks.setdefault(group, []).append(read)
                continue
            rows, why = None, read.error
            if not why:
                try:
                    rows = entry.rows(path, read.data)
                except ValueError as e:
                    why = str(e)
            found.append((read, rows, why))
    if found:
        world.cache[group] = found


class _World:
    """What is on disk: the task folders that hold old files, the registry records, the session files and the files
    of the groups of the cache."""

    def __init__(self):
        self.tasks = []
        self.records = []  # registry records
        self.sessions = []
        self.lines = []  # what is named whether or not anything is imported
        self.gone_lines, self.gone_records = set(), 0  # those of them an import counts instead, and their records
        self.bad = {}  # path -> (hash, why): a file of the cache that cannot be read
        self.kept = set()  # paths of the cache that stay, so that a later run finds a folder again
        self.machines = set()  # folders that are, or may be, the machine's own tasks, under TEMPO_CACHE
        self.skip = set()  # the real paths --skip names
        self.gone = {}  # folder -> why it is not there
        self.refused = {}  # real path -> (a folder that is there and is never taken, why)
        self.claim_locks = []
        self.looked = set()  # the real paths of the checkouts whose whole `.tempo/` was looked at
        self.cache = {}  # group of the cache -> [(file, its records or None, why none)]
        self.locks = {}  # group of the cache -> its lock files
        self.unlisted = set()  # the groups of the cache with a folder that cannot be listed
        self.unread = 0  # places that cannot be listed or asked for: what they hold is not known to be nothing


def _names(folder):
    """The names in a folder of the cache: none only when it is not there. OSError when it cannot be listed."""
    try:
        return sorted(os.listdir(folder))
    except FileNotFoundError:
        return []


def _listed(folder, unread=None):
    """The records of a folder of the cache. One that cannot be listed goes to `unread`, else it raises."""
    try:
        return [folder / name for name in _names(folder) if name.endswith(".json") and not name.startswith(".")]
    except OSError as e:
        if not unread:
            raise
        unread(folder, e)
        return []


def _state_of(folder):
    """The parent and children folders a state.json names, for finding more tasks; nothing when it cannot be read."""
    found = _File(folder / "state.json")
    state, why = _json_file(found, dict, "object") if found.data is not None else (None, "unread")
    if why:
        return []
    children = state.get("children")
    named = [state.get("parent")]
    if isinstance(children, dict):
        named += [c.get("folder") for c in children.values() if isinstance(c, dict)]
    return [x for x in named if isinstance(x, str) and x and "\0" not in x]


def _may_follow(folder):
    """Whether a `parent` or child link may bring `folder` into the import, which deletes its old files: links resolved
    it lies directly in a `.tempo/` or in that one's archive, and its state.json is a task's of TEMPO."""
    top = Path(os.path.realpath(folder)).parent
    top = top.parent if top.name == "archive" else top
    if top.name != ".tempo":
        return False
    found = _File(folder / "state.json")
    state, why = _json_file(found, dict, "object") if found.data is not None else (None, "unread")
    return not why and all(isinstance(state.get(k), str) and state[k] for k in ("task", "flow"))


def _campaign_records(cache, unread):
    """Each campaigns/<id>/campaign.json that is there."""
    out, top = [], cache / "campaigns"
    try:
        names = _names(top)
    except OSError as e:
        unread(top, e)
        return out
    for name in names:
        path = top / name / "campaign.json"
        try:
            os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            unread(top / name, e)
            continue
        out.append(path)
    return out


def _other_records(cache, unread):
    """The task folders that fleet, campaign and wait records name. Those files belong to later groups and stay."""
    out = []
    for path in [*_listed(cache / "fleet", unread), *_campaign_records(cache, unread),
                 *_listed(cache / "notify" / "waits", unread)]:
        found = _File(path)
        value, why = _json_file(found, dict, "object") if found.data is not None else (None, "unread")
        if why:
            continue
        nodes = value.get("nodes")
        named = [value.get("task_dir"), value.get("dir")]
        if isinstance(nodes, dict):
            named += [n.get("task_dir") for n in nodes.values() if isinstance(n, dict)]
        out += [x for x in named if isinstance(x, str) and x and "\0" not in x]
    return out


def _cwd_checkout():
    with contextlib.suppress(OSError):
        here = Path.cwd().resolve()
        return next((p for p in (here, *here.parents) if _there(p / ".tempo")), None)
    return None


def _why_gone(folder):
    """Why the folder cannot be read, None when it can."""
    try:
        os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        try:
            holder = _there(tempo_state._place(folder)[0])
        except OSError:
            holder = None
        if holder is None:
            return "the folder may not be entered"
        return GONE if holder else "its checkout or disk is not there"
    except OSError as e:
        return f"the folder may not be entered: {e.strerror or e}"
    return None


def _find_tops(checkouts):
    """Note the checkouts whose `.tempo` is a link, the one the command runs in first: a folder that is named by its
    real path is then the task of that checkout. A link to another checkout's `.tempo` is left out: it is that one's."""
    tempo_state._TOPS.clear()
    for holder in filter(None, [_cwd_checkout(), *checkouts]):
        link = Path(os.path.realpath(holder)) / ".tempo"
        real = os.path.realpath(link)
        if os.path.basename(real) != ".tempo" and _there(real):
            tempo_state._TOPS.setdefault(real, link)


def _scan(checkouts, skip):
    """Read what is on disk. `checkouts`: the folders the store knows. Under TEMPO_CACHE only the cache and the exact
    folders its records name are read."""
    world, cache, scoped = _World(), _cache(), _scoped()
    world.skip = skip
    checkouts = [*checkouts, *_NAMED]
    named = []  # (folder, whether a registry record or a session names it)
    passed = set()  # the real paths of the folders this run leaves
    _find_tops(checkouts)

    def unread(path, error):
        world.unread += 1
        world.lines.append(f"SKIPPED: {_shown(path)}: it cannot be read: {error.strerror or error}")

    def unlisted(*_):
        world.unread += 1

    for path in _listed(tempo_procs.HOME_CACHE / "tasks", unread):
        found = _File(path)
        value, why = _json_file(found, dict, "object")
        if not why and not isinstance(value.get("dir"), str):
            why = "it names no folder"
        if why:
            world.bad[str(path)] = (found.hash, why)
            continue
        world.records.append(_Listed(path, value, found))
        named.append((value["dir"], True))
    # one that cannot be listed gives none here: _waits(), which every change asks first, refuses it
    for path in _listed(cache / "sessions", unlisted):
        if not path.stem.isdigit():
            continue
        found = _File(path)
        value, why = _json_file(found, list, "list")
        if not why and not all(isinstance(x, str) and "\0" not in x for x in value):
            why = "it is no list of folders"
        if why:
            world.bad[str(path)] = (found.hash, why)
            continue
        world.sessions.append(_Listed(path, value, found))
        named += [(x, True) for x in value]
    named += [(x, False) for x in _other_records(cache, unread)]
    if not scoped:
        cwd = _cwd_checkout()
        named += [(str(c), None) for c in ([cwd] if cwd else []) + [Path(c) for c in checkouts]]

    mine, untold = set(), []  # untold: what may name more of the machine's own tasks and cannot be read
    if scoped and os.path.realpath(cache) != os.path.realpath(_home_cache()):
        def closed(path, error):
            unread(path, error)
            untold.append(path)

        for path in _listed(_home_cache() / "tasks", closed):
            found = _File(path)
            value, why = _json_file(found, dict, "object")
            if not why and isinstance(value.get("dir"), str):
                mine.add(os.path.realpath(value["dir"]))
            elif not _gone(path):
                world.lines.append(f"SKIPPED: {_shown(path)}: {why or 'it names no folder'}")
                untold.append(path)

    seen, scanned, queue = set(), set(), []

    def beside(holder):
        if scoped or holder in scanned:
            return
        scanned.add(holder)
        for top in (holder / ".tempo", holder / ".tempo" / "archive"):
            try:
                names = sorted(os.listdir(top))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as e:
                unread(top, e)
                break  # nothing below a closed folder can be asked for either
            for name in names:  # one by one: what cannot be asked about hides no other
                try:
                    if stat.S_ISDIR(os.stat(top / name).st_mode) and holds_old(top / name):
                        queue.append((str(top / name), False))
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError as e:
                    unread(top / name, e)

    for group in GROUPS:
        if group in CACHE_GROUPS:
            _read_group(world, group, CACHE_GROUPS[group], unread)

    queue += named
    refused = world.refused
    while queue:
        linked = len(queue[0]) > 2
        text, told = queue.pop(0)[:2]
        if told is None:  # a checkout
            beside(Path(text))
            continue
        folder = Path(os.path.expanduser(text))
        if not folder.is_absolute() or "\0" in text:
            continue
        folder = Path(os.path.abspath(folder))  # as it is spelt: a `.tempo` that is a link stays in its checkout
        spelt = tempo_state._spelt(folder)  # a record of 0.53.1 names the real path: here it is spelt so too
        if spelt and not _foreign(Path(spelt[0], spelt[1])):
            folder = Path(spelt[0], spelt[1])
        real = os.path.realpath(folder)
        if _passed(folder):
            passed.add(real)
            continue
        why = None
        if _links_out(folder) and not told:  # a record or session of this machine that names it vouches for it
            why = LEADS_OUT
        elif linked and not _may_follow(folder):
            why = "a parent or child link names it and is not followed: it is no TEMPO task folder directly in a .tempo/"
        why = why or _foreign(folder)
        if why and not _why_gone(folder) and holds_old(folder):
            refused[real] = (folder, why)  # not `seen`: a record or a checkout may still name its real path
            if told:  # a record or session names it: the rest of its checkout is looked at all the same
                beside(tempo_state._place(folder)[0])
            continue
        if real in seen:
            if told and folder in world.gone:
                world.gone[folder] = (world.gone[folder][0], True)
            continue
        seen.add(real)
        why = _why_gone(folder)
        if why:
            world.gone[folder] = (why, told)
            continue
        holder = tempo_state._place(folder)[0]
        if not linked:  # a link brings in the folder it names, not the rest of its checkout
            beside(holder)
        if not holds_old(folder):
            continue
        if not scoped:
            for other in _state_of(folder):
                other = Path(other)
                queue.append((str(other if other.is_absolute() else holder / other), False, "link"))
        if real in mine:
            world.machines.add(real)
            world.lines.append(f"SKIPPED: {_shown(folder)}: it is a task of this machine's own registry; `db import-files` "
                               "without TEMPO_CACHE imports it")
            continue
        if untold:  # taken, it would leave the machine's own store without it
            world.machines.add(real)
            world.lines.append(f"SKIPPED: {_shown(folder)}: it may be a task of this machine's own registry, which cannot "
                               f"be told while {_shown(untold[0])} cannot be read")
            continue
        world.tasks.append(_Task(folder, skip))
    world.tasks.sort(key=lambda t: str(t.folder))
    world.looked = {os.path.realpath(h) for h in scanned}
    for real in seen & refused.keys():  # taken by another name
        del refused[real]
    world.lines += [f"SKIPPED: {_shown(folder)}: {why}" for _, (folder, why) in sorted(refused.items())]
    # what names a folder that is refused or passed over stays, as for one that may not be entered
    stay = refused.keys() | passed
    world.kept.update(str(r.path) for r in world.records if os.path.realpath(r.value["dir"]) in stay)
    world.kept.update(str(x.path) for x in world.sessions if stay & set(map(os.path.realpath, x.value)))
    gone = set()  # the real paths of the folders that are not there, which records or sessions name
    for folder, (why, told) in sorted(world.gone.items()):
        if told:
            line = f"SKIPPED: {_shown(folder)}: {why}; no task is made for it"
            world.lines.append(line)
            if why == GONE:  # one whose checkout or disk is not there is named: it can come back
                world.gone_lines.add(line)
                gone.add(os.path.realpath(folder))
        if why.startswith("the folder may not"):  # it is there: what names it stays, so that a later run finds it
            real = os.path.realpath(folder)
            world.kept.update(str(r.path) for r in world.records if os.path.realpath(r.value["dir"]) == real)
            world.kept.update(str(s.path) for s in world.sessions if real in map(os.path.realpath, s.value))
    named = [[r.value["dir"]] for r in world.records] + [s.value for s in world.sessions]
    world.gone_records = sum(any(os.path.realpath(x) in gone for x in dirs) for dirs in named)
    for path, (_, why) in sorted(world.bad.items()):
        world.lines.append(f"SKIPPED: {_shown(path)}: {why}")
    if not scoped:
        # not a checkout only a link leads to
        for holder in sorted({t.holder for t in world.tasks if os.path.realpath(t.holder) in world.looked}):
            path = holder / ".tempo" / CLAIM_LOCK
            try:
                if stat.S_ISREG(os.stat(path).st_mode):
                    world.claim_locks.append(_File(path))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as e:
                unread(path, e)
    return world


def _signature(world):
    files = [f for t in world.tasks for f in t.files.values()]
    files += [r.file for r in world.records + world.sessions]
    files += [f for found in world.cache.values() for f, _, _ in found]
    return {str(f.path): f.hash for f in files}


def _counted(world):
    """The lines of a scan as an import says them: the records of task folders that are gone from a checkout that is
    there are counted, not named. A dry run names each."""
    lines = [x for x in world.lines if x not in world.gone_lines]
    n = world.gone_records
    if n:
        what, them = ("record of a task folder that is", "it") if n == 1 else ("records of task folders that are", "them")
        lines.append(f"SKIPPED: {n} {what} gone: db import-files --dry-run and the Backup name {them}")
    return lines


# ---------- what the store knows ----------

def _known(db, group):
    """{path: row} of the files of a group that the store records."""
    return {r["path"]: r for r in db.all("SELECT uid, path, hash, state, backup_path, backup_hash FROM imported_files "
                                          "WHERE machine_id = ? AND import_group = ?",
                                          (tempo_state._machine(db), group))}


def _imported(db):
    """{group: (uid of its row, when)}."""
    return {r["import_group"]: (r["uid"], r["imported_at"])
            for r in db.all("SELECT uid, import_group, imported_at FROM imports WHERE machine_id = ?",
                            (tempo_state._machine(db),))}


def _checkouts(db):
    """The stored checkouts a run looks at: those a session of this machine names a task of, and those a fleet, campaign
    or wait record of it names. A row that only a task's parent or child link made, or an import through one, is no
    licence to scan that checkout."""
    text = [r["value"] for r in db.all("SELECT value FROM attrs WHERE owner_uid NOT IN (SELECT uid FROM tasks) "
                                       "AND value LIKE ?", ('%{"$%',))]
    text += [r["value"] for r in db.all("SELECT value FROM campaign_nodes WHERE value LIKE ?", ('%{"$%',))]
    text = "\n".join(text)
    named = set(re.findall(r'"\$place": \["([^"]*)"', text))
    tasks = set(re.findall(r'"\$task": "([^"]*)"', text))
    tasks.update(r["task_uid"] for r in db.all("SELECT task_uid FROM session_tasks"))
    named.update(r["checkout_uid"] for r in db.all("SELECT uid, checkout_uid FROM tasks") if r["uid"] in tasks)
    return [r["path"] for r in db.all("SELECT uid, path FROM checkouts WHERE machine_id = ? ORDER BY path",
                                      (tempo_state._machine(db),)) if r["uid"] in named]


def _seen(db):
    """The checkouts an import has recorded something of: one with a task, or with a file below its `.tempo/` that was
    taken. A stored link to a folder makes a row in `checkouts` too, so that row alone tells nothing. One that only a
    link brought tasks in from is left out: the rest of its `.tempo/` was never looked at."""
    machine, below = tempo_state._machine(db), f"{os.sep}.tempo{os.sep}"
    held = db.all("SELECT c.path FROM checkouts c JOIN tasks t ON t.checkout_uid = c.uid WHERE c.machine_id = ?",
                  (machine,))
    files = db.all("SELECT path FROM imported_files WHERE machine_id = ? AND state <> 'skipped'", (machine,))
    return {os.path.realpath(x) for x in [r["path"] for r in held]
            + [r["path"].rsplit(below, 1)[0] for r in files if below in r["path"]]} - _linked_only(db).keys()


_LINKED = "linked_only"  # an attribute of a checkout's row: when a link first brought a task in from it


def _checkout_rows(db):
    return [(r["uid"], os.path.realpath(r["path"])) for r in
            db.all("SELECT uid, path FROM checkouts WHERE machine_id = ?", (tempo_state._machine(db),))]


def _linked_only(db):
    """{real path: since when} of the checkouts that only a task link brought tasks in from."""
    found = {path: tempo_state._attrs(db, uid).get(_LINKED) for uid, path in _checkout_rows(db)}
    return {path: since for path, since in found.items() if isinstance(since, str)}


def only_there(holder):
    """The checkout `holder` when only a command that runs in it imports its old files, else None: just a link led to
    it, and this one runs elsewhere."""
    with _store().read() as db:
        linked = os.path.realpath(holder) in _linked_only(db)
    here = _cwd_checkout()
    return holder if linked and not (here and os.path.realpath(here) == os.path.realpath(holder)) else None


def _mark_linked(db, world, made, seen):
    """Note the checkouts an import took tasks from without looking at the whole of them, and drop the note of those it
    did look at. `made`: the (task, uid) it inserted. `seen`: what `_seen` gave before."""
    linked = {os.path.realpath(task.holder) for task, _ in made} - world.looked - seen
    noted, at = _linked_only(db), tempo_state._stamp()
    for uid, path in _checkout_rows(db):
        if path in linked or path in world.looked:
            tempo_state._set_attr(db, uid, _LINKED, noted.get(path, at) if path in linked else tempo_state._MISSING)


def _fresh(found, known):
    """Whether this file is one still to be taken: not one that waits for its deletion, and not one that is gone."""
    row = known.get(str(found.path))
    if not row or row["hash"] != found.hash or found.hash is None:
        return True
    if row["state"] == "imported":
        return False
    return row["state"] != "deleted" or os.path.exists(found.path)


def _fresh_data(task, known):
    return [name for name, f in task.files.items() if name in DATA and _fresh(f, known)]


# ---------- live older processes ----------

UNLISTED = ("the processes cannot be listed, so it cannot be told whether an older session is running: nothing is "
            "changed")


def _processes():
    """The process table. StoreError when there is none: a table without this process is no table, and macOS gives an
    empty one when `ps` is refused."""
    try:
        table = tempo_procs.snapshot()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
        raise StoreError(f"{UNLISTED} ({e})") from e
    if os.getpid() not in table:
        raise StoreError(UNLISTED)
    return table


def _waits(world, left=(), groups=()):
    """One line per older process that runs: a session named by a sessions/<pid>.json of the cache, and under
    TEMPO_CACHE one of this machine's cache that lists a folder of this import, and the live older processes of each
    of `groups`, the groups of the cache that are not imported yet. `left`: the files an earlier run recorded and has
    not deleted yet, which the deletion takes whatever the scan finds. StoreError when there is a session file, or a
    file of one of `groups`, and the processes cannot be listed."""
    found = []
    try:
        for path in _listed(_cache() / "sessions"):
            if path.stem.isdigit():
                found.append((path, None))
        if _scoped() and os.path.realpath(_cache()) != os.path.realpath(_home_cache()):
            folders = {os.path.realpath(t.folder) for t in world.tasks} \
                | {os.path.realpath(os.path.dirname(path)) for path in left}
            found += [(path, folders) for path in _listed(_home_cache() / "sessions") if path.stem.isdigit()]
    except OSError as e:
        raise StoreError(f"{_shown(e.filename)}: it cannot be listed, so it cannot be told whether an older session is "
                         f"running: nothing is changed ({e.strerror or e})") from e
    cache, asked = _cache(), []
    for group in groups:
        try:
            # a hold timer may run with no ledger yet, and an older run with no claim: a lock file is all there is
            if CACHE_GROUPS[group].files(cache) \
                    or any(p.suffix == ".hold" or p.parent.name == "locks" for p in CACHE_GROUPS[group].locks(cache)):
                asked.append(CACHE_GROUPS[group])
        except OSError:  # the scan names it, and the group is not imported while it cannot be listed
            continue
    if not found and not asked:
        return []
    table, lines = _processes(), []
    for path, only in found:
        pid = int(path.stem)
        process = table.get(pid)
        if not process or not tempo_procs.is_claude(pid, table):
            continue
        try:
            dirs = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            dirs = None
        try:
            written = os.stat(path).st_mtime
        except FileNotFoundError:
            continue
        except OSError:
            written = time.time()
        if written < time.time() - process["age_s"] - 2:  # the pid was used again since
            continue
        if not isinstance(dirs, list):  # it may name any folder of this import
            lines.append(f"IMPORT WAITS: session pid {pid} (its session file {_shown(path)} cannot be read): close it")
            continue
        dirs = [x for x in dirs if isinstance(x, str)]
        if only is not None:
            dirs = [x for x in dirs if "\0" not in x and os.path.realpath(x) in only]
            if not dirs:
                continue
        lines.append(f"IMPORT WAITS: session pid {pid} ({', '.join(map(_shown, dirs)) or 'no task folder'}): close it")
    for entry in asked:
        for pid, what, how in entry.holders(cache, table):
            lines.append(f"IMPORT WAITS: {what}{'' if pid is None else f' pid {pid}'}: {how}")
    return lines


# ---------- insert and compare ----------

def _equal_time(a, b):
    """Whether `b` is the instant `a` is, at the precision `a` is written with."""
    if not (_TIMED.fullmatch(a) and _TIMED.fullmatch(b)):
        return False
    try:
        x, y = (dt.datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (a, b))
    except ValueError:
        return False
    if "." not in a:
        y = y.replace(microsecond=0)
    return x == y


def _same_folder(a, b, base):
    if not (isinstance(a, str) and isinstance(b, str) and a and b) or "\0" in a or "\0" in b:
        return False
    return os.path.realpath(os.path.join(base, a)) == os.path.realpath(os.path.join(base, b))


def _differs(source, built, base, at=()):
    """The first field in which `built` is not `source`, None when there is none. `base`: the checkout folder, from
    which a relative folder is read."""
    name = ".".join(map(str, at)) or "value"
    if isinstance(source, dict) and isinstance(built, dict):
        for key in [*source, *(k for k in built if k not in source)]:
            if key not in source or key not in built:
                return ".".join(map(str, (*at, key)))
            found = _differs(source[key], built[key], base, (*at, key))
            if found:
                return found
        return None
    if isinstance(source, list) and isinstance(built, list):
        if len(source) != len(built):
            return name
        return next(filter(None, (_differs(a, b, base, (*at, i)) for i, (a, b) in enumerate(zip(source, built)))), None)
    if type(source) is type(built) and source == built:
        return None
    if isinstance(source, str) and isinstance(built, str):
        folder = at in (("parent",), ("task_dir",), ("dir",)) or (len(at) == 3 and (at[0], at[2]) in (("children", "folder"),
                                                                                           ("nodes", "task_dir")))
        if _equal_time(source, built) or (folder and _same_folder(source, built, base)):
            return None
    return name


def _wanted(task):
    """The state the rows shall give back: the source as it is, but a wait on state.md, which goes, is one on
    task.md."""
    state = dict(task.state)
    if state.get("waiting") == "state.md":
        state["waiting"] = "task.md"
    return state


def _rebuild(db, uid):
    """The records of a task's rows: what is compared with the source."""
    row = tempo_state._row(db, uid)
    return {"state": dict(tempo_state._load(db, row)),
            "events": [tempo_state._loads(r["value"]) for r in
                       db.all("SELECT value FROM events WHERE task_uid = ? ORDER BY position", (uid,))],
            "procs": [tempo_state._loads(r["value"]) for r in tempo_state._proc_rows(db, uid)],
            "claim": tempo_state._attrs(db, uid).get("claim")}


class _Result:
    def __init__(self):
        self.lines, self.mismatches, self.files, self.skipped, self.kept = [], [], [], {}, {}
        self.tasks = self.claims = self.sessions = self.records = 0
        self.group = None  # the group of the cache whose records are counted
        self.made = []  # (task, uid)

    def counts(self):
        out = []
        for n, one, many in ((self.tasks, "task", "tasks"), (self.claims, "claimed folder", "claimed folders"),
                             (self.sessions, "session", "sessions"),
                             (self.records, f"{self.group} record", f"{self.group} records")):
            if n:
                out.append(f"{n} {one if n == 1 else many}")
        return ", ".join(out)


def _classify(db, task):
    """("new", uid or None), ("claimed", row) or ("conflict", None): what the store holds for this folder."""
    marker = tempo_state._read_marker(task.folder)
    here = tempo_state._row_at(db, task.holder, task.rel)
    if marker:
        row = tempo_state._row(db, marker)
        if row:
            open_it = row["status"] == tempo_state.CLAIMED and task.state is not None \
                and here and here["uid"] == marker
            return ("claimed", row) if open_it else ("conflict", None)
        if here:
            return "conflict", None
        return "new", marker if re.fullmatch(r"[0-9a-f]{32}", marker) else None
    if not here:
        return "new", None
    if here["status"] == tempo_state.CLAIMED and task.state is not None:
        return "claimed", here
    if here["marked_at"]:  # the folder was made again
        tempo_state._update(db, "tasks", {"uid": here["uid"]}, {"replaced_at": tempo_state._stamp()})
        return "new", None
    return "conflict", None


def _insert_task(db, task, key):
    """Make or open the rows of one folder. Returns (uid, whether it is a claim alone), None for a conflict."""
    kind, found = _classify(db, task)
    if kind == "conflict":
        return None
    at = tempo_db.utc_text(task.mtime(task.source or ".claim"))
    old = {}
    if kind == "claimed":
        uid, checkout = found["uid"], found["checkout_uid"]
        old = tempo_state._load(db, found)
    else:
        uid = found or tempo_state._uid()
        if found:  # the Marker names a task the store lost: what is left under its uid is not this one's
            for table, column in (("procs", "task_uid"), ("events", "task_uid"), ("attrs", "owner_uid")):
                tempo_state._delete(db, table, {column: found})
        checkout = tempo_state._checkout(db, task.holder, key)
        tempo_state._insert(db, "tasks", {"uid": uid, "checkout_uid": checkout, "folder": task.rel,
                                          "label": task.folder.name}, at)
    if task.state is not None:
        # the import takes tasks of any checkout: the folder it runs in says nothing about a relative parent or child
        columns, _ = tempo_state._apply(db, uid, task.folder, old, _wanted(task), at, cwd=False)
        tempo_state._update(db, "tasks", {"uid": uid}, {**columns, "written_at": at}, step=0, at=at)
    else:
        tempo_state._set_attr(db, uid, "claim", task.claim, at)
        tempo_state._update(db, "tasks", {"uid": uid}, {"status": tempo_state.CLAIMED}, step=0, at=at)
    if task.events:
        when = tempo_db.utc_text(task.mtime("events.jsonl"))
        last = db.one("SELECT MAX(position) AS n FROM events WHERE task_uid = ?", (uid,))["n"]
        for position, event in enumerate(task.events, 0 if last is None else last + 1):
            tempo_state._insert(db, "events", {"task_uid": uid, "position": position,
                                               "value": tempo_state._json(event)}, when)
    for position, row in enumerate(task.procs):
        pid = row.get("pid")
        tempo_state._insert(db, "procs", {
            "uid": tempo_state._uid(), "task_uid": uid, "label": row.get("label"),
            "pid": pid if type(pid) is int else 0,
            "start_token": None if row.get("start") is None else str(row["start"]),
            "position": position, "value": tempo_state._json(row)}, tempo_db.utc_text(task.mtime("procs.json")))
    tempo_state._claim_refs(db, uid, checkout, task.rel)
    return uid, task.state is None


def _task_at(db, folder):
    holder, rel, p = tempo_state._place(folder)
    row = tempo_state._row_at(db, holder, rel)
    return row["uid"] if row else None


def _insert_group(db, world, keys, held_changed):
    """Insert what the store does not know yet, rebuild it and compare. Writes rows into `db` and nothing anywhere
    else."""
    result, known, seen = _Result(), _known(db, "tasks"), _seen(db)
    held_folders = set()

    def hold(task, why):
        held_folders.add(os.path.realpath(task.folder))
        for name, found in task.files.items():
            if name in DATA and _fresh(found, known):
                said = why.get(name) or f"it stays with {', '.join(why)}"
                result.skipped[str(found.path)] = (found.hash, said)
                result.lines.append(f"SKIPPED: {_shown(found.path)}: {said}")

    result.skipped.update(world.bad)  # already named by the listing

    for task in world.tasks:
        fresh = _fresh_data(task, known)
        if not fresh:
            continue
        if task.folder in held_changed:
            hold(task, {fresh[0]: held_changed[task.folder]})
            continue
        if task.held:
            hold(task, task.held)
            continue
        try:
            made = _insert_task(db, task, keys.get(str(task.holder)))
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError) as e:
            raise _Unfit(task.folder, f"the store cannot take it: {e}") from e
        except StoreError as e:
            if str(task.folder) not in str(e):
                raise
            raise _Unfit(task.folder, str(e)) from e
        if made is None:
            result.lines.append(f"CONFLICT: {_shown(task.folder)}")
            for name in fresh:
                found = task.files[name]
                result.skipped[str(found.path)] = (found.hash, "the store holds this task already")
            continue
        uid, claim = made
        result.made.append((task, uid))
        result.claims += claim
        result.tasks += not claim
        for name, found in task.files.items():
            if name in task.left:
                if _fresh(found, known):
                    result.skipped[str(found.path)] = (found.hash, task.left[name])
                    result.lines.append(f"SKIPPED: {_shown(found.path)}: {task.left[name]}")
            elif _fresh(found, known):
                result.files.append(found)
        if task.bad_lines:
            path = _shown(task.files["events.jsonl"].path)
            result.lines += [f"SKIPPED: {path}: line {n} is no JSON object: it is not imported, the Backup holds it"
                             for n in task.bad_lines]

    def skipped(listed):
        """Whether --skip names this file of the cache: it stays, recorded with that reason."""
        if os.path.realpath(listed.path) not in world.skip:
            return False
        result.skipped[str(listed.path)] = (listed.file.hash, "skipped by --skip")
        result.lines.append(f"SKIPPED: {_shown(listed.path)}: skipped by --skip")
        return True

    # a session file that names a folder that waits stays: it may be all that finds it again
    for listed in world.sessions:
        if not _fresh(listed.file, known) or skipped(listed):
            continue
        dirs = {os.path.realpath(x) for x in listed.value}
        if str(listed.path) in world.kept or dirs & held_folders or dirs & world.machines:
            result.kept[str(listed.path)] = listed.file.hash
            continue
        uid = tempo_state._uid()
        at = tempo_db.utc_text(listed.file.mtime)
        tempo_state._insert(db, "sessions", {"uid": uid, "pid": int(listed.path.stem), "start_token": None,
                                             "plugin_version": None, "level": 0, "ended_at": at}, at)
        tasks = {_task_at(db, x) for x in listed.value if os.path.isdir(x)} - {None}  # False for a closed one
        for task_uid in sorted(tasks):
            tempo_state._insert(db, "session_tasks", {"session_uid": uid, "task_uid": task_uid}, at)
        linked = {r["task_uid"] for r in db.all("SELECT task_uid FROM session_tasks WHERE session_uid = ?", (uid,))}
        if linked != tasks:
            result.mismatches.append((listed.path, "dirs"))
        result.sessions += 1
        result.files.append(listed.file)

    for listed in world.records:
        if not _fresh(listed.file, known) or skipped(listed):
            continue
        folder = os.path.realpath(listed.value["dir"])
        if str(listed.path) in world.kept or folder in held_folders or folder in world.machines:
            result.kept[str(listed.path)] = listed.file.hash
            continue
        uid = _task_at(db, listed.value["dir"]) if os.path.isdir(folder) else None
        # the label as the record spells the folder, or as the folder a link leads to is called
        names = (None, Path(listed.value["dir"]).name, Path(folder).name)
        if uid and listed.value.get("task") not in names:
            result.mismatches.append((listed.path, "task"))
        result.files.append(listed.file)

    if result.files:
        holders = {str(t.holder) for t, _ in result.made}
        result.files += [f for f in world.claim_locks if str(f.path.parent.parent) in holders and _fresh(f, known)]

    # a parent or child that was claimed after its owner was written changed the owner's rows: the files' times again
    for task, uid in result.made:
        at = tempo_db.utc_text(task.mtime(task.source or ".claim"))
        for table, column in (("tasks", "uid"), ("attrs", "owner_uid"), ("task_items", "task_uid")):
            db.run(f"UPDATE {table} SET updated_at = ? WHERE {column} = ?", (at, uid))
    for task, uid in result.made:
        built = _rebuild(db, uid)
        base = str(task.holder)
        if task.state is not None:
            field = _differs(_wanted(task), built["state"], base)
            if field:
                result.mismatches.append((task.files[task.source].path, field))
        else:
            field = _differs(task.claim, built["claim"], base)
            if field:
                result.mismatches.append((task.files[".claim"].path, field))
        for name, source, rows in (("events.jsonl", task.events, built["events"]), ("procs.json", task.procs,
                                                                                    built["procs"])):
            field = _differs(source, rows[len(rows) - len(source):] if name == "events.jsonl" else rows, base)
            if field and name in task.files and name not in task.left:
                result.mismatches.append((task.files[name].path, field))
    if not _scoped():  # under TEMPO_CACHE only the folders that records name are read, and no link is followed
        _mark_linked(db, world, result.made, seen)
    return result


def _row_text(rec):
    """A numbered row as it is compared: the rows have no key, so an equal one is the same row."""
    return json.dumps(rec, sort_keys=True)


def _built_wait(db, uid):
    """The record of the wait row `uid`, as it reads back."""
    value = tempo_state._loads(db.one("SELECT value FROM waits WHERE uid = ?", (uid,))["value"])
    return tempo_state._with(value, "dir", lambda f: tempo_state._deref(db, f))


def _wait_task(db, tag, rec):
    """The uid of the task a ledger is of, None for none: that of the folder it names, else the task whose folder has
    the tag its file is named by."""
    folder = rec.get("dir")
    if isinstance(folder, str) and os.path.isabs(folder):
        return _task_at(db, folder)
    rows = db.all(tempo_state._TASK_ROW + "WHERE c.machine_id = ? AND t.replaced_at IS NULL",
                  (tempo_state._machine(db),))
    return next((row["uid"] for row in rows if tempo_procs.tag(tempo_state._folder_of(row)) == tag), None)


def _put_wait(db, tag, rec, at):
    """`_put` for a wait ledger: one row per task, and a row without a task for one whose folder is none."""
    task = _wait_task(db, tag, rec)
    held = db.all(f"SELECT uid FROM waits WHERE machine_id = ? AND task_uid {'= ?' if task else 'IS NULL'}",
                  (tempo_state._machine(db), *([task] if task else [])))
    for row in held:
        try:
            stored = _built_wait(db, row["uid"])
        except StoreError as e:
            if task:
                return "unreadable", e
            continue
        if _differs(rec, stored, "") is None:
            return "known", None
        if task or _same_folder(rec.get("dir"), stored.get("dir"), ""):
            return "conflict", None
    uid = tempo_state._uid()
    value = tempo_state._with(rec, "dir", lambda f: tempo_state._ref(db, f))
    tempo_state._insert(db, "waits", {"uid": uid, "task_uid": task, "value": tempo_state._json(value),
                                      **tempo_state._extra_columns(db, "wait", rec)}, at)
    return "added", [(tag, uid, _built_wait(db, uid))]


def _put(db, kind, key, rec, at, numbered):
    """Add the record of an old file unless the store holds one for it: ("added", its rows), ("known", None),
    ("conflict", None), or ("unreadable", why) when the stored record of its key cannot be read. `at`: the file's write
    time. `numbered`: {kind: how many rows of each text the store holds and no row of the files stands for yet}, filled
    at the first row of a kind, so that the stored rows are read once and a row that is there twice is two rows. A
    stored row that cannot be read is equal to none."""
    if kind == "wait":
        return _put_wait(db, key, rec, at)
    if kind in tempo_state._NUMBERED:
        if kind not in numbered:
            numbered[kind] = Counter(_row_text(x) for _, _, x in tempo_state._rows_of(db, kind, unreadable=[]))
        text = _row_text(rec)
        if numbered[kind][text]:
            numbered[kind][text] -= 1
            return "known", None
        table = tempo_state.KINDS[kind].table
        last = db.one(f"SELECT MAX(position) AS n FROM {table} WHERE machine_id = ?",
                      (tempo_state._machine(db),))["n"]
        where = {"position": 1 if last is None else last + 1}
    else:
        where, bad = tempo_state._where(kind, key), []
        held = tempo_state._rows_of(db, kind, where, bad)
        if bad:
            return "unreadable", bad[0][1]
        if held:
            return ("known" if _differs(rec, held[0][2], "") is None else "conflict"), None
    if kind in tempo_state._OWN_ROWS:
        tempo_state._save_own(db, kind, key, None, {}, rec, at)
    else:  # a watcher of an older TEMPO is of level 0, whatever this version's level is
        tempo_state._save_value(db, kind, where, None, {}, rec, at, {"level": 0} if kind == "watcher" else None)
    return "added", tempo_state._rows_of(db, kind, where)


def _cache_plan(group):
    """The plan of a group of the cache: the records each file gives are added to the store and compared."""
    def plan(db, world, keys, held):
        result, known, numbered = _Result(), _known(db, group), {}
        result.group = group
        for found, rows, why in world.cache.get(group, []):
            if not _fresh(found, known):
                continue
            path = str(found.path)
            if os.path.realpath(path) in world.skip:
                why = "skipped by --skip"
            why = held.get(found.path) or why
            if why:
                result.skipped[path] = (found.hash, why)
                result.lines.append(f"SKIPPED: {_shown(path)}: {why}")
                continue
            conflict, unreadable = False, None
            try:
                for kind, key, rec in rows:
                    did, made = _put(db, kind, key, rec, tempo_db.utc_text(found.mtime), numbered)
                    conflict = conflict or did == "conflict"
                    if did == "unreadable":
                        unreadable = made
                    if did != "added":
                        continue
                    result.records += 1
                    field = _differs(rec, made[0][2] if made else None, "")
                    if field:
                        result.mismatches.append((found.path, field))
            except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError) as e:
                raise _Unfit(found.path, f"the store cannot take it: {e}") from e
            if unreadable:  # this file alone: it is kept until the stored record can be read
                why = f"the store's record of it cannot be read: {unreadable}"
                result.skipped[path] = (found.hash, why)
                result.lines.append(f"SKIPPED: {_shown(path)}: {why}")
            elif conflict:
                result.skipped[path] = (found.hash, "the store holds another version of a record in it")
                result.lines.append(f"CONFLICT: {_shown(path)}")
            else:
                result.files.append(found)
        if result.files:
            result.files += [f for f in world.locks.get(group, []) if _fresh(f, known)]
        return result

    return plan


def _mismatch_lines(mismatches):
    return [f"REFUSED: {_shown(path)}: {field} does not read back from the store as it is in the file, so nothing is "
            f"imported or deleted. To keep that file and import the rest: {_command('--skip', str(path))}"
            for path, field in mismatches]


def _keys(world):
    """{checkout folder: its remote's repo key}. Runs git, so before any transaction."""
    return {str(h): tempo_state._remote_key(h) for h in sorted({t.holder for t in world.tasks})}


@contextlib.contextmanager
def _scratch():
    """A store to try the import in: a copy of the active one when there is one. It is removed at the end."""
    folder = Path(tempfile.mkdtemp(prefix="tempo-import-"))
    try:
        target = folder / "tempo.db"
        tempo_db.snapshot(target)
        yield tempo_db.open_scratch(str(target), LIMIT)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _compare(groups, skip):
    """Try the import of `groups` in a copy of the store, one after the other. Returns (world, what each gave, the
    files an earlier import recorded and has not deleted yet, the groups of the cache that are not imported)."""
    with _scratch() as store:
        with store.read() as db:
            checkouts, unimported = _checkouts(db), _unimported(_imported(db))
            left = [path for group in GROUPS for path, row in sorted(_known(db, group).items())
                    if row["state"] == "imported" and _hash(path) == row["hash"]]
        world = _scan(checkouts, skip)
        keys, results = _keys(world), []
        held = {}
        for group in groups:
            while True:
                try:
                    with store.write() as db:
                        results.append(_PLANS[group](db, world, keys, held))
                    break
                except _Unfit as e:
                    held[e.folder] = e.why
    return world, results, left, unimported


# a group of the cache joins by its entry in CACHE_GROUPS and its place in GROUPS
_PLANS = {"tasks": _insert_group, **{group: _cache_plan(group) for group in CACHE_GROUPS}}


# ---------- the Backup ----------

def _arc(path):
    """The name of a file in a Backup: its real path without the leading separator."""
    real = os.path.realpath(path)
    drive, rest = os.path.splitdrive(real)
    return (drive.rstrip(":") + "/" if drive else "") + rest.replace(os.sep, "/").lstrip("/")


def _digest(files):
    text = "".join(sorted(f"{_arc(f.path)}\0{f.hash}\n" for f in files))
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _holds_exactly(path, files):
    """Why the Backup at `path` does not hold exactly `files` with their hashes, None when it does."""
    wanted = {_arc(f.path): f.hash for f in files}
    try:
        found = {}
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                if not member.isfile() or member.name in found:
                    return "it holds something that is no single file"
                found[member.name] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
    except Exception as e:  # any damage of a gzip or a tar
        return f"it cannot be read: {e}"
    return None if found == wanted else "it does not hold the files with the hashes that were read"


def _flush_folder(folder):
    if tempo_os.WINDOWS:  # it cannot flush a folder
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        tempo_os.flush(fd)
    finally:
        os.close(fd)


def _file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class _BackupFailed(Exception):
    def __init__(self, path, why):
        super().__init__(f"{path}: {why}")
        self.path, self.why = path, why


def _write_backup(folder, group, files):
    """A finished Backup of `files` in `folder`: {"path", "hash", "time", "size", "files"}. A complete one with the same
    digest is used again, and an unfinished one is removed. Every file is as it was read: _Changed else."""
    folder = Path(folder)
    files = list({_arc(f.path): f for f in files}.values())  # a link and the file it leads to are one
    digest = _digest(files)
    stem = f"{BACKUP_PREFIX}{group}-{dt.datetime.now(dt.timezone.utc):%Y%m%d}-{digest}"
    final = folder / f"{stem}.tar.gz"
    try:
        for part in sorted(folder.glob(f"{BACKUP_PREFIX}{group}-*.part")):
            if not tempo_db._not_a_file(part):
                os.remove(part)
        for found in sorted(folder.glob(f"{BACKUP_PREFIX}{group}-*-{digest}*.tar.gz")):
            if not tempo_db._not_a_file(found) and not _holds_exactly(found, files):
                final = found
                break
        else:
            number = 1
            while os.path.lexists(final):  # a damaged one stays where it is
                number += 1
                final = folder / f"{stem}-{number}.tar.gz"
            part = final.with_name(final.name + ".part")
            try:
                _fill_backup(part, files)
                why = _holds_exactly(part, files)
                if why:
                    raise _BackupFailed(final, why)
                _at("backup-written")
                try:
                    os.link(part, final)  # unlike a rename, it never replaces a file that is there
                    os.remove(part)
                except OSError:  # a file system without hard links
                    if os.path.lexists(final):
                        raise
                    os.rename(part, final)
                _flush_folder(folder)
            except Exception:
                with contextlib.suppress(OSError):
                    os.remove(part)
                raise
        info = os.stat(final)
        return {"path": str(final), "hash": _file_hash(final), "time": tempo_db.utc_text(info.st_mtime),
                "size": info.st_size, "files": len(files)}
    except OSError as e:
        raise _BackupFailed(final, e.strerror or e) from e
    except tarfile.TarError as e:
        raise _BackupFailed(final, e) from e


def _fill_backup(part, files):
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "wb") as out:
        os.chmod(part, 0o600)
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            for found in files:
                now = _File(found.path)
                if now.hash != found.hash:
                    raise _Changed(found.path.parent, found.path)
                member = tarfile.TarInfo(_arc(found.path))
                member.size, member.mtime, member.mode = len(now.data), int(now.mtime), 0o600
                tar.addfile(member, io.BytesIO(now.data))
                _at("backup-writing")
        out.flush()
        tempo_os.flush(out.fileno())


# ---------- notify/runner.json ----------

def _runner():
    return _cache() / "notify" / "runner.json"


def _notifier():
    return str(Path(tempo_state.__file__).resolve().with_name("tempo_notify.py"))


def _old_runner():
    """runner.json as it was read, when there is one that does not name this version's notifier; else None. The
    scheduled job runs the script it names."""
    path = _runner()
    if not os.path.isfile(path):
        return None
    found = _File(path)
    if not found.error:
        value, why = _json_file(found, dict, "object")
        if not why and value.get("script") == _notifier():
            return None
    return found


def _runner_backup(group):
    """The files the Backup of `group` holds beside those it deletes: runner.json, which the import of the tasks
    changes. It is never recorded as an old file, so nothing deletes it."""
    found = _old_runner() if group == "tasks" else None
    return [found] if found and not found.error else []


def _point_runner():
    """Point runner.json to this version, when there is one: the older notifier cannot read what is in the store."""
    found = _old_runner()
    if not found:
        return
    if found.error:
        raise StoreError(found.error)
    tempo_procs._write(_runner(), json.dumps({"script": _notifier(), "python": sys.executable}) + "\n")


# ---------- recording ----------

def _record_file(db, known, group, path, hash_, state, backup=None, why=None):
    """Upsert one row of imported_files. A skipped one keeps why as an attribute of its row."""
    values = {"import_group": group, "hash": hash_, "state": state,
              "backup_path": backup and backup["path"], "backup_hash": backup and backup["hash"]}
    row = known.get(path)
    if row:
        uid = row["uid"]
        if any(row.get(k) != v for k, v in values.items() if k != "import_group"):
            tempo_state._update(db, "imported_files", {"uid": uid}, values)
    else:
        uid = tempo_state._uid()
        tempo_state._insert(db, "imported_files", {"uid": uid, "path": path, **values})
    tempo_state._set_attr(db, uid, "why", tempo_state._MISSING if why is None else why)


def _mark_group(db, group):
    found = _imported(db).get(group)
    if found:
        return found[0]
    uid = tempo_state._uid()
    tempo_state._insert(db, "imports", {"uid": uid, "import_group": group, "imported_at": tempo_state._stamp()})
    return uid


def _record_backup(db, group, backup):
    """One record per Backup, under its group's row: imported_files has one row per path, so a second import of a path
    would write over the first Backup's."""
    tempo_state._set_attr(db, _mark_group(db, group), "backup:" + os.path.basename(backup["path"]), backup)


# ---------- the deletion ----------

def _unlink_old(path, hash_):
    """Delete one old file that still has the hash it was imported with. The only place that does."""
    if _hash(path) != hash_:
        return False
    os.remove(path)
    return True


def _marker_on_disk(folder, rows_uid):
    """Write the Marker when it is not there, read it back and flush it. Raises StoreError or OSError."""
    marker = tempo_state._read_marker(folder)
    if marker is None:
        tempo_state._write_marker(folder, rows_uid)
        marker = tempo_state._read_marker(folder)
    if marker != rows_uid:
        raise StoreError(f"{folder / tempo_state.MARKER}: it names another task")
    with open(folder / tempo_state.MARKER, "rb+") as f:
        tempo_os.flush(f.fileno())
    _flush_folder(folder)


def _flush_store(path):
    """The store and its -wal on the disk. Only while this process has no connection to it: closing a file descriptor
    drops SQLite's locks."""
    for file in (Path(path), Path(f"{path}-wal")):
        with contextlib.suppress(FileNotFoundError):
            with open(file, "rb+") as f:
                tempo_os.flush(f.fileno())
    _flush_folder(Path(path).parent)


def _check_backups(store, group, rows, lines):
    """The rows whose Backup is sound. For a Backup that is gone or damaged, one is first made of the files still there;
    when that fails they are kept, with a WARN line."""
    good, lost = [], {}
    for row in rows:
        lost.setdefault((row["backup_path"], row["backup_hash"]), []).append(row)
    for (path, hash_), held in lost.items():
        try:
            sound = bool(path) and not tempo_db._not_a_file(path) and _file_hash(path) == hash_
        except OSError:
            sound = False
        if sound:
            good += held
            continue
        files, still = [], []
        for row in held:
            found = _File(row["path"])
            if found.hash == row["hash"]:
                files.append(found)
                still.append(row)
            elif _gone(row["path"]):
                good.append(row)  # already deleted: nothing left to guard
        if not files:
            continue
        try:
            with store.write() as db:
                backup = _write_backup(Path(db._path).parent, group, files + _runner_backup(group))
                known = _known(db, group)
                for row in still:
                    _record_file(db, known, group, row["path"], row["hash"], "imported", backup)
                _record_backup(db, group, backup)
        except (_BackupFailed, _Changed, StoreError) as e:
            lines.append(f"WARN: BACKUP: {_shown(path)}: it is gone or damaged and no new one can be made: {_shown(e)}. "
                         f"The {len(files)} files are kept")
            continue
        good += still
    return good


def _mark(store, group, done):
    """Record the files of `done` [(path, state, hash, why)] that the deletion dealt with."""
    if not done:
        return
    with store.write() as db:
        known = _known(db, group)
        for path, state, hash_, why in done:
            row = known[path]
            backup = {"path": row["backup_path"], "hash": row["backup_hash"]}
            _record_file(db, known, group, path, hash_, state, backup, why)


def _delete_rows(folder, rows, lines):
    """Delete the recorded files of one folder under its locks, as 0.53.1 takes them. Returns what became of them."""
    done = []
    locked = {".state.lock", ".procs.lock"} & {os.path.basename(r["path"]) for r in rows}
    held, made = [], []
    try:
        for name in (".state.lock", ".procs.lock"):
            if name in locked or any(os.path.basename(r["path"]) in DATA for r in rows):
                path = folder / name
                if not os.path.lexists(path):
                    made.append(path)
                f = open(path, "a+", encoding="utf-8")
                held.append(f)
                tempo_os.lock(f)
        ordered = sorted(rows, key=lambda r: os.path.basename(r["path"]) in LOCKS)
        data = [r for r in ordered if os.path.basename(r["path"]) not in LOCKS]
        for row in data:
            done.append(_delete_one(row, lines))
    finally:
        for f in held:
            f.close()
    for row in rows:
        if os.path.basename(row["path"]) in LOCKS:
            done.append(_delete_one(row, lines))
    for path in made:
        if str(path) not in {r["path"] for r in rows}:
            with contextlib.suppress(OSError):
                if not os.path.getsize(path):
                    os.remove(path)
    return done


def _delete_one(row, lines):
    path = row["path"]
    try:
        os.lstat(path)  # one that cannot be asked for raises: it is not recorded as deleted
    except (FileNotFoundError, NotADirectoryError):
        return path, "deleted", row["hash"], None
    try:
        unlinked = _unlink_old(path, row["hash"])
    except FileNotFoundError:
        unlinked = False
    if unlinked:
        _at("deleted-one")
    if unlinked or _gone(path):  # another command that ends the same import may delete it first
        return path, "deleted", row["hash"], None
    lines.append(f"SKIPPED: {_shown(path)}: {CHANGED}")
    return path, "skipped", _hash(path), CHANGED


def _finish(store, group, lines):
    """Delete the files that are recorded as imported and verified: after their Markers are on disk, the store is
    flushed and their Backup is checked."""
    with store.read() as db:  # a new connection: what was committed
        rows = [r for r in _known(db, group).values() if r["state"] == "imported"]
        location = str(db._path)
    if not rows:
        return
    folders = {}
    for row in rows:
        folders.setdefault(os.path.dirname(row["path"]), []).append(row)
    ready = {}
    for name, held in sorted(folders.items()):
        folder = Path(name)
        if group in CACHE_GROUPS:  # no task folder: a KEY may well be called `state`
            ready[name] = held
            continue
        task = [r for r in held if os.path.basename(r["path"]) in (*DATA, *LOCKS)]
        if not task:
            ready[name] = held
            continue
        try:
            there = _there(folder)
            holder, rel, _ = tempo_state._place(folder)
        except OSError:
            there = None
        if there is None:  # as a disk that is away: the rows stay for a later run
            lines.append(f"WARN: {_shown(folder)}: it cannot be read, so its files are kept")
            continue
        if not there:
            if _there(holder):  # deleted with its files; a disk that is away waits
                _mark(store, group, [(r["path"], "deleted", r["hash"], None) for r in held])
            continue
        with store.read() as db:
            # a run outside the checkout of a linked `.tempo` stored it by its real path
            row = tempo_state._row_at(db, holder, rel) or tempo_state._row_at(db, folder.parent, folder.name)
        if not row:
            lines.append(f"WARN: {_shown(folder)}: the store holds no task for it, so its files are kept")
            continue
        try:
            _marker_on_disk(folder, row["uid"])
            _confirm(store, row)
        except (StoreError, OSError) as e:
            lines.append(f"WARN: {_shown(folder)}: its Marker is not written, so its files are kept: {_shown(e)}")
            continue
        ready[name] = held
        _at("marker")
    if not ready:
        return
    good = _check_backups(store, group, [r for held in ready.values() for r in held], lines)
    with store.read() as db:
        current = _known(db, group)
    try:
        _flush_store(location)
    except OSError as e:
        lines.append(f"WARN: {_shown(location)}: the store cannot be flushed to the disk, so the old files are kept: "
                     f"{e.strerror or e}")
        return
    _at("flushed")
    if group == "tasks":
        try:
            _point_runner()  # before the first delete
        except (StoreError, OSError) as e:
            lines.append(f"WARN: {_shown(_runner())}: it cannot be pointed to this version, so the old files are kept: "
                         f"{_shown(e)}")
            return
    wanted = {r["path"] for r in good}
    for name, held in ready.items():
        held = [current[r["path"]] for r in held if r["path"] in wanted]
        if not held:
            continue
        held.sort(key=lambda r: not os.path.islink(r["path"]))  # a link before the file it leads to
        try:
            done = [_delete_one(r, lines) for r in held] if group in CACHE_GROUPS \
                else _delete_rows(Path(name), held, lines)
        except OSError as e:
            lines.append(f"WARN: {_shown(name)}: its files are not all deleted: {e.strerror or e}")
            continue
        _mark(store, group, done)
    for folder in (_cache() / "tasks", _cache() / "sessions"):
        with contextlib.suppress(OSError):
            os.rmdir(folder)  # only an empty one


def _confirm(store, row):
    if not row["marked_at"]:
        with store.write() as db:
            db.run("UPDATE tasks SET marked_at = ? WHERE uid = ?", (tempo_state._stamp(), row["uid"]))


# ---------- one group ----------

def _unchanged(made, files):
    """_Changed when a file that was taken is not as it was read, or the folder of a task that was made got a new
    one."""
    for found in files:
        if _hash(found.path) != found.hash:
            raise _Changed(found.path.parent, found.path)
    for task, _ in made:
        for name in DATA:
            if name not in task.files and not _gone(task.folder / name):
                raise _Changed(task.folder)


def _import_group(store, group, skip, lines, held):
    """One transaction: insert, compare, Backup, record. Returns the counts, None when there was nothing to take."""
    changes = {}
    while True:
        with store.read() as db:
            known, checkouts, unimported = _known(db, group), _checkouts(db), _unimported(_imported(db))
        world = _scan(checkouts, skip)
        _at("listed")
        keys = _keys(world)
        data = [f for f, _, _ in world.cache.get(group, [])]
        if group in CACHE_GROUPS:
            fresh = any(_fresh(f, known) for f in data)
        else:
            fresh = any(_fresh_data(t, known) for t in world.tasks) \
                or any(_fresh(x.file, known) for x in world.records + world.sessions) \
                or any(known.get(path, {}).get("hash", "") != hash_ for path, (hash_, _) in world.bad.items())
        if not fresh:
            return None
        _at("hashed")
        waits = _waits(world, groups=unimported)  # again, right before the transaction: a session may have started since the run began
        if waits:
            raise ImportWaits(waits)
        for holder in sorted({t.holder for t in world.tasks}):
            tempo_state._follow_checkout(holder)  # a moved checkout keeps its one row
        try:
            with store.write() as db:
                result = _PLANS[group](db, world, keys, held)
                _at("inserted")
                if result.mismatches:
                    raise Stopped(_mismatch_lines(result.mismatches))
                known = _known(db, group)
                backup = _write_backup(Path(db._path).parent, group, result.files + _runner_backup(group)) \
                    if result.files else None
                for found in result.files:
                    _record_file(db, known, group, str(found.path), found.hash, "imported", backup)
                for path, (hash_, why) in result.skipped.items():
                    _record_file(db, known, group, path, hash_, "skipped", why=why)
                for path, hash_ in result.kept.items():
                    _record_file(db, known, group, path, hash_, "kept")
                if backup:
                    _record_backup(db, group, backup)
                elif result.made or result.skipped or result.kept:  # one that is skipped never blocks the machine
                    _mark_group(db, group)
                if group in CACHE_GROUPS:  # one that stays is said here; one that goes is warned of when written anew
                    usage = str(_usage_file())
                    if usage in result.skipped or any(str(f.path) == usage for f in result.files):
                        _set_warned(db, group, usage in result.skipped)
                _at("backed-up")
                _unchanged(result.made, result.files)
        except _Changed as e:
            where = e.file if e.file in {f.path for f in data} else e.folder  # a file of the cache waits alone
            changes[where] = changes.get(where, 0) + 1
            if changes[where] > 3:
                if where not in {t.folder for t in world.tasks} | {f.path for f in data}:  # no task waits for it: nothing to hold back
                    raise Stopped([f"REFUSED: {_shown(e.folder)}: a file in it changes each time it is read, so nothing "
                                   "is imported or deleted: run the command again"]) from e
                held[where] = "it changed while it was read"
            continue
        except _Unfit as e:
            held[e.folder] = e.why
            continue
        except _BackupFailed as e:
            raise Stopped([f"BACKUP FAILED: {_shown(e.path)}: {_shown(e.why)}"]) from e
        _at("committed")
        return result


# ---------- the run ----------

def _store(**limit):
    return tempo_db.open_backend(tempo_db.location(), **limit)


def _machines_own(real):
    """Whether this machine's own registry or a session of it names the folder `real`, which an import without
    TEMPO_CACHE then takes. What cannot be read there may name it."""
    try:
        for path in [*_listed(_home_cache() / "tasks"), *_listed(_home_cache() / "sessions")]:
            found = _File(path)
            if found.data is None:
                if _gone(path):
                    continue
                return True
            value = _parsed(found.data.decode("utf-8", "replace"))[0]
            named = [value.get("dir")] if isinstance(value, dict) else value if isinstance(value, list) else [None]
            if any(not isinstance(x, str) or "\0" in x or os.path.realpath(x) == real for x in named):
                return True
    except OSError:
        return True
    return False


def refused(folder):
    """Why no import ever takes the task folder `folder`, None when one may."""
    with _store().read() as db:
        checkouts = _checkouts(db)
    with _naming(folder):
        world = _scan(checkouts, set())
    real = os.path.realpath(folder)
    if real in world.refused:
        return world.refused[real][1]
    if any(os.path.realpath(t.folder) == real for t in world.tasks) or _scoped() and _machines_own(real):
        return None
    return LEADS_OUT if _links_out(folder) else _foreign(folder)  # under TEMPO_CACHE a scan does not look at each one


def waiting(group, where=None):
    """The number of old files of a group that wait for its import: 0 once the group is marked imported, and for a group
    this version has no import for. One of them per task folder's file, record and session file, and one per place that
    cannot be read. A lock file alone is none. For a group of the cache only the cache is listed, never a checkout:
    each access to its records asks this."""
    if group not in GROUPS:
        return 0
    with _store().read() as db:
        if group in _imported(db):
            return 0
        checkouts = _checkouts(db)
    if group in CACHE_GROUPS:
        try:
            return len(CACHE_GROUPS[group].files(_cache()))
        except OSError:
            return 1
    with _naming(where):
        world = _scan(checkouts, set())
    files = sum(len([name for name in task.files if name in DATA]) for task in world.tasks)
    return files + len(world.records) + len(world.sessions) + world.unread


def pending(group):
    """Whether the group was never imported into the active store and one of its old files is there."""
    return waiting(group) > 0


def old_files(group):
    """The files of a group that an import now would take into its Backup and delete."""
    if group not in GROUPS:
        return []
    with _scratch() as store:
        with store.read() as db:
            checkouts = _checkouts(db)
        world = _scan(checkouts, set())
        with store.write() as db:
            return [f.path for f in _PLANS[group](db, world, _keys(world), {}).files]


def _resolved(skip):
    return {os.path.realpath(os.path.expanduser(x)) for x in skip}


def _dry_run(groups, skip):
    world, results, left, unimported = _compare(groups, skip)
    try:
        waits = _waits(world, left, unimported)
    except StoreError as e:  # it compares all the same: a dry run changes nothing
        waits = [f"REFUSED: {e}"]
    lines = list(world.lines) + waits + [f"DELETE: {_shown(path)}" for path in left]
    mismatches = []
    for result in results:
        lines += [f"DELETE: {_shown(f.path)}" for f in result.files] + result.lines
        mismatches += result.mismatches
    lines += _mismatch_lines(mismatches)
    if mismatches:
        raise Stopped(lines)
    return lines


def _mark_empty(store, groups):
    """Mark the groups for which nothing is left, so that no later command looks for their old files again."""
    with store.read() as db:
        missing = [g for g in groups if g not in _imported(db)]
    if missing:
        with store.write() as db:
            for group in missing:
                _mark_group(db, group)


def _finish_left(left, groups=()):
    """End an import that was cut short, as a run does: `left` is {group: the files it recorded as imported and that are
    still there}. Gives the lines to warn with, again at each command for as long as the end cannot be done. A busy
    store is not waited for."""
    lines, unfinished = [], "WARN: OLD FILES: the import is not finished:"
    try:
        waits = _waits(_World(), [path for paths in left.values() for path in paths], groups)
        if waits:
            return [f"{unfinished} {line}" for line in waits]
        store = _store(limit=0.2)
        with store.write():  # before anything is touched: whether what is done can be recorded
            pass
        for group in left:
            _finish(store, group, lines)
    except (StoreError, OSError) as e:
        lines.append(f"{unfinished} {_shown(e)}")
    return lines


def start(where, groups):
    """What a command does before its own work, for the groups `groups`: (the lines of an import, the warnings about old
    files or None). `where`: the task folder or checkout the command names. Once every group is imported this reads
    tables `imports` and `imported_files` and looks at the checkouts of `where` and of the working folder."""
    if not groups:
        return [], None
    with _store().read() as db:
        imported, checkouts = _imported(db), _checkouts(db)
        recorded = db.all("SELECT import_group, path, hash, state FROM imported_files WHERE machine_id = ? "
                          "AND state IN ('imported', 'skipped')", (tempo_state._machine(db),))
    try:
        here = os.getcwd()
    except OSError:
        here = None
    named = [x for x in (where, here) if x is not None]
    left = {}
    for row in recorded:
        if row["state"] == "imported" and row["import_group"] in groups and not _gone(row["path"]):
            left.setdefault(row["import_group"], []).append(row["path"])
    warnings = _finish_left(left, _unimported(imported)) if left else []
    lines = []

    def warn(scan):
        with _naming(where):
            warnings.extend(filter(None, [old_files_warning(scan=scan, once=True)]))

    open_groups = [g for g in groups if g not in imported]
    if open_groups:
        lines = _import_open(where, checkouts, open_groups)
        if "tasks" in open_groups:
            if _has_later(groups):
                warn(False)
            return lines, "\n".join(warnings) or None
    holders = {h for h in map(_checkout_of, named) if h}
    old = [h for h in holders if any(_old_folders(h))]
    scan = False
    if old and "tasks" in groups:
        for holder in old:  # one that was moved keeps what the store noted of it
            tempo_state._follow_checkout(Path(os.path.realpath(holder)))
        with _store().read() as db:
            seen, linked = _seen(db), _linked_only(db)
        skipped = {os.path.realpath(r["path"]): r["hash"] for r in recorded if r["state"] == "skipped"}
        # a checkout no import has seen, with files that no import has skipped as they are
        unseen = [] if _scoped() else [h for h in old if os.path.realpath(h) not in seen]
        if any(not _late(folder, linked.get(os.path.realpath(h))) for h in unseen for folder in _new_old(h, skipped)):
            with _leaving(seen, linked):
                found = run(["tasks"], where=where)
            lines += [] if found == ["IMPORTED: nothing"] else found
        scan = True
    if scan or _has_later(groups):
        warn(scan)
    return lines, "\n".join(warnings) or None


def _import_open(where, checkouts, open_groups):
    """Import the groups of `open_groups` that have something to import, and mark those that have nothing. What a group
    has is judged for it alone: old files of a group that is imported are later files, which a command only warns of."""
    def look():
        with _naming(where):
            return _scan(checkouts, set())

    def has(world, group):
        if group in CACHE_GROUPS:
            return bool(world.cache.get(group)) or group in world.unlisted
        return bool(world.tasks or world.records or world.sessions or world.unread)

    world, lines = look(), []
    if any(has(world, g) or (g not in CACHE_GROUPS and world.bad) for g in open_groups):
        lines, world = run(open_groups, where=where), look()
    else:  # nothing to import, and a folder that is never taken is still named
        lines = [f"SKIPPED: {_shown(folder)}: {why}" for _, (folder, why) in sorted(world.refused.items())]
    # no store is made for this: a command that only reads, or is refused, writes nothing
    empty = [g for g in open_groups if not has(world, g)]
    if empty and os.path.exists(tempo_db.location()["location"]):
        # no later command looks for their old files again. A busy store is not waited for: a command that only
        # reads goes on, and the next one marks them
        with contextlib.suppress(StoreError):
            _mark_empty(_store(limit=0.2), empty)
    return lines


def run(groups=None, skip=(), dry_run=False, where=None):
    """Import the groups' old files into the active store and give the lines to print. With `dry_run` nothing is
    changed: it compares and lists. `where`: a task folder or checkout whose checkout is looked at too. Raises Stopped,
    ImportWaits for a live older process, or StoreError."""
    with _naming(where):
        return _import(groups, _resolved(skip), dry_run)


def _outside(result):
    """One line for each folder imported from outside the checkout the command runs in, one it names among them."""
    current = None
    with contextlib.suppress(OSError):
        current = _checkout_of(os.getcwd())
    return [f"IMPORTED OUTSIDE: {_shown(task.folder)}: it is not in the current checkout"
            for task, _ in result.made if not current or os.path.realpath(task.holder) != os.path.realpath(current)]


def _import(groups, skip, dry_run):
    groups = [g for g in GROUPS if groups is None or g in groups]
    if dry_run:
        return _dry_run(groups, skip)
    store = _store(limit=LIMIT)
    for attempt in range(4):
        with store.read() as db:
            imported, checkouts = _imported(db), _checkouts(db)
            left = [path for group in GROUPS for path, row in _known(db, group).items() if row["state"] == "imported"]
        world = _scan(checkouts, skip)
        waits = _waits(world, left, _unimported(imported))
        if waits:
            raise ImportWaits(waits)
        open_groups = [g for g in GROUPS if g not in imported]
        if not open_groups or not (world.tasks or world.records or world.sessions
                                   or any(world.cache.get(g) for g in open_groups)):
            break
        try:
            seen, results, *_ = _compare(open_groups, skip)
        except (StoreError, OSError):
            with store.read() as db:
                if _imported(db).keys() != imported.keys() and attempt < 3:
                    continue
            raise
        mismatches = [m for r in results for m in r.mismatches]
        with store.read() as db:
            moved = _imported(db).keys() != imported.keys()
        gone = any(not os.path.lexists(path) for path in _signature(seen))
        if moved and (mismatches or gone):
            continue
        if mismatches:
            raise Stopped(_counted(seen) + _mismatch_lines(mismatches))
        _at("compared")
        if _signature(_scan(checkouts, skip)) != _signature(seen) and attempt < 3:
            continue
        break
    lines, done, held = [], [], {}
    named = _counted(world)  # said before anything goes: a record of a folder that is gone goes with the import
    for group in groups:
        try:
            _finish(store, group, lines)  # what an earlier run left
            _at("before-group")
            result = _import_group(store, group, skip, lines, held)
            if result:
                lines += result.lines + _outside(result)
                if result.counts():
                    done.append(result.counts())
                _finish(store, group, lines)
        except Stopped as e:
            e.lines[:0] = lines
            raise
    with store.read() as db:
        checkouts = _checkouts(db)
    after = _scan(checkouts, skip)
    named += [x for x in after.lines if x not in named and x not in after.gone_lines]
    lines = named + [x for x in dict.fromkeys(lines) if x not in named]  # what both deletions found is said once
    lines.append(f"IMPORTED: {', '.join(done) if done else 'nothing'}")
    return lines


# ---------- what db status says ----------

def status_lines(folder=None):
    """The import groups, Backups, skipped files and the warning about old files, for `db status`. `folder`: that of a
    store that is not there yet, of which only the Backups can be told."""
    if folder is not None:
        return [_backup_line(b) for b in _unrecorded(Path(folder), set())]
    with _store().read() as db:
        imported = _imported(db)
        skipped = [(path, tempo_state._attrs(db, row["uid"]).get("why"))
                   for group in GROUPS for path, row in sorted(_known(db, group).items()) if row["state"] == "skipped"]
    lines = [f"IMPORTED GROUPS: {', '.join(f'{g} at {imported[g][1]}' for g in sorted(imported)) or 'NIL'}"]
    lines += map(_backup_line, backups())
    lines += [f"SKIPPED: {_shown(path)}: {why}" for path, why in skipped if not _gone(path)]
    warning = old_files_warning()
    return lines + ([warning] if warning else [])


def _backup_line(b):
    note = "" if b["state"] == "ok" else f", {'gone' if b['state'] == 'gone' else 'recorded by no import'}"
    return (f"BACKUP: {_shown(b['path'])}: group {b['group']}, {b['time']}, {b['size']} bytes, "
            f"{b['files']} files{note}")


def backups():
    """[{"path", "group", "time", "size", "files", "state"}]: every Backup an import recorded, `gone` when it is not
    there, and every finished one in the store's folder that none recorded."""
    with _store().read() as db:
        folder = Path(db._path).parent
        records = [(group, value) for group, (uid, _) in sorted(_imported(db).items())
                   for name, value in tempo_state._attrs(db, uid).items() if name.startswith("backup:")]
    out = [{**{k: record[k] for k in ("path", "time", "size", "files")}, "group": group,
            "state": "ok" if os.path.isfile(record["path"]) else "gone"} for group, record in records]
    return out + _unrecorded(folder, {os.path.realpath(b["path"]) for b in out})


def _unrecorded(folder, known):
    """The finished Backups in `folder` whose real paths are not in `known`."""
    out = []
    for path in sorted(folder.glob(f"{BACKUP_PREFIX}*.tar.gz")):
        if os.path.realpath(path) in known or tempo_db._not_a_file(path):
            continue
        try:
            with tarfile.open(path, "r:gz") as tar:
                count = len(tar.getmembers())
        except Exception:
            count = 0
        info = os.stat(path)
        out.append({"path": str(path), "group": path.name[len(BACKUP_PREFIX):].split("-")[0],
                    "time": tempo_db.utc_text(info.st_mtime), "size": info.st_size, "files": count,
                    "state": "unrecorded"})
    return out


def _usage_file():
    return _cache() / "usage.json"


_WARNED = "warned:usage.json"  # an attribute of the group's row: its later usage.json was warned of


def _set_warned(db, group, on):
    tempo_state._set_attr(db, _mark_group(db, group), _WARNED, True if on else tempo_state._MISSING)


def _later_files(db, groups, once=False):
    """The files of the imported groups of the cache among `groups` that no import recorded as they are now, found by
    listing the cache alone. With `once`, a usage.json that was warned of is left out: an older session rewrites it at
    every turn."""
    out, imported = [], _imported(db)
    for group in groups:
        if group not in CACHE_GROUPS or group not in imported:
            continue
        known = _known(db, group)
        try:
            paths = CACHE_GROUPS[group].files(_cache())
        except OSError:
            continue
        warned = once and tempo_state._attrs(db, imported[group][0]).get(_WARNED)
        for path in paths:
            if warned and path == _usage_file():
                continue
            found, row = _File(path), known.get(str(path))
            if not _fresh(found, known):
                continue
            if row and row["state"] == "skipped" and row["hash"] == found.hash \
                    and tempo_state._attrs(db, row["uid"]).get("why") != CHANGED:
                continue
            out.append(found.path)
    return out


def _has_later(groups):
    if not any(g in CACHE_GROUPS for g in groups):
        return False
    with _store().read() as db:
        return bool(_later_files(db, groups, once=True))


def _note_warned():
    """Record that the later usage.json was warned of. A busy store is not waited for: it is warned of again."""
    with contextlib.suppress(StoreError):
        with _store(limit=0.2).write() as db:
            for group in _imported(db):
                if group in CACHE_GROUPS and _usage_file() in CACHE_GROUPS[group].files(_cache()):
                    _set_warned(db, group, True)


def old_files_warning(scan=True, once=False):
    """The `WARN: OLD FILES:` line for files an older TEMPO wrote for a group that is imported, else None. Without
    `scan` no checkout is looked at: only the cache's files are counted. With `once`, the line of a command: a
    usage.json is warned of one time only."""
    with _store().read() as db:
        tasks = scan and "tasks" in _imported(db)
        known, checkouts, linked = _known(db, "tasks"), _checkouts(db), _linked_only(db)
        changed = {path for path, row in known.items()
                   if row["state"] == "skipped" and tempo_state._attrs(db, row["uid"]).get("why") == CHANGED}
        later = _later_files(db, GROUPS, once)
    world, found = _World(), []
    if tasks:
        world = _scan(checkouts, set())
        found = [t.files[n].path for t in world.tasks if _tells(t.folder) and not (
                     os.path.realpath(t.holder) in linked  # one that was there before: never looked at
                     and not _late(t.folder, linked[os.path.realpath(t.holder)]))
                 for n in _fresh_data(t, known)
                 if not (known.get(str(t.files[n].path)) or {}).get("state") == "skipped"
                 or str(t.files[n].path) in changed or known[str(t.files[n].path)]["hash"] != t.files[n].hash]
    found += later
    if not found:
        return None
    try:
        waits = [re.match(r"IMPORT WAITS: session pid (\d+)", x).group(1) for x in _waits(world)]
    except StoreError:  # which sessions run cannot be told: the line says to close them all
        waits = []
    close = f"close the session with pid {', '.join(waits)}" if waits else "close the sessions of the older TEMPO"
    # a checkout the store's rows and the records do not lead to is looked at only by a command that runs in it
    named = [r.value["dir"] for r in world.records] + [x for s in world.sessions for x in s.value]
    reached = {os.path.realpath(h) for h in [*checkouts, *filter(None, map(_checkout_of, named))]}
    only = sorted({str(t.holder) for t in world.tasks for f in t.files.values()
                   if f.path in found and os.path.realpath(t.holder) not in reached}) if not _scoped() else []
    where = f" in {' and in '.join(map(_shown, only))}" if only else ""
    if once and _usage_file() in later:
        with contextlib.suppress(OSError):
            _note_warned()
    return (f"WARN: OLD FILES: {len(found)} old files were written after the import, the first {_shown(found[0])}: "
            f"{close}, then{where} run {_command()}")
