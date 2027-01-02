"""TEMPO facts: what the engine's stage rules read about a task besides its state. It reads and writes nothing:
artifacts in the task folder, git refs (GIT_OPTIONAL_LOCKS=0, never a fetch), the events of the store and, at SPEC,
HANDOFF, BUILD, INTEGRATE, REVIEW, QA, SHIP and CI-WAIT, the config.

gather(state, d) -> {name: fact}. Every name is present. None is unknown: the read failed, or a file does not parse. A
thing that is looked for and is not there has its empty value instead. Positions are places in the list of events.

files          frozenset of the posix paths in the task folder
card           {type (FEATURE or BUG), feedback, lane, critical, questions: [line], fast_author}
repro          {result, behaviour_change, root_cause, commit, file, name, source, blob}; a NIL field is ""
spec           {open_decisions, state_model, sibling (a `SIBLING:` line that is not NIL)}
split          the folders of the slices, of a task with a plan.md
orders         {WO-nn, or S-n/WO-nn in a slice: {depends: [(key, "start" or "order")], files, costly}}
reports        {key: {result, deviations: [(kind, text)]}}
precheck       {blocking}; order_checks: {key: {blocking}}: HIGH and MEDIUM candidates
decided        {stop kind: {position, by: "jorge" or "autopilot"}}, the newest answer or accept of each
judged         {judgement code: position of its newest `judge` event}
runs           [{label, output, position, end}] of the agents, end None while one runs
log            [{stage, artifact, result, to, position}]; holds: the positions of `bump review --hold`
fix_round      {source, file, position, orders: {WO-nn: {small, what: [line]}} or None, files} while BUILD was entered from a
               failed INTEGRATE, REVIEW or QA, or from a reopened task
limits         {max_parallel_builders, order_check, review_rounds, narrow_fix_lines, qa_rounds, ci_rounds}
git            {task_head ("" without the branch, None without a name),
                orders: {WO-nn: {head, start, in_task, outside, keep_out, local_ids}}}
integration    {file, result, head, returned, at}: the newest of integration.md and integration-docs-<n>.md; head from
               its `- Head:` line, else from its runs, "" with neither or with a run of another commit; at: the file time
integrate_run  {id, status: "running", "ended" or "dead", position, started}: the newest run labelled integrate;
               started: when its opts.json says it did (epoch seconds, as `at`), None once that is gone
sync_due       whether a move to BUILD would be refused now for the ticket's start sync
names          {repo, base_branch, task_branch, worktree_root, cfg}
open_stop      {file, kind (None when it cannot be read), critical: None or [code, why] (tempo_asks.critical), judged
               (False when there is no verdict)} of the esc-<N>.md with the highest N, when no `wait` and no `decide
               --from` event names it and its §6 Answer is empty, cannot be read or starts with `Autopilot: accepted`;
               {} without one
gates          {"spec.md" and "plan.md", each when it is there: {critical, judged, open: [D-n]}}

The facts below are read at REVIEW, QA, SHIP and CI-WAIT only; at another stage each is None (`ship`: each value).
`head` below is the head of the task branch.

ship           {tool, draft, qa_comment, fold_fixes (config pr.* and git.fold_fixes), docs_update, docs_local,
               docs_home (the home's absolute path when it is local, else as configured, "" without one), delete_merged
               (git.delete_merged_local_branches), suggest_after (distill.suggest_after), pr_base (pr.base, else
               git.base_branch), wo_pattern (git.work_order_branch with {nn} as *), repro_pattern (git.repro_branch),
               ticket (the ticket key of the task id, else the first one in the title, "" without one)}
review         of review round N = counters.review: {depth, lenses: {full, narrow}: [lens], sensitive: {full, narrow}
               (what tempo_sensitive finds in the whole diff and in the fix diff, "" for nothing and for a task or slice
               that owes no security lens for its diff), diff_lines (added and removed, base to head), prev_head (the
               head findings-r<N-1>.md names, "" without one), fix_lines (prev_head to head, 0 without it),
               raw: {review/<lens>-r<N>.md file name: position of the newest `agent start` that writes it, or None},
               check: {open (HIGH candidates of the raw files with no verdict in review/check-r<N>.md), unread (raw
               files that do not parse)}, unreviewed: [code path no round saw] (the review audit)}
extra          the Extra round: {round (K, the lowest number from counters.qa up with no findings-qa-<K>.md),
               raw: {review/<lens>-qa<K>.md file name: position or None}, file (the findings-qa-<n>.md with the highest
               number, "" without one), head (the head that file names), high (its HIGH findings), open (HIGH candidates
               of the raw files of K with no verdict in review/check-qa<K>.md), high_files (each findings-qa-<n>.md that
               holds a HIGH no answer of Jorge's covers: each findings file of this folder but findings-r<N>.md that
               tempo_audit.high_open names, the oldest first; None when the open HIGH stands only in a slice's folder)}
bumps          {review, ci}: {count, refused (0, 1 or 2: the exit code), position} of the newest `bump` of the counter,
               {} without one. For an event of an older TEMPO, which holds neither: None while its round may still be
               open (no findings-r<N>.md; for ci no later `log` under CI-WAIT), else refused 0 and the stored count
findings       {round, file, head, result, blocking, high, introduced, reading (blocking findings whose problem is
               READING): counts, set_aside: [{line, ruling ("" without one)}]} of the newest findings-r<N>.md
qa             {file, at (file time), position (of the newest run writing that file that started at or before `at`: its
               end, or its start while it runs; -1 without one, or when a `run` labelled criteria is later than that end
               and at or before `at`, since the script wrote it then; None when a time cannot be read), accepted (check 3
               is accepted at the tree of the task branch head, as tempo_audit.check_qa reads it), written (the
               position of the newest event at or before `at`; None when an event time cannot be read), round, head, result, failed: [tag], blocked: [{tag, kind}], notes: [line of §7],
               holds (the report's head still holds for the task branch: its tree, stamp-moves.txt or a docs-only move)}
               of the newest qa-r<N>.md. kind: LEFT (not checked by the script), FLAKY, MOCKED, KNOWN-LIMIT,
               MISSING-SOURCE or ENVIRONMENT
criteria       {live, none}: how many owed criteria do not and do read `Live: NONE`
docs_checks    {review/docs-delivery-*.md file name: whether it was applied}
pr_md          {at (file time), high_open (HIGH findings that no answer of Jorge's covers)}, {} without pr.md
prs            [{number, url, state}] as stored
ci             {open: {number (the count of its first bump), position, seen} or {}, files: [the files of the open
               round]}; a CI round runs from a `bump ci` that was not refused to the judgement `ci-round:<number>`. seen, of
               the events before that bump: {verdicts: {PR number: {head, verdict, position}}, the newest `ci-verdict` of
               each PR, pushed (the head of the newest `pushed`, "" without one), since (the later of the newest
               `ci-round` judgement and the newest CI-STUCK answer, -1 without one)}; None when an answer cannot be read
subjects       whether a `fixup!` commit is on the task branch
parent_watch   the parent's `children-watch` choice, "" when it has none or there is no parent; None for a parent with
               flow_rules below 3
"""
import argparse
import contextlib
import datetime as dt
import io
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import tempo_asks
import tempo_os
import tempo_procs
import tempo_say
import tempo_spec_slice
import tempo_state

LATE_STAGES = ("REVIEW", "QA", "SHIP", "CI-WAIT")
CONFIG_STAGES = ("SPEC", "HANDOFF", "BUILD", "INTEGRATE", *LATE_STAGES)
FIX_SOURCES = ("INTEGRATE", "REVIEW", "QA")
SHIP_KEYS = ("tool", "draft", "qa_comment", "fold_fixes", "docs_update", "docs_local", "docs_home", "delete_merged",
             "suggest_after", "pr_base", "wo_pattern", "repro_pattern", "ticket")
DEVIATIONS = "MECHANICAL|SCOPE|CRITERION|CONTENT|CUT"
STOP_FILES = {"spec.md": "GATE-SPEC", "plan.md": "GATE-PLAN", "task.md": "GATE-CLARIFY", "explain.md": "GATE-EXPLAIN",
              "pr.md": "GATE-PR"}


class Unparsed(Exception):
    """A file that is there and does not hold what its template asks for."""


def guard(read):
    """What `read` gives, or None: one fact that cannot be read says nothing about the others."""
    try:
        return read()
    except Exception:
        return None


def _text(path):
    """The text of the file, None when it is not there."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None


def _section(text, number):
    """The body of `## <number> ...`, or None."""
    lines = text.splitlines()
    span = tempo_spec_slice.section(lines, number)
    return "\n".join(lines[slice(*span)]).strip() if span else None


def _need(value):
    if value is None:
        raise Unparsed()
    return value


def _find(pattern, text):
    return _need(re.search(pattern, text, re.M))


def _nil(text):
    return not text.strip() or bool(re.match(r"[-*\s`]*(?:NIL|NONE)\b", text, re.I))


def _bullets(text):
    """The `- ` lines of a section with their indented continuations, each without its mark."""
    out, open_ = [], False
    for line in text.splitlines():
        if re.match(r"[-*]\s+", line):
            out.append(re.sub(r"^[-*]\s+", "", line).strip())
            open_ = True
        elif open_ and line[:1] in (" ", "\t") and line.strip():
            out[-1] += " " + line.strip()
        else:
            open_ = False
    return out


# ---------- artifacts ----------

def _files(d):
    if not d.exists():
        return frozenset()

    def stop(error):
        raise error

    return frozenset((Path(root) / name).relative_to(d).as_posix()
                     for root, _, names in os.walk(d, onerror=stop) for name in names)


def _card(d):
    text = _text(d / "task.md")
    if text is None:
        return {}
    kind = _find(r"^\s*-\s*Type:\s*(FEATURE|BUG-KNOWN|BUG-FEEDBACK)\b", text).group(1)
    lane = _find(r"(?:^Lane:|^\s*-\s*Size:)\s*([SML])\b", text).group(1)
    critical = _find(r"^\s*-\s*Critical:\s*(YES|NO)\b", text).group(1)
    questions = _need(_section(text, 6))
    return {"type": kind.split("-")[0], "feedback": kind == "BUG-FEEDBACK", "lane": lane, "critical": critical == "YES",
            "questions": [x for x in _bullets(questions) if re.match(r"Q-\d+", x)],
            "fast_author": bool(re.search(r"Issued by:\s*orchestrator\b", text))}


def _repro(d):
    text = _text(d / "repro.md")
    if text is None:
        return {}
    two = _need(_section(text, 2))

    def field(name):
        m = re.search(rf"^\s*-\s*{name}:(.*)$", two, re.M)
        value = m.group(1).replace("`", "").strip() if m else ""
        return "" if re.match(r"NIL\b", value) else value

    result = _find(r"^\s*-\s*Result:\s*(NOT REPRODUCED|REPRODUCED)\b", two).group(1)
    cause = _section(text, 4) or ""
    why = re.search(r"^\s*-\s*Why:\s*(.*)$", cause, re.M)
    change = _section(text, 6) or ""
    return {"result": result, "behaviour_change": not _nil(change),
            "root_cause": not _nil(why.group(1) if why else cause), "commit": field("Commit"),
            "file": field("Test file"), "name": field("Test name"), "source": field("Test source"),
            "blob": field("Test blob")}


def _spec(d):
    text = _text(d / "spec.md")
    if text is None:
        return {}
    one, model = _need(_section(text, 1)), _need(_section(text, 8))
    return {"open_decisions": len(re.findall(r"^\s*[-*]\s*\**\[?D-\d+\b", one, re.M)), "state_model": not _nil(model),
            "sibling": bool(re.search(r"\bSIBLING:[ \t]*(?!NIL\b)\S", text))}


def _slices(d):
    """[(n, folder)] of the slice folders beside the task's."""
    found = [(p.name[len(d.name) + 2:], p) for p in d.parent.glob(f"{d.name}-s*")
             if re.fullmatch(r"-s\d+", p.name[len(d.name):]) and p.is_dir()]
    return sorted((int(n), p) for n, p in found)


def _split(d):
    return [p.as_posix() for _, p in _slices(d)] if (d / "plan.md").exists() else []


def _numbered(d, pattern):
    """[(key prefix, number, path)] of the files named by `pattern` in the task folder and its slices."""
    out = []
    for prefix, folder in [("", d), *((f"S-{n}/", p) for n, p in _slices(d))]:
        for path in sorted(folder.glob(pattern.replace("(\\d+)", "*"))):
            m = re.fullmatch(pattern.replace(".", r"\."), path.relative_to(folder).as_posix())
            if m:
                out.append((prefix, m.group(1), path))
    return out


def _order(prefix, path):
    text = path.read_text(encoding="utf-8")
    header = _find(r"Depends on:([^\u00b7\n]*)", text).group(1)
    two = _need(_section(text, 2))
    _need(_section(text, 3))
    return {"depends": [(f"{prefix}WO-{n}", kind or "order")
                        for n, kind in re.findall(r"WO-(\d+)\s*(?:\((start|order)\))?", header)],
            "files": tempo_spec_slice.scope(text), "costly": bool(re.search(r"\bCOSTLY:", two))}


def _orders(d):
    return {f"{prefix}WO-{n}": _order(prefix, path) for prefix, n, path in _numbered(d, r"wo-(\d+).md")}


def _report(path):
    text = path.read_text(encoding="utf-8")
    result = _find(r"^\s*-\s*Result:\s*(PASS|FAIL|BLOCKED)\b", _need(_section(text, 1))).group(1)
    found = (re.match(rf"({DEVIATIONS})\b[\s:]*(.*)", x) for x in _bullets(_need(_section(text, 5))))
    return {"result": result, "deviations": [(m.group(1), m.group(2)) for m in found if m]}


def _reports(d):
    return {f"{prefix}WO-{n}": _report(path) for prefix, n, path in _numbered(d, r"report-(\d+).md")}


def _candidates(path):
    body = _need(_section(path.read_text(encoding="utf-8"), 2))
    return {"blocking": len(re.findall(r"^###\s+C-\d+:\s*(?:HIGH|MEDIUM)\b", body, re.M))}


def _precheck(d):
    path = d / "review" / "spec-precheck.md"
    return _candidates(path) if path.exists() else {}


def _order_checks(d):
    return {f"{prefix}WO-{n}": _candidates(path) for prefix, n, path in _numbered(d, r"review/order-(\d+).md")}


def _integration(d):
    found = [p for p in d.glob("integration*.md") if re.fullmatch(r"integration(-docs-\d+)?\.md", p.name)]
    if not found:
        return {}
    path = max(found, key=lambda p: p.stat().st_mtime_ns)
    text = path.read_text(encoding="utf-8")
    result = _find(r"^## 5 Result\s+(PASS|FAIL)\b", text).group(1)
    trees = sorted(set(re.findall(r"\bTREE:?\s+([0-9a-f]{7,40})\b", text)), key=len, reverse=True)
    line = re.search(r"^- Head:[ \t]*([0-9a-f]{40,64})[ \t]*$", _section(text, 1) or "", re.M)
    named = line.group(1) if line else trees[0] if trees else ""  # a report from an older TEMPO has no line
    head = named if all(named.startswith(t) for t in trees) else ""  # runs of two heads prove neither
    returned = [x for x in _bullets(_section(text, 6) or "") if not _nil(x)]
    return {"file": path.name, "result": result, "head": head, "returned": returned, "at": path.stat().st_mtime}


# ---------- events ----------

def _events(d):
    if tempo_state.read_stored(d) is None:  # not a task at its stored place: its events cannot be told
        raise Unparsed()
    return tempo_state.stored_events(d)


def _moved_events(d):
    """The events of a task that was moved, found by its marker as tempo_next.py finds its state. It records nothing."""
    if tempo_state.read_by_marker(d) is None:
        raise Unparsed()
    uid = tempo_state._read_marker(tempo_state._place(d)[2])
    with tempo_state._backend().read() as db:
        return [tempo_state._loads(r["value"])
                for r in db.all("SELECT value FROM events WHERE task_uid = ? ORDER BY position", (uid,))]


def log_of(events):
    return [{"stage": e.get("stage"), "artifact": e.get("artifact"), "result": e.get("result"), "to": e.get("to"),
             "position": i} for i, e in enumerate(events) if e.get("ev") == "log"]


def holds_of(events):
    return [i for i, e in enumerate(events)
            if e.get("ev") == "bump" and e.get("counter") == "review" and e.get("hold")]


def runs_of(events):
    runs, running = [], {}

    def end(aid, at):
        if aid in running:
            running.pop(aid)["end"] = at

    for i, e in enumerate(events):
        if e.get("ev") == "agent" and e.get("action") == "start":
            end(e.get("id"), i)  # an agent that is set going again: its earlier run is over
            run = {"label": e.get("label"), "output": e.get("output"), "position": i, "end": None}
            runs.append(run)
            running[e.get("id")] = run
        elif e.get("ev") == "agent":
            end(e.get("id"), i)
        for aid in [*running] if e.get("ev") == "drop" else e.get("closed") or []:
            end(aid, i)
    return runs


def judged_of(events):
    return {e.get("code"): i for i, e in enumerate(events) if e.get("ev") == "judge"}


def decided_of(events, kind_of):
    """`kind_of(file)`: the stop kind a waited-on file asks, None for a file that asks none. A wait for a pause or for
    something outside asks nothing, so its clearing answers no stop."""
    out, waited, waits_for, accepted = {}, None, None, []
    for i, e in enumerate(events):
        name = e.get("ev")
        by_jorge = {"position": i, "by": "jorge"}
        if name == "wait" and e.get("file"):
            # the same file waited on again keeps what it was waited for (tempo_state.py wait)
            waits_for = e.get("kind") or (waits_for if e["file"] == waited else None)
            waited = e["file"]
        elif name == "wait" and e.get("clear") and waited:
            kind = None if waits_for in ("pause", "external") else kind_of(waited)
            if kind:
                out[kind] = by_jorge
            waited = None
        elif name == "decide" and e.get("supersede"):
            m = re.fullmatch(r"D-(\d+)", e["supersede"].strip())
            if m and 1 <= int(m.group(1)) <= len(accepted):
                out[accepted[int(m.group(1)) - 1]] = by_jorge
        elif name == "decide" and e.get("kind"):
            accepted.append(e["kind"].upper())
            out[accepted[-1]] = {"position": i, "by": "autopilot"}
        elif name == "decide" and e.get("accept_audit"):
            out["AUDIT"] = by_jorge
        elif name == "set" and e.get("explain") == "off":
            out["GATE-EXPLAIN"] = by_jorge
    return out


def _kind_of(d):
    def kind_of(name):
        path = Path(tempo_say.in_task(name, d.as_posix()))
        if not re.fullmatch(r"esc-\d+\.md", path.name):
            return STOP_FILES.get(path.name)
        kind = _need(tempo_asks._kind_in(path.read_text(encoding="utf-8")))
        return kind if tempo_state.answered(path) else None

    return kind_of


def fix_round_of(state, events, orders_of):
    """The fix round the task is in, {} when it is in none. `orders_of(source, artifact)` -> (file, orders or None)."""
    if state.get("stage") != "BUILD":
        return {}
    stood = [(i, *str(e["state"]).partition("/")[::2]) for i, e in enumerate(events) if e.get("state")]
    entry = done = None
    before = None
    for i, stage, status in stood:
        if stage == "BUILD" and before != "BUILD":
            entry = i
        if stage == "DONE" or status == "DONE":
            done = i
        before = stage
    if entry is None:
        return {}
    done = done if done is not None and done < entry else None
    last = next((x for x in reversed(log_of(events[:entry + 1]))), None)
    if last and done is not None and last["position"] <= done:
        last = None
    if last and last["result"] == "FAIL" and last["stage"] in FIX_SOURCES:
        file, orders = orders_of(last["stage"], last["artifact"])
        return {"source": last["stage"], "file": file, "position": last["position"], "orders": orders}
    if done is not None and not last:
        return {"source": "REOPEN", "file": "", "position": entry, "orders": None}
    return {}


# ---------- the orders a failed round names ----------

def _returned(integration):
    """The orders of an integrate's §6; None when a line names none."""
    out = {}
    for line in (integration or {}).get("returned") or []:
        m = _need(re.match(r"(WO-\d+)\b[\s:]*(.*)", line))
        out.setdefault(m.group(1), {"small": True, "what": []})["what"].append(m.group(2))
    return out or None


def _failed(text):
    out = {}
    for line in _bullets(_need(_section(text, 5))):
        m = re.match(r"(AC-\d+[^:]*?)\s+to\s+(WO-\d+)\s*:\s*(.*)", line)
        if m:
            out.setdefault(m.group(2), {"small": False, "what": []})["what"].append(f"{m.group(1)}: {m.group(3)}")
    return out or None


def _owner_of(line, d):
    """The order an UNDO line belongs to: the one it names, else the one whose IN holds a path it cites, else the
    task's only order."""
    m = re.search(r"Owner:\s*(WO-\d+)", line)
    if m:
        return m.group(1)
    orders = {k: v for k, v in _orders(d).items() if "/" not in k}
    cited = [re.sub(r":\d+(?:-\d+)?$", "", x) for x in re.findall(r"`([^`\s]+)`", line)]
    found = [k for k, v in orders.items() if any(_in(path, v["files"]) for path in cited)]
    found = found or (list(orders) if len(orders) == 1 else [])
    return _need(found[0] if found else None)


def _findings(text, d, kept=False, gated=False):
    out = {}

    def add(order, small, what):
        entry = out.setdefault(order, {"small": True, "what": []})
        entry["small"] = entry["small"] and small
        entry["what"].append(what)

    for block in re.split(r"^###\s+", _need(_section(text, 2)), flags=re.M)[1:]:
        head = block.splitlines()[0]
        severity = _find(r"^F-\d+:\s*(HIGH|MEDIUM|LOW)\b", head).group(1)
        if _find(r"^\s*-\s*Blocking:\s*(yes|no)\b", block).group(1) != "yes":
            continue
        owner = _find(r"Owner:\s*(WO-\d+)", head).group(1)
        kind = re.search(r"^\s*-\s*Fix kind:\s*(\w+)", block, re.M)
        problem = re.search(r"^\s*-\s*Problem:\s*(.*)$", block, re.M)
        problem = problem.group(1) if problem else ""
        # a READING Jorge keeps is no work, but for a HIGH one he gave one more round for at GATE-PR
        if kept and re.match(r"\W*READING\b", problem) and not (gated and severity == "HIGH"):
            continue
        add(owner, severity == "MEDIUM" and bool(kind) and kind.group(1) == "LOCAL"
            and not re.match(r"\W*READING\b", problem), f"{head} · {problem}")
    for line in _bullets(_section(text, 5) or ""):
        if re.search(r"Ruling:\s*UNDO\b", line):
            add(_owner_of(line, d), True, line)
    return out or None


# The findings files outside the numbered rounds whose HIGH a `log` to BUILD can name: an Extra round's, a CI round's.
SIDE_FILE = r"findings-(?:qa-\d+|ci-\d+-review)\.md"


def _review_files(d, name, repo, head):
    """The findings files the orders of a REVIEW FAIL that logged `name` are read from, `name` first: for an Extra or a CI
    round's file also the other ones with an open HIGH and the newest findings-r<N>.md. `head` is called for it alone."""
    if not re.fullmatch(SIDE_FILE, name):
        return [name]
    newest = _numbered_in(d, r"findings-r(\d+)\.md")
    others = [x for x in _high_files(d, repo, head()) or [] if x != name]
    return [name, *others, *([newest[-1][1].name] if newest else [])]


def _joined(found):
    """The orders of several files as one: an order in two keeps every line, and is small only when it is in each."""
    out = {}
    for orders in found:
        for key, what in (orders or {}).items():
            entry = out.setdefault(key, {"small": True, "what": []})
            entry["small"] = entry["small"] and what["small"]
            entry["what"] += what["what"]
    return out or None


def _with_files(d, fix_round, repo, head):
    """`fix_round` with the findings files its orders were read from."""
    if not fix_round:
        return fix_round
    name = fix_round["file"]
    if fix_round["source"] == "REVIEW":
        files = guard(lambda: _review_files(d, name, repo, head))
    else:
        files = [name] if name else []
    return {**fix_round, "files": files}


def _kept_reading(state, events, name):
    """(Jorge keeps the READING findings of `name`, and gave one more round for them after that)."""
    m = re.fullmatch(r"findings-r(\d+)\.md", name)
    judgements = state.get("judgements") or {}
    if not m or (judgements.get(f"reading:r{m[1]}") or {}).get("choice") != "keep":
        return False, False
    at, gate = judged_of(events), f"gate-pr:r{m[1]}"
    gated = (judgements.get(gate) or {}).get("choice") == "round" and at.get(gate, -1) > at.get(f"reading:r{m[1]}", -1)
    return True, gated


def _orders_of(d, integration, state, events, repo, head):
    def orders_of(source, artifact):
        if source == "INTEGRATE":
            name = (integration or {}).get("file") or Path(artifact or "").name
            return name, guard(lambda: _returned(integration))
        name = Path(artifact or "").name

        def text_of(path):
            return Path(tempo_say.in_task(path, d.as_posix())).read_text(encoding="utf-8")

        def read():
            if source == "QA":
                return _failed(text_of(artifact))
            def orders_in(path, file):
                return _findings(text_of(path), d, *_kept_reading(state, events, file))

            more = _review_files(d, name, repo, head)[1:]
            return _joined([orders_in(artifact, name), *(orders_in(x, x) for x in more)])

        return name, guard(read)

    return orders_of


def _integrate_run(events):
    for i in range(len(events) - 1, -1, -1):
        e = events[i]
        if e.get("ev") == "run" and e.get("label") == "integrate":
            break
    else:
        return {}
    run = Path(e["dir"])

    def status():
        if (run / "result.txt").exists():
            return "ended"
        text = _text(run / "opts.json")
        if text is None:  # the OS cleaned the folder up
            over = any(x.get("ev") == "run-end" and x.get("id") == e.get("id") for x in events)
            return "ended" if over else "dead"
        pid = json.loads(text).get("pid")
        if not pid or tempo_os.alive(pid):  # no worker yet: never call it dead
            return "running"
        return "ended" if (run / "result.txt").exists() else "dead"

    now = status()
    opts = _text(run / "opts.json")
    return {"id": e.get("id"), "status": now, "position": i,
            "started": None if opts is None else json.loads(opts).get("started")}


# ---------- stops ----------

def _verdict(path, state):
    """(critical: None or [code, why], judged) of the stop's file."""
    try:
        found = tempo_asks.critical(path, state.get("refused"))
    except Exception:
        return None, False
    return list(found) if found else None, True


def _leaf_name(path):
    words = str(path or "").split()
    return words[0].replace("\\", "/").rpartition("/")[2] if words else ""


def _open_stop(d, state, events):
    found = _numbered_in(d, r"esc-(\d+)\.md")
    if not found:
        return {}
    path = found[-1][1]
    named = {_leaf_name(e.get("file") if e.get("ev") == "wait" else e.get("source"))
             for e in events if e.get("ev") in ("wait", "decide")}
    if path.name in named:
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {"file": path.name, "kind": None, "critical": None, "judged": False}
    if re.search(r"^##\s+6\s", text, re.M):
        said = tempo_state.section(text, 6).strip()
        if said and not re.fullmatch(r"[-*\s]*(?:NIL\.?|\{\{.*\}\})", said, re.S | re.I) \
                and not re.match(r"[-*\s]*Autopilot: accepted", said):
            return {}
    kind = tempo_asks._kind_in(text)
    critical, judged = _verdict(path, state) if kind else (None, False)
    return {"file": path.name, "kind": kind, "critical": critical, "judged": judged}


def _gates(d, state):
    out = {}
    for name in ("spec.md", "plan.md"):
        path = d / name
        if not path.exists():
            continue
        found = tempo_asks._decisions(path, tempo_asks.GATES[name])
        critical, judged = _verdict(path, state)
        out[name] = {"critical": critical, "judged": judged and found is not None,
                     "open": list(dict.fromkeys(x[0] for x in found or []))}
    return out


# ---------- config and git ----------

def _config(repo):
    return json.loads(tempo_procs.cfg(_need(repo), "resolve", "--format", "json"))["config"]


def _limits(config):
    limits = (config or {}).get("limits") or {}

    def typed(key, kind):
        return limits[key] if type(limits.get(key)) is kind else None

    return {"max_parallel_builders": typed("max_parallel_builders", int), "order_check": typed("order_check", bool),
            **{k: typed(k, int) for k in ("review_rounds", "narrow_fix_lines", "qa_rounds", "ci_rounds")}}


def _keep_out(config):
    worktree = _need(config).get("worktree") or {}
    return [p.strip().strip("/") for p in (worktree.get("link") or []) + (worktree.get("copy") or []) if p.strip("/ ")]


def _sync_due(d, state):
    """start_sync_missing: the refusal the move to BUILD would meet. A config it cannot read gives None there, and its
    warning is for a command that goes on, not for this reader."""
    with contextlib.redirect_stderr(io.StringIO()):
        return tempo_state.start_sync_missing(d, state, "BUILD", state.get("mode", "FULL")) is not None


def _git(repo, *args, ok=(0,)):
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], stdin=subprocess.DEVNULL,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                       env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if r.returncode not in ok:
        raise Unparsed(r.stderr)
    return r


def _commit(repo, ref):
    """The hash of the commit `ref` names, "" when there is none."""
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok=(0, 1)).stdout.strip()


def _in(path, files):
    """Whether the paths of an order's IN cover the file."""
    return any(tempo_spec_slice.meet(pattern, path) for x in files for pattern in tempo_spec_slice.covers(x))


def _local_ids(repo, task, start, head):
    """Each added file name, and each added line, that holds an id that means nothing outside this machine."""
    words = [r"\b(?:WO|ESC)-\d+\b", r"\.tempo/"]
    if re.fullmatch(r"T-\d+", task):
        words.append(rf"\b{task}\b")
    local = re.compile("|".join(words), re.I)
    plain = ["--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"]
    added = _git(repo, "diff", *plain, "--name-only", "--diff-filter=A", "-z", start, head).stdout.split("\0")
    out = [p for p in added if p and local.search(p)]
    path, at, hunk = "", 0, False
    for line in _git(repo, "diff", *plain, "-U0", "--src-prefix=a/", "--dst-prefix=b/", start, head).stdout.split("\n"):
        if line.startswith("diff --git "):
            hunk = False
        elif not hunk and line.startswith("+++ "):
            path = line[6:].split("\t")[0]
        elif line.startswith("@@"):
            at, hunk = int(re.search(r"\+(\d+)", line).group(1)), True
        elif hunk and line.startswith("+"):
            if local.search(line[1:]):
                out.append(f"{path}:{at}: {line[1:].strip()}")
            at += 1
    return out


def _git_facts(d, state, repo, orders, keep_out):
    _git(_need(repo), "rev-parse", "--git-dir")
    branch = state.get("task_branch")
    task_head = _commit(repo, f"refs/heads/{branch}") if branch else None
    base = task_head
    if not base and state.get("flow") == "BUG":  # before the task branch is made, orders start from the repro commit
        commit = (guard(lambda: _repro(d)) or {}).get("commit")
        base = commit and _commit(repo, commit.split()[0])
    base = base or state.get("base_commit")
    out = {}
    for key, order in (state.get("work_orders") or {}).items():
        head = order.get("branch") and _commit(repo, f"refs/heads/{order['branch']}")
        if not head:
            continue
        start = _git(repo, "merge-base", _need(base), head).stdout.strip()
        in_task = bool(task_head) and not _git(repo, "merge-base", "--is-ancestor", head, task_head,
                                               ok=(0, 1)).returncode
        changed = [p for p in _git(repo, "diff", "--no-renames", "--name-only", "-z", start, head).stdout.split("\0")
                   if p]
        kept = None if keep_out is None else [p for p in changed
                                              if any(p == k or p.startswith(k + "/") for k in keep_out)]
        files = ((orders or {}).get(key) or {}).get("files")
        out[key] = {"head": head, "start": start, "in_task": in_task,
                    "outside": None if files is None else
                    [p for p in changed if not _in(p, files) and p not in (kept or ())],
                    "keep_out": kept,
                    "local_ids": _local_ids(repo, str(state.get("task") or d.name), start, head)}
    return {"task_head": task_head, "orders": out}


# ---------- the later stages ----------

def _ticket(state, d):
    task = str(state.get("task") or d.name)
    own = re.match(r"([A-Z][A-Z0-9_]*-\d+|\d+)(?:-\d+)?$", task)
    if own and not tempo_state.LOCAL_ID.match(task):
        return own.group(1)
    for m in re.finditer(r"(?:#|/issues/)(\d+)|(?<![A-Za-z0-9_-])([A-Z][A-Z0-9_]*-\d+)(?!\w)", state.get("title") or ""):
        key = m.group(1) or m.group(2)
        if not tempo_state.LOCAL_ID.match(key):
            return key
    return ""


def _ship(state, d, repo, config):
    def of_config(read):
        return guard(lambda: read(_need(config)))

    def git_key(key):
        return of_config(lambda c: c["git"].get(key))

    docs = guard(lambda: json.loads(tempo_procs.cfg(_need(repo), "docs", "--format", "json"))) if config else None
    return {
        "tool": of_config(lambda c: c["pr"].get("tool")),
        "draft": of_config(lambda c: c["pr"].get("draft")),
        "qa_comment": of_config(lambda c: c["pr"].get("qa_comment")),
        "fold_fixes": git_key("fold_fixes"),
        "docs_update": guard(lambda: bool(_need(docs).get("update", True))),
        "docs_local": guard(lambda: bool(_need(docs).get("home_local"))),
        "docs_home": guard(lambda: str(_need(docs).get("home_abs" if docs.get("home_local") else "home") or "")),
        "delete_merged": git_key("delete_merged_local_branches"),
        "suggest_after": of_config(lambda c: c["distill"].get("suggest_after")),
        "pr_base": of_config(lambda c: c["pr"].get("base") or c["git"].get("base_branch")),
        "wo_pattern": of_config(lambda c: c["git"]["work_order_branch"].replace("{nn}", "*")),
        "repro_pattern": git_key("repro_branch"),
        "ticket": guard(lambda: _ticket(state, d)),
    }


def _task_head(state, repo):
    """The head of the task branch, "" when there is no such branch."""
    _git(_need(repo), "rev-parse", "--git-dir")
    branch = state.get("task_branch")
    return _commit(repo, f"refs/heads/{branch}") if branch else ""


def _base(state, repo, head):
    return _git(_need(repo), "merge-base", _need(state.get("base_commit")), _need(head or None)).stdout.strip()


def _lines(repo, start, end):
    """Added and removed lines of start..end; a binary file counts none."""
    out = _git(repo, "diff", "--numstat", "--no-ext-diff", "--no-textconv", start, end).stdout
    return sum(int(n) for line in out.splitlines() for n in line.split("\t")[:2] if n.isdigit())


def _positions(events):
    """{review file name: position of the newest `agent start` that writes it}."""
    return {f"{name}.md": i for i, e in enumerate(events)
            if e.get("ev") == "agent" and e.get("action") == "start" and (name := tempo_state.review_name(e))}


def _raw(d, tag):
    """{lens: path} of the raw files of the round that are there."""
    return {lens: p for lens in tempo_state.LENSES if (p := d / "review" / f"{lens}-{tag}.md").is_file()}


def _high_check(d, tag):
    import tempo_findings  # only here: no other fact reads a raw file
    raw = _raw(d, tag)
    found, unread = [], []
    for lens, path in raw.items():
        try:
            found += tempo_findings.candidates(path, lens.upper())
        except (tempo_findings.Fail, OSError, ValueError):
            unread.append(path.name)

    def unverified():
        seen = tempo_findings.verdicts(d, tag, raw.values())
        return sum(c["severity"] == "HIGH" and c["id"] not in seen for c in found)

    return {"open": guard(unverified), "unread": unread}


def _prev_head(d, n):
    text = _text(d / f"findings-r{n - 1}.md")
    return "" if text is None else _find(tempo_state.DIFF_LINE.pattern, _need(_section(text, 1))).group(2)


def _review(state, d, repo, head, events):
    n = state["counters"]["review"]
    depth = tempo_state.depth_of(d, state)
    base = guard(lambda: _base(state, repo, head))
    prev = guard(lambda: _prev_head(d, n))

    def sensitive(start):
        if int(state.get("flow_rules") or 1) < 2 or depth == "SLICE":
            return ""  # as the review audit has it
        return tempo_state.sensitive_in(_need(repo), _need(start), _need(head or None))

    full = guard(lambda: sensitive(base))
    narrow = guard(lambda: "" if _need(prev) == "" else sensitive(prev))
    positions = None if events is None else guard(lambda: _positions(events))
    return {
        "depth": depth,
        "lenses": {"full": None if full is None else guard(lambda: tempo_state.owed_full(d, state, bool(full))[1]),
                   "narrow": None if narrow is None else
                   guard(lambda: tempo_state.owed_narrow(d, state, n - 1, narrow))},
        "sensitive": {"full": full, "narrow": narrow},
        "diff_lines": guard(lambda: _lines(repo, _need(base), head)),
        "prev_head": prev,
        "fix_lines": guard(lambda: 0 if _need(prev) == "" else _lines(repo, prev, _need(head or None))),
        "raw": guard(lambda: {p.name: _need(positions).get(p.name) for p in _raw(d, f"r{n}").values()}),
        "check": guard(lambda: _high_check(d, f"r{n}")),
        "unreviewed": guard(lambda: tempo_state.review_audit(d, state, _need(head or None), _need(repo), False)[2]),
    }


def _numbered_in(d, pattern):
    """[(number, path)] of the files of the folder `d` that `pattern` names, the lowest number first."""
    if not d.exists():
        return []
    return sorted((int(m.group(1)), p) for p in d.iterdir() if (m := re.fullmatch(pattern, p.name)))


def _blocks(text):
    """(severity, blocking, problem) of each confirmed finding."""
    for block in re.split(r"^###\s+", _need(_section(text, 2)), flags=re.M)[1:]:
        severity = _find(r"^F-\d+:\s*(HIGH|MEDIUM|LOW)\b", block.splitlines()[0]).group(1)
        blocking = _find(r"^\s*-\s*Blocking:\s*(yes|no)\b", block).group(1) == "yes"
        problem = re.search(r"^\s*-\s*Problem:\s*(.*)$", block, re.M)
        yield severity, blocking, problem.group(1) if problem else ""


def _high_files(d, repo, head):
    """The findings files of this folder but findings-r<N>.md that tempo_audit.high_open names, the oldest first; None
    when the open HIGH stands only in a slice's folder, which no log of this task can hand out."""
    import tempo_audit  # only here: it imports the checkers
    left = tempo_audit.high_open(argparse.Namespace(d=d, repo=_need(repo), head=_need(head or None), accepts=()))
    own = {p for _, p in left if p.parent == d}
    if left and not own:
        return None
    return [p.name for p in sorted(own, key=lambda p: (p.stat().st_mtime, p.name))
            if not re.fullmatch(r"findings-r\d+\.md", p.name)]


def _extra(state, d, repo, head, events):
    k = state["counters"]["qa"]
    while (d / f"findings-qa-{k}.md").exists():
        k += 1
    positions = None if events is None else guard(lambda: _positions(events))
    found = _numbered_in(d, r"findings-qa-(\d+)\.md")
    text = found[-1][1].read_text(encoding="utf-8") if found else None
    return {
        "round": k,
        "raw": guard(lambda: {p.name: _need(positions).get(p.name) for p in _raw(d, f"qa{k}").values()}),
        "file": found[-1][1].name if found else "",
        "head": guard(lambda: "" if text is None else
                      _find(tempo_state.DIFF_LINE.pattern, _need(_section(text, 1))).group(2)),
        "high": guard(lambda: 0 if text is None else sum(x[0] == "HIGH" for x in _blocks(text))),
        "open": guard(lambda: _high_check(d, f"qa{k}")["open"]),
        "high_files": guard(lambda: _high_files(d, repo, head)),
    }


def _newest_findings(d):
    found = _numbered_in(d, r"findings-r(\d+)\.md")
    if not found:
        return {}
    number, path = found[-1]
    text = path.read_text(encoding="utf-8")
    result = _need(_section(text, 6))
    blocks = list(_blocks(text))
    head = re.search(tempo_state.DIFF_LINE.pattern, _need(_section(text, 1)), re.M)
    aside = [x for x in _bullets(_section(text, 5) or "") if x.startswith("SET ASIDE")]
    rulings = [re.search(r"\bRuling:\s*(.*)$", x) for x in aside]
    return {"round": number, "file": path.name, "head": head.group(2) if head else "",
            "result": _find(r"^[-*\s]*(PASS|FAIL)\b", result).group(1),
            "blocking": sum(b for _, b, _ in blocks), "high": sum(s == "HIGH" for s, _, _ in blocks),
            "introduced": sum(b and bool(re.search(r"\bINTRODUCED BY\b", p)) for _, b, p in blocks),
            "reading": sum(b and bool(re.match(r"\W*READING\b", p)) for _, b, p in blocks),
            "set_aside": [{"line": x, "ruling": m.group(1).strip() if m else ""} for x, m in zip(aside, rulings)]}


def _kind(line):
    if line.partition("Observed:")[2].strip().startswith("not checked by the script"):
        return "LEFT"
    named = (k for k in ("FLAKY", "MOCKED", "KNOWN-LIMIT", "MISSING-SOURCE") if re.search(rf"\b{k}\b", line))
    return next(named, "ENVIRONMENT")


def _time(event):
    """When an event was stored, in epoch seconds. ValueError or KeyError when it holds no time with an offset."""
    when = dt.datetime.fromisoformat(event["at"])
    if when.tzinfo is None:
        raise ValueError("a time with no offset")
    return when.timestamp()


def _written_by(events, name, at):
    """The position of the run that wrote the file `name` of file time `at`: of the runs whose output it is, the newest
    that started at or before `at`, its end, or its start while it runs; -1 without one, and when a run of the criteria
    script is later than that end and at or before `at`: the script wrote the file then. ValueError or KeyError on a
    start event or a criteria run with no time that can be read."""
    position, ended = -1, None
    for run in runs_of(events):
        if str(run["output"] or "").replace("\\", "/").rpartition("/")[2] != name:
            continue
        if _time(events[run["position"]]) <= at:
            position, ended = run["position"] if run["end"] is None else run["end"], run["end"]
    if ended is not None and any(e.get("ev") == "run" and e.get("label") == "criteria" and _time(e) <= at
                                 for e in events[ended + 1:]):
        return -1
    return position


def _written_at(events, at):
    """The position of the newest event at or before `at`, -1 without one. ValueError or KeyError on an event with no time
    that can be read."""
    position = -1
    for i, e in enumerate(events):
        if _time(e) <= at:
            position = i
    return position


def _accepted(d, repo, head):
    """Whether check 3 is accepted at the tree of `head`, as tempo_audit.check_qa reads it."""
    import tempo_audit
    tree = _git(_need(repo), "rev-parse", f"{_need(head or None)}^{{tree}}").stdout.strip()
    return any(tree.startswith(h) for h in tempo_audit.accepted(argparse.Namespace(d=d, accepts=()), "3") if h)


def _qa(d, repo, head, events):
    import tempo_audit  # only here: it imports the checkers, and only these facts need them
    found = _numbered_in(d, r"qa-r(\d+)\.md")
    if not found:
        return {}
    number, path = found[-1]
    text = path.read_text(encoding="utf-8")
    rows = [(m.group(1), m.group(2), line) for line in _bullets(_need(_section(text, 3)))
            if (m := re.match(r"((?:AC|DW)-\d+):\s+(PASS|FAIL|BLOCKED|STAGE|NOT BUILT)\b", line))]

    def holds():
        t = argparse.Namespace(d=d, repo=_need(repo), head=_need(head or None), cfg=None, joint=False)
        try:
            tempo_audit.held(t, path, text)
        except tempo_audit.Wrong:
            return False
        return True

    at = path.stat().st_mtime
    return {"file": path.name, "at": at,
            "position": None if events is None else guard(lambda: _written_by(events, path.name, at)),
            "written": None if events is None else guard(lambda: _written_at(events, at)),
            "accepted": guard(lambda: _accepted(d, repo, head)), "round": number, "head": tempo_audit.qa_head(text) or "",
            "result": _find(r"^[-*\s]*(PASS|FAIL)\b", _need(_section(text, 6))).group(1),
            "failed": [tag for tag, said, _ in rows if said == "FAIL"],
            "blocked": [{"tag": tag, "kind": _kind(line)} for tag, said, line in rows if said == "BLOCKED"],
            "notes": [x for x in _bullets(_section(text, 7) or "") if not _nil(x)],
            "holds": guard(holds)}


def _criteria(d):
    import tempo_audit
    tags, none = tempo_audit.criteria(d)
    return {"live": len(tags - none), "none": len(none)}


def _docs_checks(d):
    return {p.name: bool(re.search(r"^APPLIED: \S+\s*\Z", p.read_text(encoding="utf-8"), re.M))
            for p in sorted((d / "review").glob("docs-delivery-*.md"))}


def _pr_md(d, repo, head):
    path = d / "pr.md"
    if not path.exists():
        return {}

    def high_open():
        import tempo_audit
        return len(tempo_audit.high_open(
            argparse.Namespace(d=d, repo=_need(repo), head=_need(head or None), accepts=())))

    return {"at": path.stat().st_mtime, "high_open": guard(high_open)}


def _ci_waited(events, after):
    return any(e.get("ev") == "log" and e.get("stage") == "CI-WAIT" for e in events[after + 1:])


def _bumps(state, d, events):
    def newest(counter):
        for i in range(len(events) - 1, -1, -1):
            e = events[i]
            if e.get("ev") != "bump" or e.get("counter") != counter:
                continue
            if "refused" in e:
                return {"count": e.get("count"), "refused": e["refused"], "position": i}
            count = state["counters"].get(counter, 0)
            closed = (d / f"findings-r{count}.md").exists() if counter == "review" else _ci_waited(events, i)
            return {"count": count, "refused": 0, "position": i} if closed else None
        return {}

    return {counter: guard(lambda: newest(counter)) for counter in ("review", "ci")}


def _seen(d, events):
    """What the watch had said in `events`, those before the `bump` of a CI round."""
    at, verdicts, pushed, closed = judged_of(events), {}, "", -1
    for code, position in sorted(at.items(), key=lambda x: x[1]):
        name, _, subject = str(code).partition(":")
        if name == "ci-verdict":
            number, _, head = subject.partition("@")
            verdicts[int(number)] = {"head": head, "verdict": events[position].get("choice"), "position": position}
        elif name == "pushed":
            pushed = subject
        elif name == "ci-round":
            closed = position
    stuck = decided_of(events, _kind_of(d)).get("CI-STUCK")
    return {"verdicts": verdicts, "pushed": pushed, "since": max(closed, stuck["position"] if stuck else -1)}


def _ci(d, events):
    open_, unknown = {}, False
    for i, e in enumerate(events):
        if e.get("ev") == "bump" and e.get("counter") == "ci":
            if "refused" not in e:  # an older TEMPO: its round number cannot be told
                unknown = unknown or not _ci_waited(events, i)
            elif not e["refused"] and not open_:
                open_ = {"number": e["count"], "position": i}
        elif e.get("ev") == "judge" and str(e.get("code")).startswith("ci-round:"):
            unknown = False
            if open_ and e["code"] == f"ci-round:{open_['number']}":
                open_ = {}
    if not open_:
        return {"open": None if unknown else {}, "files": None if unknown else []}
    n = open_["number"]
    open_["seen"] = guard(lambda: _seen(d, events[:open_["position"]]))
    files = [d / "ci" / f"round-{n}.md", d / f"findings-ci-{n}.md", d / f"findings-ci-{n}-review.md",
             *(d / "review").glob(f"*-ci{n}.md")]
    return {"open": open_, "files": sorted(p.relative_to(d).as_posix() for p in files if p.is_file())}


def _prs(state):
    return [{"number": e.get("number"), "url": e.get("url"), "state": e.get("state") or "OPEN"}
            for e in state.get("prs") or []]


def _subjects(state, repo, head):
    start = _base(state, repo, head)
    return any(x.startswith("fixup!") for x in _git(repo, "log", "--format=%s", f"{start}..{head}").stdout.splitlines())


def _parent_watch(state, d):
    if not state.get("parent"):
        return ""
    path = Path(state["parent"])
    if not path.is_absolute() and not tempo_state.is_task(path):
        path = d.parent.parent / path  # from the checkout, as the review audit resolves it
    parent = _need(tempo_state.read(path))
    if int(parent.get("flow_rules") or 1) < 3:
        return None
    return ((parent.get("judgements") or {}).get("children-watch") or {}).get("choice", "")


def _late_facts(state, d, repo, events):
    """The facts that the stage rules of REVIEW, QA, SHIP and CI-WAIT read, None each at another stage."""
    late = state.get("stage") in LATE_STAGES
    head = guard(lambda: _task_head(state, repo)) if late else None

    def read(fact):
        return guard(fact) if late else None

    def of_events(fact):
        return None if events is None else read(fact)

    return {
        "review": read(lambda: _review(state, d, repo, head, events)),
        "extra": read(lambda: _extra(state, d, repo, head, events)),
        "bumps": of_events(lambda: _bumps(state, d, events)),
        "findings": read(lambda: _newest_findings(d)),
        "qa": read(lambda: _qa(d, repo, head, events)),
        "criteria": read(lambda: _criteria(d)),
        "docs_checks": read(lambda: _docs_checks(d)),
        "pr_md": read(lambda: _pr_md(d, repo, head)),
        "prs": read(lambda: _prs(state)),
        "ci": of_events(lambda: _ci(d, events)),
        "subjects": read(lambda: _subjects(state, repo, head)),
        "parent_watch": read(lambda: _parent_watch(state, d)),
    }


def gather(state, d):
    """The facts of the task in `d`, whose stored state is `state`."""
    d = Path(d).resolve()
    repo = d.parent.parent if d.parent.name == ".tempo" else None
    config = guard(lambda: _config(repo)) if state.get("stage") in CONFIG_STAGES else None
    events = guard(lambda: _events(d))

    def task_head():
        return _task_head(state, repo)

    orders = guard(lambda: _orders(d))
    integration = guard(lambda: _integration(d))

    def of_events(read):
        return None if events is None else guard(lambda: read(events))

    return {
        "files": guard(lambda: _files(d)),
        "card": guard(lambda: _card(d)),
        "repro": guard(lambda: _repro(d)),
        "spec": guard(lambda: _spec(d)),
        "split": guard(lambda: _split(d)),
        "orders": orders,
        "reports": guard(lambda: _reports(d)),
        "precheck": guard(lambda: _precheck(d)),
        "order_checks": guard(lambda: _order_checks(d)),
        "decided": of_events(lambda ev: decided_of(ev, _kind_of(d))),
        "judged": of_events(judged_of),
        "open_stop": guard(lambda: _open_stop(d, state, _moved_events(d) if events is None else events)),
        "gates": guard(lambda: _gates(d, state)),
        "runs": of_events(runs_of),
        "log": of_events(log_of),
        "holds": of_events(holds_of),
        "fix_round": {} if state.get("stage") != "BUILD" else
        of_events(lambda ev: _with_files(d, fix_round_of(state, ev, _orders_of(d, integration, state, ev, repo,
                                                                             task_head)), repo, task_head)),
        "limits": _limits(config),
        "git": guard(lambda: _git_facts(d, state, repo, orders, guard(lambda: _keep_out(config)))),
        "integration": integration,
        "integrate_run": of_events(_integrate_run),
        "sync_due": guard(lambda: _sync_due(d, state)),
        "ship": _ship(state, d, repo, config) if state.get("stage") in LATE_STAGES else dict.fromkeys(SHIP_KEYS),
        **_late_facts(state, d, repo, events),
        "names": {"repo": repo.as_posix() if repo else None, "base_branch": state.get("base_branch"),
                  "task_branch": state.get("task_branch"),
                  "worktree_root": guard(lambda: config["git"]["worktree_root"]),
                  "cfg": guard(lambda: shlex.join([*tempo_procs.config_python(), tempo_procs.CONFIG.as_posix()]))},
    }
