#!/usr/bin/env python3
"""TEMPO replay: what the engine would have answered at each step of past tasks, against what was done next
(docs/tempo-engine-design.md, section 6).

  tempo_replay.py --store <folder> [--stage STAGE ...] [--shapes]

--store is a folder with a copy of a store (tempo.db), outside any git checkout and not this machine's store. It is
read through a read-only connection. For each task and each event it rebuilds the state and the facts from the events
before it, asks the engine, and classes the answer by the next event:
  AGREES          that event answers the kind of the action
  AGREES-ASSUMED  it does once a judgement that the log never recorded is taken as one of its choices
  NOT-COMPARABLE  the answer is `READ unplaced`, or a row of tempo_replay_explained.py covers the mismatch
  REGRESSION      any other mismatch
Git and the contents of documents are not in a log, so those facts are unknown. Prints totals by stage and class only,
`NOT SHOWN` beside a stage where more than half is NOT-COMPARABLE, and `REGRESSION <n>`. --shapes adds one line per
mismatch with its stage, step code and event name. No task, path or text of a task is printed.
Exit 0; 1 a REGRESSION is counted; 2 the store is refused or cannot be read, and on a usage error.
Import it: replay(tasks, decide). Standard library only.
"""
import argparse
import copy
import functools
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempo_python  # noqa: E402
if __name__ == "__main__":  # on a fixed Python, before anything else
    if not (tempo_python.helps() or tempo_python.switch(required=False)):
        print(tempo_python.refusal(), file=sys.stderr)
        sys.exit(2)
import tempo_facts  # noqa: E402
import tempo_flow  # noqa: E402
import tempo_next  # noqa: E402
import tempo_say  # noqa: E402
import tempo_state  # noqa: E402
try:
    from tempo_replay_explained import EXPLAINED  # {(stage, step code, event name): (class, rule number, reason)}
except ModuleNotFoundError as e:
    if e.name != "tempo_replay_explained":
        raise
    EXPLAINED = {}

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

SCRIPTS = Path(__file__).resolve().parent
MOVED = ("TRIAGE", "EXPLORE", "INVESTIGATE", "REPRODUCE", "ROOT-CAUSE", "SPEC", "HANDOFF", "BUILD", "INTEGRATE",
         "REVIEW", "QA", "SHIP", "CI-WAIT")
CLASSES = ("AGREES", "AGREES-ASSUMED", "REGRESSION", "NOT-COMPARABLE")
SILENT = ("run", "run-end", "land", "notified")  # they move nothing: never the next step
REPORT_FLOWS = ("QA", "INV")  # they run under their own sections, whatever the stage name
DEPTH = 6  # judgements assumed one after another for one step
LABEL = "task"
DIR = f"/replay/.tempo/{LABEL}"
JUDGE = re.compile(r"\bjudge\s+(?:'(?:[^']|'\\'')*'|\S+)\s+([a-z-]+(?::[\w@.-]+)?)")
COMMAND = re.compile(r"tempo_state\.py['\"]?\s+([a-z]+)(.*?)(?=tempo_state\.py|$)", re.S)
ARG = r"(?:'(?:[^']|'\\'')*'|\"[^\"]*\"|\S+)"


@functools.lru_cache(maxsize=None)
def _held():
    return tempo_next.held()  # it reads every reference file: once for a run


def decide(state, facts):
    """The engine's answer as (action, do, then, why); None where it has no rule for the stage."""
    a = tempo_flow.next_action(state, facts)
    if a["action"] == "READ section" or a["action"] == "WAIT agents" and "the engine has no rule" in a["why"]:
        return None
    return a["action"], a["do"], a["then"], a["why"]


# ---------- the state and the facts, from the events ----------

def _new_state(e):
    st = tempo_state.new_state(e.get("task") or LABEL, e.get("flow"), "a task", e.get("base_branch"),
                               e.get("base_commit"), e.get("task_branch"), e.get("mode", "FULL"), e.get("parent"),
                               e.get("review_limit", 3), e.get("qa_limit", 3), e.get("review_extensions", 1),
                               bool(e.get("autopilot")), e.get("ci_limit", 0))
    st.update({k: True for k in ("explain", "fast", "keep_lane", "no_sync") if e.get(k)})
    return st


def _apply(st, e):
    """Change the state as the command of the event did, for the fields that the events hold."""
    name, at = e.get("ev"), str(e.get("at") or "")
    if e.get("state"):
        st["stage"], _, st["status"] = str(e["state"]).partition("/")
    for aid in e.get("closed") or []:
        st["agents"].pop(aid, None)
    if name in ("set", "revive"):
        for key in ("lane", "next", "mode", "title", "pr", "task_branch", "base_branch", "base_commit", "flow"):
            if e.get(key) is not None:
                st[key] = e[key]
        for key in ("autopilot", "critical", "pattern", "fast", "explain", "no_sync"):
            if e.get(key):
                st[key] = e[key] == "on"
        if st.get("lane") in ("M", "L"):
            st.pop("fast", None)
    elif name == "log":
        st["log"].append([at, at, e.get("stage"), e.get("artifact"), e.get("result")])
        st["next"] = e.get("next")
        artifact = str(e.get("artifact"))
        for counter, pattern in (("review", r"findings-r(\d+)\.md$"), ("qa", r"qa-(?:joint-)?r(\d+)\.md$")):
            m = re.search(pattern, artifact)
            if m:
                st["counters"][counter] = max(st["counters"][counter], int(m.group(1)))
        if e.get("stage") == "INTEGRATE" and e.get("result") != "BLOCKED":
            st.pop("overlap", None)
    elif name == "bump":
        counter, c = e.get("counter"), st["counters"]
        if counter == "review" and not e.get("hold") and c.pop("review_held", False):
            return
        c[counter] = c.get(counter, 0) + 1
        if e.get("hold"):
            c["review_held"] = True
    elif name == "wo":
        order = st["work_orders"].setdefault(e.get("wo"), {})
        if "DONE" in (e.get("status"), order.get("status")):
            order["built"] = True
        order.update({k: e[k] for k in ("worktree", "branch", "status", "check") if e.get(k)})
    elif name == "agent" and e.get("action") == "start":
        st["agents"][e.get("id")] = {k: e.get(k) or "" for k in ("label", "output", "prompt")}
    elif name == "agent":
        st["agents"].pop(e.get("id"), None)
    elif name == "wait":
        st["waiting"] = e.get("file")
    elif name == "overlap":
        st["overlap"] = {"head": e.get("head"), "files": {}, "took": None}
    elif name == "decide" and e.get("kind"):
        st["decisions"].append({"kind": e["kind"]})
    elif name == "synced":
        st.setdefault("synced", {})[e.get("event")] = {"at": at, "result": e.get("result")}
    elif name == "child":
        st["children"][e.get("repo")] = {"dropped": bool(e.get("drop"))}
    elif name == "drop":
        st["agents"] = {}
    elif name == "pause":
        if e.get("clear"):
            st.pop("paused", None)
        else:
            st["paused"] = {"at": at}
    elif name == "judge":
        st.setdefault("judgements", {})[e.get("code")] = {"choice": e.get("choice"), "why": e.get("why"), "at": at}


def _artifact(path):
    """An artifact as a path in the task folder."""
    return re.sub(r"^(?:.*/)?\.tempo/[^/]+/", "", str(path or ""))


def _made(events):
    """The files the events say are there: each logged artifact and the output of each agent that ended."""
    out, outputs = set(), {}
    for e in events:
        if e.get("ev") == "log":
            out.add(_artifact(e.get("artifact")))
        ended = list(e.get("closed") or [])
        if e.get("ev") == "agent" and e.get("action") == "start":
            outputs[e.get("id")] = _artifact(e.get("output"))
        elif e.get("ev") == "agent":
            ended.append(e.get("id"))
        out.update(outputs.pop(aid) for aid in ended if aid in outputs)
    return frozenset(out)


def _bumps(state, events, files):
    """The newest `bump` of each counter; an event of an older TEMPO says whether it was refused only once its round
    closed, as tempo_facts has it."""
    out = {}
    for counter in ("review", "ci"):
        out[counter] = {}
        for i in range(len(events) - 1, -1, -1):
            e = events[i]
            if e.get("ev") != "bump" or e.get("counter") != counter:
                continue
            count = state["counters"].get(counter, 0)
            if "refused" in e:
                out[counter] = {"count": e.get("count"), "refused": e["refused"], "position": i}
            else:
                closed = f"findings-r{count}.md" in files if counter == "review" else tempo_facts._ci_waited(events, i)
                out[counter] = {"count": count, "refused": 0, "position": i} if closed else None
            break
    return out


def _late(state, events, files):
    """The facts of the stages after the integrate: empty for what was not made, None for what only a file, git or the
    config says."""
    def named(pattern):
        return {f.rpartition("/")[2] for f in files if re.fullmatch(pattern, f)}

    def absent(pattern, value):
        return None if named(pattern) else value

    positions = tempo_facts._positions(events)
    n, k = state["counters"]["review"], state["counters"]["qa"]
    while f"findings-qa-{k}.md" in files:
        k += 1

    def raw(tag):
        return {name: positions.get(name) for name in named(rf"review/[a-z]+-{tag}\.md")
                if name.rpartition("-")[0] in tempo_state.LENSES}

    found = sorted(named(r"findings-qa-\d+\.md"), key=lambda x: int(re.search(r"\d+", x).group()))
    ci = tempo_facts._ci(Path("/replay/none"), events)  # no folder is there: the files of an open round are unknown
    return {
        "ship": dict.fromkeys(tempo_facts.SHIP_KEYS),
        "review": {"depth": None, "lenses": {"full": None, "narrow": None}, "sensitive": {"full": None, "narrow": None},
                   "diff_lines": None, "prev_head": None, "fix_lines": None, "raw": raw(f"r{n}"),
                   "check": {"open": None, "unread": None}, "unreviewed": None},
        "extra": {"round": k, "raw": raw(f"qa{k}"), "file": found[-1] if found else "",
                  "head": None if found else "", "high": None if found else 0, "open": None,
                  "high_files": None if found or named(r"findings-ci-\d+-review\.md") else []},
        "bumps": _bumps(state, events, files),
        "findings": absent(r"findings-r\d+\.md", {}), "qa": absent(r"qa-r\d+\.md", {}), "criteria": None,
        "docs_checks": absent(r"review/docs-delivery-\d+-\d+\.md", {}),
        "pr_md": {"at": None, "high_open": None} if "pr.md" in files else {},
        "prs": None if state.get("pr") else [], "ci": {"open": ci["open"], "files": None if ci["open"] else ci["files"]},
        "subjects": None, "parent_watch": None if state.get("parent") else "",
    }


def _facts(state, events, synced_later):
    """The facts at this point of the log: {} or [] for what was not made yet, None for what a log does not hold."""
    files = _made(events)

    def later(pattern, absent):
        return None if any(re.fullmatch(pattern, f) for f in files) else absent

    def kind_of(name):
        if re.fullmatch(r"(?:.*/)?esc-\d+\.md", name):
            raise tempo_facts.Unparsed()  # its kind is in its text
        return tempo_facts.STOP_FILES.get(name.rsplit("/", 1)[-1])

    built = any(r["output"] and re.search(r"(?:^|/)wo-\d+\.md$", r["output"]) or r["label"] == "architect"
                for r in tempo_facts.runs_of(events) if r["end"] is not None)
    run = tempo_facts.guard(lambda: next(
        ({"id": e.get("id"), "position": i,
          "started": None,  # the run's folder is not read
          "status": "ended" if any(x.get("ev") == "run-end" and x.get("id") == e.get("id") for x in events)
          else "running"}
         for i, e in reversed(list(enumerate(events))) if e.get("ev") == "run" and e.get("label") == "integrate"), {}))
    due = synced_later and "start" not in (state.get("synced") or {}) \
        and tempo_state.sync_due(DIR, state, "BUILD", state.get("mode", "FULL"))
    return {
        "files": files, "card": later(r"task\.md", {}), "repro": later(r"repro\.md", {}),
        "spec": later(r"spec\.md", {}), "split": later(r"plan\.md", []),
        "orders": None if state.get("work_orders") or built else later(r"wo-\d+\.md", {}),
        "reports": later(r"report-\d+\.md", {}), "precheck": later(r"review/spec-precheck\.md", {}),
        "order_checks": later(r"review/order-\d+\.md", {}),
        "decided": tempo_facts.guard(lambda: tempo_facts.decided_of(events, kind_of)),
        "judged": tempo_facts.judged_of(events),
        "runs": tempo_facts.runs_of(events), "log": tempo_facts.log_of(events), "holds": tempo_facts.holds_of(events),
        "fix_round": tempo_facts.fix_round_of(state, events,
                                              lambda source, artifact: (_artifact(artifact), None)),
        "limits": dict.fromkeys(("max_parallel_builders", "order_check", "review_rounds", "narrow_fix_lines",
                                 "qa_rounds", "ci_rounds")), "git": None,
        **_late(state, events, files),
        "integration": later(r"integration(?:-docs-\d+)?\.md", {}), "integrate_run": run, "sync_due": bool(due),
        "names": {"repo": "<repo>", "base_branch": state.get("base_branch"), "task_branch": state.get("task_branch"),
                  "worktree_root": "<worktree_root>", "cfg": "<cfg>"},
        "dir": DIR, "label": LABEL, "claimed": False, "scripts": SCRIPTS.as_posix(),
        "skill": SCRIPTS.parent.as_posix(), "held": _held(), "ready": [],
    }


# ---------- the answer against the next event ----------

def _commands(text):
    """[(subcommand, the rest)] of the tempo_state.py commands a line holds."""
    return [(m.group(1), m.group(2)) for m in COMMAND.finditer(text)]


def _names(command, rest, e):
    """Whether the event is the one the command records; a `log` also by the stages it names."""
    name = e.get("ev")
    if name != ("set" if command == "set" and name == "revive" else command):
        return False
    if command == "log":
        stage = re.match(rf"\s+{ARG}\s+([A-Z][A-Z-]*)\b", rest)
        to = re.search(r"--to\s+([A-Z][A-Z-]*)\b", rest)
        return (not stage or stage.group(1) == e.get("stage")) and (not to or to.group(1) == e.get("to"))
    return True


def _agrees(answer, e, state):
    action, do, then, _ = answer
    kind, name = action.split(" ")[0], e.get("ev")
    if kind == "AGENT":
        return name == "agent" and e.get("action") == "start"
    if action == "RUN stop-file":  # on autopilot the file is written: the next ask judges it, then waits or accepts
        return name == "wait" and bool(e.get("file")) or name == "decide"
    if kind == "ASK":
        return name == "wait" and bool(e.get("file")) or name == "decide" and bool(state.get("autopilot"))
    if kind == "WAIT":
        return name in ("wo", "log") or name == "agent" and e.get("action") == "done"
    if kind == "RUN":
        return any(_names(c, rest, e) for c, rest in (_commands(then) or _commands("\n".join(do))))
    if kind == "JUDGE":
        judged = JUDGE.search(then)
        if name == "judge":
            return bool(judged) and str(e.get("code")).split(":")[0] == judged.group(1).split(":")[0]
        return any(_names(c, rest, e) for c, rest in _commands("\n".join([then, *do])) if c != "judge")
    return False  # DONE: no further change of state


def _assumed(answer, e, state, facts, ask, depth=0):
    """Whether a choice of a judgement that was never recorded leads to the step that was taken."""
    m = JUDGE.search("\n".join([answer[2], *answer[1]]))
    if not m or depth >= DEPTH or e.get("ev") == "judge":
        return False
    code = m.group(1)
    if code in (state.get("judgements") or {}):
        return False
    for choice in tempo_say.JUDGES.get(code.split(":")[0], ()):
        assumed = copy.deepcopy(state)
        assumed.setdefault("judgements", {})[code] = {"choice": choice, "why": "assumed", "at": ""}
        got = ask(assumed, facts)
        if got and got[0] != "READ unplaced" and (_agrees(got, e, assumed)
                                                  or _assumed(got, e, assumed, facts, ask, depth + 1)):
            return True
    return False


def _same_command(before, e):
    """Whether two events are rows of one `agent` command, which writes one per id: nothing is asked between them."""
    return e.get("ev") == "agent" and all(before.get(k) == e.get(k) for k in ("ev", "action", "at", "state"))


def replay(tasks, decide, stages=None, shapes=None):
    """Counter of (stage, class) over the steps of `tasks` ([{"folder", "events"}]) at which `decide(state, facts)`
    answers; a stage it answers None for is skipped. `stages`: only these. `shapes`: a list that gets one line per
    mismatch."""
    totals = Counter()
    for task in tasks:
        events = task["events"]
        if not events or events[0].get("ev") != "init":
            continue
        synced = any(e.get("ev") == "synced" and e.get("event") == "start" for e in events)
        state = _new_state(events[0])
        for i, e in enumerate(events):
            if i and e.get("ev") not in SILENT and not _same_command(events[i - 1], e):
                stage = state["stage"]
                if (stage in (stages or MOVED) and stage in MOVED and state["status"] == "RUNNING"
                        and not state.get("paused") and state.get("flow") not in REPORT_FLOWS):
                    _step(totals, stage, state, events[:i], e, synced, decide, shapes)
            _apply(state, e)
    return totals


def _step(totals, stage, state, before, e, synced, ask, shapes):
    facts = _facts(state, before, synced)
    answer = ask(copy.deepcopy(state), facts)
    if answer is None:
        return
    code = (answer[0].split(" ") + [""])[1]
    name = str(e.get("ev"))
    row = None
    if answer[0] == "READ unplaced":
        got = "NOT-COMPARABLE"
    elif _agrees(answer, e, state):
        got = "AGREES"
    elif _assumed(answer, e, state, facts, ask):
        got = "AGREES-ASSUMED"
    else:
        row = EXPLAINED.get((stage, code, name))
        got = "NOT-COMPARABLE" if row else "REGRESSION"
    totals[(stage, got)] += 1
    if shapes is not None and (row or got == "REGRESSION"):
        why = f" ({row[0]}, rule {row[1]}: {row[2]})" if row else ""
        shapes.append(f"MISMATCH: {stage} {code} {name} {got}{why}")


# ---------- the command ----------

def refusal(store):
    """Why the folder `store` is not replayed, or None. Looked at before anything in it is opened."""
    if tempo_state.is_machine_store(store):
        return "it is this machine's store: replay a copy of it"
    real = store.resolve()
    if any(os.path.lexists(folder / ".git") for folder in (real, *real.parents)):
        return "it lies in a git checkout: keep the copy outside any repo"
    if not (store / "tempo.db").is_file():
        return "it holds no tempo.db"
    return None


def table(totals):
    """The lines to print: one row per stage with a step, then the totals."""
    def row(label, counts, tail=""):
        return f"{label:<12}" + "".join(f"{n:>{len(c) + 2}}" for c, n in zip(CLASSES, counts)) + tail

    out = [f"{'STAGE':<12}" + "".join(f"  {c}" for c in CLASSES)]
    for stage in MOVED:
        counts = [totals[(stage, c)] for c in CLASSES]
        if any(counts):
            out.append(row(stage, counts, "  NOT SHOWN" if counts[3] * 2 > sum(counts) else ""))
    out.append(row("TOTAL", [sum(n for (_, c), n in totals.items() if c == wanted) for wanted in CLASSES]))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--store", required=True)
    p.add_argument("--stage", action="append", choices=MOVED)
    p.add_argument("--shapes", action="store_true")
    a = p.parse_args(argv)
    store = Path(a.store).expanduser().absolute()
    before = os.environ.get("TEMPO_CACHE")
    shapes = [] if a.shapes else None
    try:
        why = refusal(store)
        if why:
            print(f"tempo_replay: --store is refused: {why}", file=sys.stderr)
            return 2
        os.environ["TEMPO_CACHE"] = str(store)
        tasks = [{"folder": folder, "events": events} for folder, events in tempo_state.stored_tasks()]
        totals = replay(tasks, decide, a.stage, shapes)
    except (tempo_state.StoreError, tempo_state.NotImported, OSError, ValueError) as e:
        print(f"tempo_replay: the store cannot be read: {tempo_say.one(e)}", file=sys.stderr)
        return 2
    finally:
        if before is None:
            os.environ.pop("TEMPO_CACHE", None)
        else:
            os.environ["TEMPO_CACHE"] = before
    regressions = sum(n for (_, c), n in totals.items() if c == "REGRESSION")
    print("\n".join([*(shapes or []), *table(totals), f"REGRESSION {regressions}"]))
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
