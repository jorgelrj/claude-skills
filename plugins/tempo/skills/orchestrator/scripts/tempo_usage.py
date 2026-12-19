#!/usr/bin/env python3
"""TEMPO usage: the account's plan usage (the 5-hour and 7-day windows), kept where the campaign can read it.

Claude Code sends `rate_limits` to a status-line command as JSON on stdin, shaped like
{"five_hour": {"used_percentage": 42, "resets_at": 1765000000}, "seven_day": {...}} (subscription accounts only,
after the session's first reply). Fleet gives each worker `tempo_usage.py record` as its status line, so every
worker keeps the reading fresh (chained behind the user's own status line when they have one). A headless run has no status line: fleet records the `rate_limit_event`s of its
stream-json log here too (`record_events`).

The readings go to <cache>/usage.json (<cache> = $TEMPO_CACHE or ~/.cache/tempo), keyed by the account's config
dir ($CLAUDE_CONFIG_DIR, else ~/.claude), one entry per window with the time it was read:
  {"version": 1, "dirs": {"<config dir>": {"five_hour": {"used_pct": 42.0, "resets_at": 1765000000.0,
                                                         "at": 1764990000.0, "source": "statusline"}}}}
`readings()` also reads <config dir>/statusline-rate-limits.json (a status line's own cache of `rate_limits`, read
only, its age the file's time). Per window the newest window wins, and within one window the highest use (use only
grows until the reset), so an old event read late never lowers a newer reading.

Usage: tempo_usage.py <command>
  record [--chain <cmd>]  read the status-line JSON on stdin, keep its rate_limits, print a short status line
                       (`TEMPO <worker>  5h 42% @15:00 · 7d 59%`). With --chain, run <cmd> (the user's own status
                       line) through a shell with the same input and print its output unchanged instead; if it
                       fails, prints nothing or runs past a few seconds, print the TEMPO line. With
                       TEMPO_FLEET=<KEY> it also keeps the session's cost (`cost.total_cost_usd`) in
                       <cache>/fleet/usd/<KEY>.json as {"sessions": {"<session_id>": <usd>}}: the campaign shows its
                       sum as the node's cost when the fleet has no run cost. Never fails: a bad input prints the
                       line anyway.
  show [--json]        the readings for this config dir: one `USAGE: <window> <pct>% resets <time> age <s> s
                       (<source>)` line per window, or `USAGE: none`. --json prints them as an object.
Exit 0 always for record; show exits 0.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tempo_os  # noqa: E402

WINDOWS = ("five_hour", "seven_day")
SAME_WINDOW_S = 600  # two readings whose resets are this close are of the same window
CHAIN_TIMEOUT_S = 3  # a chained status line slower than this is dropped for the TEMPO line
LABELS = {"five_hour": "5h", "seven_day": "7d"}


def cache():
    """The TEMPO cache: tempo_procs.HOME_CACHE when the caller loaded it (tests patch it), else from the env."""
    mod = sys.modules.get("tempo_procs")
    if mod is not None:
        return Path(mod.HOME_CACHE)
    return Path(os.environ.get("TEMPO_CACHE") or Path.home() / ".cache" / "tempo")


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def dir_key(d=None):
    return os.path.realpath(str(d or config_dir()))


def usage_path():
    return cache() / "usage.json"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _load():
    try:
        d = json.loads(usage_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def store(values, at, source, d=None):
    """Keep {window: {"used_pct", "resets_at"}} for the config dir, each merged with the one kept (`merge`).
    Written atomically under <cache>/usage.lock."""
    values = {w: v for w, v in (values or {}).items() if w in WINDOWS and v.get("used_pct") is not None}
    if not values:
        return False
    p = usage_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "a+", encoding="utf-8") as lk:
        tempo_os.lock(lk)
        data = _load()
        data["version"] = 1
        dirs = data.setdefault("dirs", {})
        mine = dirs.setdefault(dir_key(d), {})
        for w, v in values.items():
            mine[w] = merge(mine.get(w), {"used_pct": float(v["used_pct"]), "resets_at": _num(v.get("resets_at")),
                                          "at": float(at), "source": source})
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        tempo_os.replace(tmp, p)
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
    when given, utilization, a fraction of 1 or a percent). A rejected run with no utilization is at 100%.
    The events carry no time of their own: `at` is when the log was read, and `merge` keeps a higher reading of
    the same window, or a newer window's, over them."""
    out = {}
    for i in infos or []:
        if not isinstance(i, dict) or i.get("rateLimitType") not in WINDOWS:
            continue
        u = _num(i.get("utilization"))
        if u is not None:
            pct = u * 100 if u <= 1 else u
        elif i.get("status") == "rejected":
            pct = 100.0
        else:
            continue
        out[i["rateLimitType"]] = {"used_pct": round(pct, 1), "resets_at": _num(i.get("resetsAt"))}
    return store(out, at, "stream", d)


def readings(d=None):
    """{window: {"used_pct", "resets_at", "at", "source"}}: the freshest per window of usage.json and the status
    line's own cache (<config dir>/statusline-rate-limits.json, its time the file's)."""
    got = {}
    mine = ((_load().get("dirs") or {}).get(dir_key(d)) or {})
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


def worker_usd_path(key):
    return cache() / "fleet" / "usd" / f"{key}.json"


def _worker_sessions(key):
    try:
        d = json.loads(worker_usd_path(key).read_text(encoding="utf-8"))
        s = d.get("sessions") if isinstance(d, dict) else None
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def note_worker_usd(data):
    """Keep the status line's session cost for the worker TEMPO_FLEET names. Never raises."""
    try:
        key = os.environ.get("TEMPO_FLEET")
        sid = data.get("session_id")
        usd = (data.get("cost") or {}).get("total_cost_usd")
        if not key or not isinstance(sid, str) or not sid or isinstance(usd, bool) or not isinstance(usd, (int, float)):
            return
        sessions = _worker_sessions(key)
        sessions[sid] = float(usd)
        p = worker_usd_path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps({"sessions": sessions}, sort_keys=True), encoding="utf-8")
        tempo_os.replace(tmp, p)
    except Exception:
        pass


def worker_usd(key):
    """The worker's cost, the sum of its sessions rounded to cents; None with no file or no number."""
    if not key:
        return None
    vals = [v for v in _worker_sessions(key).values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(vals), 2) if vals else None


def forget_worker_usd(key):
    try:
        worker_usd_path(key).unlink()
    except OSError:
        pass


def cmd_record(chain=None):
    values = {}
    raw = ""
    try:
        raw = sys.stdin.read()
    except Exception:
        pass
    try:
        data = json.loads(raw or "{}")
        values = from_rate_limits(data.get("rate_limits") if isinstance(data, dict) else None)
        store(values, time.time(), "statusline")
        note_worker_usd(data)
    except Exception:  # a status line must print, whatever came in
        pass
    if not values:
        try:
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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["record"]:
        chain = argv[argv.index("--chain") + 1] if "--chain" in argv[:-1] else None
        return cmd_record(chain)
    if argv[:1] == ["show"]:
        return cmd_show("--json" in argv[1:])
    print(__doc__.strip().split("\n\n")[-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
