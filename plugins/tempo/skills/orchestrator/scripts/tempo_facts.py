"""TEMPO facts: what the engine's stage rules read about a task besides its state. It reads and writes nothing:
artifacts in the task folder, git refs (GIT_OPTIONAL_LOCKS=0, never a fetch), the events of the store and, at SPEC,
HANDOFF, BUILD and INTEGRATE, the config.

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
fix_round      {source, file, position, orders: {WO-nn: {small, what: [line]}} or None} while BUILD was entered from a
               failed INTEGRATE, REVIEW or QA, or from a reopened task
limits         {max_parallel_builders, order_check}
git            {task_head ("" without the branch, None without a name),
                orders: {WO-nn: {head, start, in_task, outside, keep_out, local_ids}}}
integration    {file, result, head, returned, at}: the newest of integration.md and integration-docs-<n>.md; head from
               its `- Head:` line, else from its runs, "" with neither or with a run of another commit; at: the file time
integrate_run  {id, status: "running", "ended" or "dead", position, started}: the newest run labelled integrate;
               started: when its opts.json says it did (epoch seconds, as `at`), None once that is gone
sync_due       whether a move to BUILD would be refused now for the ticket's start sync
names          {repo, base_branch, task_branch, worktree_root, cfg}
"""
import contextlib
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

CONFIG_STAGES = ("SPEC", "HANDOFF", "BUILD", "INTEGRATE")
FIX_SOURCES = ("INTEGRATE", "REVIEW", "QA")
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


def _findings(text, d):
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
        add(owner, severity == "MEDIUM" and bool(kind) and kind.group(1) == "LOCAL"
            and not re.match(r"\W*READING\b", problem), f"{head} · {problem}")
    for line in _bullets(_section(text, 5) or ""):
        if re.search(r"Ruling:\s*UNDO\b", line):
            add(_owner_of(line, d), True, line)
    return out or None


def _orders_of(d, integration):
    def orders_of(source, artifact):
        if source == "INTEGRATE":
            name = (integration or {}).get("file") or Path(artifact or "").name
            return name, guard(lambda: _returned(integration))
        name = Path(artifact or "").name

        def read():
            text = Path(tempo_say.in_task(artifact, d.as_posix())).read_text(encoding="utf-8")
            return _failed(text) if source == "QA" else _findings(text, d)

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


# ---------- config and git ----------

def _config(repo):
    return json.loads(tempo_procs.cfg(_need(repo), "resolve", "--format", "json"))["config"]


def _limits(config):
    limits = (config or {}).get("limits") or {}
    builders, check = limits.get("max_parallel_builders"), limits.get("order_check")
    return {"max_parallel_builders": builders if type(builders) is int else None,
            "order_check": check if type(check) is bool else None}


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


def gather(state, d):
    """The facts of the task in `d`, whose stored state is `state`."""
    d = Path(d).resolve()
    repo = d.parent.parent if d.parent.name == ".tempo" else None
    config = guard(lambda: _config(repo)) if state.get("stage") in CONFIG_STAGES else None
    events = guard(lambda: _events(d))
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
        "runs": of_events(runs_of),
        "log": of_events(log_of),
        "holds": of_events(holds_of),
        "fix_round": {} if state.get("stage") != "BUILD" else
        of_events(lambda ev: fix_round_of(state, ev, _orders_of(d, integration))),
        "limits": _limits(config),
        "git": guard(lambda: _git_facts(d, state, repo, orders, guard(lambda: _keep_out(config)))),
        "integration": integration,
        "integrate_run": of_events(_integrate_run),
        "sync_due": guard(lambda: _sync_due(d, state)),
        "names": {"repo": repo.as_posix() if repo else None, "base_branch": state.get("base_branch"),
                  "task_branch": state.get("task_branch"),
                  "worktree_root": guard(lambda: config["git"]["worktree_root"]),
                  "cfg": guard(lambda: shlex.join([*tempo_procs.config_python(), tempo_procs.CONFIG.as_posix()]))},
    }
