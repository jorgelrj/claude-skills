#!/usr/bin/env python3
"""TEMPO notifier: tells Jorge, through the channels he set up, that a run waits on him. Standard library only.

`tempo_state.py wait` starts `alert` detached; a scheduler (or a person) runs `tick` for the reminders.
Channels (tempo_notify_channels.py): Pushover, Slack, the desktop banner. Settings come from
`tempo_config.py notify-settings --reveal`, read through a pipe and never printed.

Usage: tempo_notify.py <command> [args] [--at "YYYY-MM-DD HH:MM"]
  alert    <task-dir> [--seq N] [--source wait|fleet]   the first message of a wait: one per active channel, once per seq
  close    <task-dir> --seq N                           the wait ended: cancel the Pushover receipt held for seq N only
  tick                                                  reminders (ladder), the emergency step, retries, receipt cancels,
                                                        the daily digest after quiet hours; one line in tick.log. Then
                                                        `tempo_land.py run --scheduled`, which finishes the tasks whose PR
                                                        merged, with notifications off too, and then the alerts and
                                                        reminders of the waiting list's other items (tempo_asks.py)
  test     [--repo R]                                   send one test message per active channel; exit 1 when one failed
  preview  <task-dir>                                   print the alert text of the task's open wait
  list     [--json]                                     one row per open wait, and the receipts that could not be cancelled
  dismiss  <task-dir|task-id>                           no more reminders for this wait (a new wait alerts again)
  relay    <waited-file|task-dir>                       the session asks Jorge a worker's question: send that wait's
                                                        alert now and end its hold
  hold     <task-dir> --seq N                           the hold timer (started detached): sends the alert of a held
                                                        wait when the hold ends
  install [--label L] [--every MIN] [--scheduler launchd|systemd|cron|schtasks] [--dry-run]   schedule `tick` (tempo_notify_install.py)
  uninstall [--label L] [--scheduler launchd|systemd|cron|schtasks]                           remove the scheduled job
  status [--label L]                                    installed or not, last tick, secrets the job cannot see, failed cancels
Python API (tempo_fleet.py): alert(task_dir, seq=None, source="wait"), event(rec, status, text), failed_cancels().

A fleet or campaign worker's question wait is held, with no alert, reminder or digest row, while the watcher of a
session covers it, for up to notify.session_hold_minutes (default 10, 0: off) from when it was written. `relay`, the
time limit or a watcher that stopped ends the hold. A wait the session answered with a pick of its own stays silent.

Kill switches: TEMPO_NOTIFY=0 (no notifier runs), notify.enabled: false, TEMPO_FLEET_NOTIFY=0 (fleet sends only).
Test aids: TEMPO_NOTIFY_NOW="YYYY-MM-DD HH:MM" is the clock (--at wins); TEMPO_PUSHOVER_API and TEMPO_SLACK_API move the
channels to a stand-in server.
In the store (tempo_state): the wait ledger of each task, the held events, the digest claims, and the lease
`hold:<tag>:<seq>` of a wait's hold timer. Files under <cache> (TEMPO_CACHE or ~/.cache/tempo): notify/runner.json (this
script and its python, rewritten by every run), notify/tick.log. A record that cannot be read or is not imported is never
taken for one that is not there: nothing is sent on it.
No secret is written to any file or printed: reasons pass through channels.redact().
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_notify_channels as channels  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

FMT = "%Y-%m-%d %H:%M"
STALE_CLAIM = 120      # seconds: a claim older than this belongs to a process that died
MAX_ATTEMPTS = 3       # sends of one step on one channel, retryable failures included
REMOTE = ("pushover", "slack")
KIND_WORDS = {"question": "asks you", "external": "waits on someone else", "pause": "is paused, as you asked"}
LIMITS = {"pushover": 1024, "slack": 3000, "desktop": 240}
TITLE_LIMIT = 250
DEFAULT_KINDS = {"question": {"alert": True, "ladder": [15, 60, 240]}, "external": {"alert": True, "ladder": [240]},
                 "pause": {"alert": False, "ladder": []}}
# The mark of an answer the campaign or fleet session picked itself, not Jorge's (no apostrophe: typed in a shell)
SESSION_PICK = "[session pick, not from Jorge] "
WATCHER_STALE = 300    # seconds: a watcher whose heartbeat is older is gone
HOLD_POLL = 15.0       # seconds between two looks of a hold timer
REPEAT_FOR = 60.0      # seconds a refused write is tried again after something went out
REPEAT_PAUSE = 1.0
LAND_MAX = 240         # seconds one landing may take, less than a tick: the next one goes on, with the tasks it did not reach first
READS = ("tasks", "fleet", "campaign", "notify")  # the import groups the notifier reads
CAMPAIGN_FINAL = ("DONE", "PARTIAL", "STOPPED")
FALLBACK = {"enabled": True, "session_hold_minutes": 10, "tick_minutes": 5, "quiet_hours": None, "stale_after_days": 3,
            "desktop": {"enabled": True}, "pushover": {"enabled": False}, "slack": {"enabled": False},
            "kinds": DEFAULT_KINDS, "fleet": {"remote_statuses": ["BLOCKED", "STALLED", "FAILED"]}}
_AT = None
_SETTINGS = {}
_GOOD = {}  # repo -> its last settings read well: a long-lived process judges by them while a read fails
NO_GOOD_LOOKS = 4  # failed looks in a row before a hold timer that never read them acts on the defaults
_REPOS = {}


# ---------------------------------------------------------------- clock

def parse_ts(s):
    try:
        return dt.datetime.strptime(str(s), FMT)
    except (TypeError, ValueError):
        return None


def clock():
    return parse_ts(_AT) or parse_ts(os.environ.get("TEMPO_NOTIFY_NOW")) or dt.datetime.now()


def fmt_age(minutes):
    m = max(0, int(minutes))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


def in_quiet(now, qh):
    """True while `now` is inside quiet_hours {start, end} (local, may cross midnight)."""
    t = _quiet_times(qh)
    if not t:
        return False
    start, end = t
    cur = now.hour * 60 + now.minute
    return start <= cur < end if start < end else (cur >= start or cur < end)


def _quiet_times(qh):
    try:
        out = []
        for k in ("start", "end"):
            h, m = str(qh[k]).split(":")
            out.append(int(h) * 60 + int(m))
        return None if out[0] == out[1] else tuple(out)
    except (TypeError, KeyError, ValueError):
        return None


# ---------------------------------------------------------------- paths, files

def ndir():
    return Path(tempo_procs.HOME_CACHE) / "notify"


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tempo_os.replace(tmp, path)


def write_runner():
    runner = ndir() / "runner.json"
    try:
        # until all it reads is imported the scheduled job keeps running the older notifier, which reads the old files
        if runner.exists() and any(tempo_state.import_waits(group) for group in READS):
            return
        write_json(runner, {"script": os.path.abspath(__file__), "python": sys.executable})
    except (OSError, tempo_state.StoreError):
        pass


def log(line):
    """One line in notify/tick.log."""
    try:
        ndir().mkdir(parents=True, exist_ok=True)
        with open(ndir() / "tick.log", "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().strftime(FMT)} {line}\n")
    except OSError:
        pass


def repeated(write, what):
    """`write()` for what records something that went out already: a refused one is tried again for REPEAT_FOR seconds,
    then logged, and None is returned."""
    end = time.monotonic() + REPEAT_FOR
    while True:
        try:
            return write()
        except tempo_state.StoreError as e:
            if time.monotonic() >= end:
                log(f"notify: {what} is not recorded: {e}")
                return None
            time.sleep(REPEAT_PAUSE)


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- state and settings

def read_state(d):
    return tempo_state.read(d)


def _child(folder):
    """The state of a child's folder, None for one with none or that cannot be read: its siblings go on."""
    try:
        return tempo_state.read(folder)
    except tempo_state.StoreError:
        return None


def child_states(st):
    """(folder, state) of each child at every level (a workspace task's child, a split task's slice, a split workspace
    child's slice) that is not dropped or archived, nor under a dropped one, and whose state reads: a parent before
    its own children, each folder once. A workspace parent has no PR of its own: its children carry them
    (orchestrator 6.8.1). A slice has none (orchestrator 9.3): the split parent holds it."""
    out, seen = [], set()

    def walk(parent):
        children = parent.get("children") if isinstance(parent, dict) else None
        for c in children.values() if isinstance(children, dict) else []:
            if not isinstance(c, dict) or c.get("dropped") or not c.get("folder") or tempo_state.archived(c["folder"]):
                continue
            folder = Path(c["folder"])
            key = folder.resolve()
            if key in seen:
                continue
            seen.add(key)
            cs = _child(folder)
            if cs is None:
                continue
            out.append((folder, cs))
            walk(cs)

    walk(st)
    return out


def waits_on(st, seq):
    return bool(st) and st.get("status") == "WAITING-ON-JORGE" and bool(st.get("waiting")) \
        and _int(st.get("wait_seq")) == _int(seq)


def derive_kind(st):
    k = st.get("wait_kind")
    if k in KIND_WORDS:
        return k
    return "external" if st.get("waiting") == "pr.md" and st.get("stage") == "CI-WAIT" else "question"


def repo_of(d):
    d = str(Path(d).resolve())
    if d not in _REPOS:
        try:
            r = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                               timeout=15, stdin=subprocess.DEVNULL)
            _REPOS[d] = r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else d
        except (OSError, subprocess.SubprocessError):
            _REPOS[d] = d
    return _REPOS[d]


def settings_for(repo):
    """{"notify", "files", "warnings", "error", "project"} for `repo`, cached for this run. The JSON comes through a pipe and is never
    printed. When it cannot be read the answer is the last one this process read well; with none, the defaults with the
    desktop only, and `error` says why."""
    key = str(repo)
    if key not in _SETTINGS:
        try:
            j = json.loads(tempo_procs.cfg(repo, "notify-settings", "--reveal"))
            if not isinstance(j.get("notify"), dict):
                raise ValueError("no notify block")
            _SETTINGS[key] = _GOOD[key] = {"notify": j["notify"], "files": j.get("files") or [],
                                           "warnings": j.get("warnings") or [], "error": None,
                                           "project": j.get("project") or key}
        except Exception as e:
            why = (getattr(e, "stderr", None) or str(e) or type(e).__name__).strip().splitlines()
            why = (why[-1] if why else type(e).__name__)[:300]
            _SETTINGS[key] = _GOOD.get(key) or {"notify": FALLBACK, "files": [], "warnings": [],
                                                "error": f"config: {why}", "project": key}
    return _SETTINGS[key]


def slack_key(s):
    """The non-secret id of the Slack destination of a `settings_for` result: `slack:<name>` for a named one, `slack:@<project>`
    for an inline one, None when Slack is not active. It never holds a secret."""
    n = s["notify"]
    if n.get("enabled") is False or "slack" not in channels.active(n):
        return None
    dest = (n.get("slack") or {}).get("destination")
    return f"slack:{dest}" if dest else f"slack:@{s.get('project') or ''}"


def wait_key(w):
    return slack_key(settings_for(repo_of(w["dir"])))


def kind_policy(notify, kind):
    d = DEFAULT_KINDS.get(kind, DEFAULT_KINDS["question"])
    k = ((notify.get("kinds") or {}).get(kind)) or {}
    ladder = k.get("ladder", d["ladder"])
    return {"alert": k.get("alert", d["alert"]) is not False,
            "ladder": sorted({int(x) for x in ladder if str(x).lstrip("-").isdigit() and int(x) > 0}) if isinstance(ladder, list) else d["ladder"]}


# ---------------------------------------------------------------- the wait ledger

class Ledger:
    """The wait ledger of a task inside one change of it (`update_ledger`)."""

    def __init__(self, task_dir, data):
        self.dir, self.data = task_dir, data
        for k, v in (("seq", 0), ("steps", {}), ("dismissed", False), ("receipt", None), ("cancels", []), ("logged", False)):
            data.setdefault(k, v)

    def _park_receipt(self):
        r = self.data.get("receipt")
        if r and r.get("id"):
            self.data["cancels"].append({"seq": r.get("seq", self.data["seq"]), "receipt": r["id"], "expire": r.get("expire"),
                                         "attempts": 0, "state": "pending", "reason": ""})
        self.data["receipt"] = None

    def reset(self, seq, task):
        """A new seq: the old receipt goes to the cancels list, everything else of the old wait is dropped."""
        self._park_receipt()
        self.data.update({"seq": seq, "task": task, "dir": str(self.dir), "steps": {}, "dismissed": False, "logged": False})

    def sync(self, st):
        """The ledger belongs to one task instance (state.json `task` and `started`). A different owner, or none with a `seq`
        above the state's wait_seq (one task's seq never goes down), is another task that had this folder: reset it as a new
        seq does. A ledger with no owner and a seq the state has reached is adopted. True when something changed."""
        D, own = self.data, owner_of(st)
        if D.get("owner") == own:
            return False
        if D.get("owner") is None and D["seq"] <= _int(st.get("wait_seq")):
            D["owner"] = own
            return True
        self._park_receipt()
        D.update({"seq": 0, "steps": {}, "dismissed": False, "logged": False, "owner": own, "task": st.get("task"),
                  "dir": str(self.dir)})
        for k in ("seen", "relayed", "answered"):
            D.pop(k, None)
        return True

    def at_seq(self, st, seq):
        """Move the ledger to wait `seq` of the task `st`; False when it is past it."""
        self.sync(st)
        if self.data["seq"] < seq:
            self.reset(seq, st.get("task"))
        return self.data["seq"] == seq

    def settle(self, st):
        """The wait this ledger is for ended (cleared, ended with the task, dismissed): park its receipt."""
        if self.data.get("receipt") and (not waits_on(st, self.data["seq"]) or self.data.get("dismissed")):
            self._park_receipt()
            return True
        return False


def owner_of(st):
    return {"task": st.get("task"), "started": st.get("started")}


def read_ledger(d):
    """The wait record of the task in `d`, {} when there is none. Raises StoreError when it cannot be told: one that
    cannot be read, or an old file that is not imported."""
    return tempo_state.record("wait", str(Path(d).resolve())) or {}


def update_ledger(d, fn, number=None):
    """Change the wait ledger of the task in `d` in one transaction, so no network call, process or other write may be in
    it: fn(L) edits L.data, and what it returns is returned. Nothing is written when L.data is as it was. None, without a
    call of fn, for a folder that is no task. With a `number` that is no longer the task's Change number:
    ChangedMeanwhile."""
    d = Path(d).resolve()
    read_ledger(d)  # one that is left behind is never taken for a new one
    out = [None]

    def apply(rec):
        ledger = Ledger(d, rec)
        before = json.dumps(rec, sort_keys=True)
        out[0] = fn(ledger)
        return json.dumps(rec, sort_keys=True) != before

    tempo_state.change_record("wait", str(d), apply, number=number)
    return out[0]


def peek(d, st):
    """The task's ledger as a reader sees it: {} when it belongs to another task that had the folder."""
    D = read_ledger(d)
    own = D.get("owner")
    return D if (own == owner_of(st) if own is not None else _int(D.get("seq")) <= _int(st.get("wait_seq"))) else {}


def ordkey(step):
    """alert comes before every ladder step; a ladder step is its minute value; emergency and digest are not ordered."""
    if step == "alert":
        return -1
    return int(step) if str(step).isdigit() else None


def _live(entry, ts):
    return entry["state"] in ("sent", "held") or (entry["state"] == "sending" and ts - entry.get("at", 0) < STALE_CLAIM)


def claim(d, seq, task, step, channel, hold=False):
    """(how, why): "go" (marked sending), "held" (marked held, quiet hours), or "gone" / "done" / "skip" with the reason."""
    def cannot(why):
        log(f"notify: {task} seq {seq} {channel} {step}: {why}")
        return "skip", why

    for _ in range(tempo_state.TRIES):
        try:
            st = read_state(d)
            if not waits_on(st, seq):
                return "gone", f"{task} no longer waits on seq {seq}"
            got = update_ledger(d, lambda L: _claim(L, st, seq, task, step, channel, hold), number=st.number)
        except tempo_state.ChangedMeanwhile:
            continue
        except tempo_state.StoreError as e:
            return cannot(f"cannot tell whether it was sent, so it is not: {e}")
        return got or ("gone", f"{task} no longer waits on seq {seq}")
    return cannot("cannot tell whether it was sent, so it is not: the task changes each time it is read")


def _claim(L, st, seq, task, step, channel, hold):
    D = L.data
    L.sync(st)
    if D["seq"] > seq:
        return "gone", f"{task} is past seq {seq} (ledger at {D['seq']})"
    if D["seq"] < seq:
        L.reset(seq, task)
    if D["dismissed"]:
        return "skip", f"{task} seq {seq} is dismissed"
    ts = time.time()
    per = D["steps"].get(step, {})
    e = per.get(channel)
    if e:
        if e["state"] == "sent":
            return "done", f"{channel} already sent for seq {seq}"
        if e["state"] == "held":
            return "done", f"{channel} already held for seq {seq}"
        if e["state"] == "final":
            return "done", f"{channel} failed for good for seq {seq}"
        if e["state"] == "sending" and ts - e.get("at", 0) < STALE_CLAIM:
            return "done", f"{channel} already claimed for seq {seq}"
        if e.get("attempts", 0) >= MAX_ATTEMPTS:
            return "done", f"{channel} gave up after {MAX_ATTEMPTS} attempts for seq {seq}"
    k = ordkey(step)
    if k is not None:
        later = [ordkey(s2) for s2, p2 in D["steps"].items() if s2 != step and ordkey(s2) is not None
                 and p2.get(channel) and _live(p2[channel], ts)]
        if later and k <= max(later):
            return "done", f"{channel} step {step} is passed (step {max(later)} came first)"
    attempts = (e or {}).get("attempts", 0)
    D["steps"].setdefault(step, {})[channel] = \
        {"state": "held", "at": ts, "attempts": attempts} if hold else \
        {"state": "sending", "at": ts, "pid": os.getpid(), "attempts": attempts}
    return ("held" if hold else "go"), ""


def finish(d, seq, step, channel, res, fleet=False, expire_in=None):
    """Record a send's end in the ledger. Returns None when the ledger moved on or the write is refused for good, else
    {"first": bool}: the first record of this wait for a fleet task (its log gets the WAITING since line once)."""
    def end(L):
        D = L.data
        if D["seq"] != seq:
            return None
        e = D["steps"].setdefault(step, {}).setdefault(channel, {"attempts": 0})
        e["attempts"] = e.get("attempts", 0) + 1
        e["at"] = time.time()
        e.pop("pid", None)
        e["state"] = "sent" if res["ok"] else ("final" if res["final"] else "failed")
        e["reason"] = res["reason"]
        if res["ok"] and step == "emergency" and res.get("receipt"):
            D["receipt"] = {"id": res["receipt"], "seq": seq,
                            "expire": time.time() + expire_in if expire_in else None}
        first = fleet and not D["logged"]
        if fleet:
            D["logged"] = True
        return {"first": first}

    return repeated(lambda: update_ledger(d, end), f"the end of {channel} {step} of seq {seq} at {d}")


def process_cancels(d, notify, only_seq=None):
    """Cancel every pending receipt of the task's ledger (only seq N's when given). A refused cancel (4xx) is final; no network,
    timeout, 5xx and 429 stay pending for the next tick; an expired receipt needs none. Returns the lines to show."""
    todo = [dict(c) for c in read_ledger(d).get("cancels", [])
            if c["state"] == "pending" and (only_seq is None or c["seq"] == only_seq)]
    out = []
    for c in todo:
        if c.get("expire") and time.time() > c["expire"]:
            new = {"state": "expired", "reason": ""}
        else:
            res = channels.cancel_receipt(notify, c["receipt"])
            if res["ok"]:
                new = {"state": "cancelled", "reason": ""}
            elif res["final"]:
                new = {"state": "failed", "reason": res["reason"]}
            else:
                new = {"state": "pending", "reason": res["reason"], "attempts": c.get("attempts", 0) + 1}
        def ended(L, c=c, new=new):
            for x in L.data["cancels"]:
                if x["receipt"] == c["receipt"] and x["seq"] == c["seq"] and x["state"] == "pending":
                    x.update(new)

        update_ledger(d, ended)
        out.append(f"cancel seq {c['seq']}: {new['state']}" + (f" ({new['reason']})" if new["reason"] else ""))
    return out


def failed_cancels():
    """`<task-id> seq <N>: cancel failed: <errors> — acknowledge it in the Pushover app` for every refused cancel, and
    one line for each wait record that cannot be read."""
    bad = []
    try:
        found = tempo_state.records("wait", unreadable=bad)
    except tempo_state.StoreError as e:
        return [f"cancel status unknown: {e}"]
    out = [f"{D.get('task', Path(key).name)} seq {c.get('seq')}: cancel failed: {c.get('reason')} "
           "— acknowledge it in the Pushover app"
           for key, D in found.items() for c in D.get("cancels", []) if c.get("state") == "failed"]
    return out + [f"cancel status unknown: {key}: {e}" for key, e in bad]


# ---------------------------------------------------------------- the hold of a worker's question

def asks(st):
    """state.json waits on a question."""
    return bool(st) and st.get("status") == "WAITING-ON-JORGE" and bool(st.get("waiting")) and derive_kind(st) == "question"


def hold_limit(notify):
    """notify.session_hold_minutes; 0: holding is off."""
    return max(0, _int(notify.get("session_hold_minutes"), FALLBACK["session_hold_minutes"]))


def _same_dir(a, b):
    if not a or not b:
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return Path(a).resolve() == Path(b).resolve()


def _common_dir(path):
    """The repo of `path` as tempo_fleet.repo_id names it (the git common dir, else the path)."""
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                       timeout=10, stdin=subprocess.DEVNULL)
    return str((Path(path) / r.stdout.strip()).resolve()) if r.returncode == 0 and r.stdout.strip() else str(path)


def _record_holds(rec, d):
    """The fleet record is the one of the worker in folder `d`: under its cwd/.tempo, or its task folder or a child's."""
    if rec.get("cwd") and (Path(rec["cwd"]) / ".tempo").resolve() in d.parents:
        return True
    top = rec.get("task_dir")
    if not top:
        return False
    if Path(top).resolve() in (d, *d.parents):
        return True
    return any(_same_dir(folder, d) for folder, _ in child_states(read_state(top)))


def _campaigns():
    """Every campaign record that is not over. Raises when one cannot be read."""
    return [rec for rec in tempo_state.records("campaign").values() if rec and rec.get("state") not in CAMPAIGN_FINAL]


def _nodes_of(campaigns, d, st, rec):
    """The ids of the campaigns that have this worker as a node: the plan key, and the node's recorded task folder,
    else the campaign's repo. Never the key alone."""
    folder = (rec or {}).get("task_dir") or d
    out = []
    for c in campaigns:
        for p in c["plan"]["nodes"]:
            if p.get("key") != st.get("fleet"):
                continue
            recorded = (c["nodes"].get(p["id"]) or {}).get("task_dir")
            if _same_dir(recorded, folder) if recorded else _same_dir(c.get("repo"), (rec or {}).get("repo")):
                out.append(c["id"])
    return out


def _alive(m, limit):
    """The watcher memory `m` when it is that of a session whose watcher runs, or ended after printing a change less than
    one time limit ago."""
    if not m or not m.get("session"):
        return None
    if m.get("handed"):
        return m if time.time() - float(m["handed"]) < limit * 60 else None
    if not m.get("pid") or not tempo_os.alive(m["pid"]) or time.time() - float(m.get("beat") or 0) > WATCHER_STALE:
        return None
    return m


def watched(d, st, limit, campaigns):
    """A session's watcher covers the worker in `d`: a campaign node only by a campaign watcher of its campaign (or of
    every campaign), any other worker by a fleet watcher of the session that started it or of its repo."""
    rec = tempo_state.record("fleet", st["fleet"])
    if rec and not _record_holds(rec, d):
        rec = None
    ids = _nodes_of(campaigns, d, st, rec)
    if ids:
        memories = tempo_state.records("watcher", "campaign", unreadable=[])  # one that cannot be read counts as none
        return any(_alive(memories.get(k), limit) for k in ["campaign", *(f"campaign:{i}" for i in ids)])
    if not rec:
        return False
    theirs = rec.get("repo_id") or (_common_dir(rec["repo"]) if rec.get("repo") else None)
    for memory in tempo_state.records("watcher", "fleet:", unreadable=[]).values():
        m = _alive(memory, limit)
        if m and (m["session"] == rec.get("started_by")
                  or (theirs and m.get("repo_id") and (m["repo_id"] == theirs or _same_dir(m["repo_id"], theirs)))):
            return True
    return False


def campaign_watched(cid):
    """A session's watcher covers the campaign `cid` now."""
    memories = tempo_state.records("watcher", "campaign", unreadable=[])
    return any(_alive(memories.get(k), FALLBACK["session_hold_minutes"]) for k in ("campaign", f"campaign:{cid}"))


def silenced(d, st, led, campaigns):
    """The session answered this question with a pick of its own, and it was not relayed since."""
    seq = _int(st.get("wait_seq"))
    mine = led if led.get("seq") == seq else {}
    if mine.get("relayed") == seq:
        return False
    if mine.get("answered") == seq:
        return True
    for c in campaigns:
        for n in c["nodes"].values():
            q = n.get("queued_resume") or {}
            if str(q.get("words") or "").startswith(SESSION_PICK) \
                    and any(_int(s) == seq and _same_dir(f, d) for f, s in q.get("waits") or []):
                return True
    return False


def held(d, st, notify, now):
    """The wait of `d` sends nothing for now: a worker's question, silenced, or watched, younger than the time limit,
    not relayed and not alerted. Any read error: not held."""
    if not (asks(st) and st.get("fleet")):
        return False
    try:
        d = Path(d).resolve()
        seq = _int(st.get("wait_seq"))
        led = peek(d, st)
        led = led if led.get("seq") == seq else {}
        if led.get("relayed") == seq:
            return False
        campaigns = _campaigns()
        if silenced(d, st, led, campaigns):
            return True
        limit = hold_limit(notify)
        if not limit or led.get("steps", {}).get("alert"):
            return False
        since = parse_ts(st.get("waiting_since")) or event_start(d, st)
        if since is None or (now - since).total_seconds() >= limit * 60:
            return False
        return watched(d, st, limit, campaigns)
    except Exception:
        return False


def question_waits(d):
    """(folder, seq) of each open question wait of the worker in `d`: the task's own, then each waiting child's and
    slice's at every level (child_states)."""
    st = read_state(d) if d else None
    if not st:
        return []
    out = [(Path(d).resolve(), _int(st.get("wait_seq")))] if asks(st) else []
    return out + [(folder.resolve(), _int(cs.get("wait_seq"))) for folder, cs in child_states(st) if asks(cs)]


def all_held(waits):
    """There is a wait and every one of the (folder, seq) `waits` is held."""
    def one(d):
        st = read_state(d)
        return bool(st) and held(d, st, settings_for(repo_of(d))["notify"], clock())
    return bool(waits) and all(one(d) for d, _ in waits)


def _mark(d, seq, key):
    try:
        st = read_state(d)
        if not waits_on(st, seq):
            return

        def mark(L):
            if L.at_seq(st, seq):
                L.data[key] = seq

        update_ledger(d, mark)
    except tempo_state.StoreError as e:
        log(f"notify: {d} seq {seq} is not marked {key}: {e}")


def cancel_emergency(d, seq):
    """A pick silenced wait `seq`: cancel the emergency receipt sent for it, so Pushover stops repeating it. Never
    raises."""
    if _off():
        return
    try:
        def park(L):
            r = L.data.get("receipt")
            if not r or _int(r.get("seq", L.data["seq"])) != seq:
                return False
            L._park_receipt()
            return True

        if not update_ledger(d, park):
            return
        s = settings_for(repo_of(d))
        if not s["error"]:  # else it stays pending: the next tick cancels it
            process_cancels(d, s["notify"], only_seq=seq)
    except Exception:
        pass


def answered(d, seq, cancel=True):
    """The session answered wait `seq` with a pick of its own. `cancel` False: the caller cancels the emergency receipt
    itself, once it has saved what it must."""
    _mark(d, seq, "answered")
    if cancel:
        cancel_emergency(d, seq)


def unsilence(d):
    """The question is asked again: the pick that silenced it no longer does."""
    def forget(L):
        L.data.pop("answered", None)

    try:
        update_ledger(d, forget)
    except tempo_state.StoreError as e:
        log(f"notify: {d} stays silenced: {e}")


def allowed(notify, kind):
    """An alert of this kind would be sent somewhere."""
    return notify.get("enabled") is not False and kind_policy(notify, kind)["alert"] and bool(channels.active(notify))


def hold_name(d, seq):
    """The lease of the hold timer of wait `seq` of the task in `d`."""
    return f"hold:{tempo_procs.tag(Path(d).resolve())}:{seq}"


def ensure_hold(d):
    """Start the hold timer of the worker's question wait in `d` unless one runs or the wait needs none. False only
    when it cannot be started."""
    if _off():
        return True
    try:
        d = Path(d).resolve()
        st = read_state(d)
        if not (asks(st) and st.get("fleet")):
            return True
        seq = _int(st.get("wait_seq"))
        led = peek(d, st)
        led = led if led.get("seq") == seq else {}
        if led.get("steps", {}).get("alert") or led.get("dismissed") or silenced(d, st, led, _campaigns()):
            return True
        if not allowed(settings_for(repo_of(d))["notify"], "question") or tempo_state.leased(hold_name(d, seq)):
            return True
        env = {k: v for k, v in os.environ.items() if k not in ("TEMPO_TAG", "TEMPO_SVC", "TEMPO_RUN")}
        tempo_os.spawn([sys.executable, str(Path(__file__).resolve()), "hold", str(d), "--seq", str(seq)],
                       cwd=str(tempo_procs.HOME_CACHE), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        return True
    except tempo_state.StoreError as e:  # it cannot be told what the wait needs, so nothing is started or sent for it
        log(f"notify: no hold timer for {d}: {e}")
        return True
    except Exception:
        return False


def cmd_hold(d, seq):
    """Wait with the hold of wait `seq`, then send its alert. Ends when the wait ended, was alerted or dismissed."""
    if _off():
        return 0
    d = Path(d).resolve()
    with tempo_state.lease(hold_name(d, seq), wait=0) as mine:
        if not mine:
            return 0
        poll = min(HOLD_POLL, float(os.environ.get("TEMPO_NOTIFY_HOLD_POLL") or HOLD_POLL))
        failed = 0  # looks in a row with no settings ever read well
        said = None
        while True:
            try:
                st = read_state(d)
                if not waits_on(st, seq):
                    return 0
                led = peek(d, st)
                if led.get("seq") == seq and (led.get("dismissed") or led.get("steps", {}).get("alert")):
                    return 0
                _SETTINGS.clear()  # each look judges by the settings as they are now
                s = settings_for(repo_of(d))
                failed = failed + 1 if s["error"] else 0
                if (not s["error"] or failed >= NO_GOOD_LOOKS) and not held(d, st, s["notify"], clock()):
                    # 1: it could not tell what was sent. Held again: the watcher came back
                    if cmd_alert(d, seq, say=lambda *_: None) != 1 and not held(d, st, s["notify"], clock()):
                        return 0
            except tempo_state.StoreError as e:  # it says nothing about the wait: look again
                if str(e) != said:
                    said = str(e)
                    log(f"notify: the hold of {d} looks again: {e}")
            time.sleep(poll)


# ---------------------------------------------------------------- the registry and the queue

def mark_seen(d, st, now):
    """A wait with no waiting_since (its `wait` ran under an older plugin): the ledger keeps when a tick first saw its seq."""
    seq = _int(st.get("wait_seq"))

    def seen(L):
        L.sync(st)
        if (L.data.get("seen") or {}).get("seq") != seq:
            L.data["seen"] = {"seq": seq, "at": now.strftime(FMT)}

    update_ledger(d, seen)


def scan(now, mark=False):
    """One entry per task folder of this machine: {"dir", "st", "wait", "why", "not_imported"}; "st" None when the folder
    is gone or its state cannot be read ("why"). A wait record that cannot be read gives "why" too, and no wait. `mark` (a tick): note the first sight of a wait that has no waiting_since, and mark a
    gone task, so that it is reported once."""
    out, unread = [], []
    gone = set(tempo_state.prune(write=mark))
    tempo_state.tasks(unreadable=unread)
    for d in sorted({*tempo_state.folders(), *gone, *(folder for folder, _ in unread)}, key=str):
        st, why, skipped = None, "gone" if d in gone else "", None
        if not why:
            try:
                st = read_state(d)
            except tempo_state.NotImported as e:
                why, skipped = "unreadable", f"NOT IMPORTED: {e}"
            except tempo_state.StoreError:
                why = "unreadable"
            if st is None and not why:
                continue  # a claimed folder with no state yet
        w = None
        try:
            if mark and st and st.get("status") == "WAITING-ON-JORGE" and st.get("waiting") \
                    and parse_ts(st.get("waiting_since")) is None and event_start(d, st) is None:
                mark_seen(d, st, now)
            w = wait_info(d, st, now) if st else None
            if w:
                w["held"] = held(d, st, settings_for(repo_of(d))["notify"], now)
        except tempo_state.StoreError as e:  # one task that cannot be read never ends the scan of the others
            w, why = None, f"unreadable: {e}"
            skipped = f"NOT IMPORTED: {e}" if isinstance(e, tempo_state.NotImported) else f"UNREADABLE: {d}: {e}"
        out.append({"dir": d, "st": st, "why": why, "wait": w, "not_imported": skipped})
    ids = [(e["st"].get("task") or e["dir"].name) for e in out if e["st"]]
    for e in out:  # a task id several registered folders share (ids restart per repo) is named by its folder
        if e["wait"]:
            e["wait"]["label"] = str(e["dir"].resolve()) if ids.count(e["wait"]["task"]) > 1 else e["wait"]["task"]
    return out


def event_start(d, st):
    """When the wait the state shows began, from the task's events.jsonl: the `at` of the first `wait` event that names the
    waited file after the last `wait` event that cleared or named another file. A bad line is skipped. None when there is none."""
    waits = [e for e in tempo_state.events(d) if e.get("ev") == "wait"]
    f = st.get("waiting")
    last = max((i for i, e in enumerate(waits) if e.get("clear") or e.get("file") != f), default=-1)
    for e in waits[last + 1:]:
        if e.get("file") == f:
            try:
                return dt.datetime.fromisoformat(str(e["at"])).astimezone().replace(tzinfo=None, second=0, microsecond=0)
            except (KeyError, ValueError):
                return None
    return None


def wait_info(d, st, now):
    if st.get("status") != "WAITING-ON-JORGE" or not st.get("waiting"):
        return None
    seq = _int(st.get("wait_seq"))
    led = peek(d, st)
    since = parse_ts(st.get("waiting_since")) or event_start(d, st)
    if since is None and (led.get("seen") or {}).get("seq") == seq:
        since = parse_ts(led["seen"].get("at"))
    if since is None:
        return None
    age = max(0.0, (now - since).total_seconds() / 60)
    stale_days = (settings_for(repo_of(d))["notify"].get("stale_after_days") or 3)
    return {"task": st.get("task") or Path(d).name, "seq": seq, "kind": derive_kind(st), "since": since, "age": age,
            "file": st["waiting"], "dismissed": bool(led.get("dismissed")) and led.get("seq") == seq,
            "stale": age > float(stale_days) * 1440, "dir": Path(d)}


def open_waits(entries):
    return [e["wait"] for e in entries if e["wait"]]


def queue_line(waits):
    live = [w for w in waits if not w["dismissed"] and not w.get("held")]
    if not live:
        return ""
    o = max(live, key=lambda w: w["age"])
    return f"{len(live)} waiting, oldest {fmt_age(o['age'])} ({o['task']})"


# ---------------------------------------------------------------- text

def section(text, n):
    m = re.search(rf"^##\s+{n}\b[^\n]*\n(.*?)(?=^##\s|\Z)", text or "", re.M | re.S)
    return clean(m.group(1)) if m else ""


def clean(s):
    """The text without template placeholders ({{...}}) and blank edges."""
    return "\n".join(l.rstrip() for l in (s or "").splitlines() if "{{" not in l).strip()


def first_paragraph(s):
    return (re.split(r"\n\s*\n", s.strip(), maxsplit=1)[0] if s.strip() else "").strip()


def cut(s, n):
    return s if len(s) <= n else s[:max(n - 1, 0)].rstrip() + "…"


def waiting_line(d, st):
    return f"TEMPO WAITING: {st['task']} {st['stage']} {(Path(d) / st['waiting']).as_posix()}"


def parts(d, st):
    """{"question", "options", "rec", "extra"}: what the wait's file says (esc question, options and recommendation, or the fallback text). All empty when it cannot be read."""
    f = st.get("waiting") or ""
    try:
        text = (Path(d) / f).read_text(encoding="utf-8")
    except (OSError, ValueError):
        text = None
    out = {"question": "", "options": [], "rec": "", "extra": ""}
    if text is None:
        return out
    if re.match(r"esc-\d+\.md$", f):
        out["question"] = section(text, 1)
        out["options"] = [l.strip() for l in section(text, 4).splitlines() if re.match(r"\s*-\s*\([a-z]\)", l)]
        out["rec"] = " ".join(section(text, 5).split())
    elif f == "explain.md":
        out["extra"] = first_paragraph(section(text, 2))
    elif f == "plan.md":
        out["extra"] = "\n".join(l.strip() for l in section(text, 7).splitlines() if l.strip())
    elif f == "spec.md":
        ds = [l.strip() for l in section(text, 1).splitlines() if re.match(r"\s*-\s*D-\d+", l)]
        out["extra"] = "\n".join(ds) if ds else "approve the Spec"
    elif f == "pr.md":
        if st.get("flow") == "WORKSPACE":  # a parent has no PR of its own: its next line, then each open child PR
            out["extra"] = "\n".join(x for x in (str(st.get("next") or ""), workspace_prs(st)) if x)
        else:
            out["extra"] = pr_url(st)
    else:
        body = text.split("\n", 1)[1] if "\n" in text else ""
        out["extra"] = clean(body)[:300].strip()
    return out


def workspace_prs(st):
    """The URL of each OPEN PR of a workspace parent's children that waits on the merge, as tempo_fleet.wait_pr picks
    them: the children parked at pr.md in CI-WAIT, else the children not DONE; each one's `prs` entries that are OPEN
    (or have no state), else its `pr`. The parent has no PR of its own, and its first child's may have merged."""
    kids = []
    for c in (st.get("children") or {}).values() if isinstance(st.get("children"), dict) else []:
        if not isinstance(c, dict) or c.get("dropped") or not c.get("folder") or tempo_state.archived(c["folder"]):
            continue
        kid = _child(c["folder"])
        if kid is not None:
            kids.append(kid)
    parked = [c for c in kids if c.get("status") == "WAITING-ON-JORGE" and c.get("stage") == "CI-WAIT"
              and Path(c.get("waiting") or "").name == "pr.md"]
    for pool in (parked, [c for c in kids if c.get("status") != "DONE"]):
        urls = []
        for c in pool:
            prs = [e for e in c.get("prs") or [] if isinstance(e, dict) and e.get("url")]
            if not prs and isinstance(c.get("pr"), str) and c["pr"]:
                prs = [{"url": c["pr"]}]
            urls += [e["url"] for e in sorted(prs, key=lambda e: not e.get("main"))
                     if (e.get("state") or "OPEN") == "OPEN" and re.search(r"/pull/\d+", e["url"])]
        urls = list(dict.fromkeys(urls))
        if urls:
            return ", ".join(urls)
    return ""


def pr_url(st):
    for e in st.get("prs") or []:
        if e.get("main"):
            return e.get("url") or ""
    return st.get("pr") or ""


def fit(head, body, tail, limit, rec=""):
    """head + body + rec + tail as lines in `limit` characters. The body (question, then options) is cut first, ending `…`;
    then the recommendation line `rec`; the tail (resume, queue) is never cut; the head goes before the recommendation."""
    def join(h, b, r, t):
        return "\n".join(x for x in ("\n".join(h), b, r, "\n".join(t)) if x)
    q, opts = body
    ot = "\n".join(opts)
    b = "\n".join(x for x in (q, ot) if x)
    text = join(head, b, rec, tail)
    if len(text) <= limit:
        return text
    room = limit - len(join(head, "", rec, tail)) - 1
    if room > 0:
        if ot and len(ot) < room:
            qroom = room - len(ot) - 1
            b = "\n".join(x for x in (cut(q, qroom) if qroom >= 20 else "", ot) if x)
        else:
            b = cut(b, room)
        text = join(head, b, rec, tail)
        if len(text) <= limit:
            return text
    for h in (head, []):
        text = join(h, "", rec, tail)
        if len(text) <= limit:
            return text
    rroom = limit - len(join([], "", "", tail)) - 1
    if rec and rroom >= 20:
        return join([], "", cut(rec, rroom), tail)
    text = join([], "", "", tail)
    return text if len(text) <= limit else cut(text, limit)


def alert_text(d, st, kind, channel, queue="", age=None):
    """(title, text) of the alert for one channel; `age` (minutes) marks a reminder."""
    task = st.get("task") or Path(d).name
    title = f"TEMPO {task}: {KIND_WORDS.get(kind, KIND_WORDS['question'])}"
    if age is not None:
        title += f" (waiting {fmt_age(age)})"
    p = parts(d, st)
    resume = [f"/tempo:resume {task} <answer>"]
    rec = ""
    if p["rec"]:
        rec = f"Recommendation: {p['rec']}"
        resume.append(f"/tempo:resume {task} yes")
    tail = resume + ([queue] if queue else [])
    if p["extra"]:
        body = (p["extra"], [])
    else:
        body = (p["question"], p["options"])
    if channel == "desktop":  # 240 chars: no WAITING line, no options; the question is cut before anything else
        head = []
        body = (p["extra"] or p["question"], [])
        m = re.match(r"\s*\(?([a-z])\)?(?=[,.:;\s]|$)", p["rec"]) if p["rec"] else None
        letters = {x.group(1) for o in p["options"] for x in [re.match(r"\s*-\s*\(([a-z])\)", o)] if x}
        if m and (not letters or m.group(1) in letters):
            rec = f"recommended: ({m.group(1)})"
    else:
        head = [waiting_line(d, st)]
    return cut(title, TITLE_LIMIT), fit(head, body, tail, LIMITS.get(channel, 1024), rec)


def first_line(d, st):
    p = parts(d, st)
    text = p["question"] or p["extra"] or st.get("waiting") or ""
    return (text.strip().splitlines() or [""])[0]


def digest_text(waits, channel, now, events=()):
    live = [w for w in waits if not w["dismissed"] and not w.get("held")]
    rows, stale = [], []
    for w in sorted(live, key=lambda w: -w["age"]):
        st = read_state(w["dir"]) or {}
        if w["stale"]:
            stale.append(f"{w['task']} {w['kind']} {fmt_age(w['age'])}: /tempo:notify dismiss {w.get('label', w['task'])}")
        else:
            rows.append(f"{w['task']} {w['kind']} {fmt_age(w['age'])}: {cut(first_line(w['dir'], st), 120)} "
                        f"— /tempo:resume {w['task']} <answer>")
    body = rows + (["stale:"] + stale if stale else [])
    if events:
        body += ["fleet, during quiet hours:"] + [f"{e['at'][11:16]} {e['key']} {e['status']}: {cut(str(e['text']), 120)}"
                                                  for e in events]
    q = queue_line(waits)
    return "TEMPO digest", fit([q] if q else [], ("\n".join(body), []), [], LIMITS[channel])


# ---------------------------------------------------------------- sending one step on one channel

def result_text(res, notify):
    if res["ok"]:
        return "ok"
    why = channels.redact(res["reason"] or "failed", notify)
    why = why[:240]
    return why if why.startswith("skipped:") else f"failed: {why}"


def record(c, step, channel, result, fin):
    """tempo_state.py notified (state.json and events.jsonl), and for a fleet task its log."""
    try:
        subprocess.run([sys.executable, str(Path(__file__).resolve().with_name("tempo_state.py")), "--no-import",
                        "notified", str(c["dir"]),
                        "--seq", str(c["seq"]), "--step", step, "--channel", channel, "--result", result],
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                       env={**os.environ, "TEMPO_NOTIFY": "0"})
    except (OSError, subprocess.SubprocessError):
        pass
    key = c["st"].get("fleet")
    if key and fin is not None:
        try:
            lines = []
            if fin["first"]:
                lines.append(f"WAITING since {c['st'].get('waiting_since')} (seq {c['seq']}, {c['kind']})")
            lines.append(f"notified via {channel} {step} {result}")
            p = Path(tempo_procs.HOME_CACHE) / "fleet" / "logs" / f"{key}.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            stamp = dt.datetime.now().astimezone().strftime(FMT)
            with open(p, "a", encoding="utf-8") as f:
                f.write("".join(f"{stamp} {l}\n" for l in lines))
        except OSError:
            pass


def deliver(c, step, channel, msg, quiet, emergency=None, hold=False):
    """Claim, send and record one step on one channel. Returns (outcome, text): outcome ok | failed | held | skip.
    A remote channel inside quiet hours holds the step; so does one whose digest is about to go out (`hold`): the digest
    covers it, and every earlier step counts as passed."""
    notify = c["notify"]
    msg = {**msg, "silent": bool(quiet)}
    c.setdefault("tried", set()).add((step, channel))  # a retry in the same tick would send it twice
    if channel in REMOTE and (quiet or hold):
        how, why = claim(c["dir"], c["seq"], c["task"], step, channel, hold=True)
        if how == "held":
            record(c, step, channel, "skipped: quiet hours" if quiet else "skipped: covered by the digest", None)
            return "held", f"{channel} held ({'quiet hours' if quiet else 'the digest covers it'})"
        return "skip", why
    how, why = claim(c["dir"], c["seq"], c["task"], step, channel)
    if how != "go":
        c["unknown"] = c.get("unknown") or why.startswith("cannot tell")
        return "skip", why
    if channel == "config":
        res = {"ok": False, "final": True, "reason": c["error"], "receipt": None}
    else:
        res = channels.send(channel, notify, msg)
    fin = finish(c["dir"], c["seq"], step, channel, res, fleet=bool(c["st"].get("fleet")), expire_in=emergency)
    result = result_text(res, notify)
    record(c, step, channel, result, fin)
    return ("ok" if res["ok"] else "failed"), f"{channel} {result}"


def context(d, st, now, seq=None):
    d = Path(d).resolve()
    s = settings_for(repo_of(d))
    seq = _int(seq if seq is not None else st.get("wait_seq"))
    return {"dir": d, "st": st, "seq": seq, "task": st.get("task") or d.name, "kind": derive_kind(st),
            "notify": s["notify"], "error": s["error"], "now": now, "slack_key": slack_key(s)}


def active_channels(c):
    n = c["notify"]
    if n.get("enabled") is False:
        return []
    out = channels.active(n)
    if c["error"]:
        out = out + ["config"]
    return out


def base_msg(notify, channel, title, text, silent=False):
    """The one message shape every send uses (alert, reminder, digest, fleet event, `test`): the configured Pushover sound,
    and no priority of its own, so the channel applies `notify.pushover.priority`."""
    p = notify.get("pushover") or {}
    return {"title": title, "text": text, "priority": None, "sound": p.get("sound") if channel == "pushover" else None,
            "silent": silent}


def message(c, waits, age=None, channel="pushover"):
    """Slack counts the open waits of the task's own destination; Pushover and the desktop count every wait."""
    if channel == "slack":
        queue = queue_line([w for w in waits if wait_key(w) == c["slack_key"]])
    else:
        queue = queue_line(waits)
    title, text = alert_text(c["dir"], c["st"], c["kind"], channel, queue, age)
    return base_msg(c["notify"], channel, title, text)


def send_step(c, step, waits, age=None, emergency=False, only=None, say=None, hold=(), skip=(), out=None):
    """The step on every active channel (or `only`, minus `skip`). Returns the number sent ok; `out` gets each channel's outcome."""
    quiet = in_quiet(c["now"], c["notify"].get("quiet_hours"))
    sent = 0
    for ch in active_channels(c):
        if (only and ch not in only) or ch in skip:
            continue
        msg = message(c, waits, age, channel=ch if ch in LIMITS else "desktop")
        em = None
        if emergency and ch == "pushover":
            p = c["notify"].get("pushover") or {}
            msg["priority"] = 2
            msg["retry"] = max(30, _int(p.get("emergency_retry_seconds"), 300))
            msg["expire"] = min(10800, _int(p.get("emergency_expire_seconds"), 3600))
            em = msg["expire"]
        elif emergency:
            continue
        outcome, text = deliver(c, step, ch, msg, quiet, emergency=em, hold=ch in hold)
        sent += outcome == "ok"
        if out is not None:
            out[ch] = outcome
        if say:
            say(outcome, text)
    return sent


# ---------------------------------------------------------------- commands

def _off():
    return os.environ.get("TEMPO_NOTIFY") == "0"


def cmd_alert(d, seq=None, source="wait", say=print, step="alert", only=None):
    if _off() or (source == "fleet" and os.environ.get("TEMPO_FLEET_NOTIFY") == "0"):
        return 0
    d = Path(d).resolve()
    st = read_state(d)
    if not st:
        say(f"alert: {d} holds no task")
        return 1
    seq = _int(seq if seq is not None else st.get("wait_seq"))
    if not waits_on(st, seq):
        say(f"alert: {st.get('task')} no longer waits on seq {seq}")
        return 0
    try:
        read_ledger(d)
    except tempo_state.StoreError as e:
        log(f"notify: no alert for {d} seq {seq}: cannot tell whether it was sent: {e}")
        if isinstance(e, tempo_state.NotImported):
            raise
        say(f"alert: cannot tell whether seq {seq} was sent, so nothing is: {e}")
        return 1
    now = clock()
    c = context(d, st, now, seq)
    if not kind_policy(c["notify"], c["kind"])["alert"]:
        say(f"alert: kind {c['kind']} sends no alert")
        return 0
    if c["notify"].get("enabled") is False:
        say("alert: notify.enabled is false")
        return 0
    if held(d, st, c["notify"], now):
        def move(L):  # an older wait's receipt goes to the cancels list; nothing is claimed
            L.at_seq(st, seq)

        update_ledger(d, move)
        cancel_parked(c, say)
        if ensure_hold(d):
            say(f"alert: seq {seq} is held: a session watches this worker")
            return 0
    waits = open_waits(scan(now))
    for w in waits:
        if w["dir"].resolve() == d:  # it is being alerted, so it counts in the queue line
            w["held"] = False
    out = {}
    w = wait_info(d, st, now)
    send_step(c, step, waits, w["age"] if w and step != "alert" else None, only=only, out=out,
              say=lambda o, t: say(f"alert: {t}"))
    if w and st.get("fleet") and c["kind"] == "question" and hold_limit(c["notify"]):  # a hold can make it late
        cover(c, w["age"], out, note=False)
    cancel_parked(c, say)
    return 1 if c.get("unknown") else 0


def cancel_parked(c, say):
    if not c["error"]:  # a new seq cancels the receipt of the one before it
        for line in process_cancels(c["dir"], c["notify"]):
            say(f"alert: {line}")


def cover(c, age, alerted, note=True):
    """The alert took the place of the ladder step already due: on each channel it went (or is held) for, that step
    counts as passed. `note`: say so in state.json and the events too."""
    due = [m for m in kind_policy(c["notify"], c["kind"])["ladder"] if m <= age]
    if not due:
        return
    step = str(max(due))
    for ch, o in alerted.items():
        if o in ("ok", "held") and claim(c["dir"], c["seq"], c["task"], step, ch, hold=True)[0] == "held" and note:
            record(c, step, ch, "skipped: covered by the alert", None)


def alert(task_dir, seq=None, source="wait"):
    """For tempo_fleet.py: the alert of a task's wait. Never raises."""
    try:
        cmd_alert(task_dir, seq, source, say=lambda *_: None)
    except Exception:
        pass


def reopened(task_dir, seq):
    """For tempo_fleet.py: the answer to wait `seq` was not used, so its question is open again. One more send, once per
    wait, under a step of its own that no ladder step blocks, on each channel that already told of this wait; any other
    channel gets the alert. Never raises."""
    try:
        led = peek(task_dir, read_state(task_dir))
        told = {ch for per in led.get("steps", {}).values() for ch, e in per.items() if e["state"] in ("sent", "held")}
        if led.get("seq") == seq and told:
            cmd_alert(task_dir, seq, "fleet", say=lambda *_: None, step="reopened", only=told)
    except Exception:
        pass


def cmd_relay(path, say=print):
    """The session asks Jorge the question `path` belongs to: end the hold and send that wait's alert."""
    if _off():
        return 0
    p = Path(path).resolve()
    d = next((x for x in (p, *p.parents) if tempo_state.is_task(x)), None)
    st = read_state(d) if d else None
    if not st:
        say(f"relay: no task folder at or above {path}")
        return 1
    seq = _int(st.get("wait_seq"))
    if not waits_on(st, seq):
        say(f"relay: {st.get('task')} waits on nothing")
        return 0
    _mark(d, seq, "relayed")
    return cmd_alert(d, seq, say=say)


def cmd_close(d, seq, say=print):
    if _off():
        return 0
    d = Path(d).resolve()
    st = read_state(d)
    if waits_on(st, seq):
        say(f"close: seq {seq} still waits")
        return 0
    def close(L):
        if st:
            L.sync(st)  # another task's ledger at a reused folder is reset, its receipt parked
        at = L.data["seq"]
        if at <= seq:  # this wait's receipt (or an older one's) goes to the cancels list; a newer seq's stays
            L._park_receipt()
        return at

    ledger_seq = update_ledger(d, close) or 0
    if ledger_seq > seq:
        say(f"close: seq {seq} is past (ledger at {ledger_seq})")
    s = settings_for(repo_of(d))
    if not s["error"]:
        for line in process_cancels(d, s["notify"], only_seq=seq):
            say(f"close: {line}")
    return 0


def _tick_task(e, waits, now, say):
    """What a tick does for one task: how many notifications it sent."""
    d = e["dir"]
    st, w = e["st"], e["wait"]
    led = peek(d, st)
    if not w and not (led.get("receipt") or any(x.get("state") == "pending" for x in led.get("cancels", []))):
        return 0  # most registered tasks wait on nothing and have no receipt: they cost one file read
    c = context(d, st, now)

    def settle(L):  # a wait that ended or was dismissed: its receipt goes to the cancels list
        L.sync(st)
        if L.data["seq"]:
            L.settle(st)

    update_ledger(d, settle)
    if not c["error"]:
        for line in process_cancels(d, c["notify"]):
            say(f"tick: {c['task']} {line}")
    if not w or c["notify"].get("enabled") is False or w["dismissed"] or w["stale"]:
        return 0
    return tick_wait(c, w, waits, say)


def cmd_tick(say=print):
    if _off():
        return 0
    try:
        tempo_state.require_import(*READS)  # a scheduled tick never imports
    except tempo_state.NotImported as e:
        log(f"tick: NOT IMPORTED: {e}")
        say(f"tick: NOT IMPORTED: {e}")
        return 0
    now = clock()
    entries = scan(now, mark=True)
    waits = open_waits(entries)
    sent = 0
    unread = set()  # one task that cannot be read never stops the alerts and digests of the others
    for e in entries:
        d = e["dir"]
        if e["st"] is None or e["why"]:
            say(f"skip {d}: {e['why']}")
            continue
        try:
            sent += _tick_task(e, waits, now, say)
        except tempo_state.StoreError as error:
            unread.add(d)
            say(f"skip {d}: {error}")
    try:
        sent += tick_digest([w for w in waits if w["dir"] not in unread], now, say)
    except tempo_state.StoreError as error:
        log(f"notify: no digest: {error}")
        say(f"skip the digest: {error}")
    log(f"tick: {len(waits)} waits, {sent} sent")
    say(f"tick: {len(waits)} waits, {sent} sent")
    return 0


def _fleet_told(a):
    """Fleet's own event told this item when it came up (`event`), so only its reminders are left to send."""
    return a["source"] == "fleet" and a["kind"] != "orphaned" \
        or a["source"] == "campaign" and a["kind"] in ("question", "gate-pr", "blocked", "stalled", "failed")


def _muted(a):
    """The fleet's kill switches cover the item: `fleet.notify: false` of its worker, or TEMPO_FLEET_NOTIFY=0."""
    return bool(a["item"].get("muted")) or os.environ.get("TEMPO_FLEET_NOTIFY") == "0" and (
        _fleet_told(a) or a["source"] in ("fleet", "campaign") and a["kind"] == "orphaned")


def _ask_due(a, pol, t):
    """The step of the ask `a` that is due: 0 its first alert, then the minutes of the last reminder reached; None: none."""
    if a["item"].get("who") == "session":  # it has the hold's time to act, then a person hears of it
        since = (a["sent"].get("session") or {}).get("at")
        if since is None:
            tempo_state.change_ask(a["key"], lambda value, state: value.setdefault("sent", {}).update(session={"at": t}) or state)
        if since is None or t - since < FALLBACK["session_hold_minutes"] * 60:
            return None
    none = None if _fleet_told(a) or not pol["alert"] else 0
    if none is None or a["item"].get("told"):
        first = a["asked"]  # told in another way, or no alert is wanted: the reminders count from then
    else:  # the first try, sent or not: when every try of the alert failed, the next reminder gets new ones
        first = min((x["first"] for x in a["sent"].values() if x.get("first")), default=t)
    return max([m for m in pol["ladder"] if m * 60 <= t - first], default=none)


def _claim_ask(a, channel, step, t):
    """Mark the ask's step on the channel as being sent; whether this process sends it."""
    got = []

    def take(value, state):
        sent = value.setdefault("sent", {})
        e = sent.get(channel) or {}
        if state != "OPEN" or (e.get("step") or 0) > step:
            return None
        if e.get("step") == step:
            if e["state"] == "sent" or e["tries"] >= MAX_ATTEMPTS or (e["state"] == "sending" and t - e["at"] < STALE_CLAIM):
                return None
        else:
            e = {"first": t, **e, "step": step, "tries": 0}
        sent[channel] = {**e, "state": "sending", "tries": e["tries"] + 1, "at": t}
        got.append(True)
        return state

    tempo_state.change_ask(a["key"], take)
    return bool(got)


def asks_due(say=print):
    """Send what is due for the asks that no task's wait covers: one alert each on every channel (fleet sends that of its
    workers itself), then the reminders of its kind (question, or external for a PR to merge) until it is closed. What is due for one destination at once is one
    message. Quiet hours hold the remote channels. The rows must be fresh (tempo_dash.waiting). Returns how many went out."""
    if _off():
        return 0
    now, t, batches = clock(), time.time(), {}
    quiet_now = {}
    for a in tempo_state.asks():
        i = a["item"]
        if a["source"] == "task" or _muted(a) or not i.get("where") or i.get("unsure"):
            continue
        s = settings_for(repo_of(i.get("in") or os.getcwd()))
        n = s["notify"]
        if n.get("enabled") is False or t - (a["asked"] or t) > float(n.get("stale_after_days") or FALLBACK["stale_after_days"]) * 86400:
            continue
        step = _ask_due(a, kind_policy(n, "external" if a["kind"] in ("merge", "blocked-pr") else "question"), t)
        if step is None:
            continue
        quiet = in_quiet(now, n.get("quiet_hours"))
        for ch in channels.active(n):
            if ch in REMOTE and quiet or not step and ch in (i.get("told") or ()):
                continue
            dest = (ch, slack_key(s) if ch == "slack" else "")
            batches.setdefault(dest, []).append((a, step, n))
            quiet_now[dest] = quiet
    out = 0
    for (ch, _), found in batches.items():
        mine = [(a, n) for a, step, n in found if _claim_ask(a, ch, step, t)]
        if not mine:
            continue
        lines = [f"{a['id']} {a['item']['where']}: {cut(a['item']['what'], 300)}" for a, _ in mine]
        n = mine[0][1]
        what = "1 thing waits on you" if len(mine) == 1 else f"{len(mine)} things wait on you"
        tail = [f"Answer: {mine[0][0]['item']['answer']}"] if len(mine) == 1 and mine[0][0]["item"].get("answer") else ["The list: /tempo:waiting"]
        text = fit([], ("\n".join(lines), []), tail, LIMITS.get(ch, 1024))
        res = channels.send(ch, n, base_msg(n, ch, f"TEMPO: {what}", text, quiet_now[(ch, _)]))
        for a, _n in mine:
            def end(value, state):
                e = value["sent"][ch]
                e["state"] = "sent" if res["ok"] else "failed"
                if not res["ok"] and res["final"]:
                    e["tries"] = MAX_ATTEMPTS
                return state
            repeated(lambda: tempo_state.change_ask(a["key"], end), f"the end of {ch} for {a['id']}")
        out += bool(res["ok"])
        said_ = f"asks: {ch} {', '.join(a['id'] for a, _n in mine)} {result_text(res, n)}"
        log(f"notify: {said_}")
        say(said_)
    return out


def tick_asks(say=print):
    """Bring the waiting list up to date and send what is due for it. What goes wrong here stops nothing else."""
    if _off():
        return
    try:
        tempo_state.require_import(*READS)
        import tempo_dash
        tempo_dash.waiting()
        asks_due(say)
    except tempo_state.NotImported:
        pass  # the tick said it
    except Exception as e:  # noqa: BLE001 - the next tick tries again
        log(f"notify: the waiting list: {type(e).__name__}: {str(e)[:200]}")


def land(say=print):
    """Finish the tasks whose PR merged, in a process of its own and after the reminders went out: what goes wrong there
    delays the next ones by LAND_MAX at most."""
    try:
        import tempo_notify_install
        tempo_notify_install.answer_probe()
        p = tempo_os.spawn([sys.executable, str(Path(__file__).resolve().with_name("tempo_land.py")), "run", "--scheduled"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           encoding="utf-8", errors="replace")
    except OSError as e:
        return log(f"land: {e}")
    try:
        out = p.communicate(timeout=LAND_MAX)[0]
    except subprocess.TimeoutExpired:
        tempo_os.kill(p.pid, force=True, group=True)  # the next tick goes on where it was
        p.communicate()
        return log(f"land: stopped after {LAND_MAX} s; the next tick goes on")
    for line in out.splitlines():
        say(line)
        if not line.startswith(("OPEN:", "CLOSED:", "HOLD:", "LAND: 0 landed")):
            log(f"land: {line}")


def said(say, c, step, outcome, text, prefix=""):
    """A tick line for what was sent, held or failed; a step already sent or passed is not worth a line."""
    if outcome != "skip":
        say(f"tick: {c['task']} {step} {prefix}{text}")


def catch_up(c, waits, hold, say):
    """The alert of a wait the detached alert never reached (no `alert` step and no later step on a channel): {channel: outcome}."""
    D = peek(c["dir"], c["st"])
    steps = D.get("steps", {}) if D.get("seq") == c["seq"] else {}
    todo = {ch for ch in active_channels(c) if ch != "config" and not steps.get("alert", {}).get(ch)
            and not any(ordkey(s2) is not None and per.get(ch) for s2, per in steps.items())}
    out = {}
    if todo:
        send_step(c, "alert", waits, only=todo, hold=hold, out=out, say=lambda o, t: said(say, c, "alert", o, t))
    return out


def tick_wait(c, w, waits, say):
    if w.get("held"):
        return 0
    notify, kind, age = c["notify"], w["kind"], w["age"]
    pol = kind_policy(notify, kind)
    sent = 0
    quiet = in_quiet(c["now"], notify.get("quiet_hours"))
    pv = notify.get("pushover") or {}
    em = pv.get("emergency_after_minutes")
    hold = digest_pending(c["now"], notify, c["slack_key"])
    if kind == "question" and "pushover" in channels.active(notify) and em is not None and age >= float(em):
        sent += send_step(c, "emergency", waits, age, emergency=True,  # only quiet hours hold it, never the digest
                          say=lambda o, t: said(say, c, "emergency", o, t))
    caught = catch_up(c, waits, hold, say) if pol["alert"] else {}  # alert off: no alert step, the ladder still runs
    sent += sum(1 for o in caught.values() if o == "ok")
    cover(c, age, caught)  # the alert took this tick's place: the due step counts as passed
    due = [m for m in pol["ladder"] if m <= age]
    if due:
        step = str(max(due))
        sent += send_step(c, step, waits, age, hold=hold, skip=set(caught), say=lambda o, t: said(say, c, step, o, t))
    sent += retries(c, waits, age, quiet, say)
    return sent


def retries(c, waits, age, quiet, say):
    """Steps that failed on a retryable class (at most 3 attempts), or whose claim is older than 2 minutes."""
    def due(L):
        L.sync(c["st"])
        if L.data["seq"] != c["seq"]:
            return []
        ts = time.time()
        return [(s2, ch) for s2, per in L.data["steps"].items() for ch, e in per.items()
                if (e["state"] == "failed" and e.get("attempts", 0) < MAX_ATTEMPTS)
                or (e["state"] == "sending" and ts - e.get("at", 0) >= STALE_CLAIM)]

    todo = update_ledger(c["dir"], due) or []
    sent = 0
    active = active_channels(c)
    for step, ch in sorted(todo, key=lambda x: (ordkey(x[0]) is None, ordkey(x[0]) or 0)):
        if ch not in active or ch == "config" or (ch in REMOTE and quiet) or (step, ch) in c.get("tried", ()):
            continue
        em = step == "emergency"
        sent += send_step(c, step, waits, None if step == "alert" else age, emergency=em, only={ch},
                          say=lambda o, t, s=step: said(say, c, s, o, t, "retry "))
    return sent


def digest_pending(now, notify, slack_key=None):
    """The remote channels whose digest of today goes out at this tick (the first at or after quiet_hours.end). Pushover is
    claimed as `pushover`, Slack under the task's own destination key, the same key the digest claims."""
    t = _quiet_times(notify.get("quiet_hours"))
    if not t or in_quiet(now, notify["quiet_hours"]) or now.hour * 60 + now.minute < t[1]:
        return ()
    bad = []
    try:
        day = tempo_state.records("digest", f"{now.strftime('%Y-%m-%d')}/", unreadable=bad)
    except tempo_state.StoreError as e:
        day, bad = {}, [("", e)]
    taken = [*day, *(key for key, _ in bad)]
    if any("/" not in key for key in taken):  # it cannot be told which went out, so no step is held for one
        return ()
    taken = {key.split("/", 1)[1] for key in taken}
    keys = {"pushover": "pushover", "slack": slack_key}
    return tuple(ch for ch in channels.active(notify) if ch in REMOTE and keys[ch] and keys[ch] not in taken)


def tick_digest(waits, now, say):
    """The digests at the first tick at or after quiet_hours.end each day, claimed per day and key, so a day's later tick sends
    none. Pushover: one machine-wide digest of every wait and held event. Slack: one per destination key, listing only the
    waits and held events of the repos that use it. Settings: those of the waits' repos and of the held events' repos, else
    of the working directory's; the first repo in sorted order gives a digest's settings."""
    sent = 0
    events = held_events(now)
    repos = {repo_of(w["dir"]) for w in waits} | {e["repo"] for e in events if e.get("repo")}
    groups = {}  # destination key -> the settings of its first repo in sorted order
    for repo in sorted(repos or {repo_of(Path.cwd())}):
        s = settings_for(repo)
        n = s["notify"]
        t = _quiet_times(n.get("quiet_hours"))
        if not t or n.get("enabled") is False or s["error"]:
            continue
        if in_quiet(now, n["quiet_hours"]) or now.hour * 60 + now.minute < t[1]:
            continue
        if "pushover" in channels.active(n):
            sent += send_digest(waits, n, "pushover", now, say)
        key = slack_key(s)
        if key:
            groups.setdefault(key, n)
    for key in sorted(groups):
        group_waits = [w for w in waits if wait_key(w) == key]
        group_events = [e for e in events if e.get("repo") and slack_key(settings_for(e["repo"])) == key]
        sent += send_digest(group_waits, groups[key], "slack", now, say, key=key, events=group_events)
    return sent


def _held(now):
    """(the held events newer than 7 days, the numbers of the older ones). Each event has its number as `n`. One that
    cannot be read is logged and left out."""
    bad = []
    found = tempo_state.records("held", unreadable=bad)
    for key, e in bad:
        log(f"notify: the held event {key} cannot be read, so it is in no digest: {e}")
    keep = now - dt.timedelta(days=7)
    new = [{**e, "n": n} for n, e in found.items() if (parse_ts(e.get("at")) or now) >= keep]
    return new, [n for n in found if n not in {e["n"] for e in new}]


def held_events(now):
    """The fleet events held in quiet hours, newer than 7 days."""
    return _held(now)[0]


def hold_event(now, key, status, text, repo):
    tempo_state.add_record("held", {"at": now.strftime(FMT), "key": key, "status": status, "text": str(text),
                                    "repo": repo, "listed": []})
    for number in _held(now)[1]:
        tempo_state.forget_record("held", number)


def mark_listed(key, events):
    def listed(rec):
        if key in rec.setdefault("listed", []):
            return False
        rec["listed"].append(key)

    for e in events:
        repeated(lambda: tempo_state.change_record("held", e["n"], listed),
                 f"that the digest {key} listed the held event {e['n']}")


def digest_claim(date, key):
    name, taken = f"{date}/{key}", []

    def take(e):
        ts = time.time()
        if e and (e["state"] in ("sent", "final") or (e["state"] == "sending" and ts - e.get("at", 0) < STALE_CLAIM)
                  or e.get("attempts", 0) >= MAX_ATTEMPTS):
            return False
        e.update({"state": "sending", "at": ts, "pid": os.getpid(), "attempts": e.get("attempts", 0), "reason": ""})
        taken.append(True)

    try:
        tempo_state.record("digest", name)  # one that is left behind is never taken for a new one
        tempo_state.change_record("digest", name, take)
    except tempo_state.StoreError as e:
        log(f"notify: no digest {key}: cannot tell whether it was sent: {e}")
        return False
    if taken:
        keep = (dt.datetime.strptime(date, "%Y-%m-%d") - dt.timedelta(days=7)).strftime("%Y-%m-%d")
        try:
            for old in tempo_state.records("digest", unreadable=[]):
                if old.split("/", 1)[0] < keep:
                    tempo_state.forget_record("digest", old)
        except tempo_state.StoreError:
            pass  # the next day's claim forgets them
    return bool(taken)


def digest_finish(date, key, res):
    def end(e):
        e["attempts"] = e.get("attempts", 0) + 1
        e["at"] = time.time()
        e.pop("pid", None)
        e["state"] = "sent" if res["ok"] else ("final" if res["final"] else "failed")
        e["reason"] = res["reason"]

    repeated(lambda: tempo_state.change_record("digest", f"{date}/{key}", end), f"the end of the digest {key} of {date}")


def send_digest(waits, notify, channel, now, say, key=None, events=None):
    """One digest on `channel`, claimed per day under `key` (the channel name, or a Slack destination key). `waits` and
    `events` (default: every held event) are what the digest lists."""
    key = key or channel
    date = now.strftime("%Y-%m-%d")
    if not digest_claim(date, key):
        return 0
    live = [w for w in waits if not w["dismissed"] and not w.get("held")]
    events = [e for e in (held_events(now) if events is None else events) if key not in e.get("listed", [])]
    if not live and not events:  # nothing to say at the first tick of the day: no digest, and the day's claim is spent
        digest_finish(date, key, {"ok": True, "final": True, "reason": "", "receipt": None})
        return 0
    title, text = digest_text(waits, channel, now, events)
    res = channels.send(channel, notify, base_msg(notify, channel, title, text))
    digest_finish(date, key, res)
    if res["ok"] and events:
        mark_listed(key, events)
    say(f"tick: digest {key} {result_text(res, notify)}")
    if not res["ok"] and res["final"]:
        log(f"digest {key}: {result_text(res, notify)}")
    return 1 if res["ok"] else 0


def cmd_test(repo, say=print):
    repo = repo or repo_of(Path.cwd())
    s = settings_for(repo)
    if s["error"]:
        say(f"FAILED: {s['error']}")
        return 1
    n = s["notify"]
    for line in s["warnings"]:
        say(line)
    for f in s["files"]:
        say(f"read {f}")
    sl = n.get("slack") or {}
    if channels.slack_mode(n) == "bot" and sl.get("webhook_url"):
        say("slack: both webhook_url and bot_token are set; the bot is used")
    if n.get("enabled") is False:
        say("notify.enabled is false: nothing is sent")
        return 0
    act = channels.active(n)
    if not any(ch in REMOTE for ch in act):
        say('no Pushover or Slack channel is set: see the README section "Notifications"')
    bad = 0
    for ch in act:
        res = channels.send(ch, n, base_msg(n, ch, "TEMPO notification test", "TEMPO notification test"))
        lab = channels.label(ch, n)
        if res["ok"]:
            say(f"{lab}: OK")
        elif res["reason"].startswith("skipped:"):
            say(f"{lab}: {res['reason']}")
        else:
            h = channels.hint(res["reason"])
            say(f"{lab}: FAILED: {res['reason']}" + (f" — {h}" if h else ""))
            bad += 1
    return 1 if bad else 0


def find_tasks(arg, now):
    """The task folders `arg` names: a folder wins; else every registered task whose id or folder name is `arg`. Several of them
    (ids restart per repo): the ones that wait, or the first when none does."""
    p = Path(arg)
    if p.is_dir() and tempo_state.is_task(p):
        return [p.resolve()]
    hits = [e for e in scan(now) if e["st"] and (e["st"].get("task") == arg or e["dir"].name == arg)]
    if len(hits) > 1:
        waiting = [e for e in hits if e["wait"]]
        hits = waiting if waiting else hits[:1]
    return [e["dir"].resolve() for e in hits]


def refuse_several(arg, dirs, say):
    say(f"{arg} names several waiting tasks; give the folder:")
    for d in dirs:
        say(str(d))
    return 1


def cmd_preview(arg, say=print):
    tempo_state.require_import(*READS)
    now = clock()
    dirs = find_tasks(arg, now)
    if len(dirs) > 1:
        return refuse_several(arg, dirs, say)
    d = dirs[0] if dirs else None
    st = read_state(d) if d else None
    if not st or not st.get("waiting"):
        say(f"{arg} waits on nothing")
        return 1
    w = wait_info(d, st, now)
    q = queue_line(open_waits(scan(now))) if w else ""
    title, text = alert_text(d, st, derive_kind(st), "pushover", q)
    say(title)
    say("")
    say(text)
    return 0


def dest_name(key):
    """The `list` word for a destination key: the name, `inline`, or None."""
    if not key:
        return None
    return "inline" if key.startswith("slack:@") else key[len("slack:"):]


def cmd_list(as_json, say=print):
    tempo_state.require_import(*READS)
    now = clock()
    found = scan(now)
    ws = open_waits(found)
    skipped = [{"dir": str(e["dir"]), "why": e["not_imported"]} for e in found if e["not_imported"]]
    rows = [{"task": w["task"], "label": w.get("label", w["task"]), "kind": w["kind"], "age": fmt_age(w["age"]), "file": w["file"], "seq": w["seq"],
             "mark": "dismissed" if w["dismissed"] else ("stale" if w["stale"] else ""), "slack": dest_name(wait_key(w))}
            for w in ws]
    fails = failed_cancels()
    if as_json:
        say(json.dumps({"waits": rows, "cancel_failed": fails,
                        **({"unreadable": skipped} if skipped else {})}, indent=1))
        return 0
    if not rows and not any(u["why"].startswith("UNREADABLE") for u in skipped):
        say("list: no open waits")
    for r in rows:
        say("  ".join(x for x in (r["label"], r["kind"], r["age"], r["file"], r["mark"],
                              f"slack:{r['slack']}" if r["slack"] else "") if x))
    for line in fails:
        say(line)
    for u in skipped:
        say(u["why"])
    return 0


def cmd_dismiss(arg, say=print):
    tempo_state.require_import(*READS)
    now = clock()
    dirs = find_tasks(arg, now)
    if len(dirs) > 1:
        return refuse_several(arg, dirs, say)
    d = dirs[0] if dirs else None
    st = read_state(d) if d else None
    if not st:
        say(f"dismiss: no task {arg}")
        return 1
    if not st.get("waiting") or st.get("status") != "WAITING-ON-JORGE":
        say(f"dismiss: {st.get('task')} waits on nothing")
        return 1
    seq = _int(st.get("wait_seq"))
    def dismiss(L):
        L.sync(st)
        if L.data["seq"] < seq:
            L.reset(seq, st.get("task"))
        L.data["task"] = st.get("task")
        L.data["dismissed"] = True
        L._park_receipt()

    update_ledger(d, dismiss)
    s = settings_for(repo_of(d))
    if not s["error"]:
        process_cancels(d, s["notify"])
    say(f"dismissed {st.get('task')} seq {seq}")
    return 0


def event(rec, status, text):
    """For tempo_fleet.py: a fleet event. The desktop banner always, Pushover and Slack for the statuses of
    notify.fleet.remote_statuses. Never raises."""
    try:
        if _off() or os.environ.get("TEMPO_FLEET_NOTIFY") == "0" or not (rec.get("fleet") or {}).get("notify", True):
            return
        s = settings_for(repo_of(rec.get("cwd") or os.getcwd()))
        n = s["notify"]
        if n.get("enabled") is False:
            return
        now = clock()
        quiet = in_quiet(now, n.get("quiet_hours"))
        remote = str(status).upper() in [str(x).upper() for x in (n.get("fleet") or {}).get("remote_statuses", [])]
        if remote and quiet and any(ch in REMOTE for ch in channels.active(n)):  # held for the next digest, not sent
            try:
                hold_event(now, rec["key"], str(status).upper(), text, repo_of(rec.get("cwd") or os.getcwd()))
            except Exception as e:  # the banner still goes out
                log(f"notify: the event of {rec['key']} is in no digest: {e}")
        for ch in channels.active(n):
            if ch in REMOTE and (not remote or quiet):
                continue
            channels.send(ch, n, base_msg(n, ch, f"TEMPO fleet {rec['key']}", str(text), quiet))
    except Exception:
        pass


def main(argv=None):
    global _AT
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in ("install", "uninstall", "status"):
        import tempo_notify_install
        code = tempo_notify_install.main(argv)
        if code == 0 and (argv[0] == "status" or (argv[0] == "install" and "--dry-run" not in argv)):
            write_runner()  # a refused install, a dry run and an uninstall write nothing
        return code
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--at", help='the clock, "YYYY-MM-DD HH:MM" (beats TEMPO_NOTIFY_NOW)')
    p = argparse.ArgumentParser(prog="tempo_notify.py", description="TEMPO notifier")
    sp = p.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("alert", parents=[common]); x.add_argument("dir"); x.add_argument("--seq", type=int)
    x.add_argument("--source", choices=["wait", "fleet"], default="wait")
    x = sp.add_parser("close", parents=[common]); x.add_argument("dir"); x.add_argument("--seq", type=int, required=True)
    sp.add_parser("tick", parents=[common])
    x = sp.add_parser("test", parents=[common]); x.add_argument("--repo")
    x = sp.add_parser("preview", parents=[common]); x.add_argument("dir")
    x = sp.add_parser("list", parents=[common]); x.add_argument("--json", action="store_true")
    x = sp.add_parser("dismiss", parents=[common]); x.add_argument("task")
    x = sp.add_parser("relay", parents=[common]); x.add_argument("path")
    x = sp.add_parser("hold", parents=[common]); x.add_argument("dir"); x.add_argument("--seq", type=int, required=True)
    a = p.parse_args(argv)
    write_runner()
    _AT = a.at
    def command():
        if a.cmd == "alert":
            return cmd_alert(a.dir, a.seq, a.source)
        if a.cmd == "close":
            return cmd_close(a.dir, a.seq)
        if a.cmd == "tick":
            code = cmd_tick()
            land()
            tick_asks()
            return code
        if a.cmd == "test":
            return cmd_test(a.repo)
        if a.cmd == "preview":
            return cmd_preview(a.dir)
        if a.cmd == "list":
            return cmd_list(a.json)
        if a.cmd == "relay":
            return cmd_relay(a.path)
        if a.cmd == "hold":
            return cmd_hold(a.dir, a.seq)
        return cmd_dismiss(a.task)

    try:
        return tempo_state.not_imported_exit(command)
    except Exception as e:
        print(f"tempo_notify: {a.cmd}: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
