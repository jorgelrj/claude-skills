#!/usr/bin/env python3
"""TEMPO dashboard: a local, read-only web page of the TEMPO tasks on this machine.

It reads each task's state, events (the history tempo_state.py and tempo_run.py add) and
process rows from the store, and the documents of its folder. It writes nothing there. A task from
before 0.22.0 has no events and shows only the agents still in flight. The server
listens on 127.0.0.1 only and answers GET only. The one outside call is gh, read-only, when /api/prs, `prs`
or `waiting` asks for the open PRs (their last look is kept in <cache>/pr-live.json). A process row never carries its command
line (it can hold passwords), and the files that repeat it (procs.json, procs.log, procs/) are never served.

Usage: tempo_dash.py <command> [--port N] [--root DIR ...] [--allow-host NAME ...]
  list     [--json] [--hours N] [--lite] [--only-roots]
           the same tasks in the terminal, no server: NEEDS YOU, RUNNING and DONE, a
           workspace's children under their parent, then one UNREADABLE line per task folder whose state cannot
           be read. --json prints the body of /api/tasks. --lite leaves out what costs a scan (agent models, files,
           processes): the in-Claude panel polls with it. --hours as /api/tasks (24; 0: all).
           --only-roots lists only the --root folders' tasks (and their children), not every registered one.
  prs      [--json]                        the open PRs of the listed tasks in merge order (depends_on), with what GitHub
           says now: the body of /api/prs. It calls gh (tempo_ci.py snapshot), cached 120 s.
  campaigns [--json] [--hours N]           the /tempo:campaign campaigns, live or ended in the last N hours (24; 0: all):
           the lines of `tempo_campaign.py status`, or with --json the body of /api/campaigns. It reads only the campaign
           registry.
  waiting  [--json]                        everything that waits on a person now, over every session, fleet and campaign
           of this machine: one `WAITS: A-n` line each with where, for how long, from whom, what, and the command that
           answers it; `WAITS: nothing waits on you` when there is none. Questions, gates and merges (a finished task's PR
           too), workers that are blocked, stalled or lost their supervisor, sessions that ended in the middle of a task,
           answers a worker did not take, questions a session asked itself (tempo_asks.py add). A `SESSION:` line needs the
           session that runs the campaign or batch, not a person. GitHub is asked about each PR of the list first
           (cached 120 s): a merged one is not on it. What cannot be read is an UNREADABLE line, never "nothing". It also
           brings the rows of `tempo_asks.py` in line. `list --json` carries the same as `waiting`, from the last looks.
  start    start the server detached from this shell, or find the one already running. A server of another plugin
           version or script path is stopped first.
           Prints DASH: http://127.0.0.1:<port>/. Log: <cache>/dash.log, record: <cache>/dash.json
           (<cache> is $TEMPO_CACHE or ~/.cache/tempo). Exit 1 when the port is taken by something else.
  stop     stop the recorded server
  status   print the URL, or DASH: not running
  serve    run in the foreground (port 0 picks a free port and prints it)
  --port defaults to 4310. --root adds a folder: its .tempo/*/ and */.tempo/*/ tasks are listed
  next to the registered ones (tempo_procs.py registry). --allow-host accepts one more Host header,
  with or without a port, such as the name `tailscale serve` forwards (my-mac.tailnet.ts.net).
Endpoints:
  /                          dashboard.html, the file next to this script
  /api/tasks[?hours=N]       tasks RUNNING or WAITING-ON-JORGE, or with a PR not recorded MERGED or CLOSED, or changed in
                             the last N hours (24; 0: all); and `unreadable`, the task folders whose state could not be
                             read. Each task carries `section` (needs, running, done), `reason`, `issues`, `criteria`
                             (met x of y in the latest QA report's §3) and `pr_live` (the cached GitHub look, never a new one)
  /api/prs                   the open PRs in merge order with their live state: gh runs only for this request, only for
                             PRs not recorded MERGED or CLOSED, at most once per PR every 120 s (tempo_ci.py snapshot)
  /api/campaigns[?hours=N]   the campaigns, as `tempo_campaign.py status --json` gives them: their nodes by wave, what
                             each needs from you and the action to fill, the usage limit one waits out (its window,
                             percentage and reset) and the last usage reading. When tempo_campaign.py is missing or fails it
                             answers {"version": 1, "at": T, "campaigns": [], "error": "<why>"}, never a 500
  /api/file?tag=T&path=P     one document of a listed task, as text (the last 512 KB)
Exit 0 ok, 1 error.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_asks  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

HERE = Path(__file__).resolve().parent
RECORD = tempo_procs.HOME_CACHE / "dash.json"
SCRIPT = str(HERE / "tempo_dash.py")  # with VERSION, what tells this server from another install's
try:
    VERSION = str(json.loads((HERE.parents[2] / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"])
except (OSError, ValueError, KeyError):
    VERSION = ""
SUFFIXES = (".md", ".txt", ".log", ".json", ".jsonl", ".diff")
LIVE = ("RUNNING", "WAITING-ON-JORGE")
# Where the templates state a verdict: the line under "## N Result" (findings, integration, qa),
# or "- Result: X" (work report, spec rules check, repro).
VERDICT = re.compile(r"^## \d+ Result\s*\n[-\s]*([A-Z]+(?: [A-Z]+)*)|^- Result:\s*([A-Z]+(?: [A-Z]+)*)", re.M)
META, MODELS, SCANNED = {}, {}, [0.0]  # agent id -> metadata file, agent id -> model, time of the last scan
OWNED = [0.0, {}, set()]  # time of the last process listing, that listing, the (pid, start) it was taken for
CRITERION = re.compile(r"^- \[?((?:AC|DW)-[\w.-]+?)\]?:?\s+(PASS|FAIL|BLOCKED|STAGE|NOT BUILT)\b", re.M)
QA_REPORT = re.compile(r"^qa(?:-joint)?-r(\d+)\.md$")
CLOSED = ("MERGED", "CLOSED")
LIVE_TTL = 120  # seconds a PR's GitHub look is reused
LIVE_FILE = tempo_procs.HOME_CACHE / "pr-live.json"
LIVE_LOCK = threading.Lock()


def text(p, root=None, tail=False, cap=512 * 1024):
    """Up to cap bytes of a regular file (inside root, when given), else OSError: a FIFO would block every
    poll, a huge file would cost it seconds, a symlink could lead out of the task folder."""
    p = Path(p).resolve()
    if root is not None and not p.is_relative_to(Path(root).resolve()):
        raise OSError(f"{p}: outside {root}")
    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))  # O_NONBLOCK: opening a FIFO returns at once (Windows has none)
    with open(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{p}: not a regular file")
        f.seek(max(0, st.st_size - cap) if tail else 0)
        return f.read(cap).decode("utf-8", "replace")


def load_state(d):
    """The state of the task in `d`, or None when it has none. StoreError when there is one that cannot be read."""
    return tempo_state.read(d)


HIDDEN = ("procs.json", "procs.log", "procs")  # the ledger, the teardown log, the service logs: all hold command lines


def hidden(d, p):
    """True when p is, or sits under, one of HIDDEN. By file identity, not by name: a case-insensitive
    volume opens procs.json under other spellings."""
    for x in (p, *p.parents):
        if x == d:
            return False
        for h in HIDDEN:
            try:
                if os.path.samefile(x, d / h):
                    return True
            except OSError:
                pass  # this task has no such file
    return False


def inside(d, rel):
    """<d>/<rel> resolved, when it stays in the task folder and is a file the dashboard may show; else None."""
    try:
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            return None
        p = (d / rel).resolve()  # the checks run on the target, so a symlink cannot lead out or to a hidden file
        ok = p.is_relative_to(d) and p.suffix.lower() in SUFFIXES and p.is_file() and not hidden(d, p)
        return p if ok else None
    except (OSError, ValueError):
        return None


def owned():
    """({task folder: the pids of the live Claude sessions that registered it}, the folders any session registered).
    A resumed task has a new session, so the one that claimed it says nothing. The sessions are read at each call; the
    processes are listed once every 10 s, and again for a session that registered since."""
    sessions = tempo_state.sessions(ended=True)  # an ended one still says that its task had a session
    seen = {(x["pid"], x["start"]) for x in sessions if not x["ended"]}
    if time.time() - OWNED[0] > 10 or not seen <= OWNED[2]:
        OWNED[:] = [time.time(), tempo_procs.snapshot(), seen]
    table, live, known = OWNED[1], {}, set()
    for session in sessions:
        dirs, pid = set(session["dirs"]), session["pid"]
        known |= dirs
        if not session["ended"] and tempo_procs.is_claude(pid, table) \
                and tempo_procs.alive(pid, session["start"], table):
            for d in dirs:
                live.setdefault(d, set()).add(pid)
    return live, known


def model(aid):
    if aid not in MODELS:
        if aid not in META and time.time() - SCANNED[0] > 30:  # a new agent's metadata: scan again, at most every 30 s
            SCANNED[0] = time.time()
            config = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
            for f in glob.glob(os.path.join(glob.escape(config), "projects/*/*/subagents/agent-*.meta.json")):
                META[Path(f).name[6:-10]] = f
        try:
            meta = json.loads(text(META[aid]))
            MODELS[aid] = meta.get("pickedEffortModel") or meta.get("model")
        except Exception:
            return None
    return MODELS[aid]


def agents(st, evs, lite=False):
    out, live = [], {}  # live: id -> rows not ended yet
    for e in evs or []:
        mine = e.get("ev") == "agent"
        if mine and e.get("action") == "start":
            out.append({"id": e.get("id"), "label": e.get("label"), "output": e.get("output"),
                        "prompt": e.get("prompt"), "started": e.get("at"), "ended": None})
            live.setdefault(str(e.get("id")), []).append(out[-1])
        for aid in ([e.get("id")] if mine and e.get("action") == "done" else e.get("closed") or []):
            for x in live.pop(str(aid), []):
                x["ended"] = e.get("at")
    seen = {x["id"] for x in out}
    # In flight with no start event: the task, or this agent, started before events.jsonl existed.
    out = [{"id": k, "label": v.get("label"), "output": v.get("output"), "prompt": v.get("prompt"),
            "started": v.get("started"), "ended": None}
           for k, v in (st.get("agents") or {}).items() if k not in seen] + out
    for x in out:
        x["model"] = None if lite else model(str(x["id"]))
    return out


def runs(evs):
    out = []
    for e in [e for e in evs or [] if e.get("ev") == "run"][-20:]:
        rd = Path(str(e.get("dir")))
        state, result = "gone", None
        # only a folder tempo_run.py made: a line in events.jsonl must not point the server at other files
        if rd.name == e.get("id") and rd.name.startswith("tempo-run-") and rd.is_dir():
            try:
                state, result = "done", (text(rd / "result.txt", rd, cap=65536).splitlines() or [None])[0]
            except OSError:  # no result yet
                try:
                    waits = text(rd / "state", rd, cap=64).startswith("waiting")
                except OSError:
                    waits = False
                state = "waiting for a slot" if waits else "running"
        out.append({"id": e.get("id"), "label": e.get("label"), "heavy": bool(e.get("heavy")),
                    "started": e.get("at"), "state": state, "result": result})
    return out


def procs(d):
    # Field by field: a ledger row's "command" holds database passwords and never leaves this function.
    return [{"label": r.get("label"), "pid": r.get("pid"),
             "alive": not r.get("stopped") and tempo_procs.alive(r.get("pid")),
             "started": r.get("started_at"), "stopped": r.get("stopped"), "log": r.get("log")}
            for r in tempo_state.procs(d)]


def results(d):
    out = {}
    for p in sorted([*d.glob("*.md"), *d.glob("review/*.md"), *d.glob("qa/*.md")]):
        try:
            m = VERDICT.search(text(p, d))
        except OSError:
            continue
        if m:
            out[p.relative_to(d).as_posix()] = m.group(1) or m.group(2)
    return out


def files(d):
    out = []
    for base, dirs, names in os.walk(d):
        rel = Path(base).relative_to(d)
        top = not rel.parts  # os.walk gives the names on disk, so the top-level HIDDEN ones are skipped by name
        dirs[:] = [] if len(rel.parts) >= 2 else [x for x in dirs if x != "worktrees" and not (top and x.lower() in HIDDEN)]
        out += [(rel / n).as_posix() for n in names if Path(n).suffix.lower() in SUFFIXES and not (top and n.lower() in HIDDEN)]
    return sorted(out)[:300]


def criteria(d):
    """Criteria met in the newest QA report's §3 (qa-rN.md, qa-joint-rN.md, at the top or under qa/): PASS, and STAGE for a
    Done-when step a later stage does, count as met. None when the task has no QA report with tagged criteria."""
    found = []
    for p in [*d.glob("qa*-r*.md"), *d.glob("qa/qa*-r*.md")]:
        m = QA_REPORT.match(p.name)
        if m:
            found.append((int(m.group(1)), "joint" in p.name, p))
    for n, _, p in sorted(found, key=lambda x: x[:2], reverse=True):
        try:
            body = text(p, d)
        except OSError:
            continue
        sec = re.search(r"^## 3\b[^\n]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
        rows = CRITERION.findall(sec.group(1) if sec else "")
        if rows:
            unmet = [f"{tag} {res}" for tag, res in rows if res not in ("PASS", "STAGE")]
            return {"file": p.relative_to(d).as_posix(), "round": n, "met": len(rows) - len(unmet), "total": len(rows), "unmet": unmet}
    return None


def pr_no(url):
    m = re.search(r"(\d+)\s*$", str(url))
    return m.group(1) if m else "?"


def open_prs(st):
    """The task's PRs not recorded MERGED or CLOSED. A missing state is OPEN, as tempo_state.py reads it, and a state.json
    from before `prs` existed has only `pr`."""
    prs = st.get("prs")
    if not isinstance(prs, list):
        prs = [{"url": st["pr"], "main": True}] if isinstance(st.get("pr"), str) and st["pr"] else []
    return [e for e in prs if isinstance(e, dict) and e.get("url") and e.get("state", "OPEN") not in CLOSED]


def still_open(st, cache):
    """open_prs less those GitHub's last good answer says merged or closed: the record lags until
    tempo_land.py (the scheduled job, /tempo:cleanup) writes it, and the dashboard never writes. A later look gh did
    not answer keeps that answer's fields (live), so its `error` does not bring the PR back."""
    return [e for e in open_prs(st) if (cache.get(e["url"]) or {}).get("state") not in CLOSED]


def live_cache():
    """{url: the last GitHub look}, as `prs` and /api/prs left it in <cache>/pr-live.json. A read, never a gh call."""
    try:
        data = json.loads(LIVE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def live(targets, ttl=LIVE_TTL):
    """{url: look} for targets [(url, checkout)]: the cached look when it is younger than ttl seconds, else a new one through
    tempo_ci.py snapshot. A look gh did not answer keeps the last good fields, marked with `error`. No target, no gh call."""
    targets = [(u, c) for u, c in dict.fromkeys(targets) if u]
    if not targets:
        return {}
    import tempo_ci  # only for this request: the rest of the dashboard never calls gh
    with LIVE_LOCK:  # two pages asking at once make one round of gh calls
        cache, now = live_cache(), time.time()
        stale = [(u, c) for u, c in targets if now - float((cache.get(u) or {}).get("at") or 0) >= ttl]
        if stale:
            got = tempo_ci.snapshot([(c if c and Path(c).is_dir() else None, u) for u, c in stale])["prs"]
            for u, _ in stale:
                g = got.get(u) or {"error": "not read"}
                cache[u] = {**(cache.get(u) or {}), "error": g["error"], "at": now} if g.get("error") else {**g, "at": now, "ok_at": now}
            try:
                LIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = LIVE_FILE.with_name(f".{LIVE_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                tempo_os.replace(tmp, LIVE_FILE)
            except OSError:
                pass  # no cache folder: the next request asks again
        return {u: cache.get(u) for u, _ in targets}


def unverified(look, now=None):
    """True when the look is not GitHub's answer of the last 10 minutes: gh failed, or nobody asked since."""
    return not look or bool(look.get("error")) or (now or time.time()) - float(look.get("ok_at") or 0) > 600


def pr_trouble(look):
    """What an open PR's look says needs work: a red check, a conflict, a base that moved on, a changes request."""
    if not look or not look.get("state") or look.get("state") != "OPEN":
        return []
    out = []
    if (look.get("checks") or {}).get("fail"):
        out.append("CI red")
    if look.get("mergeStateStatus") == "DIRTY" or look.get("mergeable") == "CONFLICTING":
        out.append("conflict")
    elif look.get("mergeStateStatus") == "BEHIND":
        out.append("behind its base")
    if look.get("reviewDecision") == "CHANGES_REQUESTED":
        out.append("changes requested")
    return out


def judge(st, alive, crit, looks, reviews=None):
    """(section, reason, issues) for one task. section: needs (you have to act), running or done. issues: [{text, needs}],
    what a finished task left behind; one with needs true puts the task under NEEDS YOU."""
    status, stage, flow = st.get("status"), st.get("stage"), str(st.get("flow") or "").upper()
    issues = []
    if crit and crit["unmet"]:
        issues.append({"text": f"criteria {crit['met']}/{crit['total']}: " + ", ".join(crit["unmet"][:4]), "needs": True})
    for f in st.get("followups") or []:
        if isinstance(f, dict) and f.get("status") == "OPEN":
            after = f.get("after") or []
            states = {e.get("url"): e.get("state", "OPEN") for e in (st.get("prs") or []) if isinstance(e, dict)}
            ready = all(states.get(u) == "MERGED" for u in after)
            issues.append({"text": f"follow-up {f.get('id')} {'ready' if ready else 'open'}", "needs": ready})
    for e in open_prs(st):
        bad = pr_trouble(looks.get(e["url"]))
        if bad:
            issues.append({"text": f"PR #{pr_no(e['url'])}: " + ", ".join(bad), "needs": True})
    if st.get("audit_accepts"):
        issues.append({"text": "audit mismatch accepted", "needs": False})
    for r in reviews or []:
        issues.append({"text": f"review not run: {r}", "needs": False})
    if status == "DROPPED":
        why = str((st.get("dropped") or {}).get("why") or "") if isinstance(st.get("dropped"), dict) else ""
        return "done", f"dropped: {why}", [dict(i, needs=False) for i in issues]
    if status == "WAITING-ON-JORGE":
        return "needs", "waiting on you" + (f": {Path(str(st['waiting'])).name}" if st.get("waiting") else ""), issues
    if status in ("FAILED", "ABORTED"):
        return "needs", status.lower() + (f": {st['next']}" if st.get("next") else ""), issues
    if stage == "DONE" or status == "DONE":
        if not open_prs(st) and not st.get("prs") and not st.get("pr") and flow in ("FEATURE", "BUG") \
                and not st.get("parent") and st.get("mode", "FULL") == "FULL":
            issues.append({"text": "ended without a PR", "needs": False})  # a QA or investigation run has no PR by design
        if any(i["needs"] for i in issues):
            return "needs", "done, with " + "; ".join(i["text"] for i in issues if i["needs"]), issues
        n, gone = len(still_open(st, looks)), len(open_prs(st)) - len(still_open(st, looks))
        return "done", ("done" + (f", {n} PR{'s' if n > 1 else ''} open" if n else "")
                        + (f", {gone} PR{'s' if gone > 1 else ''} merged or closed on GitHub (/tempo:cleanup records it)" if gone else "")), issues
    if alive is False and status == "RUNNING":
        return "needs", "session gone: resume or drop it", issues
    return "running", str(stage or status or "unknown stage"), issues


def review_debt(st):
    """What the task's recorded review audit says is owed, or None when no audit is recorded. `tempo_state.py reviews
    <dir> --head H --record` keeps it in state.json as `review_audit` {at, head, result, missing, unreviewed}; the dashboard
    only reads it, never runs the audit (it needs the head and git, and its plain form exits 1 on the FAIL it reports).
    An OK or ACCEPTED audit owes nothing: []."""
    a = st.get("review_audit")
    if not isinstance(a, dict):
        return None
    if str(a.get("result") or "").upper() != "FAIL":
        return []
    owed = [str(m) for m in a.get("missing") or [] if str(m).strip()]
    files = [str(f) for f in a.get("unreviewed") or [] if str(f).strip()]
    if files:
        owed.append(f"{len(files)} file{'s' if len(files) > 1 else ''} changed since the newest reviewed head ({', '.join(files[:3])}"
                    + (", ..." if len(files) > 3 else "") + ")")
    return owed


def task(d, st, mtime, lite=False, cache=None, owned_=None):
    evs = tempo_state.events(d)
    w = st.get("waiting")
    wf = (inside(d, w) or inside(d, Path(w).name)) if w else None  # a bare name, or a path that ends in it
    try:
        qa = [x for x in text(d / "qa/progress.md", d, tail=True, cap=65536).splitlines() if x.strip()]
    except OSError:
        qa = []
    live_, known = owned() if owned_ is None else owned_
    owners = sorted(live_.get(str(d), ()))
    alive = True if owners else False if str(d) in known else None
    cache = live_cache() if cache is None else cache
    looks = {e["url"]: cache[e["url"]] for e in open_prs(st) if isinstance(cache.get(e["url"]), dict)}
    crit = criteria(d)
    debt = review_debt(st)
    section, reason, issues = judge(st, alive, crit, looks, debt)
    out = {"tag": tempo_procs.tag(d), "task": d.name, "dir": str(d), "checkout": d.parent.parent.name,
           "mtime": mtime, "alive": alive, "owners": owners, "state": st,
           "agents": agents(st, evs, lite), "runs": runs(evs), "procs": [] if lite else procs(d),
           "waiting_text": "\n".join(text(wf).splitlines()[:30]) if wf else None,
           "qa_progress": qa[-1] if qa else None, "results": results(d), "files": [] if lite else files(d),
           "criteria": crit, "section": section, "reason": reason, "issues": issues,
           "pr_live": {u: {**v, "unverified": unverified(v)} for u, v in looks.items()}}
    if debt is not None:
        out["reviews_missing"] = debt
    return out


def tasks(roots, hours, lite=False, unreadable=None, registered=True):
    """The tasks to show. A folder whose state exists but cannot be read goes to `unreadable` (a list the caller
    passes) as {dir, why}, never into the list and never breaking it. registered=False leaves out the machine's
    registry: only the roots' tasks (and their children)."""
    tempo_state.require_import()  # before any folder: its error would else count as that folder's
    queue = [(c, False) for c in tempo_procs.registry().values()] if registered else []
    for r in roots:
        queue += [(c, False) for pat in (".tempo/*/", "*/.tempo/*/") for c in glob.glob(os.path.join(glob.escape(r), pat))]
    known = {}  # every state in one read of the store: a read per folder is several times slower
    if registered:
        try:
            known = {str(folder.resolve()): st for folder, st in tempo_state.tasks()}
        except (tempo_state.StoreError, OSError):  # each folder then says why it cannot be read
            pass
    out, bad, cache, sessions = {}, {}, live_cache(), None
    while queue:
        c, forced = queue.pop(0)
        try:  # one broken folder never breaks the list
            d = Path(c).resolve()
            if str(d) in out or str(d) in bad:
                continue
            try:
                st = known[str(d)] if str(d) in known else load_state(d)
            except tempo_state.StoreError as e:
                bad[str(d)] = f"NOT IMPORTED: {e}" if isinstance(e, tempo_state.NotImported) else str(e)
                continue
            if st is None:
                continue
            mtime = st.written
            if forced or not hours or st.get("status") in LIVE or still_open(st, cache) or time.time() - mtime < hours * 3600:
                sessions = sessions or owned()  # asked here, so a failed process listing is this task's error
                out[str(d)] = task(d, st, mtime, lite, cache, sessions)
                queue += [(ch["folder"], True) for ch in (st.get("children") or {}).values()
                          if isinstance(ch, dict) and ch.get("folder") and not tempo_state.archived(ch["folder"])]
        except Exception as e:
            bad.setdefault(str(Path(c)), f"{type(e).__name__}: {e}")
            continue
    # A parent needs you when one of its children does: a workspace answers its children's stops. Repeated until no
    # task changes, so a wait below a split child reaches the root.
    lifted = True
    while lifted:
        lifted = False
        for t in out.values():
            if t["state"].get("status") == "DROPPED":
                continue  # a dropped parent is done for good, whatever its children still need
            for name, ch in (t["state"].get("children") or {}).items():
                k = out.get(str(Path(ch["folder"]).resolve())) if isinstance(ch, dict) and ch.get("folder") else None
                if k and k["section"] == "needs" and t["section"] != "needs":
                    t["section"], t["reason"], lifted = "needs", f"child {name}: {k['reason']}", True
    if unreadable is not None:
        unreadable += [{"dir": k, "why": v} for k, v in sorted(bad.items())]
    return [out[k] for k in sorted(out)]


def merge_order(found, cache=None):
    """The open PRs of the listed tasks: grouped by repo, each group in merge order (a PR after those it depends on), with
    `depth` 1 + its deepest dependency in the same repo, else 0. Children's PRs come from their own task. A PR that
    GitHub's last good look (the cache) says merged or closed is left out, though state.json still records it OPEN
    (still_open): asking gh about it again would tell nothing new."""
    cache = live_cache() if cache is None else cache
    rows, seen = [], set()
    for t in found:
        for e in still_open(t["state"], cache):
            if e["url"] in seen:
                continue
            seen.add(e["url"])
            m = re.match(r"^(?:https?://[^/]+/)?([^/\s]+/[^/\s]+)/pull/(\d+)", e["url"])
            rows.append({"url": e["url"], "repo": e.get("repo") or (m.group(1) if m else None),
                         "number": e.get("number") or (int(m.group(2)) if m else None), "base": e.get("base"),
                         "depends_on": [u for u in e.get("depends_on") or []], "checkout": e.get("checkout"),
                         "state": e.get("state", "OPEN"), "task": t["task"], "tag": t["tag"], "task_checkout": t["checkout"]})
    by = {r["url"]: r for r in rows}
    done, order = set(), []

    def visit(r, path=()):
        if r["url"] in done or r["url"] in path:  # a cycle is listed as it comes
            return
        for u in r["depends_on"]:
            if u in by:
                visit(by[u], path + (r["url"],))
        done.add(r["url"])
        order.append(r)
    for r in rows:
        visit(r)
    depth = {}
    for r in order:
        depth[r["url"]] = max([depth.get(u, -1) + 1 for u in r["depends_on"] if u in by and by[u]["repo"] == r["repo"]] or [0])
        r["depth"] = depth[r["url"]]
    repos = list(dict.fromkeys(r["repo"] for r in order))
    return [r for repo in repos for r in order if r["repo"] == repo]


def prs_body(roots, hours=24):
    """The body of /api/prs and `prs --json`: the open PRs in merge order, each with its look (gh at most every 120 s)."""
    bad = []
    rows = merge_order(tasks(roots, hours, lite=True, unreadable=bad))
    looks, now = live([(r["url"], r["checkout"] if r["checkout"] else None) for r in rows]), time.time()
    for r in rows:
        look = looks.get(r["url"]) or {}
        r["live"] = {k: v for k, v in look.items() if k != "unverified"} or None
        r["unverified"], r["trouble"] = unverified(look, now), pr_trouble(look)
    asked = len(rows)
    answered = sum(1 for r in rows if r["live"] and not r["live"].get("error"))
    skipped = [u for u in bad if u["why"].startswith("NOT IMPORTED: ")]
    return {"now": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "asked": asked, "answered": answered,
            "prs": rows, **({"unreadable": skipped} if skipped else {})}


def tasks_body(roots, hours, lite=False, registered=True):
    """The body of /api/tasks and `list --json`. `waiting` (waiting_body) is left out of a list of some roots only."""
    bad = []
    found = tasks(roots, hours, lite, bad, registered)
    return {"now": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "host": socket.gethostname(),
            "tasks": found, "unreadable": bad, **({"waiting": tempo_asks.label(waiting_body(found, bad))} if registered else {})}


def waiting(roots=(), hours=24, check=True):
    """The waiting list, with the rows of tempo_asks brought in line with it. `check`: ask GitHub about its PRs (at most
    every 120 s), else judge them by the last looks."""
    bad, begun = [], time.time()
    body = waiting_body(tasks(roots, hours, lite=True, unreadable=bad), bad, check)
    try:
        return tempo_asks.sync(body, begun)
    except tempo_state.StoreError as e:  # the list itself was read
        return {**body, "unreadable": body["unreadable"] + [{"where": "asks", "why": str(e)}]}


def asks(d, st):
    """(what, from whom, the file, since) of a task that waits: since in seconds since the epoch, or None."""
    import tempo_fleet
    import tempo_notify
    since = tempo_notify.parse_ts(st.get("waiting_since")) or tempo_notify.event_start(d, st)
    since = since.timestamp() if since else None
    f = str(st.get("waiting") or "")
    file = str(Path(d) / f) if f else None
    refused = f" (answer not taken: {st['refused']})" if st.get("refused") else ""
    if Path(f).name == "pr.md" and st.get("stage") == "CI-WAIT":
        url = tempo_fleet.wait_pr(st) or "(see pr.md)"
        return f"PR {url} waited on a merge under an older TEMPO: a resume ends the task", "you or a reviewer", None, since
    said = " ".join(tempo_notify.parts(d, st)["question"].split())
    return f"question at {st.get('stage')}" + (f": {tempo_notify.cut(said, 140)}" if said else "") + refused, "you", file, since


def merge_words(look):
    """(kind, what stops it or None) of an open PR with this look; None when it waits on nobody now: its checks run, or it
    is merged or closed."""
    if look and look.get("state") and look["state"] != "OPEN":
        return None
    stops = pr_trouble(look)
    if stops:
        return "blocked-pr", ", ".join(stops)
    if ((look or {}).get("checks") or {}).get("pending"):
        return None
    return "merge", None


def waiting_body(found, unread=(), check=False):
    """What waits now: {"items", "unreadable"}, what needs a person first (tempo_asks.ordered). `found`: the rows of
    tasks(), `unread`: the folders it could not read. Each wait is listed once, by the campaign that has it, else its
    fleet worker, else its task. An item has `who`: person, or session when the session that runs its campaign or batch
    acts on it; `key` and `source`, or `task` [folder, seq], say which row of the asks it is. `check`: ask GitHub about
    the PRs. It writes no record; a part that cannot be read is an `unreadable` {where, why}."""
    import tempo_notify
    items, bad = [], [{"where": u["dir"], "why": u["why"]} for u in unread]
    by_dir = {t["dir"]: t for t in found}
    done, keys = set(), set()  # the task folders and fleet keys that were judged
    told = set()  # the PRs a campaign names as ones that cannot merge
    last, askew = {}, {}  # by PR: the last look of an ended campaign that lists it; the item of one that is out of line

    def real(d):
        return str(Path(d).resolve()) if d else None

    def state(d):
        if d in by_dir:
            return by_dir[d]["state"]
        try:
            return load_state(d) if d else None
        except tempo_state.StoreError as e:
            if d not in [b["where"] for b in bad]:
                bad.append({"where": d, "why": str(e)})

    def add(kind, where, what, answer, folder, who="you", file=None, since=None, key=None, source=None, task=None,
            pr=None, session=False, worker=None):
        """task: (folder, state) of the task whose wait it is. session: the session that runs it acts on it. worker: the
        fleet record it is about, whose `fleet.notify: false` mutes its alerts."""
        if task and tempo_asks.audience(file, task[1].get("refused")) == "session" and tempo_notify.held(
                task[0], task[1], {"session_hold_minutes": tempo_asks.SESSION_HOLD_MIN}, tempo_notify.clock()):
            session = True
        items.append({"kind": kind, "where": where, "what": tempo_state.shown(" ".join(str(what).split())), "from": who, "file": file, "since": since,
                      "answer": answer, "in": folder, "pr": pr, "who": "session" if session else "person",
                      "muted": True if worker and not (worker.get("fleet") or {}).get("notify", True) else None,
                      **({"task": [real(task[0]), task[1].get("wait_seq") or 0]} if task else {"key": key, "source": source})})

    def campaigns():
        import tempo_campaign
        import tempo_fleet
        lost = []
        needs, taken = tempo_campaign.person_waits(unreadable=lost)
        bad.extend({"where": f"campaign {cid}", "why": str(why)} for cid, why in lost)
        done.update(real(d) for d in taken)
        for nd in needs:
            d = real(nd["task_dir"])
            if nd["kind"] == "blocked-pr":
                told.add(nd["pr"])
            if nd["kind"] in ("merge", "blocked-pr") and nd["last"]:
                last[nd["pr"]] = nd["last"]
            what, who, file, since = nd["text"], "you", nd["question"], nd["ended"]
            fill = nd["actions"][0]["fill"] if nd["actions"] else ""
            st, task = state(d), None
            try:
                worker = tempo_fleet.load(nd["key"]) if nd["key"] else None
            except tempo_state.StoreError:  # fleet() names it
                worker = None
            if st and nd["kind"] in ("question", "gate-pr", "merge"):
                own = st.get("status") == "WAITING-ON-JORGE"
                task = (d, st) if own else next(iter(tempo_fleet.child_waits(st)), None) if nd["kind"] != "merge" else None
            if task:
                asked, who, _, since = asks(*task)
                what = asked if nd["kind"] == "question" else what
            elif nd["kind"] in ("blocked", "stalled", "orphaned"):
                since = tempo_fleet.quiet_since(worker) if worker else None
            if nd["not_taken"] and "not taken" not in what:
                what += f" ({nd['not_taken']})"
            add(nd["kind"], f"campaign {nd['campaign']}" + (f"/{nd['node']}" if nd["node"] else ""), what,
                (fill.strip().replace("--max-usd  --max-hours", "--max-usd <usd> --max-hours <h>")
                 + (" <answer>" if " answer " in fill else "")), nd["repo"], who, file, since, task=task, pr=nd["pr"],
                source="campaign", key=f"pr|{nd['pr']}" if nd["kind"] in ("merge", "blocked-pr") and nd["pr"] else
                f"campaign|{nd['campaign']}|{nd['node'] or ''}|{nd['kind']}|{nd['pr'] or ''}"
                + (f"|{nd['run'] or worker and worker.get('supervisor_pid')}" if nd["kind"] in ("cap", "campaign-orphaned", "orphaned") else ""),
                worker=worker if nd["kind"] in ("question", "gate-pr", "blocked", "stalled", "failed", "orphaned") else None,
                session=nd["session"] and tempo_notify.campaign_watched(nd["campaign"]))
            if d:
                done.add(d)
            if nd["key"]:
                keys.add(nd["key"])

    def fleet():
        import tempo_fleet
        lost = []
        recs = tempo_fleet.records(lost)
        bad.extend({"where": f"fleet {key}", "why": str(why)} for key, why in lost)
        for rec in recs:
            key, status = rec["key"], tempo_fleet.shown_status(rec)
            d = real(rec.get("task_dir")) or next(
                (t["dir"] for t in found if t["state"].get("fleet") == key and not t["state"].get("parent")
                 and t["mtime"] >= rec["created"] - 1), None)
            if status in tempo_fleet.ENDED or d in done or key in keys:
                continue
            st = state(d)
            if d:
                done.add(d)  # its own supervisor watches it: no session of its own is no news
            quiet = tempo_fleet.quiet_since(rec)
            row = {"source": "fleet", "worker": rec, "key": f"fleet|{key}|{rec.get('created')}|{status}"
                   + (f"|{rec.get('supervisor_pid')}" if status == "ORPHANED" else "")}
            if status == "ORPHANED":
                add("orphaned", f"fleet {key}", "its supervisor died; nothing watches the worker", "/tempo:fleet repair",
                    rec["repo"], since=quiet, **row)
            elif status in ("BLOCKED", "STALLED"):
                add(status.lower(), f"fleet {key}", f"{status}: {rec.get('reason') or 'the session went quiet'}",
                    f"/tempo:fleet resume {key}", rec["repo"], since=quiet, **row)
            elif rec.get("held_answer") or tempo_fleet.answer_hold(rec, st):
                continue  # your answer is on its way
            else:
                own = st and st.get("status") == "WAITING-ON-JORGE"
                open_ = [(d, st)] if own else tempo_fleet.child_waits(st) if st else []
                for folder, cs in open_:
                    what, who, file, since = asks(folder, cs)
                    if rec.get("not_taken") and "not taken" not in what:
                        what += f" ({rec['not_taken']})"
                    verb = "answer" if status in ("WAITING", "RUNNING") and who == "you" else "resume"
                    add("question" if who == "you" else "merge", f"fleet {key}", what,
                        f"/tempo:fleet {verb} {key}" + (" <answer>" if who == "you" and not rec.get("paused_from") else ""), rec["repo"], who, file, since, task=(folder, cs))
                if status == "WAITING" and not open_:
                    add("question", f"fleet {key}", rec.get("reason") or "a question", f"/tempo:fleet answer {key} <answer>",
                        rec["repo"], since=quiet, **row)

    def sessions():
        up = {}
        for t in found:
            for ch in (t["state"].get("children") or {}).values():
                if isinstance(ch, dict) and ch.get("folder"):
                    up[real(ch["folder"])] = t["dir"]
        gone = {t["dir"] for t in found if t["alive"] is False and t["state"].get("status") == "RUNNING"
                and t["state"].get("stage") != "DONE"}
        waits = {t["dir"] for t in found if t["state"].get("status") == "WAITING-ON-JORGE"}
        for t in found:
            d, st, top, above = t["dir"], t["state"], t["dir"], set()
            # a child is answered through its parent, but not through a dropped one
            while (top in up and up[top] in by_dir and up[top] not in above
                   and by_dir[up[top]]["state"].get("status") != "DROPPED"):
                top = up[top]
                above.add(top)
            if d in done or above & done or d not in gone | waits or above & (waits if d in waits else waits | gone):
                continue
            if d in gone and any(by_dir[p]["state"].get("status") in tempo_state.ENDED for p in above):
                continue  # its parent was stopped or is done: nobody waits for the child
            where, folder = f"{t['checkout']}/{t['task']}", str(Path(top).parent.parent)
            resume = f"/tempo:resume {Path(top).name}"
            if d in gone:
                add("gone", where, f"its session ended at {st.get('stage')}: resume or drop it", resume, folder, since=t["mtime"],
                    source="gone", key=f"gone|{d}|{int(t['mtime'])}")
            else:
                what, who, file, since = asks(d, st)
                add("question" if who == "you" else "merge", where, what, resume + (" <answer>" if who == "you" else ""),
                    folder, who, file, since, task=(d, st))

    def questions():
        """What a session asked itself, and every other open ask that no part above finds anew."""
        looked = {}
        for a in tempo_state.asks():
            i = a["item"]
            if a["source"] not in tempo_asks.DERIVED and i.get("where"):
                items.append({"file": None, "answer": None, "in": None, "from": "you", "who": "person", "pr": None, **i, "id": a["id"],
                              "kind": a["kind"], "source": a["source"], "key": a["key"], "since": i.get("since") or a["asked"],
                              **({"settled": "answered"} if a["source"] == "prompt" and tempo_asks.prompt_open(i, looked) is False else
                                 {"settled": "its task folder is gone"} if a["source"] == "landing" and not os.path.isdir(i["folder"]) else {})})

    def prs():
        """Drop what a merge settled, and list the PRs of finished tasks that no campaign lists."""
        nodes = set()  # a live campaign lists its own; what one that ended leaves out is listed here
        import tempo_campaign
        for rec in tempo_campaign.records([]):
            live_ = rec["state"] not in tempo_campaign.FINAL_STATES
            if live_ or rec["state"] != "STOPPED" and tempo_campaign.listed(rec, 24, tempo_campaign.now()):
                nodes |= {real(n["task_dir"]) for n in rec["nodes"].values() if n.get("task_dir") and (live_ or n["status"] != "DONE")}
        ended = [t for t in found if t["state"].get("status") == "DONE" and t["dir"] not in nodes]
        targets = [(i["pr"], i["in"]) for i in items if i.get("pr")]
        stuck = {t["dir"]: open_prs(t["state"]) for t in found
                 if t["state"].get("status") == "WAITING-ON-JORGE" and t["state"].get("stage") == "CI-WAIT"}
        for t in ended:
            targets += [(e["url"], e.get("checkout")) for e in open_prs(t["state"])]
            if open_prs(t["state"]):
                targets += [(b["url"], None) for b in t["state"].get("below") or [] if (b.get("url") or "-") != "-"]
        targets += [(e["url"], e.get("checkout")) for es in stuck.values() for e in es]
        looks = live(targets) if check else live_cache()

        def over(url):
            return (looks.get(url) or {}).get("state") in CLOSED

        def outdated(i):
            """Whether GitHub's answer since the last look of the ended campaign that lists this PR says otherwise."""
            was, look = last.get(i.get("pr")), looks.get(i.get("pr")) or {}
            if was is None or i.get("source") != "campaign" or i["kind"] not in ("merge", "blocked-pr") or look.get("error") \
                    or look.get("state") != "OPEN" or float(look.get("ok_at") or 0) < float(was.get("at") or 0):
                return False
            stopped = bool(was.get("merge") or was.get("review") == "changes-requested")
            if i["kind"] == "merge" and (was.get("review") == "review-required") != (look.get("reviewDecision") == "REVIEW_REQUIRED"):
                return True  # its words on the approval are old
            return bool(was.get("base") and look.get("baseRefName") and was["base"] != look["baseRefName"]
                        or (pr_trouble(look) if i["kind"] == "merge" else stopped and not pr_trouble(look)))

        for i in list(items):
            url, gone = i.get("pr"), i["kind"] == "closed-pr"
            if outdated(i):  # listed below as any finished task's PR
                items.remove(i)
                if url in askew:
                    add(*askew[url][0], **askew[url][1])
                continue
            if url and i["kind"] != "gate-pr" and not gone and over(url) and not (i.get("task") and i["kind"] == "question"):
                items.remove(i)
                if i.get("source") == "session":
                    items.append({**i, "settled": f"its PR is {looks[url]['state'].lower()}"})
            elif url and i["kind"] == "merge" and (merge_words(looks.get(url)) or ("", None))[1]:
                i.update(kind="blocked-pr", what=f"PR {url} cannot merge: {merge_words(looks[url])[1]}")
                if i.get("source") == "campaign":
                    cid, _, node = i["where"].removeprefix("campaign ").partition("/")
                    conflict = "conflict" in i["what"]
                    move = conflict and tempo_campaign.moves_it(tempo_campaign.load(cid), node)
                    if move:  # one of a chain
                        i.update(what=f"{i['what']}; {move}", answer="/tempo:feature" + move.rpartition("/tempo:feature")[2], who="person")
                    else:
                        i.update(answer=f"/tempo:campaign retry {cid} {node} --rebuild" if conflict else "",
                                 who="session" if conflict and tempo_notify.campaign_watched(cid) else "person")
            elif url and i["kind"] == "merge" and check and unverified(looks.get(url)):
                i.update(what=i["what"] + " (GitHub was not read: it may be merged)", unsure=True)
            elif i.get("task") and stuck.get(i["task"][0]) and all(over(e["url"]) for e in stuck[i["task"][0]]):
                # its check was on a PR that is over, but the task still waits: only an answer ends it
                if i["kind"] == "merge":  # an older TEMPO's wait for it, which tempo_land.py ends
                    items.remove(i)
                elif all(looks[e["url"]]["state"] == "MERGED" for e in stuck[i["task"][0]]):
                    i.update(what=f"{i['what']} (its PR merged: resume the task to finish it)",
                             answer=str(i.get("answer") or "").replace("<answer>", "its PR merged"))
        rows, mine, upper = [], [], {}
        for t in ended:
            st, below, left = t["state"], [], set()  # left: the branches below whose PR merged or closed
            for b in st.get("below") or []:
                if (b.get("url") or "-") != "-":
                    left.add(b.get("branch")) if over(b["url"]) else below.append(b["url"])
            for e in open_prs(st):
                words, base = merge_words(looks.get(e["url"])), (looks.get(e["url"]) or {}).get("baseRefName")
                if words and not words[1] and not st.get("linked") and e.get("main", True) and base and base in left:
                    words = "blocked-pr", f"its base is still {base}, so a merge would not reach the base branch"
                rows.append((t, e, words, below))
        # a stack merges from a PR only when nothing below it is stopped: the one to act on is that lower PR
        stopped, held, more = {i["pr"] for i in items if i["kind"] == "blocked-pr"} | {e["url"] for _, e, w, _ in rows if w and w[1]}, set(), True
        while more:
            more = {e["url"] for t, e, _, below in rows if t["state"].get("linked") and e.get("main", True)
                    and e["url"] not in stopped and stopped & set(below)}
            stopped |= more
            held |= more

        direct = {e["url"]: below for t, e, _, below in rows if t["state"].get("linked") and e.get("main", True)}

        def under(url):
            """Every open PR below this one in its GitHub stack: a task names only the one its own PR is based on."""
            out, todo = [], list(direct.get(url, ()))
            while todo:
                u = todo.pop(0)
                if u != url and u not in out:
                    out.append(u)
                    todo += direct.get(u, ())
            return out

        def draft(url):
            return bool((looks.get(url) or {}).get("isDraft"))

        def unapproved(url):
            return (looks.get(url) or {}).get("reviewDecision") == "REVIEW_REQUIRED"

        def covered(url):
            """Those whose merge the request for `url` stands for. One that can merge now keeps its own under one that cannot."""
            out, stuck = [], False
            for u in [url, *under(url)]:  # from the top down
                now = draft(u) or unapproved(u)
                if u != url and (now or not stuck):
                    out.append(u)
                stuck = stuck or now
            return out

        def drop(urls):  # merge requests of ended campaigns that no longer hold
            items[:] = [i for i in items if not (i.get("pr") in urls and i["pr"] in last and i["kind"] == "merge" and i.get("source") == "campaign")]
        drop(held)
        # a question about a PR does not stand for its merge
        listed = {i.get("pr") for i in items if i.get("source") != "session" or i["kind"] == "merge"}
        for t, e, words, below in rows:
            st, url = t["state"], e["url"]
            if url in listed and st.get("linked") and not pr_trouble(looks.get(url)):  # those below wait with it, one request per stack
                upper.update(dict.fromkeys(under(url), url))
            if url in listed or url in held or not words:
                continue
            if below and e.get("main", True):
                if not st.get("linked"):
                    continue  # it comes after the one below
                if words[0] == "merge":
                    upper.update(dict.fromkeys(covered(url), url))
            mine.append((t, e, words, under(url)))
        drop({u for _, e, (kind, _), _ in mine if kind == "merge" for u in covered(e["url"])})
        for t, e, (kind, stops), below in mine:
            url, st = e["url"], t["state"]
            if url in upper and not stops:
                continue  # the merge of the one above it merges it too
            look, onto = looks.get(url) or {}, f"/tempo:feature --onto {t['task']}"
            what = (f"PR {url} cannot merge: {stops}" if stops else
                    f"PR {url} is a draft: mark it ready, then merge it" if look.get("isDraft") and not below else
                    f"PR {url} waits on your merge; one GitHub stack: it merges the {len(below)} below it too; mark the drafts as ready "
                    f"first: {', '.join(u for u in [*below[::-1], url] if draft(u))}" if any(map(draft, [url, *below])) else
                    f"PR {url} waits on your merge" + (f"; one GitHub stack: it merges the {len(below)} below it too" if below else ""))
            lacking = [u for u in [*below[::-1], url] if unapproved(u)] if not stops else []
            what += f"; {tempo_asks.APPROVAL_FIRST}" + (f": {', '.join(lacking)}" if below else "") if lacking else ""
            todo = "move the PR onto its new base" if stops and stops.startswith("its base is still") else "<what to do>"
            unsure = check and unverified(look) or not look.get("state")
            what += " (GitHub was not read: it may be merged)" if unsure else ""
            add(kind, f"{t['checkout']}/{t['task']}", what, f"{onto} {todo}" if stops else None,
                str(Path(t["dir"]).parent.parent), since=t["mtime"], source="pr", key=f"pr|{url}", pr=url)
            items[-1].update(unsure=unsure or None, told=["desktop"] if st.get("fleet") else None)  # the fleet's DONE banner

    def stacks():
        import tempo_base
        for d, st, low, url in tempo_base.out_of_line([(t["dir"], t["state"]) for t in found]):
            askew[st["pr"]] = (("blocked-pr", f"{Path(d).parent.parent.name}/{Path(d).name}",
                                f"{st['task_branch']} (PR {st['pr']}) lacks the last change of the PR below it, {url} ({low}): update that branch "
                                f"before you merge the stack", f"/tempo:feature --onto {Path(d).name} move the PR onto its new base",
                                str(Path(d).parent.parent)), {"source": "pr", "key": f"pr|{st['pr']}", "pr": st["pr"]})
            if st["pr"] not in told | {i["pr"] for i in items}:
                add(*askew[st["pr"]][0], **askew[st["pr"]][1])

    for name, part in (("campaigns", campaigns), ("fleet", fleet), ("tasks", sessions), ("asks", questions), ("stacks", stacks), ("PRs", prs)):
        try:
            part()
        except Exception as e:  # noqa: BLE001 - one part that fails never hides the others
            bad.append({"where": name, "why": f"{type(e).__name__}: {e}"})
    return {"items": tempo_asks.ordered(items), "unreadable": bad}


def waiting_lines(body, now=None):
    now = time.time() if now is None else now
    out = [tempo_asks.line(i, now) for i in tempo_asks.for_person(body["items"])]
    if not out:
        out = ["WAITS: unknown, not everything could be read" if body["unreadable"] else "WAITS: nothing waits on you"]
    out += [tempo_asks.line(i, now) for i in body["items"] if i.get("who") == "session"]
    return out + [f"UNREADABLE: {u['where']}  ({u['why']})" for u in body["unreadable"]]


CAMPAIGN_SCRIPT = HERE / "tempo_campaign.py"


def campaigns_body(hours=24):
    """The body of /api/campaigns and `campaigns --json`: tempo_campaign.status_body, which reads only its registry.
    A missing or broken tempo_campaign gives no campaign and the reason, never an exception; records that are not
    imported are such a reason, never an empty list."""
    try:
        tempo_state.require_import("tasks", "fleet", "campaign")
        import tempo_campaign
        return tempo_campaign.status_body(hours=hours)
    except Exception as e:  # noqa: BLE001 - the page and the panel must keep their task view
        return {"version": 1, "at": time.time(), "campaigns": [], "error": f"tempo_campaign: {type(e).__name__}: {e}"}


def campaigns_text(hours=24):
    """`campaigns` in the terminal: what `tempo_campaign.py status` prints, and its exit code."""
    if not CAMPAIGN_SCRIPT.is_file():
        return "CAMPAIGN: none (tempo_campaign.py is missing)", 0
    r = subprocess.run([sys.executable, str(CAMPAIGN_SCRIPT), "status", "--hours", f"{hours:g}"], capture_output=True,
                       env={**os.environ, "TEMPO_NO_IMPORT": "1"},
                       text=True, stdin=subprocess.DEVNULL)
    return (r.stdout + r.stderr).rstrip("\n"), r.returncode


SECTIONS = (("needs", "NEEDS YOU"), ("running", "RUNNING"), ("done", "DONE"))


def list_lines(body):
    """`list` in the terminal: one line per task under its section, children indented under their parent."""
    found = body["tasks"]
    by_dir = {t["dir"]: t for t in found}
    kids = {}
    for t in found:
        for ch in (t["state"].get("children") or {}).values():
            k = by_dir.get(str(Path(ch["folder"]).resolve())) if isinstance(ch, dict) and ch.get("folder") else None
            if k and k is not t:
                kids.setdefault(t["dir"], []).append(k)
    nested = {k["dir"] for v in kids.values() for k in v}

    def line(t, pad):
        st = t["state"]
        prs = " ".join(f"PR #{pr_no(e['url'])}" for e in open_prs(st))
        crit = t.get("criteria")
        bits = [f"{pad}{t['task']}  {t['checkout']}  {st.get('stage')}/{st.get('status')}  {st.get('title') or ''}".rstrip(),
                f"-- {t['reason']}"]
        if crit:
            bits.append(f"criteria {crit['met']}/{crit['total']}")
        if prs:
            bits.append(prs)
        out = ["  ".join(bits)]
        for i in t.get("issues") or []:
            if not i["needs"] or t["section"] != "needs":
                out.append(f"{pad}    note: {i['text']}")
        for k in kids.get(t["dir"], []):
            out += line(k, pad + "    ")
        return out

    out = []
    for key, title in SECTIONS:
        top = [t for t in found if t["section"] == key and t["dir"] not in nested]
        if top:
            out.append(title)
            for t in sorted(top, key=lambda x: -x["mtime"]):
                out += line(t, "  ")
    if not found:
        out.append("TASKS: none")
    out += [u["why"] if u["why"].startswith("NOT IMPORTED: ") else f"UNREADABLE: {u['dir']}  ({u['why']})"
            for u in body.get("unreadable") or []]
    return out


def prs_lines(body):
    out = []
    for r in body["prs"]:
        lv = r.get("live") or {}
        c = lv.get("checks") or {}
        what = (f"{lv.get('state')}{' draft' if lv.get('isDraft') else ''}  green {c.get('pass', 0) + c.get('skipping', 0)}  "
                f"pending {c.get('pending', 0)}  red {c.get('fail', 0)}" if lv.get("state") else "state unknown")
        out.append(f"{'  ' * (r['depth'] + 1)}{r['repo'] or '?'}#{r['number']}  {r['task']}  {what}"
                   + (f"  needs: {', '.join(r['trouble'])}" if r["trouble"] else "")
                   + ("  needs an approving review" if lv.get("state") == "OPEN" and lv.get("reviewDecision") == "REVIEW_REQUIRED" else "")
                   + ("  (recorded OPEN: /tempo:cleanup records it)" if lv.get("state") in CLOSED and not lv.get("error") else "")
                   + (f"  UNVERIFIED ({lv['error']})" if lv.get("error") else "  UNVERIFIED" if r["unverified"] else ""))
    out += [u["why"] for u in body.get("unreadable") or []]
    return out + [f"PRS: {body['asked']} open, {body['answered']} answered by GitHub"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, ctype="text/plain; charset=utf-8"):
        body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def __getattr__(self, name):  # do_POST, do_PUT and every other method but GET
        if name.startswith("do_"):
            return lambda: self.reply(405, "GET only\n")
        raise AttributeError(name)

    def do_GET(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host") or ""
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}") and host.rsplit(":", 1)[0].lower() not in self.server.hosts:
            return self.reply(403, "forbidden host\n")  # a web page that rebinds its own name to 127.0.0.1
        u = urlparse(self.path)
        q = parse_qs(u.query)
        hours = q.get("hours", ["24"])[0]
        hours = float(hours) if hours.replace(".", "", 1).isdigit() else 24
        if u.path == "/api/tasks":
            body = tasks_body(self.server.roots, hours)
            self.server.tags.update((t["tag"], t["dir"]) for t in body["tasks"])
            return self.reply(200, json.dumps(body, ensure_ascii=False), "application/json")
        if u.path == "/api/prs":
            return self.reply(200, json.dumps(prs_body(self.server.roots, hours), ensure_ascii=False), "application/json")
        if u.path == "/api/campaigns":
            return self.reply(200, json.dumps(campaigns_body(hours), ensure_ascii=False), "application/json")
        if u.path == "/api/file":
            d = self.server.tags.get(q.get("tag", [""])[0])
            p = inside(Path(d), q.get("path", [""])[0]) if d else None
            if not p:
                return self.reply(404, "not found\n")
            with open(p, "rb") as f:
                f.seek(max(0, p.stat().st_size - 512 * 1024))
                return self.reply(200, f.read())
        if u.path == "/":
            page = HERE / "dashboard.html"
            if page.is_file():
                return self.reply(200, page.read_bytes(), "text/html; charset=utf-8")
            return self.reply(404, "dashboard.html is missing next to tempo_dash.py\n")
        self.reply(404, "not found\n")


def server(port, roots, hosts=()):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.roots, srv.tags = [str(Path(r).resolve()) for r in roots], {}  # tags: the folders /api/file may read
    srv.hosts = {h.lower() for h in hosts}  # opt-in names a proxy forwards, e.g. tailscale serve
    return srv


def url(port):
    return f"DASH: http://127.0.0.1:{port}/"


def answers(port):
    try:
        socket.create_connection(("127.0.0.1", port), 0.5).close()
        return True
    except OSError:
        return False


# A Python, then this script; the group holds the text after its name. A path may hold blanks.
SERVER = re.compile(r"""(?:^|[\s\\/"'])(?:python|pypy)[\w.]*["']?\s(?:.*?[\s\\/"'])?tempo_dash\.py["']?(?=\s|$)(.*)""",
                    re.I | re.S)
# That text is matched as printed, never split: the printed line has lost the borders of its words.
SERVE = re.compile(r"""\s*["']?(?:-.*?\s["']?)?serve["']?(?=\s|$)""", re.S)
PORT = re.compile(r"""(?:^|\s)["']?--p(?:o(?:rt?)?)?(?:=|["']?\s+)["']?(\d+)["']?(?=\s|$)""")


def serving(rec):
    """True when the recorded pid runs this script's `serve` on the recorded port, in this or an older version, in any
    form of the command. A pid may have been reused, and a command that only names the file is no server."""
    pid, port = int(rec["pid"]), int(rec["port"])
    cmd = (tempo_procs.snapshot().get(pid) or {}).get("command", "") if tempo_os.WINDOWS else \
        subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, encoding="utf-8",
                       errors="replace").stdout
    found = SERVER.search(cmd)
    if not found or not SERVE.match(found.group(1)):
        return False
    ports = [int(p) for p in PORT.findall(found.group(1))]
    return port in ports if ports else port == 4310


def recorded():
    """dash.json, when its pid is a dashboard server (serving) and its port answers; else None. Only such a process is
    ever signalled."""
    try:
        rec = json.loads(RECORD.read_text(encoding="utf-8"))
        return rec if serving(rec) and answers(int(rec["port"])) else None
    except (OSError, OverflowError, ValueError, KeyError, TypeError):
        return None


def own(rec):
    return rec.get("script") == SCRIPT and rec.get("version") == VERSION


def replace_server(rec):
    """Stop the recorded server of another plugin version or script path, and wait until its port is free."""
    for force in (False, True):
        if force and not serving(rec):  # it ended and another program holds the port, or the pid is another's now
            break
        tempo_os.kill(rec["pid"], force=force)
        for _ in range(50):
            if not answers(rec["port"]):
                break
            time.sleep(0.1)
        if not answers(rec["port"]):
            break
    RECORD.unlink(missing_ok=True)


def start(port, roots, hosts=()):
    rec = recorded()
    if not rec:
        RECORD.unlink(missing_ok=True)  # it names no server
    elif not own(rec):
        replace_server(rec)  # one that stays on this port is reported as any other holder of it
        rec = None
    if rec:
        print(url(rec["port"]))
        return 0
    if answers(port):
        print(f"tempo_dash: port {port} is taken by something else; pass --port N", file=sys.stderr)
        return 1
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    # No TEMPO_TAG, TEMPO_OWNER, TEMPO_SVC or TEMPO_RUN: the server is no task's process, so no teardown or
    # SessionEnd hook stops it. The variables of the store stay, so it reads the store this command reads.
    env = tempo_procs.child_env()
    roots = [str(Path(r).resolve()) for r in roots]
    args = [sys.executable, os.path.abspath(__file__), "serve", "--port", str(port)] + (["--root"] + roots if roots else []) + \
        [x for h in hosts for x in ("--allow-host", h)]
    with open(RECORD.parent / "dash.log", "a", encoding="utf-8") as log:
        p = tempo_os.spawn(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=RECORD.parent)
    end = time.monotonic() + 10
    while time.monotonic() < end:
        rec = recorded()  # written by the server that got the port: ours, or a start that ran at the same moment
        if rec and own(rec):
            print(url(rec["port"]))
            return 0
        if p.poll() is not None and not answers(port):
            break
        time.sleep(0.1)
    if p.poll() is None:
        p.kill()
    print(f"tempo_dash: the server did not start; see {RECORD.parent / 'dash.log'}", file=sys.stderr)
    return 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_dash.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["start", "stop", "status", "serve", "list", "prs", "campaigns", "waiting"])
    p.add_argument("--port", type=int, default=4310)
    p.add_argument("--root", nargs="+", action="extend", default=[])
    p.add_argument("--allow-host", action="append", default=[])
    p.add_argument("--json", action="store_true", help="list, prs, campaigns, waiting: print JSON")
    p.add_argument("--hours", type=float, default=24,
                   help="list, prs: also tasks changed in the last N hours (0: all); campaigns: ended in the last N hours "
                        "(0: all)")
    p.add_argument("--lite", action="store_true", help="list: leave out agent models, files and processes")
    p.add_argument("--only-roots", action="store_true",
                   help="list: only the --root folders' tasks, not the other registered ones on this machine")
    a = p.parse_args(argv)
    if a.only_roots and not a.root:
        sys.exit("tempo_dash: --only-roots needs --root")
    if a.cmd == "campaigns":
        def show():
            tempo_state.require_import("tasks", "fleet", "campaign")  # before any line: exit 4, never an empty list
            if a.json:
                print(json.dumps(campaigns_body(a.hours), ensure_ascii=False))
                return 0
            out, code = campaigns_text(a.hours)
            print(out)
            return code
        return tempo_state.not_imported_exit(show)
    if a.cmd == "waiting":
        def show_waiting():
            tempo_state.require_import("tasks", "fleet", "campaign")
            body = waiting([str(Path(r).resolve()) for r in a.root], a.hours)
            print(json.dumps(body, ensure_ascii=False) if a.json else "\n".join(waiting_lines(body)))
            return 0
        return tempo_state.not_imported_exit(show_waiting)
    if a.cmd in ("list", "prs"):
        roots = [str(Path(r).resolve()) for r in a.root]
        try:
            body = tasks_body(roots, a.hours, a.lite, not a.only_roots) if a.cmd == "list" else prs_body(roots, a.hours)
        except tempo_state.NotImported as e:
            print(f"NOT IMPORTED: {e}", file=sys.stderr)
            return 4
        except tempo_state.StoreError as e:  # never an empty list
            print(f"REFUSED: {e}", file=sys.stderr)
            return 5
        print(json.dumps(body, ensure_ascii=False) if a.json else "\n".join(list_lines(body) if a.cmd == "list" else prs_lines(body)))
        return 0
    if a.cmd == "start":
        return start(a.port, a.root, a.allow_host)
    if a.cmd == "serve":
        try:
            srv = server(a.port, a.root, a.allow_host)
        except OSError as e:
            sys.exit(f"tempo_dash: cannot listen on 127.0.0.1:{a.port}: {e}")
        if a.port:  # port 0 is a test or a one-off look: it never replaces the recorded server
            RECORD.parent.mkdir(parents=True, exist_ok=True)
            RECORD.write_text(json.dumps({"pid": os.getpid(), "port": a.port, "roots": srv.roots, "script": SCRIPT,
                                          "version": VERSION}), encoding="utf-8")
        print(url(srv.server_address[1]), flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    rec = recorded()
    if a.cmd == "stop" and rec:
        tempo_os.kill(rec["pid"])
        RECORD.unlink(missing_ok=True)
        print("DASH: stopped")
    else:
        if a.cmd == "stop":
            RECORD.unlink(missing_ok=True)  # it names no server: nothing is signalled
        print(url(rec["port"]) if rec else "DASH: not running")
    return 0


if __name__ == "__main__":
    sys.exit(main())
