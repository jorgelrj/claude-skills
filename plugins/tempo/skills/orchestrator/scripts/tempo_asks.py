#!/usr/bin/env python3
"""TEMPO asks: the record behind the waiting list (`tempo_dash.py waiting`). Standard library only.

Everything that waits on a person, or on the session that runs a campaign or a fleet, is one row of the store's `asks`,
named A-n: a task's wait (written by `tempo_state.py wait` itself), a need of a campaign or a fleet worker, the green PR of
a finished task, a session that ended in the middle of a task, a question a session asked itself (`add`), and a permission
prompt nobody answered for two minutes (hooks/ask_prompt.py; answered only in its session). A row is
closed when its wait is settled. A new source of asks needs no change here: any open row of a source this script does not
derive is on the list as its `item` says.

Usage: tempo_asks.py <command> [args]
  add    --kind KIND (--file F | --text T) [--recommend R] [--campaign ID] [--node N] [--pr URL] [--blocks B] [--repo DIR]
                         record a question this session asks a person: it is on the list, sends one alert and its reminders,
                         until `close`. With --pr it closes by itself once that PR merged or closed. The same words again
                         (for the same campaign or repo, node, kind and PR) are the same row; other words are a question of
                         their own, so close the one they replace. KIND is a free word: scope, replan, skip, merge,
                         cleanup, question. Prints `ASK: A-n <question>` and how to close it.
  close  A-n [--answer W] [--why W]
                         the question is answered or no longer needed. For a PR to merge, or a session that ended:
                         leave it off the list from now on. Any other ask is refused: it ends when its wait does.
  check  [--repo DIR]    ask GitHub now about every PR that TEMPO records as open for this repo: one `OPEN: <url> ...` line for
                         each that is, `UNVERIFIED: <url> ...` for one GitHub did not answer for, then `CHECK: ...`
  sync   [--alert]       bring the rows in line with what waits now, and with --alert send what is due (tempo_notify.py). The
                         supervisors and the scheduled job run it.
Exit 0 ok, 1 refused, 4 old files not imported, 5 the store cannot be used.
"""
import argparse
import hashlib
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
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

DERIVED = ("task", "campaign", "fleet", "pr", "gone")  # the sources tempo_dash.waiting_body finds anew at each look
SESSION_HOLD_MIN = 10  # minutes a session that watches its workers has to answer what is its own to answer
AWAY_S = 1800  # a person who wrote nothing for this long comes back: the whole list is shown

# Whose word a question needs, by its kind (escalation.md section 2). Every kind that is not here is the session's.
PERSON_KINDS = {"HARD-TO-UNDO", "COSTLY", "MISSING-SOURCE", "NO-REPRO", "REPRO-TEST", "AUDIT", "GATE-PR", "GATE-EXPLAIN",
                "CHILD-STOPPED", "ASK"}
FILE_KINDS = {"spec.md": "GATE-SPEC", "plan.md": "GATE-PLAN"}
KIND_WORD = re.compile(r"\b[A-Z][A-Z-]+[A-Z]\b")
RISK = re.compile(r"\b(?:DATA|ACCESS|CONTRACT) risk\b|NEEDS-JORGE|\b(?:money|secret|password|test account)s?\b", re.I)


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _section(text, n):
    m = re.search(rf"^##\s+{n}\b[^\n]*\n(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def _kind_in(text):
    m = KIND_WORD.search(_section(text, 2))
    return m.group(0) if m else None


def audience(file, refused=None):
    """`person` or `session`: whose answer the question in `file` needs, once a person approved the campaign or batch. A
    question that cannot be read, that has no recommendation or names a risk is a person's, and so is the second one of
    its kind from the same task, and one whose last answer the worker did not take (`refused`)."""
    if refused:
        return "person"
    path = Path(file or "")
    if path.name in FILE_KINDS:
        return "session"
    text = _read(path) if re.fullmatch(r"esc-\d+\.md", path.name) else None
    kind = _kind_in(text) if text else None
    if not kind or kind in PERSON_KINDS:
        return "person"
    recommended = _section(text, 5)
    if not recommended or recommended.upper().startswith("NIL") or RISK.search(_section(text, 1) + "\n" + _section(text, 3)):
        return "person"
    if kind == "LOOP-LIMIT" and re.search(r"\bqa\b", text.split("\n## ", 1)[0], re.I):
        return "person"
    mine = int(re.search(r"\d+", path.name).group(0))
    for other in path.parent.glob("esc-*.md"):
        n = re.fullmatch(r"esc-(\d+)\.md", other.name)
        if n and int(n.group(1)) < mine and _kind_in(_read(other) or "") == kind:
            return "person"
    return "session"


# ---------- the lines ----------

def short_age(seconds):
    m = max(0, int(seconds // 60))
    return f"{m}m" if m < 60 else f"{m // 60}h {m % 60}m" if m < 1440 else f"{m // 1440}d {m % 1440 // 60}h"


def line(i, now=None):
    age = "?" if i.get("since") is None else short_age((time.time() if now is None else now) - i["since"])
    word = "SESSION" if i.get("who") == "session" else "WAITS"
    return "  ".join(x for x in (
        f"{word}: {i.get('id') + ' ' if i.get('id') else ''}{i.get('where')}", age, "from the session that runs it" if word == "SESSION" else f"from {i.get('from') or 'you'}", i.get("what"),
        i.get("file"), f"answer: {i['answer']}  (in {i['in']})" if i.get("answer") else "answer: nothing to run here") if x)


def for_person(items):
    return [i for i in items if i.get("who") != "session"]


def rows(open_asks=None):
    """The list as the stored rows have it, first the one to act on first. It reads nothing else but whether a permission
    prompt is still open, for LOOK_S at most, so a hook can ask for it."""
    out, looked = [], {}
    for a in tempo_state.asks() if open_asks is None else open_asks:
        i = a["item"]
        if a["source"] == "prompt" and prompt_open(i, looked, LOOK_S) is False:
            continue
        if a["source"] == "task" and not i.get("where") and not i.get("under"):  # nothing looked at it since its wait was written
            d = Path(a["dir"])
            i = {"where": f"{d.parent.parent.name}/{d.name}", "what": f"question at {i.get('stage')}",
                 "file": str(d / i["file"]) if i.get("file") else None, "answer": f"/tempo:resume {d.name} <answer>",
                 "in": str(d.parent.parent)}
        if i.get("where"):
            out.append({"kind": a["kind"], **i, "id": a["id"], "since": i.get("since") or a["asked"]})
    return ordered(out)


def ordered(items):
    """What needs a person first, a question or gate before all else, a PR to merge last, then the longest wait first."""
    rank = {"permission": 0, "question": 0, "gate-pr": 0, "blocked": 0, "merge": 2, "pr-conflict": 2}
    return sorted(items, key=lambda i: (i.get("who") == "session", rank.get(i.get("kind"), 1), i.get("since") or time.time()))


def block(items, limit=10):
    """The whole list, for a person who comes back; "" when nothing waits."""
    items = for_person(items)
    if not items:
        return ""
    head = f"{len(items)} thing{'s' if len(items) > 1 else ''} wait{'' if len(items) > 1 else 's'} on you"
    more = [f"and {len(items) - limit} more: /tempo:waiting"] if len(items) > limit else []
    return "\n".join([head, *map(line, items[:limit]), *more])


# ---------- the rows ----------

def sync(body, begun=0.0):
    """Bring the rows in line with tempo_dash.waiting_body's `body`, begun at `begun`, and give each of its items its `id`. A
    row whose source could not be read stays open. Writes only what differs."""
    known = {(a["dir"], a["seq"]) if a["source"] == "task" else a["key"]: a for a in tempo_state.asks(closed=True)}
    keep, write = set(), []
    for i in body["items"]:
        key = tuple(i["task"]) if i.get("task") else i.get("key")
        if key is None or i.get("id"):
            continue
        keep.add(key)
        item = {**{k: i.get(k) for k in ("where", "what", "from", "who", "file", "since", "answer", "in", "pr", "unsure", "told", "muted")}, "under": None}
        a = known.get(key)
        if a and a["state"] != "OPEN" and tempo_state.ask_dismissed(a["key"], a["why"]):
            continue
        if not a or a["state"] != "OPEN" or a["kind"] != i["kind"] or any(a["item"].get(k) != v for k, v in item.items()):
            write.append({"kind": i["kind"], "item": item, "asked": i["since"], **(
                {"dir": i["task"][0], "seq": i["task"][1]} if i.get("task") else {"key": key, "source": i["source"]})})
    if write:
        tempo_state.put_asks(write)
    lost = [str(u["where"]) for u in body["unreadable"]]
    if lost:
        import tempo_dash
        looks = tempo_dash.live_cache()

    def unread(a):
        if a["key"].startswith("pr|") and lost:
            if (looks.get(a["key"][3:]) or {}).get("state") in tempo_dash.CLOSED:
                return False  # GitHub settled it
            # a campaign or a finished task lists it, whichever wrote the row
            return any(w in ("PRs", "stacks") or w.startswith("campaign") or os.path.isabs(w) for w in lost)
        if a["source"] in ("campaign", "fleet"):
            return any(w.startswith(a["source"]) for w in lost)
        return any(w == "tasks" or w == a["item"].get("dir") or os.path.isabs(w) for w in lost)

    for key, a in known.items():
        if a["state"] != "OPEN" or key in keep or a["source"] not in DERIVED or unread(a):
            continue
        if a["source"] != "task":
            tempo_state.change_ask(a["key"], lambda value, state: "CLOSED")
        elif a["item"].get("where") or a["asked"] < begun and not a["item"].get("under"):
            # another item stands for it: its parent's wait, or the campaign that has its answer on the way
            tempo_state.change_ask(a["key"], lambda value, state: value.update(item={**value["item"], "where": None, "under": True}) or "OPEN")
    for i in body["items"]:
        if i.get("settled"):
            tempo_state.change_ask(i["key"], lambda value, state: value.update(why=i["settled"]) or "CLOSED")
    return label(body)


def label(body):
    """Give the items the ids of their rows, and leave out what is settled or a person took off the list (`close`)."""
    known = {(a["dir"], a["seq"]) if a["source"] == "task" else a["key"]: a for a in tempo_state.asks(closed=True)}
    out = []
    for i in body["items"]:
        a = known.get(tuple(i["task"]) if i.get("task") else i.get("key"))
        if i.get("settled") or a and tempo_state.ask_dismissed(a["key"], a["why"]):
            continue
        out.append({**i, "id": a["id"]} if a else i)
    body["items"] = out
    return body


def spawn_sync():
    """Start `sync --alert` detached: a need came up or was settled. TEMPO_NOTIFY=0 leaves it to the scheduled job and the
    list itself. Never raises."""
    if os.environ.get("TEMPO_NOTIFY") == "0":
        return
    args = [sys.executable, str(Path(__file__).resolve()), "sync", "--alert"]
    try:
        if os.environ.get("TEMPO_NOTIFY_SYNC") == "1":
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        else:
            tempo_os.spawn(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ---------- a session's own questions, and what a hook tells the session ----------

def add(kind, text, recommend=None, campaign=None, node=None, pr=None, blocks=None, repo=None, file=None):
    """Record a question this session asks. Returns its row."""
    said = " ".join((_section(text, 1) or text).split())
    if not said:
        sys.exit("tempo_asks: the question is empty")
    repo = str(Path(repo or os.getcwd()).resolve())
    same = [campaign or repo, node or "", kind, pr or "", said]
    key = "session|" + hashlib.sha256("|".join(same).encode("utf-8")).hexdigest()[:16]
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    item = {"where": f"campaign {campaign}" + (f"/{node}" if node else "") if campaign else f"{Path(repo).name} session",
            "what": said[:2000] + (f" (recommended: {recommend})" if recommend else "") + (f" (it blocks {blocks})" if blocks else ""),
            "question": said[:2000], "from": "you", "who": "person", "file": str(Path(file).resolve()) if file else None, "in": repo,
            "pr": pr, "campaign": campaign, "node": node, "session": sid,
            "answer": "in the session that asked" + (f"; when it is closed: claude --resume {sid}" if sid else "")}
    tempo_state.put_asks([{"key": key, "source": "session", "kind": kind, "item": item, "again": True}])
    return next(a for a in tempo_state.asks() if a["key"] == key)


def close(ident, answer=None, why=None):
    """(whether it is closed, what to say)."""
    a = next((a for a in tempo_state.asks(closed=True) if a["id"].lower() == ident.lower()), None)
    if not a:
        return False, f"no ask {ident}"
    if a["state"] != "OPEN":
        return True, f"{a['id']} is closed already"
    if a["source"] in ("task", "campaign", "fleet") and not a["key"].startswith("pr|"):
        return False, f"{a['id']} ends when its wait does; answer it with: {a['item'].get('answer') or '/tempo:waiting'}"
    said = " ".join((answer or why or "closed").split())[:2000]
    tempo_state.change_ask(a["key"], lambda value, state: value.update(why=said, answered=bool(answer)) or "CLOSED")
    return True, f"{a['id']} closed"


def of_campaign(cid):
    """The open questions its session asked for campaign `cid`."""
    return [a for a in tempo_state.asks() if a["source"] == "session" and a["item"].get("campaign") == cid]


def asked_by(session, open_asks):
    return [a for a in open_asks if a["source"] == "session" and session and a["item"].get("session") == session]


# ---------- permission prompts ----------

LOOK_S = 1.5  # seconds a hook may wait for Claude Code's answer
TAIL = 1 << 20  # bytes of a transcript that are read for the call a prompt is about
SUBAGENT_S = 600  # a subagent that wrote nothing for this long before the prompt is not the one that asks
STARTS_AGENT = ("Agent", "Task")  # a call that runs for as long as its subagent, so it says nothing about a prompt
CALL_WORDS = ("command", "file_path", "notebook_path", "url", "description")  # the first of these says what a call does


def claude_sessions(claude=None, config=None, limit=5):
    """{session id: its entry} of the running sessions, by `claude agents --json`; None when that cannot be read. claude: the
    program that the session's hook found, for a caller with another PATH. config: its CLAUDE_CONFIG_DIR."""
    exe = claude if claude and os.path.isfile(claude) else tempo_os.which("claude")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    if config:
        env["CLAUDE_CONFIG_DIR"] = config
    try:
        r = subprocess.run([exe or "", "agents", "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=limit, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {s["sessionId"]: s for s in json.loads(r.stdout) if s.get("sessionId")} if r.returncode == 0 else None
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None


def tool_calls(transcript):
    """({id: (name, what it does)} of the last answer's tool calls without a result, {ids with one}) at a transcript's end."""
    calls, last, ended = {}, None, set()
    try:
        with open(transcript or "", "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - TAIL))
            lines = f.read().splitlines()
    except OSError:
        return {}, ended
    for text in lines:
        if b'"tool_use"' not in text and b'"tool_result"' not in text:
            continue
        try:
            message = json.loads(text)["message"]
            for part in message["content"]:
                if part.get("type") == "tool_result":
                    ended.add(part["tool_use_id"])
                elif part.get("type") == "tool_use":
                    if message.get("id") != last:
                        calls, last = {}, message.get("id")
                    given = part.get("input") or {}
                    calls[part["id"]] = (part["name"], next((str(given[k]) for k in CALL_WORDS if given.get(k)), ""))
        except (ValueError, KeyError, TypeError, AttributeError):  # half a line, or another format
            continue
    return {k: v for k, v in calls.items() if k not in ended}, ended


def open_calls(transcript, since):
    """({id: (name, what it does)} of the calls a prompt open since `since` can be about, [subagent transcripts they are in]).
    A subagent's calls are only in a transcript of its own; when one has any, the call that started it is left out."""
    calls, logs, found = tool_calls(transcript)[0], [], []
    if transcript:
        for path in (Path(transcript).parent / Path(transcript).stem / "subagents").rglob("agent-*.jsonl"):
            try:
                found.append((path.stat().st_mtime, str(path)))
            except OSError:
                continue
    for wrote, path in sorted(found, reverse=True)[:16]:
        inner = tool_calls(path)[0] if wrote > since - SUBAGENT_S else {}
        inner = {k: v for k, v in inner.items() if v[0] not in STARTS_AGENT}
        if inner:
            logs.append(path)
            calls = {**{k: v for k, v in calls.items() if v[0] not in STARTS_AGENT}, **inner}
    return calls, logs


def ended_calls(item):
    """The calls of `item` that have their result."""
    return {c for path in (item.get("transcript"), *item.get("logs", ())) for c in tool_calls(path)[1]} & set(item.get("calls") or ())


def prompt_item(session, transcript, cwd, since):
    """The list's item of the permission prompt that session `session` shows since `since`."""
    calls, logs = open_calls(transcript, since)
    return {"where": f"{Path(cwd).name} session", "from": "you", "who": "person", "in": cwd, "since": since, "session": session,
            "answer": "allow or refuse it in that session", "transcript": transcript, "logs": logs,
            "calls": sorted(k for k, v in calls.items() if v[0] not in STARTS_AGENT),
            "claude": tempo_os.which("claude"), "config": os.environ.get("CLAUDE_CONFIG_DIR")}


def prompt_open(item, looked=None, limit=5):
    """Whether the session still shows its prompt: False once it was answered or Claude Code does not list the session (it
    ended), None when neither Claude Code nor the transcript tells. looked: what claude_sessions said, kept for the other
    prompts of one look."""
    if item.get("calls") and set(item["calls"]) <= ended_calls(item):
        return False
    looked = {} if looked is None else looked
    of = (item.get("claude"), item.get("config"))
    if of not in looked:
        looked[of] = claude_sessions(*of, limit)
    found = looked[of]
    if found is None:
        return None
    now = found.get(item["session"])
    if now is None:
        return False
    item["name"] = now.get("name")
    return now.get("status") == "waiting" and now.get("waitingFor") != "input needed"  # that is a question of its own


def next_prompt(item):
    """Whether one of the calls of `item` got its result since the last look, so that a prompt that is open now is about another
    one. That call is then no longer of `item`, so this happens once for each at most."""
    done = ended_calls(item)
    item["calls"] = [c for c in item["calls"] if c not in done]
    return bool(done)


def add_prompt(item):
    """Write the prompt of `item` as an ask. Whether it did: not when it was answered, when nothing says that it is open, or
    when a row stands for it already. One session shows one prompt at a time, so a row of an earlier prompt is closed."""
    calls, logs = open_calls(item.get("transcript"), item["since"])
    still = prompt_open(item)
    if still is False or still is None and not (item["calls"] and calls):
        return False
    for a in tempo_state.asks():
        if a["source"] == "prompt" and a["item"].get("session") == item["session"]:
            old = a["item"]
            # by the calls that still wait, since a result may be too far back in the transcript to be found
            wait = {c for path in (old.get("transcript"), *old.get("logs", ())) for c in tool_calls(path)[0]}
            same = old.get("calls") and set(old["calls"]) <= wait or old["since"] >= item["since"]
            if same and prompt_open(old) is not False:
                return False
            tempo_state.change_ask(a["key"], lambda value, state: value.update(why="answered") or "CLOSED")
    import tempo_evidence
    own = {k: v for k, v in calls.items() if k in item["calls"]}
    if not own:  # what it was about first has ended
        item, own = {**item, "logs": logs, "calls": sorted(k for k, v in calls.items() if v[0] not in STARTS_AGENT)}, calls
    said = " or ".join(f"{name}: {what}" if what else name for name, what in own.values())
    said = " ".join(tempo_evidence.redact(tempo_state.shown(said)).split())  # an alert may leave this machine
    item = {**item, "what": "a permission prompt is open" + (f": {said[:200]}{'...' if len(said) > 200 else ''}" if said else "")}
    if item.get("name"):
        item["where"] += f" {item['name']}"
    tempo_state.put_asks([{"key": f"prompt|{item['session']}|{int(item['since'])}", "source": "prompt", "kind": "permission",
                           "item": item, "asked": item["since"]}])
    return True


def near(folder, cwd):
    """Whether a session in `cwd` works on the checkout `folder`: one holds the other."""
    if not folder or not cwd:
        return False
    a, b = Path(folder).resolve(), Path(cwd).resolve()
    return a == b or a in b.parents or b in a.parents


def recorded_open(cwd):
    """The PRs of this repo's tasks that the store records as open: [(url, task)]. No network."""
    out = {}
    for folder, st in tempo_state.tasks():
        if st.get("status") == "DROPPED" or not near(folder.parent.parent, cwd):
            continue
        for e in st.get("prs") or []:
            if isinstance(e, dict) and e.get("url") and e.get("state", "OPEN") not in ("MERGED", "CLOSED"):
                out.setdefault(e["url"], folder.name)
    return list(out.items())


def check(repo, say=print):
    """Ask GitHub now about the PRs recorded_open names."""
    import tempo_dash
    found = recorded_open(repo)
    looks = tempo_dash.live([(url, None) for url, _ in found], ttl=0)
    still = lost = 0
    for url, task in found:
        look = looks.get(url) or {"error": "not read"}
        if look.get("error"):
            lost += 1
            say(f"UNVERIFIED: {url}  {task}  {look['error']}")
        elif look.get("state") == "OPEN":
            still += 1
            say(f"OPEN: {url}  {task}  {', '.join(tempo_dash.pr_trouble(look)) or 'not merged'}")
    say(f"CHECK: {still} of {len(found)} recorded PRs still open" + (f", {lost} not read" if lost else ""))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_asks.py", description="TEMPO asks: the record behind the waiting list")
    sp = p.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("add")
    x.add_argument("--kind", required=True)
    given = x.add_mutually_exclusive_group(required=True)
    given.add_argument("--file")
    given.add_argument("--text")
    for name in ("--recommend", "--campaign", "--node", "--pr", "--blocks", "--repo"):
        x.add_argument(name)
    x = sp.add_parser("close")
    x.add_argument("id")
    x.add_argument("--answer")
    x.add_argument("--why")
    sp.add_parser("check").add_argument("--repo", default=".")
    sp.add_parser("sync").add_argument("--alert", action="store_true")
    a = p.parse_args(argv)

    def command():
        if a.cmd == "add":
            text = a.text if a.file is None else _read(a.file)
            if text is None:
                sys.exit(f"tempo_asks: {a.file} cannot be read")
            made = add(a.kind, text, a.recommend, a.campaign, a.node, a.pr, a.blocks, a.repo, a.file)
            spawn_sync()
            print(f"ASK: {made['id']}  {made['item']['question']}")
            print(f"Once it is answered: tempo_asks.py close {made['id']} --answer \"<the words>\"")
            return 0
        if a.cmd == "close":
            done, said = close(a.id, a.answer, a.why)
            print(("CLOSED: " if done else "REFUSED: ") + said)
            return 0 if done else 1
        if a.cmd == "check":
            return check(a.repo)
        import tempo_dash
        tempo_state.require_import("tasks", "fleet", "campaign", "notify")
        body = tempo_dash.waiting(check=a.alert)
        if a.alert:
            import tempo_notify
            tempo_notify.asks_due()
        print(f"SYNC: {len(body['items'])} open, {len(for_person(body['items']))} on a person")
        return 0

    try:
        return tempo_state.not_imported_exit(command)
    except tempo_state.StoreError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
