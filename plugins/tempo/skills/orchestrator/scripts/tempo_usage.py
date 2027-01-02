#!/usr/bin/env python3
"""TEMPO usage: the account's plan usage (the 5-hour and 7-day windows), kept where the campaign can read it, and what
each agent of a task used.

Claude Code sends `rate_limits` to a status-line command as JSON on stdin, shaped like
{"five_hour": {"used_percentage": 42, "resets_at": 1765000000}, "seven_day": {...}} (subscription accounts only,
after the session's first reply). Fleet gives each worker `tempo_usage.py record` as its status line, so every
worker keeps the reading fresh (chained behind the user's own status line when they have one). A headless run has no status line: fleet records the `rate_limit_event`s of its
stream-json log here too (`record_events`).

The readings go to the TEMPO database, one `usage` record per account config dir ($CLAUDE_CONFIG_DIR, else
~/.claude), one entry per window with the time it was read:
  {"five_hour": {"used_pct": 42.0, "resets_at": 1765000000.0, "at": 1764990000.0, "source": "statusline"}}
`readings()` also reads <config dir>/statusline-rate-limits.json (a status line's own cache of `rate_limits`, read
only, its age the file's time). Per window the newest window wins, and within one window the highest use (use only
grows until the reset), so an old event read late never lowers a newer reading.

Agent runs: one row of the store per agent of a task, with its role, stage, lane, model, tokens, start, end and result.
They come from the transcripts Claude Code keeps on this machine (<config dir>/projects/<project>/<session>/subagents/
agent-<id>.jsonl), which repeat a message once per content block, so usage is counted once per message id. `tempo_state.py`
looks at each stage move and at the end of a task; an agent that still runs has no end until a later look. The tokens of
the session itself are not in them. Only numbers and names are kept, and nothing leaves the machine.

Usage: tempo_usage.py <command>
  record [--chain <cmd>]  read the status-line JSON on stdin, keep its rate_limits, print a short status line
                       (`TEMPO <worker>  5h 42% @15:00 · 7d 59%`). With --chain, run <cmd> (the user's own status
                       line) through a shell with the same input and print its output unchanged instead; if it
                       fails, prints nothing or runs past a few seconds, print the TEMPO line. With
                       TEMPO_FLEET=<KEY> it also keeps the session's cost (`cost.total_cost_usd`) in the
                       worker's `usd` record as {"sessions": {"<session_id>": <usd>}}: the campaign shows its
                       sum as the node's cost when the fleet has no run cost. Never fails: a bad input, or a store
                       that cannot be used, prints the line anyway.
  show [--json]        the readings for this config dir: one `USAGE: <window> <pct>% resets <time> age <s> s
                       (<source>)` line per window, or `USAGE: none`. --json prints them as an object.
  runs [<task>] [--json]  look again at the task's agents (a task folder or an id), then one `RUN:` line per agent and the
                       task's `RUNS:` total: agents, tokens, minutes from start to PR. Without a task: the total of every
                       recorded task. --json prints a list with one object per task.
Exit 0 always for record; show exits 0; runs exits 1 when no agent run is recorded.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else; a status line prints without one too
    import tempo_python  # noqa: E402
    if sys.argv[1:2] == ["record"]:
        tempo_python.switch(search=False, required=False)
    else:
        tempo_python.switch(required=not tempo_python.helps())

WINDOWS = ("five_hour", "seven_day")
SAME_WINDOW_S = 600  # two readings whose resets are this close are of the same window
CHAIN_TIMEOUT_S = 3  # a chained status line slower than this is dropped for the TEMPO line
LABELS = {"five_hour": "5h", "seven_day": "7d"}


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def dir_key(d=None):
    return os.path.realpath(str(d or config_dir()))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _store_access():
    import tempo_state  # inside: a status line must print also when the store's modules do not load
    return tempo_state


def store(values, at, source, d=None):
    """Keep {window: {"used_pct", "resets_at"}} for the config dir, each merged with the one kept (`merge`), in one
    transaction of the store."""
    values = {w: v for w, v in (values or {}).items() if w in WINDOWS and v.get("used_pct") is not None}
    if not values:
        return False

    def put(mine):
        for w, v in values.items():
            mine[w] = merge(mine.get(w), {"used_pct": float(v["used_pct"]), "resets_at": _num(v.get("resets_at")),
                                          "at": float(at), "source": source})

    _store_access().change_record("usage", dir_key(d), put)
    return True


def merge(kept, new):
    """The reading to keep for one window, of the one kept and a new one. A reading's time alone cannot decide:
    a headless run's events are stamped when its log is read, so an event from the run's start comes in as new.
    A window's use only grows until its reset, so:
    - the same window (resets within SAME_WINDOW_S of each other): the higher use, at the later of the two times
      (the use then is at least that)
    - two windows: the one that resets later (the newer window)
    - a reset unknown on either: the later reading."""
    if not isinstance(kept, dict) or _num(kept.get("used_pct")) is None or _num(kept.get("at")) is None:
        return new
    ka, na = _num(kept.get("resets_at")), _num(new.get("resets_at"))
    if ka and na:
        if abs(ka - na) <= SAME_WINDOW_S:
            top = new if float(new["used_pct"]) >= float(kept["used_pct"]) else kept
            return {**top, "at": max(float(kept["at"]), float(new["at"]))}
        return new if na > ka else kept
    return new if float(new["at"]) >= float(kept["at"]) else kept


def from_rate_limits(rl):
    """{window: {"used_pct", "resets_at"}} from Claude Code's `rate_limits` object."""
    out = {}
    for w in WINDOWS:
        x = (rl or {}).get(w) if isinstance(rl, dict) else None
        if isinstance(x, dict) and _num(x.get("used_percentage")) is not None:
            out[w] = {"used_pct": _num(x["used_percentage"]), "resets_at": _num(x.get("resets_at"))}
    return out


def record_events(infos, at, d=None):
    """Keep what headless `rate_limit_event`s said (their `rate_limit_info`: status, resetsAt, rateLimitType and,
    when given, utilization, a fraction of 1 or a percent). A rejected run with no utilization is at 100%. Claude Code
    2.1.358 gives the use per window instead, in `unifiedWindows`: {window: {utilization, resetsAt, status}} (#420).
    The events carry no time of their own: `at` is when the log was read, and `merge` keeps a higher reading of
    the same window, or a newer window's, over them."""
    out = {}
    for i in infos or []:
        if not isinstance(i, dict):
            continue
        windows = i.get("unifiedWindows")
        said = [(i.get("rateLimitType"), i)] + list(windows.items() if isinstance(windows, dict) else ())
        for w, x in said:  # the event's own window first, so what unifiedWindows says of it wins
            if w not in WINDOWS or not isinstance(x, dict):
                continue
            u = _num(x.get("utilization"))
            if u is not None:
                pct = u * 100 if u <= 1 else u
            elif x.get("status") == "rejected":
                pct = 100.0
            else:
                continue
            out[w] = {"used_pct": round(pct, 1), "resets_at": _num(x.get("resetsAt"))}
    return store(out, at, "stream", d)


def readings(d=None):
    """{window: {"used_pct", "resets_at", "at", "source"}}: the freshest per window of the kept readings and the status
    line's own cache (<config dir>/statusline-rate-limits.json, its time the file's)."""
    got = {}
    mine = _store_access().record("usage", dir_key(d)) or {}  # a store that cannot be read raises
    for w in WINDOWS:
        x = mine.get(w)
        if isinstance(x, dict) and _num(x.get("used_pct")) is not None and _num(x.get("at")) is not None:
            got[w] = {"used_pct": float(x["used_pct"]), "resets_at": _num(x.get("resets_at")), "at": float(x["at"]),
                      "source": x.get("source") or "statusline"}
    f = Path(d or config_dir()) / "statusline-rate-limits.json"
    try:
        at = f.stat().st_mtime
        rl = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rl = None
    for w, v in from_rate_limits(rl).items():
        got[w] = merge(got.get(w), {**v, "at": at, "source": "statusline cache"})
    return got


def _when(t):
    x = dt.datetime.fromtimestamp(t).astimezone()
    return x.strftime("%H:%M") if t - time.time() < 20 * 3600 else x.strftime("%a %H:%M")


def line(values):
    parts = []
    for w in WINDOWS:
        v = values.get(w)
        if v:
            at = f" @{_when(v['resets_at'])}" if v.get("resets_at") else ""
            parts.append(f"{LABELS[w]} {v['used_pct']:g}%{at}")
    who = os.environ.get("TEMPO_FLEET")
    head = f"TEMPO {who}" if who else "TEMPO"
    return head + ("  " + " · ".join(parts) if parts else "")


def _worker_sessions(key):
    s = (_store_access().record("usd", key) or {}).get("sessions")
    return s if isinstance(s, dict) else {}


def note_worker_usd(data):
    """Keep the status line's session cost for the worker TEMPO_FLEET names. Never raises."""
    try:
        key = os.environ.get("TEMPO_FLEET")
        sid = data.get("session_id")
        usd = (data.get("cost") or {}).get("total_cost_usd")
        if not key or not isinstance(sid, str) or not sid or isinstance(usd, bool) or not isinstance(usd, (int, float)):
            return

        def put(rec):
            sessions = rec.get("sessions")
            rec["sessions"] = {**(sessions if isinstance(sessions, dict) else {}), sid: float(usd)}

        _store_access().change_record("usd", key, put)
    except Exception:
        pass


def worker_usd(key):
    """The worker's cost, the sum of its sessions rounded to cents; None with no record or no number."""
    if not key:
        return None
    vals = [v for v in _worker_sessions(key).values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(vals), 2) if vals else None


def forget_worker_usd(key):
    _store_access().forget_record("usd", key)


def cmd_record(chain=None):
    values = {}
    until = None
    raw = ""
    try:
        raw = sys.stdin.read()
    except Exception:
        pass
    try:
        data = json.loads(raw or "{}")
        values = from_rate_limits(data.get("rate_limits") if isinstance(data, dict) else None)
        until = time.monotonic() + _store_access().HOOK_WAIT  # one wait for all `record` does
        try:
            with _store_access().short_waits(until):  # an import holds the store for minutes: a status line does not wait
                store(values, time.time(), "statusline")
        finally:
            with _store_access().short_waits(until):  # what is left of it
                note_worker_usd(data)
    except Exception:  # a status line must print, whatever came in and whatever the store does
        pass
    if not values:
        try:
            with _store_access().short_waits(until):
                values = readings()
        except Exception:
            values = {}
    if chain:  # the user's own status line: same input, its output unchanged; any failure falls back to ours
        try:
            r = subprocess.run(chain, shell=True, input=raw, capture_output=True, text=True, timeout=CHAIN_TIMEOUT_S)
            if r.returncode == 0 and r.stdout:
                sys.stdout.write(r.stdout)
                return 0
        except Exception:
            pass
    print(line(values))
    return 0


def cmd_show(as_json):
    r = readings()
    t = time.time()
    if as_json:
        print(json.dumps({w: {**v, "age_s": round(t - v["at"], 1)} for w, v in r.items()}, indent=1))
        return 0
    if not r:
        print("USAGE: none")
    for w, v in r.items():
        at = _when(v["resets_at"]) if v.get("resets_at") else "-"
        print(f"USAGE: {w} {v['used_pct']:g}% resets {at} age {int(t - v['at'])} s ({v['source']})")
    return 0


# ---------- agent runs ----------

TOKENS = {"input_tokens": "input_tokens", "output_tokens": "output_tokens", "cache_read_tokens": "cache_read_input_tokens",
          "cache_write_tokens": "cache_creation_input_tokens"}  # our column: the name in a transcript
# only from the start of a word: tried from each character of a long unbroken text, the search is quadratic
FOLDER = re.compile(r"(?<![^\s\"'`(<=])(?:[^\s\"'`(<=]*/)?\.tempo/(?!worktrees/)[\w.-]+(?=/)")


def _epoch(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def _object(line):
    try:
        r = json.loads(line)
        return r if isinstance(r, dict) else {}
    except ValueError:  # a line that is being written
        return {}


def read_transcript(path):
    """{"model", the tokens, "started_at", "ended_at", "over"} of an agent's transcript. `over`: its last turn ended."""
    used, first, last = {}, None, b"{}"
    with open(path, "rb") as f:
        for line in f:
            first = first or _object(line).get("timestamp")
            last = line
            if b'"assistant"' in line:  # the other lines hold tool results, often large: not parsed
                r = _object(line)
                m = r.get("message")
                if r.get("type") == "assistant" and isinstance(m, dict) and isinstance(m.get("usage"), dict):
                    used[m.get("id")] = (m.get("model"), m["usage"], m.get("stop_reason"))  # once per message id
    end = _object(last)
    by_model = {}
    for model, usage, _ in used.values():
        by_model[model] = by_model.get(model, 0) + (usage.get("output_tokens") or 0)
    tokens = {ours: sum(usage.get(theirs) or 0 for _, usage, _ in used.values()) for ours, theirs in TOKENS.items()}
    message = end.get("message") if isinstance(end.get("message"), dict) else {}
    return {"model": max(by_model, key=by_model.get, default=None), **tokens, "started_at": first,
            "ended_at": end.get("timestamp"),
            "over": end.get("toolEndsTurn") is True or message.get("stop_reason") == "end_turn"}


def _meta(path):
    try:
        return _object(Path(f"{str(path)[:-len('.jsonl')]}.meta.json").read_bytes())
    except OSError:
        return {}


def _names(path, d):
    """Whether the first task folder the agent's prompt names is `d`."""
    with open(path, "rb") as f:
        r = _object(f.readline())
    m = r.get("message")
    prompt = m.get("content") if isinstance(m, dict) else None
    found = FOLDER.search(prompt if isinstance(prompt, str) else json.dumps(prompt))
    return bool(found) and os.path.realpath(os.path.join(r.get("cwd") or "", found.group(0))) == os.path.realpath(d)


def _transcripts(ids):
    """{agent id: transcript} of this session's agents, and of `ids` wherever they ran."""
    root, session = Path(_store_access().SUBAGENTS), os.environ.get("CLAUDE_CODE_SESSION_ID") or ""

    def found(which):
        return {p.name[len("agent-"):-len(".jsonl")]: p for p in root.glob(f"*/{which}/subagents/agent-*.jsonl")}

    mine = found(session) if re.fullmatch(r"[A-Za-z0-9_-]+", session) else {}
    return mine, ({**found("*"), **mine} if set(ids) - set(mine) else mine)


def look(d, seconds=None):
    """Bring the stored agent runs of the task in `d` up to date. An agent belongs to it by `agent start`, or, in this
    session, by the task folder its prompt names. A transcript that has not grown since the agent ended is not read
    again. After `seconds` no further one is read."""
    store = _store_access()
    until = None if seconds is None else time.monotonic() + seconds
    known = {}  # agent id: what the task's events say of it
    for e in store.events(d):
        if e.get("ev") == "agent" and e.get("id"):
            aid = str(e["id"]).split()[0]
            if e.get("action") == "start":
                known[aid] = {"at": e.get("at"), **known.get(aid, {}), "closed": None,
                              "stage": str(e.get("state") or "").split("/")[0] or None}
            elif aid in known:
                known[aid]["closed"] = e.get("at")
        for aid in e.get("closed") or []:
            if aid in known:
                known[aid].update(closed=e.get("at"), **({"result": e.get("result")} if e.get("ev") == "log" else {}))
    have = {r["agent_id"]: r for task in store.agent_runs(d) for r in task["runs"]}
    mine, files = _transcripts([*known, *have])
    others = [aid for aid, p in mine.items() if aid not in known and aid not in have
              and str(_meta(p).get("agentType")).startswith("tempo:") and _names(p, d)]
    lane = (store.read(d) or {}).get("lane")
    out = {}
    for aid in [*known, *(aid for aid in have if aid not in known), *others]:
        if until is not None and time.monotonic() > until:
            break
        said, old, path = known.get(aid, {}), have.get(aid, {}), files.get(aid)
        new = {k: v for k, v in old.items() if k not in ("task_uid", "agent_id", "machine_id", "updated_at", "revision")}
        size = os.path.getsize(path) if path else None
        if path and not (old.get("ended_at") and old["read_bytes"] == size):
            got, meta = read_transcript(path), _meta(path)
            over = got.pop("over") or meta.get("finished") is True or bool(said.get("closed"))
            times = {k: _stamped(got.pop(k)) for k in ("started_at", "ended_at")}
            role = str(meta.get("agentType") or "").rpartition(":")[2] or None
            new.update(got, role=role, read_bytes=size, started_at=times["started_at"],
                       ended_at=(times["ended_at"] or _stamped(said.get("closed"))) if over else None)
        elif not path and not old.get("ended_at"):  # no transcript here (any more): what TEMPO itself saw
            new.update(started_at=old.get("started_at") or _stamped(said.get("at")), ended_at=_stamped(said.get("closed")))
        new["result"] = (said.get("result") or "DONE") if new.get("ended_at") else None
        new["stage"] = said.get("stage") or old.get("stage")
        new["lane"] = lane if lane in ("S", "M", "L") else old.get("lane")
        if any(old.get(k) != v for k, v in new.items()) or not old:
            out[aid] = new
    store.keep_agent_runs(d, out)


def _stamped(text):
    return _store_access().utc_text(_epoch(text)) if text else None


def totals(d=None):
    """One object per task with recorded agent runs, of the folder `d` or of all: what medians per lane need."""
    out = []
    for task in _store_access().agent_runs(d):
        runs = [{k: r[k] for k in ("agent_id", "role", "stage", "lane", "model", *TOKENS, "started_at", "ended_at",
                                   "result")} for r in task["runs"]]
        events = [e for e in task["events"] if e.get("at")]
        start = next((e["at"] for e in events), None)
        pr = next((e["at"] for e in events if e.get("ev") == "set" and e.get("pr")
                   or e.get("ev") == "pr" and e.get("action") == "add"), None)
        out.append({"task": task["label"], "folder": str(task["folder"]),
                    "lane": next((r["lane"] for r in runs if r["lane"]), None), "agents": len(runs),
                    "running": sum(not r["ended_at"] for r in runs),
                    **{k: sum(r[k] or 0 for r in runs) for k in TOKENS}, "started_at": _stamped(start),
                    "pr_at": _stamped(pr),
                    "start_to_pr_minutes": round((_epoch(pr) - _epoch(start)) / 60, 1) if pr else None, "runs": runs})
    return out


def _tokens(x):
    return (f"input {x['input_tokens'] or 0:,}, output {x['output_tokens'] or 0:,}, cache read "
            f"{x['cache_read_tokens'] or 0:,}, cache write {x['cache_write_tokens'] or 0:,}")


def total_line(t):
    return (f"RUNS: {t['task']}  LANE: {t['lane'] or '-'}  AGENTS: {t['agents']}"
            + (f" ({t['running']} with no end)" if t["running"] else "") + f"  TOKENS: {_tokens(t)}  START TO PR: "
            + (f"{t['start_to_pr_minutes']:.0f} min" if t["start_to_pr_minutes"] is not None else "-"))


def run_line(r):
    took = "no end"
    if r["ended_at"] and r["started_at"]:
        took = f"{(_epoch(r['ended_at']) - _epoch(r['started_at'])) / 60:.0f} min"
    return (f"RUN: {r['role'] or '-'} | {r['stage'] or '-'} | {r['model'] or '-'} | {_tokens(r)} | {took} | "
            f"{r['result'] or '-'}")


def cmd_runs(name, as_json):
    store = _store_access()
    if name is not None:
        for folder in {str(t["folder"]) for t in store.agent_runs() if t["label"] == name} | {
                name, os.path.join(".tempo", name)}:
            try:
                if store.is_task(folder):
                    look(folder)
            except store.NotImported:  # another checkout's old folder of that id, unless it is the one asked for
                if folder == name:
                    raise
    found = totals()
    if name is not None:
        at = os.path.realpath(name)
        found = [t for t in found if t["task"] == name or os.path.realpath(t["folder"]) == at]
    if as_json:
        print(json.dumps(found, indent=1))
    for t in [] if as_json else found:
        if name is not None:
            print("\n".join(map(run_line, t["runs"])))
        print(total_line(t))
    if not found and not as_json:
        print("RUNS: none")
    return 0 if found else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["record"]:
        chain = argv[argv.index("--chain") + 1] if "--chain" in argv[:-1] else None
        return cmd_record(chain)
    if argv[:1] == ["show"]:
        return _store_access().not_imported_exit(lambda: cmd_show("--json" in argv[1:]))
    if argv[:1] == ["runs"]:
        name = next((x for x in argv[1:] if not x.startswith("--")), None)
        return _store_access().not_imported_exit(lambda: cmd_runs(name, "--json" in argv[1:]))
    print(__doc__.strip().split("\n\n")[-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
