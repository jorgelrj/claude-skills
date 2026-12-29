#!/usr/bin/env python3
"""TEMPO ticket ledger: the scope of one ticket across every task that works on it (#162).

A large ticket takes several TEMPO runs. Each run tracks its own scope; nothing tracked the ticket's. The ledger is
`<tempo-root>/tickets/<KEY>/ledger.md`: one line per child card (story, Sub-task or sub-issue), acceptance criterion,
dependency and non-code step, each with its state, its owner and the task and PR that cover it. Every task on the key
reads it and updates it, and the ticket sync moves a child card to code review only when every item of that card is DONE.
This script is the only writer of the file, which follows the `ledger.md` template.

Usage: tempo_ticket.py <command> <tempo-root> <KEY> [args]
  init  <root> KEY --title T [--tracker TYPE]   (make the ledger; exit 3 and EXISTS when there is one)
  add   <root> KEY --kind KIND --text T [--card CARD] [--owner WHO] [--state S]   (prints the item's L-nn id)
  set   <root> KEY L-nn [--state S] [--task ID] [--pr URL] [--owner WHO] [--text T]
  link  <root> KEY --task ID [--title T]        (record that a task works on the key; a no-op when it is listed)
  show  <root> KEY [--json | --summary]         (done and left; exit 3 and NIL when there is no ledger. --summary: the
                                                one line a closing message starts with, `Ticket KEY: finished` or
                                                `Ticket KEY: not finished, <n> of <m> left: <first three>`)
  cards <root> KEY [--event pr|merged] [--card CARD ...]          (READY, HOLD or MOVED per card; READY: every item of the card is DONE and it has some,
                                                a card with no item holds, --card names one the ledger may lack, and
                                                for the ticket itself every item of the ledger)
  moved <root> KEY --card CARD --event pr|merged   (record that the sync moved that card, so it moves once; refused unless the card is READY)
KIND: STORY, CRITERION, DEPENDENCY, STEP. State: OPEN, PARTLY, DONE, BLOCKED, ELSEWHERE (owned by someone else).
An item with no card belongs to the ticket itself; the ticket's own card is the key. Only DONE counts as done.
Exit 0 ok, 1 error, 3 no ledger or a ledger that exists.
"""
import argparse
import datetime
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())

if sys.platform == "win32":
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):  # a hook may hold stdout in a StringIO
            _s.reconfigure(encoding="utf-8")

KINDS = ("STORY", "CRITERION", "DEPENDENCY", "STEP")
STATES = ("OPEN", "PARTLY", "DONE", "BLOCKED", "ELSEWHERE")
EVENTS = ("pr", "merged")
ITEM = re.compile(r"^- (L-\d+) \| (\w+) \| ([^|]*) \| (\w+) \| ([^|]*) \| ([^|]*) \| (.*)$")
TASK = re.compile(r"^- (\S+) \| ([^|]*) \| (.*)$")
MOVE = re.compile(r"^- (\S+) \| (pr|merged) \| (.*)$")
KEY_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#-]*$")


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def path(root, key):
    if not KEY_OK.match(key) or key in (".", ".."):
        sys.exit(f"tempo_ticket: '{key}' is not a ticket key")
    return Path(root) / "tickets" / key / "ledger.md"


def parse(text):
    """The ledger as a dict: title, tracker, updated, items, tasks, moves."""
    led = {"title": "", "tracker": "", "updated": "", "items": [], "tasks": [], "moves": []}
    sec = 0
    for line in text.splitlines():
        h = re.match(r"^## (\d+) ", line)
        if h:
            sec = int(h.group(1)); continue
        if sec == 1:
            m = re.match(r"^- (Title|Tracker|Updated): (.*)$", line)
            if m:
                led[m.group(1).lower()] = m.group(2)
        elif sec == 2 and (m := ITEM.match(line)):
            i, kind, card, state, owner, cover, t = m.groups()
            led["items"].append({"id": i, "kind": kind, "card": "" if card.strip() in ("", "-") else card.strip(),
                                 "state": state, "owner": owner.strip() if owner.strip() != "-" else "",
                                 "by": cover.strip() if cover.strip() != "-" else "", "text": t})
        elif sec == 3 and (m := TASK.match(line)):
            led["tasks"].append({"task": m.group(1), "started": m.group(2).strip(), "title": m.group(3)})
        elif sec == 4 and (m := MOVE.match(line)):
            led["moves"].append({"card": m.group(1), "event": m.group(2), "at": m.group(3)})
    return led


def render(key, led):
    items = "\n".join(f"- {i['id']} | {i['kind']} | {i['card'] or '-'} | {i['state']} | {i['owner'] or '-'} | "
                      f"{i['by'] or '-'} | {i['text']}" for i in led["items"]) or "NIL"
    tasks = "\n".join(f"- {t['task']} | {t['started']} | {t['title']}" for t in led["tasks"]) or "NIL"
    moves = "\n".join(f"- {m['card']} | {m['event']} | {m['at']}" for m in led["moves"]) or "NIL"
    return (f"# Ledger: {key}\n"
            f"Written by: tempo_ticket.py · Read by: every task on this ticket, /tempo:ticket\n\n"
            f"## 1 Ticket\n- Title: {led['title']}\n- Tracker: {led['tracker'] or 'NIL'}\n- Updated: {led['updated']}\n\n"
            f"## 2 Items\n{items}\n\n## 3 Tasks\n{tasks}\n\n## 4 Moves\n{moves}\n")


def load(root, key):
    p = path(root, key)
    try:
        return parse(p.read_text(encoding="utf-8"))
    except OSError:
        return None


def change(root, key, fn):
    """Read, change and write the ledger under one lease, so tasks that run together never lose each other's line."""
    import tempo_procs  # inside functions: tempo_state imports this module at the top
    import tempo_state
    p = path(root, key)
    p.parent.mkdir(parents=True, exist_ok=True)  # init makes it; a command on a missing ledger leaves only the folder
    with tempo_state.lease(f"ledger:{tempo_procs.tag(p.parent)}"):
        led = parse(p.read_text(encoding="utf-8")) if p.exists() else None
        out = fn(led)
        if out is not None:
            led = out[0]
            led["updated"] = now()
            tmp = p.with_name(".ledger.md.tmp")
            tmp.write_text(render(key, led), encoding="utf-8")
            tmp.replace(p)
            return out[1]
        return None


def link(root, key, task, title=""):
    """List the task on the key's ledger. False when the key has no ledger."""
    if not path(root, key).exists():
        return False
    def f(led):
        if led is None:
            return None
        if any(t["task"] == task for t in led["tasks"]):
            return led, "already listed"
        led["tasks"].append({"task": task, "started": now(), "title": one_line(title)})
        return led, "added"
    return change(root, key, f) is not None


def one_line(s):
    return re.sub(r"\s*\|\s*", " / ", " ".join((s or "").split()))


def cards(led, key):
    """card -> its items. The ticket itself holds every item of the ledger, its children's included."""
    out = {key: list(led["items"])}
    for i in led["items"]:
        if i["card"] and i["card"] != key:
            out.setdefault(i["card"], []).append(i)
    return out


def not_done(led, key, card):
    """The items that keep a card from READY; None when the card has no item at all (it holds as well)."""
    its = cards(led, key).get(card)
    if not its:
        return None
    return [i for i in its if i["state"] != "DONE"]


def summary(key, led):
    items = led["items"]
    done = [i for i in items if i["state"] == "DONE"]
    lines = [f"LEDGER: {key} {len(done)} of {len(items)} done" + (f" · {led['title']}" if led["title"] else "")]
    for i in items:
        if i["state"] != "DONE":
            who = f" · owner {i['owner']}" if i["owner"] else ""
            by = f" · {i['by']}" if i["by"] else ""
            card = f" [{i['card']}]" if i["card"] else ""
            lines.append(f"LEFT: {i['id']} {i['kind']} {i['state']}{card}{who}{by} · {i['text']}")
    for c, its in cards(led, key).items():
        lines.append(f"CARD: {c} {sum(i['state'] == 'DONE' for i in its)} of {len(its)} done")
    lines += [f"TASK: {t['task']} · {t['started']} · {t['title']}" for t in led["tasks"]]
    return lines


def closing(key, led):
    """Whether the whole ticket is finished, in one line. Only DONE is finished: what is blocked, or owned by someone
    else, is left."""
    left = [i for i in led["items"] if i["state"] != "DONE"]
    if not led["items"]:
        return f"Ticket {key}: not finished, its ledger names no item yet"
    if not left:
        return f"Ticket {key}: finished"
    first = "; ".join(f"{i['id']} {i['text']}" + (f" ({i['state']})" if i["state"] in ("BLOCKED", "ELSEWHERE") else "") for i in left[:3])
    return f"Ticket {key}: not finished, {len(left)} of {len(led['items'])} left: {first}" + ("; ..." if left[3:] else "")


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_ticket.py", description="TEMPO ticket ledger")
    sp = p.add_subparsers(dest="cmd", required=True)
    for name in ("init", "add", "set", "link", "show", "cards", "moved"):
        s = sp.add_parser(name); s.add_argument("root"); s.add_argument("key")
        if name == "init":
            s.add_argument("--title", required=True); s.add_argument("--tracker", default="")
        if name == "add":
            s.add_argument("--kind", required=True, choices=KINDS); s.add_argument("--text", required=True)
            s.add_argument("--card", default=""); s.add_argument("--owner", default="")
            s.add_argument("--state", default="OPEN", choices=STATES)
        if name == "set":
            s.add_argument("item"); s.add_argument("--state", choices=STATES); s.add_argument("--task")
            s.add_argument("--pr"); s.add_argument("--owner"); s.add_argument("--text")
        if name == "link":
            s.add_argument("--task", required=True); s.add_argument("--title", default="")
        if name == "show":
            how = s.add_mutually_exclusive_group()
            how.add_argument("--json", action="store_true"); how.add_argument("--summary", action="store_true")
        if name == "cards":
            s.add_argument("--event", choices=EVENTS)
            s.add_argument("--card", action="append", default=[])
        if name == "moved":
            s.add_argument("--card", required=True); s.add_argument("--event", required=True, choices=EVENTS)
    a = p.parse_args(argv)
    key = a.key
    c = getattr(a, "card", None)
    if a.cmd in ("cards", "moved") and any(not n.strip() for n in (c if isinstance(c, list) else [c] if c is not None else [])):
        sys.exit("tempo_ticket: a card name is blank")

    if a.cmd == "init":
        def f(led):
            if led is not None:
                return None
            return {"title": one_line(a.title), "tracker": a.tracker, "updated": "", "items": [], "tasks": [], "moves": []}, True
        if not change(a.root, key, f):
            print(f"EXISTS: {path(a.root, key).as_posix()}"); return 3
        print(f"LEDGER: {path(a.root, key).as_posix()}"); return 0

    if a.cmd in ("show", "cards"):
        led = load(a.root, key)
        if led is None:
            print(f"NIL: no ledger for {key}"); return 3
        if a.cmd == "show":
            if a.json:
                print(json.dumps({"key": key, **led}, indent=2, ensure_ascii=False))
            else:
                print(closing(key, led) if a.summary else "\n".join(summary(key, led)))
            return 0
        by_card = cards(led, key)
        for extra in a.card:  # a card the caller names that no item mentions: it has nothing to be done, so it holds
            by_card.setdefault(extra, [])
        for c, its in by_card.items():
            left = [i for i in its if i["state"] != "DONE"]
            moved = {m["event"] for m in led["moves"] if m["card"] == c}
            if a.event and a.event in moved:
                print(f"MOVED: {c} already moved on {a.event}")
            elif not its:
                print(f"HOLD: {c} no items in the ledger for it")
            elif left:
                print(f"HOLD: {c} {len(left)} item(s) not done: " + ", ".join(i["id"] for i in left))
            else:
                print(f"READY: {c} all {len(its)} item(s) done")
        return 0

    def need(led):
        if led is None:
            sys.exit(f"NIL: no ledger for {key} (init it first)")
        return led

    if a.cmd == "add":
        def f(led):
            led = need(led)
            n = max([int(i["id"][2:]) for i in led["items"]], default=0) + 1
            led["items"].append({"id": f"L-{n:02d}", "kind": a.kind, "card": one_line(a.card), "state": a.state,
                                 "owner": one_line(a.owner), "by": "", "text": one_line(a.text)})
            return led, f"L-{n:02d}"
        print(f"ITEM: {change(a.root, key, f)}"); return 0

    if a.cmd == "set":
        def f(led):
            led = need(led)
            it = next((i for i in led["items"] if i["id"] == a.item), None)
            if not it:
                sys.exit(f"tempo_ticket: {key} has no item {a.item}")
            if a.state:
                it["state"] = a.state
            if a.task or a.pr:
                cover = [x for x in (it["by"].split(" ") if it["by"] else []) if x]
                for x in (a.task, a.pr):
                    if x and x not in cover:
                        cover.append(one_line(x).replace(" ", ""))
                it["by"] = " ".join(cover)
            if a.owner is not None:
                it["owner"] = one_line(a.owner)
            if a.text:
                it["text"] = one_line(a.text)
            return led, f"{it['id']} {it['state']}"
        print(f"ITEM: {change(a.root, key, f)}"); return 0

    if a.cmd == "link":
        if not link(a.root, key, a.task, a.title):
            sys.exit(f"NIL: no ledger for {key} (init it first)")
        print(f"LINKED: {a.task}"); return 0

    if a.cmd == "moved":
        def f(led):
            led = need(led)
            left = not_done(led, key, a.card)
            if left is None or left:
                why = "no items in the ledger for it" if left is None else "items not done: " + ", ".join(i["id"] for i in left)
                sys.exit(f"tempo_ticket: {a.card} is not READY ({why}); nothing recorded")
            if not any(m["card"] == a.card and m["event"] == a.event for m in led["moves"]):
                led["moves"].append({"card": a.card, "event": a.event, "at": now()})
            return led, f"{a.card} {a.event}"
        print(f"MOVED: {change(a.root, key, f)}"); return 0
    return 1


if __name__ == "__main__":
    import tempo_state  # noqa: E402
    sys.exit(tempo_state.not_imported_exit(main))  # the ledger is not written without its lease
