"""TEMPO flow, plan stages: the stage rules from TRIAGE to HANDOFF and the fast lane (docs/tempo-engine-design.md).

It does no input or output and imports only tempo_say. STAGES: {stage: decide(state, facts) -> (action, do, then,
why)}. `facts` is what tempo_facts.gather gives, plus `dir`, `label`, `claimed`, `scripts`, `skill`, `held` and
`ready`. Each step is one function that answers, or gives None when it is not owed; the first that answers wins. A fact
that is None gives `READ unplaced`, never a step past it. NEEDS: the facts a stage always reads. RULES: the ledger rows.
fast_steps(state, facts): the lines a READ answer of REVIEW or QA gets while the fast lane is on.

A DO line that starts with a command is that command alone, so it can be run as printed.
"""
import re
import shlex
from pathlib import PurePosixPath

from tempo_say import architect_runs, in_task, one, plan_checks, rules, script, state_cmd, to_lane_m, unplaced

q = shlex.quote

BRIEFED = ("triage", "scout", "investigator", "reproducer", "architect")  # given the brief (orchestrator 1.0.11.3)


class Unknown(Exception):
    """A fact that a step needs is unknown; args name it."""


def fact(facts, name):
    value = facts.get(name)
    if value is None:
        raise Unknown(name)
    return value


def known(holder, name, label=None):
    value = holder.get(name)
    if not value:
        raise Unknown(label or name)
    return value


def cfg_and_repo(facts):
    names = fact(facts, "names")
    return known(names, "cfg", "names.cfg"), known(names, "repo", "names.repo")


# ---------- the parts of an answer ----------

def cmd(facts, verb, *words):
    """A tempo_state.py command on the task folder."""
    return state_cmd(facts, verb, q(facts["dir"]), *words)


def judge(facts, code, choices):
    return cmd(facts, "judge", code, q(f"<{'|'.join(choices)}>"), "--why", q("<reason>"))


def log(facts, stage, artifact, to):
    return cmd(facts, "log", stage, q(artifact), "PASS", "--to", to)


def check(facts, name):
    checker = PurePosixPath(facts["skill"]).parent / "document-standard" / "scripts" / "check_doc.py"
    return f"python3 {q(str(checker))} {q(facts['dir'] + '/' + name)}"


def ref(facts, name, rule=""):
    return f"{facts['skill']}/references/{name}" + (f" {rule}" if rule else "")


def make(facts, role, label, output, mode=None, inputs=(), fields=(), again=False):
    """The tempo_prompt.py call of one agent. `inputs`: names in the task folder, or absolute paths."""
    words = [script(facts, "tempo_prompt.py"), "make", q(facts["dir"]), "--role", role]
    words += ["--mode", mode] if mode else []
    words += ["--label", label, "--output", q(output)]
    for path in inputs:
        words += ["--input", q(path if path.startswith("/") else f"{facts['dir']}/{path}")]
    if role in BRIEFED and facts.get("brief"):  # the state's brief.md is an absolute path, as this machine writes it
        words += ["--input", q(one(facts["brief"])), "--input", q(f"{facts['dir']}/brief-check.txt")]
    for name, value in fields:
        words += ["--field", q(f"{name}={one(value)}")]
    return " ".join(words + (["--again"] if again else []))


def common(facts):
    """[the command that sets the shared facts] before the task's first agent, else []."""
    if "prompts/common.json" in fact(facts, "files"):
        return []
    cfg, repo = cfg_and_repo(facts)
    sets = " ".join(f"--set {q(x)}" for x in ("language=<language>", "docs line=<the docs line>",
                                              "docs files=<docs.txt, or NIL>"))
    return [f"{script(facts, 'tempo_prompt.py')} common {q(facts['dir'])} --cfg {q(cfg)} --repo {q(repo)} {sets}",
            "its `NOT SET:` line names the facts that are left: set each with another --set on the same command"]


def agents(facts, step, why, calls, labels, notes=()):
    """The answer that starts agents: a prompt each, then one `agent start` for all."""
    start = " ".join(q(f"{label}=<agent id>") for label in labels)
    do = [*notes, *common(facts), *calls, cmd(facts, "agent", "start", start),
          f"give the Agent tool each `SEND:` line, and start the stall watcher ({ref(facts, 'after-stage.md', '2.7.0')})"]
    then = f"when each replies: {cmd(facts, 'agent', 'done', q('<agent id>'))}, then ask again"
    return f"AGENT {step}", do, then, why


def runs_of(facts, label=None, output=None):
    """The runs whose label starts with `label`, or whose output ends with `output`, in event order."""
    return [r for r in fact(facts, "runs")
            if label and str(r.get("label") or "").startswith(label)
            or output and f"/{r.get('output') or ''}".endswith(f"/{output}")]


def newest(runs):
    return max((r["position"] for r in runs), default=None)


def answered(facts, kind, after=None):
    """The newest answer or accept of a stop, when it is later than the position `after`; else None."""
    got = fact(facts, "decided").get(kind)
    return got if got and (after is None or got["position"] > after) else None


def explaining(state):
    return bool(state.get("explain")) and (state.get("mode") or "FULL") == "FULL"


def lane_of(state):
    return known(state, "lane")


def feature(state):
    return state.get("flow") == "FEATURE"


def wait_for(facts, step, name, why, do):
    then = f"{cmd(facts, 'wait', q(name))}, send the question, then end the turn"
    return f"ASK {step}", do, then, why


# ---------- TRIAGE ----------

def ticket_sync(state, facts):
    if state.get("parent") or not fact(facts, "sync_due"):
        return None
    cfg, repo = cfg_and_repo(facts)
    do = [f"{cfg} sync start --repo {q(repo)} --text {q(one(state.get('title') or ''))} --task {q(facts['dir'])}",
          f"show what it printed, then keep the ticket snapshot ({ref(facts, 'start.md', '1.9.2')})"]
    then = f"`--task` records it ({cmd(facts, 'synced', 'start')} only if it did not)"
    return "RUN ticket-sync", do, then, "the ticket's start sync is due and not recorded"


def _by_the_brief(state, facts, document):
    """What the session does itself when it writes `document` in a run from a brief."""
    return (f"a run from a brief ({one(state['brief'])}): write the {document} by triage-rubric 2.13, so what a "
            f"`SETTLED:` line of {facts['dir']}/brief-check.txt holds is not asked ({ref(facts, 'brief.md', '1.0.11.4')})")


def fit(state, facts):
    """The fast lane: the session writes the Task Card itself and judges whether the request fits."""
    if not state.get("fast"):
        return None
    to = "REPRODUCE" if state.get("flow") == "BUG" else "HANDOFF"
    do = [f"write {facts['dir']}/task.md from its template, `Issued by: orchestrator`; when it is there, check it "
          f"({ref(facts, 'fast-lane.md', '3.1.1 step 1')}); call no agent for it",
          check(facts, "task.md"),
          f"judge the fit by the conditions of {ref(facts, 'fast-lane.md', '3.1.1 step 1')}"]
    if state.get("brief"):
        do.insert(0, _by_the_brief(state, facts, "Task Card"))
    if not fact(facts, "card"):
        do.append(f"when the Type you write is not the stored flow ({one(state.get('flow'))}), run `set --flow` with it "
                  "first, then ask again")
    if state.get("flow") == "FEATURE":
        repo = known(fact(facts, "names"), "repo", "names.repo")
        do.insert(len(do) - 2, f"{script(facts, 'tempo_search.py')} {q(facts['dir'])} --repo {q(repo)} --ref "
                     f"{q(known(state, 'base_commit'))}")
    then = (f"fits: {cmd(facts, 'set', '--lane S')}, then {log(facts, 'TRIAGE', 'task.md', to)}. Does not fit, or in "
            f"doubt: {cmd(facts, 'set', '--fast off')}")
    return "JUDGE fit", do, then, "the fast lane is on and the fit is not recorded"


def _questions(facts):
    """(questions, NEEDS-JORGE ones, COSTLY ones, the others) of the Task Card."""
    all_ = fact(facts, "card").get("questions") or []
    needs = [x for x in all_ if "NEEDS-JORGE" in x]
    costly = [x for x in all_ if "COSTLY" in x and x not in needs]
    return all_, needs, costly, [x for x in all_ if x not in needs and x not in costly]


def _clarify(state, facts):
    """(the newest triage run, the answer or accept later than it, whether NEEDS-JORGE lines still wait for Jorge)."""
    last = newest(runs_of(facts, label="triage", output="task.md"))
    got = answered(facts, "GATE-CLARIFY", last)
    needs = _questions(facts)[1]
    waits = bool(state.get("autopilot") and needs and not (got and got["by"] == "jorge"))
    return last, got, waits


def _accept_owed(state, facts):
    """The questions autopilot accepts that have no decide yet since the newest triage run."""
    if not state.get("autopilot") or not fact(facts, "card"):
        return []
    _, got, _ = _clarify(state, facts)
    others = _questions(facts)[3]
    if not got:
        return others
    if got["by"] == "jorge":
        return []
    done = {one(x.get("question") or "") for x in state.get("decisions") or []
            if str(x.get("kind")).upper() == "GATE-CLARIFY"}
    return [x for x in others if one(x) not in done]


def _slice(state, facts):
    """The <n> of a slice's `-s<n>`, read from its task id, folder or task branch; "" for any other task. A workspace
    child has a parent too, so the parent alone says nothing."""
    if not state.get("parent"):
        return ""
    for name in (state.get("task"), PurePosixPath(facts["dir"]).name, state.get("task_branch")):
        found = re.search(r"-s(\d+)$", name or "")
        if found:
            return found[1]
    return ""


def slice_build(state, facts):
    n = _slice(state, facts)
    if not n:
        return None
    parent = in_task(state["parent"], facts["dir"])
    build = cmd(facts, "set", "--lane", q("<S|M|L>"), "--stage BUILD")
    do = [f"read the slice's size in the `### S-{n}` line of {parent}/plan.md: a slice has no triage "
          f"({ref(facts, 'split-tasks.md', '9.3')})", build]
    return "RUN slice-build", do, build, "a slice of a split task goes straight to BUILD"


def child_lane(state, facts):
    """A workspace child with no lane, Task Card or triage run yet: the parent's plan sized it."""
    if not state.get("parent") or state.get("lane") or fact(facts, "card") \
            or runs_of(facts, label="triage", output="task.md"):
        return None
    parent = in_task(state["parent"], facts["dir"])
    do = [f"read this task's slice size in {parent}/plan.md and the open decisions of its §7 for it "
          f"({ref(facts, 'workspaces.md', '6.6.4')})",
          "size L, or an open decision: triage's request is the slice line, and it also gets the parent's plan.md and "
          "task.md"]
    small = cmd(facts, "set", "--lane", q("<S|M>"), "--stage HANDOFF")
    large = cmd(facts, "set", "--lane", q("<the slice size>"))
    then = f"size S or M with no open decision: {small}. Size L, or an open decision: {large}, then ask again"
    return "RUN child-lane", do, then, "a workspace child is sized by its parent's plan, and no lane is stored"


def triage_agent(state, facts):
    card = fact(facts, "card")
    rewrite = bool(card.get("fast_author"))
    if card and not rewrite:
        _, got, waits = _clarify(state, facts)
        asked, _, costly, _ = _questions(facts)
        only_costly = state.get("autopilot") and asked and len(costly) == len(asked)
        if not (got and not waits or only_costly) or _accept_owed(state, facts):
            return None
    again = bool(card) and not rewrite
    inputs = ["task.md"] if card else []
    override = state.get("lane") if state.get("keep_lane") else None
    answers = "<each answer of Jorge and each recommendation autopilot took, with its Q-n>"
    fields = [("answers", answers)] if again else [("request", "<Jorge's request, verbatim>"),
                               ("flow hint", "bug" if state.get("flow") == "BUG" else "feature"),
                               ("lane override", override or "<the lane of --lane or --quick in the request, or NIL>"),
                               ("sources", "<the FOUND and MISSING lines, or NIL>"),
                               ("ticket", "<the ticket body, or NIL>"),
                               ("autopilot", "ON" if state.get("autopilot") else "OFF")]
    if state.get("parent"):  # 6.6.4.2: a child is triaged from its slice line, with what the parent wrote
        parent = in_task(state["parent"], facts["dir"])
        inputs += [f"{parent}/plan.md", f"{parent}/task.md"]
        fields = [(name, "<the slice line>" if name == "request" else value) for name, value in fields]
    notes = [f"what triage is given, and the ticket ledger: {ref(facts, 'plan.md', '3.1')}"]
    if again:
        notes.append("pass it the answers: Jorge's, and each recommendation autopilot took; a COSTLY question left "
                     "undecided becomes an assumption")
    call = make(facts, "triage", "triage", "task.md", inputs=inputs, fields=fields, again=again)
    why = "an answer is newer than the Task Card" if again else "no Task Card by triage is there"
    return agents(facts, "triage", why, [call], ["triage"], notes)


def clarify_accept(state, facts):
    others = _accept_owed(state, facts)
    if not others:
        return None
    do = [f"one decide per question, with its recommended option ({facts['skill']}/SKILL.md §4.5.2); one it refuses "
          "as critical is Jorge's: end its line in task.md §6 with NEEDS-JORGE"]
    for line in others:
        do.append(cmd(facts, "decide", "GATE-CLARIFY", "--question", q(one(line)), "--choice",
                      q("<the recommended option>"), "--why", q("<its reason>"), "--from", "task.md"))
    return "RUN clarify-accept", do, "each command records itself", "autopilot accepts these questions"


def ask_clarify(state, facts):
    if not fact(facts, "card"):
        return None
    _, got, waits = _clarify(state, facts)
    asked, needs, _, _ = _questions(facts)
    if state.get("autopilot"):
        if not waits:
            return None
        asked = needs
    elif not asked or got:
        return None
    do = [f"write {facts['dir']}/esc-<N>.md (GATE-CLARIFY) and raise it as {facts['skill']}/SKILL.md §4.2 says",
          *[f"question: {one(x)}" for x in asked]]
    return wait_for(facts, "clarify", "esc-<N>.md", "the Task Card asks Jorge a question", do)


def critical_on(state, facts):
    if state.get("critical") or not fact(facts, "card").get("critical"):
        return None
    return ("RUN critical", [cmd(facts, "set", "--critical on")], "the command records itself",
            "the Task Card says Critical: YES")


def flow_step(state, facts):
    """`init` guessed the flow; the Task Card's Type decides it (3.1 Route)."""
    kind = fact(facts, "card").get("type")
    if not kind or kind == state.get("flow"):
        return None
    cfg, repo = cfg_and_repo(facts)
    names = f"{cfg} names --repo {q(repo)} --type {'fix' if kind == 'BUG' else 'feat'} --slug '<the slug of the task>'"
    change = cmd(facts, "set", "--flow", q(kind), "--task-branch", q("<the task_branch it prints>"))
    do = [f"the Task Card says {one(kind)} and the stored flow is {one(state.get('flow'))}; add `--ticket <key>` to "
          "`names` when the task has one, and leave `--task-branch` out when the name does not follow the type",
          names, change]
    return "RUN flow", do, change, "the flow disagrees with the Task Card's Type"


def triage_done(state, facts):
    card = fact(facts, "card")
    kept = state.get("keep_lane") or state.get("parent")  # a child is not sized again
    lane = (state.get("lane") if kept else None) or card.get("lane") or lane_of(state)
    if state.get("flow") == "BUG":
        to = "INVESTIGATE" if card.get("feedback") else "REPRODUCE"
    else:
        to = "HANDOFF" if lane == "S" else "EXPLORE"
    set_lane, move = cmd(facts, "set", "--lane", q(lane)), log(facts, "TRIAGE", "task.md", to)
    do = [check(facts, "task.md"),
          f"a Done-when line set aside by an assumption is a triage error: call triage again with it "
          f"({ref(facts, 'plan.md', '3.1')})",
          set_lane, move]
    return "RUN triage-done", do, f"{set_lane}, then {move}", "the Task Card is complete"


# ---------- EXPLORE ----------

def skip_explore(state, facts):
    if lane_of(state) != "S":
        return None
    move = log(facts, "EXPLORE", "task.md", "HANDOFF")
    return "RUN explore-done", [move], move, "lane S has no Explore"


def search(state, facts):
    files = fact(facts, "files")
    unjudged = (lane_of(state) == "M" and "search" not in (state.get("judgements") or {})
                and not any(x.startswith("explore/") for x in files))
    if "context.md" in files and not unjudged:
        return None
    _, repo = cfg_and_repo(facts)
    do = [f"{script(facts, 'tempo_search.py')} {q(facts['dir'])} --repo {q(repo)} --ref "
          f"{q(known(state, 'base_commit'))}",
          "`SEARCH: THIN` (exit 3) is `thin`, `SEARCH: OK` is `found`"]
    return "RUN search", do, judge(facts, "search", ("found", "thin")), "no search of the code is recorded"


def judge_external(state, facts):
    if "external" in (state.get("judgements") or {}):
        return None
    do = ["does the change call another service or library whose behaviour decides the result (payments, webhooks, "
          f"queues, external APIs), or port existing code ({ref(facts, 'plan.md', '3.2')})?"]
    return "JUDGE external", do, judge(facts, "external", ("yes", "no")), "it decides which scouts the lane owes"


def _lenses(state):
    """The scout lenses the lane owes."""
    said = state.get("judgements") or {}
    external = (said.get("external") or {}).get("choice") == "yes"
    if lane_of(state) == "L":
        return ["CODE-PATHS", "CONSUMED-BEHAVIOUR" if external else "PATTERNS-AND-TESTS"]
    thin = (said.get("search") or {}).get("choice") == "thin"
    return (["CODE-PATHS"] if thin else []) + (["CONSUMED-BEHAVIOUR"] if external else [])


def _starts(facts, lens):
    return len(runs_of(facts, label=f"scout-{lens}", output=f"explore/{lens}.md"))


def _owed(facts, lens):
    return f"explore/{lens}.md" not in fact(facts, "files") and _starts(facts, lens) < 2


def _scouts(facts, lenses, why):
    calls, labels, notes = [], [], [f"what each scout is given: {ref(facts, 'plan.md', '3.2')}"]
    for lens in lenses:
        label = f"scout-{lens}"
        labels.append(label)
        if _starts(facts, lens):
            notes.append(f"{label} ended without its file: start it once more from {facts['dir']}/prompts/{label}.md")
            continue
        inputs = ["task.md"] + [x for x in ["context.md"] if x in fact(facts, "files")]
        fields = [("lens", lens)]
        if lens == "CONSUMED-BEHAVIOUR":
            fields.append(("services", "<the services and code to port that task.md names, with their paths>"))
        calls.append(make(facts, "scout", label, f"explore/{lens}.md", inputs=inputs, fields=fields))
    return agents(facts, "scouts", why, calls, labels, notes)


def scouts(state, facts):
    lenses = [x for x in _lenses(state) if _owed(facts, x)]
    return _scouts(facts, lenses, "the lane owes these lenses") if lenses else None


def explore_done(state, facts):
    missing = [x for x in _lenses(state) if f"explore/{x}.md" not in fact(facts, "files")]
    do = [f"merge the explore/ files into {facts['dir']}/context.md, when there are any "
          f"({ref(facts, 'plan.md', '3.2')})"]
    do += [f"add \"Lens {x} missing: <error>\" to context.md §6 Risks" for x in missing]
    do.append(f"a `MISSING SOURCE:` line of a scout raises MISSING-SOURCE first ({ref(facts, 'after-stage.md', '2.4')})")
    move = log(facts, "EXPLORE", "context.md", "SPEC")
    return "RUN explore-done", [*do, move], move, "every lens the lane owes has run"


# ---------- INVESTIGATE, REPRODUCE, ROOT-CAUSE ----------

def _reproducer(state, facts, mode="BUG", step="reproducer", why="the document of the stage is not there", extra=()):
    files = fact(facts, "files")
    inputs = [x for x in ("task.md", "hypotheses.md", "repro.md") if x in files]
    fields = [("base", state.get("base_commit") or "<base commit>"), ("repro branch", "<the repro branch name>"),
              ("budget", "<hypotheses count and minutes from config>"),
              ("tree", "<the tree to read>")]
    if mode == "BUG" and state.get("stage") == "INVESTIGATE" and "hypotheses.md" not in files:
        plugin = PurePosixPath(facts["skill"]).parents[1]
        fields.append(("investigator instructions", f"{plugin}/agents/investigator.md"))
    fields += extra
    call = make(facts, "reproducer", "reproducer", "repro.md", mode=mode, inputs=inputs, fields=fields)
    return agents(facts, step, why, [call], ["reproducer"], [f"what it is given: {ref(facts, 'bug.md', '3.4')}"])


def reproducer(state, facts):
    name = "hypotheses.md" if state.get("stage") == "INVESTIGATE" else "repro.md"
    if name in fact(facts, "files") and (name == "hypotheses.md" or fact(facts, "repro")):
        return None
    return _reproducer(state, facts)


def hypotheses_done(state, facts):
    move = log(facts, "INVESTIGATE", "hypotheses.md", "REPRODUCE")
    do = [check(facts, "hypotheses.md"), move]
    return "RUN hypotheses-done", do, move, "hypotheses.md is written"


def _not_reproduced(facts):
    return fact(facts, "repro").get("result") == "NOT REPRODUCED"


def _leaves_fast(state):
    return bool(state.get("fast")) and not state.get("keep_lane")


def leave_fast(state, facts):
    """The fast lane ends for a bug that cannot be reproduced, or whose fix changes behaviour."""
    if not _leaves_fast(state):
        return None
    if _not_reproduced(facts):
        return to_lane_m(state, facts, ["the bug cannot be reproduced"])
    if fact(facts, "repro").get("behaviour_change"):
        return to_lane_m(state, facts, ["the root cause changes behaviour"])
    return None


def _no_repro_answer(facts):
    return answered(facts, "NO-REPRO", newest(runs_of(facts, label="reproducer", output="repro.md")))


def no_repro(state, facts):
    if not _not_reproduced(facts) or _no_repro_answer(facts):
        return None
    do = [f"write {facts['dir']}/esc-<N>.md (NO-REPRO), with what was tried and each question for the reporter "
          f"({ref(facts, 'bug.md', '3.3')}), and raise it as {facts['skill']}/SKILL.md §4.2 says"]
    return wait_for(facts, "no-repro", "esc-<N>.md", "the bug is NOT REPRODUCED", do)


def investigator(state, facts):
    if not _not_reproduced(facts):
        return None
    got = _no_repro_answer(facts)
    if not got or "hypotheses.md" not in fact(facts, "files"):
        return None
    if any(r["position"] > got["position"] for r in runs_of(facts, label="investigator")):
        return None
    note = (f"first add the reporter's words, verbatim, to hypotheses.md §2 Facts and mark its §6 question answered "
            f"({ref(facts, 'bug.md', '3.3 Reporter answer')})")
    call = make(facts, "investigator", "investigator", "hypotheses.md", mode="HYPOTHESES",
                inputs=["task.md", "hypotheses.md"])
    return agents(facts, "investigator", "the reporter's answer reruns the hypotheses", [call], ["investigator"],
                  [note])


def rerun_reproducer(state, facts):
    if not _not_reproduced(facts) or not _no_repro_answer(facts):
        return None
    return _reproducer(state, facts, why="NO-REPRO is answered and no reproducer ran since",
                       extra=[("reporter", "<the reporter's words, Jorge's NO-REPRO answer, verbatim>")])


def _commit(facts):
    """The repro commit as a name that is safe in a command and a judgement code, "" for none."""
    words = str(fact(facts, "repro").get("commit") or "").split()
    name = words[0] if words else ""
    if name and not re.fullmatch(r"\w[\w.-]*", name):
        raise Unknown("repro.commit")
    return name


def local_ids(state, facts):
    commit = _commit(facts)
    code = f"local-ids:{commit}" if commit else "local-ids"
    if code in (state.get("judgements") or {}):
        return None
    _, repo = cfg_and_repo(facts)
    do = [f"git -C {q(repo)} show {commit}"] if commit else []
    do.append("the commit's message, file names and added lines name no task id, order, escalation or .tempo/ path "
              f"of this task; one that does is renamed by the reproducer and the commit amended "
              f"({ref(facts, 'bug.md', '3.4 Local ids')})")
    return "JUDGE local-ids", do, judge(facts, code, ("clean", "reworded")), "the repro commit is not checked"


def repro_done(state, facts):
    repro = fact(facts, "repro")
    commit = _commit(facts)
    _, repo = cfg_and_repo(facts)
    do = [check(facts, "repro.md")]
    blob, source, path = (one(repro.get(x) or "") for x in ("blob", "source", "file"))
    if (blob or source) and commit:
        if not blob:
            do.append(f"repro.md §2 has no Test blob: add it once from `git rev-parse <commit>:<test file>`, marked "
                      f"`(from Commit)` ({ref(facts, 'bug.md', '3.4 Repro guard')})")
        words = [script(facts, "tempo_repro.py"), "check", "--repo", q(repo), "--ref", commit, "--file", q(path)]
        for flag, value in (("--name", repro.get("name")), ("--source-hash", source)):
            words += [flag, q(one(value))] if value else []
        do.append(" ".join(words + ["--blob", q(blob.split()[0] if blob else "<blob>")]))
        do.append(f"it SHALL print PASS; a FAIL, or a Commit that no longer resolves: "
                  f"{ref(facts, 'bug.md', '3.4 Old repro tests')}")
    move = log(facts, "REPRODUCE", "repro.md", "ROOT-CAUSE")
    return "RUN repro-done", [*do, move], move, "the bug is reproduced by a committed test"


def root_cause_agent(state, facts):
    if fact(facts, "repro").get("root_cause"):
        return None
    return _reproducer(state, facts, mode="ROOT-CAUSE", step="root-cause", why="repro.md §4 to §8 are NIL")


def behaviour_change(state, facts):
    if not fact(facts, "repro").get("behaviour_change"):
        return None
    if answered(facts, "BEHAVIOUR-CHANGE", newest(runs_of(facts, label="reproducer", output="repro.md"))):
        return None
    do = [f"write {facts['dir']}/esc-<N>.md (BEHAVIOUR-CHANGE) with the old and the new behaviour and who it "
          f"affects, and raise it as {facts['skill']}/SKILL.md §4.2 says"]
    return wait_for(facts, "behaviour-change", "esc-<N>.md", "the fix changes intended behaviour", do)


def root_cause_done(state, facts):
    move = log(facts, "ROOT-CAUSE", "repro.md", "HANDOFF")
    return "RUN root-cause-done", [check(facts, "repro.md"), move], move, "the root cause is written and accepted"


# ---------- an answer that may change the plan ----------

def _judged(state, facts, got, subject):
    """(the judgement code of this answer, its choice or None). `ok`: it approves; `return`: it asks for a change."""
    code = f"plan:{subject}@{got['position']}"
    return code, ((state.get("judgements") or {}).get(code) or {}).get("choice")


def _judge_answer(facts, code, stop):
    do = [f"does Jorge's answer to {stop} approve what was asked, or ask for a change?",
          "ok: it approves. return: it asks for a change, which is made before anything moves"]
    return "JUDGE answer", do, judge(facts, code, ("ok", "return")), "the answer is not judged"


def _answer_to(state, facts, stop, subject, agent_label):
    """(code, choice) of Jorge's answer to `stop` that no run of `agent_label` came after, else (None, None)."""
    got = answered(facts, stop, newest(runs_of(facts, label=agent_label)))
    if not got or got["by"] != "jorge":
        return None, None
    return _judged(state, facts, got, subject)


def judge_answer(state, facts):
    for stop, subject in (("GATE-SPEC", "gate-spec"), ("COSTLY", "costly")):
        code, choice = _answer_to(state, facts, stop, subject, "architect")
        if code and not choice:
            return _judge_answer(facts, code, stop)
        if choice == "return":
            return _amend(state, facts, [], f"Jorge's answer to {stop} asks for a change",
                          [("answer", "<Jorge's answer, verbatim>")])
    return None


def judge_behaviour(state, facts):
    code, choice = _answer_to(state, facts, "BEHAVIOUR-CHANGE", "behaviour", "reproducer")
    if code and not choice:
        return _judge_answer(facts, code, "BEHAVIOUR-CHANGE")
    if choice != "return":
        return None
    return _reproducer(state, facts, mode="ROOT-CAUSE", step="root-cause",
                       why="Jorge's answer to BEHAVIOUR-CHANGE asks for another fix",
                       extra=[("answer", "<Jorge's answer, verbatim>")])


# ---------- the explanation ----------

def _write_explanation(state, facts):
    what = "repro.md" if state.get("flow") == "BUG" else "spec.md (when there is one)"
    return [f"write {facts['dir']}/explain.md from its template, from task.md, context.md and {what} "
            f"({ref(facts, 'explain.md', '3.6.1')})", check(facts, "explain.md")]


def _record_explanation(facts):
    do = [f"copy Jorge's reply into {facts['dir']}/explain.md §4 ({ref(facts, 'explain.md', '3.6.1')})"]
    return "RUN explain", do, cmd(facts, "set", "--explain off"), "the explanation is answered"


def _rewrite_explanation(facts):
    """The gate's answer asked for a change, and the architect made it: the explanation follows, with no new stop."""
    do = [f"rewrite {facts['dir']}/explain.md §1 to §3 from the amended Spec, keep §4 with his words, and raise no "
          f"stop ({ref(facts, 'explain.md', '3.6.1')})", check(facts, "explain.md")]
    return "RUN explain", do, cmd(facts, "set", "--explain off"), "Jorge's answer at the gate is carried out"


def explain_write(state, facts):
    if not explaining(state) or "explain.md" in fact(facts, "files"):
        return None
    then = "then ask again: a GATE-SPEC that stops carries it, else GATE-EXPLAIN is raised"
    return "RUN explain", _write_explanation(state, facts), then, "the explanation is not written"


def explain_ask(state, facts):
    if not explaining(state):
        return None
    if "explain.md" not in fact(facts, "files"):
        return explain_write(state, facts)
    gate = fact(facts, "decided").get("GATE-SPEC")
    got = answered(facts, "GATE-EXPLAIN")
    if gate and gate["by"] == "jorge" and not (got and got["position"] > gate["position"]):
        code, choice = _judged(state, facts, gate, "gate-spec")
        if not choice:
            return _judge_answer(facts, code, "GATE-SPEC")
        return _rewrite_explanation(facts) if choice == "return" else _record_explanation(facts)
    last = newest([r for label in ("architect", "reproducer", "triage") for r in runs_of(facts, label=label)])
    changed = []
    if got and (last is None or got["position"] > last):
        code, choice = _judged(state, facts, got, "explain")
        if not choice:
            return _judge_answer(facts, code, "GATE-EXPLAIN")
        if choice == "ok":
            return _record_explanation(facts)
        changed = [f"make the change he asked for first, when it is not made yet ({ref(facts, 'explain.md', '3.6.1')})"]
    if got:
        changed.append("rewrite explain.md §1 to §3 from what changed, and keep §4")
    do = [*changed, f"raise GATE-EXPLAIN: send explain.md §1 to §3 ({ref(facts, 'explain.md', '4.4.1')}); only "
          "Jorge's own reply answers it, never a dialog"]
    action, do, then, why = wait_for(facts, "explain", "explain.md", "Explain is pending", do)
    return action, do, f"{then}; on his yes: {cmd(facts, 'set', '--explain off')}", why


def explain_first(state, facts):
    """Before the plan call: a bug, an S lane or a fast-lane task explains, then plans."""
    if state.get("stage") != "HANDOFF" or not explaining(state) or fact(facts, "orders"):
        return None
    if _needs_spec(state, facts) or "spec.md" in fact(facts, "files"):
        return None
    files = fact(facts, "files")
    merge = []
    if feature(state) and lane_of(state) == "S" and not state.get("fast"):
        lens = "PATTERNS-AND-TESTS"
        if "context.md" not in files and _owed(facts, lens):
            return _scouts(facts, [lens], "the explanation rests on what the app already does")
        if f"explore/{lens}.md" in files:
            merge = [f"merge {facts['dir']}/explore/{lens}.md into {facts['dir']}/context.md "
                     f"({ref(facts, 'plan.md', '3.2')})"]
    written = explain_write(state, facts)
    if written:
        return written[0], [*merge, *written[1]], written[2], written[3]
    return explain_ask(state, facts)


# ---------- SPEC and HANDOFF ----------

def _came_straight(state, facts):
    """A child that went to HANDOFF with no triage (6.6.4.1): the parent's plan is its Spec."""
    return bool(state.get("parent")) and "task.md" not in fact(facts, "files")


def _needs_spec(state, facts):
    """A feature of lane M or L whose plan starts with a Spec."""
    return feature(state) and not _came_straight(state, facts) and not state.get("fast") and lane_of(state) != "S"


def _parent_files(state, facts):
    """What a child's architect also gets."""
    if not state.get("parent"):
        return []
    parent = in_task(state["parent"], facts["dir"])
    return [f"{parent}/plan.md", f"{parent}/context.md"]


def _architect_inputs(state, facts):
    """(inputs, fields) of a HANDOFF call."""
    files = fact(facts, "files")
    fields = [("slice", "<the parent plan.md slice of this task>")] if state.get("parent") else []
    wanted = ("repro.md", "task.md") if state.get("flow") == "BUG" else ("spec.md", "task.md", "context.md")
    own = [] if _came_straight(state, facts) else [x for x in wanted if x in files]
    return own + _parent_files(state, facts), fields


def _architect(state, facts, mode, why):
    lane = lane_of(state)
    if mode == "HANDOFF":
        inputs, fields = _architect_inputs(state, facts)
    else:
        inputs = [x for x in ("task.md", "context.md") if x in fact(facts, "files")] + _parent_files(state, facts)
        fields = [("lane", lane), ("base", state.get("base_commit") or "<base commit>"), ("tree", "<the tree to read>")]
    fields += [("bars command", "<the bars command or its lines>"), ("split limits", "<the split limits>")]
    output = "wo-01.md" if mode == "HANDOFF" else "spec.md"
    notes = [f"what the architect is given: {ref(facts, 'plan.md', '3.7' if mode == 'HANDOFF' else '3.6')}"]
    if lane == "M" or lane == "S" and mode == "HANDOFF":
        notes.append("pass `model: sonnet` on the Agent call")
    call = make(facts, "architect", "architect", output, mode=mode, inputs=inputs, fields=fields)
    return agents(facts, "architect", why, [call], ["architect"], notes)


def _amend(state, facts, inputs, why, fields=()):
    files = fact(facts, "files")
    inputs = inputs + [x for x in ("spec.md", "task.md") if x in files] + _parent_files(state, facts)
    call = make(facts, "architect", "architect", "spec.md" if "spec.md" in files else "wo-01.md", mode="AMEND",
                inputs=inputs, fields=fields, again=True)
    notes = [f"continue the same architect, a new one when it cannot be reached ({ref(facts, 'plan.md', '3.6')})"]
    return agents(facts, "amend", why, [call], ["architect"], notes)


def architect_plan(state, facts):
    if _needs_spec(state, facts):
        # orders at HANDOFF with no Spec: a lane raised on evidence does not go back for one (3.7)
        if "spec.md" in fact(facts, "files") or state.get("stage") == "HANDOFF" and fact(facts, "orders"):
            return None
        mode = "SPEC" if explaining(state) else "SPEC+HANDOFF"
        return _architect(state, facts, mode, "no spec.md is there")
    if fact(facts, "orders") or "spec.md" in fact(facts, "files"):
        return None
    return _architect(state, facts, "HANDOFF", "no Work Order is there")


def _plan_call(facts):
    return len(architect_runs(fact(facts, "runs")))


def _plan_judged(state, facts):
    return (state.get("judgements") or {}).get(f"plan:{_plan_call(facts)}")


def judge_plan(state, facts):
    orders = fact(facts, "orders")
    if not orders or _plan_judged(state, facts):
        return None
    code = f"plan:{_plan_call(facts)}"
    do, then = plan_checks(facts, orders, code, None if state.get("parent") else "<M|L>")  # a child is not sized again
    return "JUDGE plan", do, then, "the orders of this plan call are not checked"


def plan_return(state, facts):
    judged = _plan_judged(state, facts) or {}
    if not fact(facts, "orders") or judged.get("choice") != "return":
        return None
    fields = [("failed checks", "<the SLICE FAIL, cost and §5 lines that failed>"),
              ("reason", judged.get("why") or "<why the plan was returned>")]
    return _amend(state, facts, [], "the plan checks returned the plan", fields)


def _owes_precheck(state, facts):
    if not feature(state) or _came_straight(state, facts) or "spec.md" not in fact(facts, "files"):
        return False
    lane = lane_of(state)
    return lane == "L" or lane == "M" and bool(fact(facts, "spec").get("state_model"))


def precheck(state, facts):
    if not _owes_precheck(state, facts) or "review/spec-precheck.md" in fact(facts, "files"):
        return None
    inputs = ["spec.md", *sorted(x for x in fact(facts, "files") if re.fullmatch(r"wo-\d+\.md", x))]
    inputs += [x for x in ["context.md"] if x in fact(facts, "files")]
    call = make(facts, "reviewer", "reviewer-precheck", "review/spec-precheck.md", inputs=inputs,
                fields=[("lens", "SPEC-PRECHECK")])
    return agents(facts, "precheck", "the Spec has had no pre-check", [call], ["reviewer-precheck"],
                  [f"it runs once ({ref(facts, 'plan.md', '3.6 Pre-check')})"])


def precheck_amend(state, facts):
    if not _owes_precheck(state, facts) or "review/spec-precheck.md" not in fact(facts, "files"):
        return None
    if not fact(facts, "precheck").get("blocking"):
        return None
    ran = newest(runs_of(facts, output="review/spec-precheck.md"))
    if ran is None:
        raise Unknown("runs: no pre-check run is recorded")
    if any(r["position"] > ran for r in runs_of(facts, label="architect")):
        return None
    return _amend(state, facts, ["review/spec-precheck.md"], "the pre-check holds a HIGH or MEDIUM candidate")


def spec_explain_write(state, facts):
    return explain_write(state, facts) if feature(state) and "spec.md" in fact(facts, "files") else None


def _first_plan_run(facts):
    return min((r["position"] for r in runs_of(facts, label="architect")), default=None)


def gate_spec(state, facts):
    if not feature(state) or _came_straight(state, facts) or (state.get("mode") or "FULL") != "FULL":
        return None
    if "spec.md" not in fact(facts, "files"):
        return None
    lane = lane_of(state)
    if not (lane == "L" or lane == "M" and fact(facts, "spec").get("open_decisions")):
        return None
    if answered(facts, "GATE-SPEC", _first_plan_run(facts)):
        return None
    do = [f"raise GATE-SPEC on {facts['dir']}/spec.md as {facts['skill']}/SKILL.md §4.2 and §4.5 say; open with the "
          f"COST: lines ({ref(facts, 'plan.md', '3.6 Gate')})",
          f"{script(facts, 'tempo_cost.py')} {q(facts['dir'])}"]
    if explaining(state):
        do.append(f"the message opens with explain.md §1 to §3, and his answer answers both "
                  f"({ref(facts, 'explain.md', '3.6.1')})")
    action, do, then, why = wait_for(facts, "gate-spec", "spec.md", "the Spec waits on Jorge's gate", do)
    return action, do, f"{then}; an answer that changes the plan goes to the architect in AMEND mode", why


def spec_explain_ask(state, facts):
    return explain_ask(state, facts) if "spec.md" in fact(facts, "files") or fact(facts, "orders") else None


def architect_orders(state, facts):
    if fact(facts, "orders"):
        return None
    return _architect(state, facts, "HANDOFF", "the Spec has no orders yet")


def plan_md(state, facts):
    if state.get("stage") != "HANDOFF" or state.get("mode") != "PLAN-ONLY":
        return None
    files = fact(facts, "files")
    explain = bool(state.get("explain")) and "explain.md" not in files  # GATE-PLAN carries the explanation
    if "plan.md" in files and not explain:
        return None
    do = []
    if "plan.md" not in files:
        do += [f"write {facts['dir']}/plan.md from its template, SCOPE: REPO, one slice per Work Order "
               f"({ref(facts, 'plan-only.md', '3.13')})", check(facts, "plan.md")]
    if explain:
        do += _write_explanation(state, facts)
    return "RUN plan-md", do, "then ask again", "a PLAN-ONLY run has not written what GATE-PLAN shows"


def costly(state, facts):
    # a plan with no Spec has no GATE-SPEC: a bug, and an S feature also once its lane was raised (3.7)
    if state.get("fast") or not (state.get("flow") == "BUG" or "spec.md" not in fact(facts, "files")):
        return None
    if not (fact(facts, "orders").get("WO-01") or {}).get("costly"):
        return None
    if answered(facts, "COSTLY", _first_plan_run(facts)):
        return None
    do = [f"write {facts['dir']}/esc-<N>.md (COSTLY) with each COSTLY D-n of wo-01.md §2, at most 3, and raise it "
          f"as {facts['skill']}/SKILL.md §4.2 says ({ref(facts, 'plan.md', '3.7 COSTLY')})"]
    return wait_for(facts, "costly", "esc-<N>.md", "wo-01.md holds a COSTLY question", do)


def _pattern(state, facts, ask_reply):
    """The `set --pattern on` lines of a move: a command when the Spec says SIBLING, else, at SPEC, a conditional one."""
    if not feature(state) or state.get("pattern") or lane_of(state) != "M" or "spec.md" not in fact(facts, "files"):
        return []
    command = cmd(facts, "set", "--pattern on")
    condition = "the plan needs no schema, design or dependency change"
    if fact(facts, "spec").get("sibling"):
        return [f"when {condition}, run: {command} ({ref(facts, 'plan.md', '3.6 Pattern task')})"]
    if not ask_reply:
        return []
    return [f"IF the architect's reply has a `SIBLING:` line that is not NIL, and {condition}, THEN run: {command} "
            f"({ref(facts, 'plan.md', '3.6 Pattern task')})"]


def spec_done(state, facts):
    move = log(facts, "SPEC", "spec.md", "HANDOFF")
    return "RUN spec-done", [*_pattern(state, facts, True), move], move, "the Spec owes nothing more"


def handoff_done(state, facts):
    split = fact(facts, "split")
    plan_only = state.get("mode") == "PLAN-ONLY"
    to = "PLANNED" if plan_only else "SLICES" if split else "BUILD"
    artifact = "plan.md" if split or plan_only else "wo-01.md"
    move = log(facts, "HANDOFF", artifact, to)
    slices = f"Slices S-1 to S-{len(split)}"
    if to == "SLICES":
        move += f" --next {q(slices)}"
    elif plan_only:
        move += f" --next {q(f'Run {slices} (resume with build)' if split else 'Run BUILD wave 1 (resume with build)')}"
    do = [*_pattern(state, facts, False)]
    if split:
        do.append(f"the orders sit in the slice folders: {ref(facts, 'split-tasks.md', '9.2.1')}")
    do.append(move)
    then = f"{move}, then raise GATE-PLAN as {ref(facts, 'plan-only.md', '3.13')} says" if plan_only else move
    return "RUN handoff-done", do, then, "the orders owe nothing more"


def write_order(state, facts):
    """The fast lane: the session writes wo-01.md itself."""
    if fact(facts, "orders"):
        return None
    source = "repro.md §5 and §8" if state.get("flow") == "BUG" else "task.md"
    move = log(facts, "HANDOFF", "wo-01.md", "BUILD")
    do = [f"write {facts['dir']}/wo-01.md from its template, `Lane: S`, its criteria from {source} "
          f"({ref(facts, 'fast-lane.md', '3.1.1 step 2')})", check(facts, "wo-01.md"), move]
    if state.get("brief"):
        stale = ("before the first Work Order, tell Jorge the number of `STALE:` lines and of `UNCHECKED:` lines of "
                 f"each repo in {facts['dir']}/brief-check.txt, with any `BASE: <repo> UNKNOWN` line; on the order's §2 "
                 "`Assumptions:` line record what each such fact you rely on says at the base, holds or changed "
                 f"({ref(facts, 'brief.md', '1.0.11.5')})")
        do = [stale, _by_the_brief(state, facts, "Work Order"), *do]
    return "RUN write-order", do, move, "the fast lane has no Work Order yet"


def fast_steps(state, facts):
    """The lines a READ answer of REVIEW or QA gets while the fast lane is on."""
    if not state.get("fast"):
        return []
    out = [f"fast lane: the review and the criteria are steps 5 and 6 of {ref(facts, 'fast-lane.md')}"]
    if state.get("keep_lane"):
        return [*out, "Jorge set the lane: nothing moves this task to lane M"]
    command, tell = to_lane_m(state, facts, ["<the reasons>"])[1]
    return [*out, "WHEN a HIGH finding is confirmed, or one still blocks after one fix, move to lane M:",
            command, tell]


# ---------- the stages ----------

def _not_moved(state, facts, flow):
    """A workspace or report-only task keeps its own file: these stage rules are for a feature or a bug."""
    name = {"WORKSPACE": "workspaces.md", "INV": "investigation.md", "QA": "standalone-qa.md"}[flow]
    files = [ref(facts, name)] + ([ref(facts, "plan.md")] if flow == "WORKSPACE" else [])
    do = [f"read {' and '.join(files)}, then go on as they say for stage {one(state.get('stage'))}"]
    then = f"as the file says ({cmd(facts, 'log', '<STAGE> <artifact> <PASS|FAIL|BLOCKED>')})"
    return "READ section", do, then, f"the engine has no rule for this stage in the flow {flow}"


def _stage(stage, *steps, fast=None):
    """decide(state, facts) over `steps`; `fast`: the steps in their place while the fast lane is on."""
    def decide(state, facts):
        flow = state.get("flow")
        if flow in ("WORKSPACE", "INV", "QA"):
            return _not_moved(state, facts, flow)
        facts = {**facts, "brief": state.get("brief")}  # for make()
        try:
            for name in NEEDS[stage]:
                fact(facts, name)
            if flow not in ("FEATURE", "BUG"):
                raise Unknown("flow")
            for step in fast if fast and state.get("fast") else steps:
                answer = step(state, facts)
                if answer:
                    return answer
        except Unknown as e:
            return unplaced(state, facts, list(e.args))
        return unplaced(state, facts, ["no step of this stage holds"])
    return decide


NEEDS = {
    "TRIAGE": ("files", "card", "sync_due"),
    "EXPLORE": ("files",),
    "INVESTIGATE": ("files",),
    "REPRODUCE": ("files", "repro"),
    "ROOT-CAUSE": ("files", "repro"),
    "SPEC": ("files", "orders"),
    "HANDOFF": ("files", "orders"),
}

_EXPLAIN = (explain_write, explain_ask)
_PLAN = (explain_first, architect_plan, judge_plan, plan_return, precheck, precheck_amend, spec_explain_write,
         gate_spec, judge_answer, spec_explain_ask, architect_orders)

STAGES = {
    "TRIAGE": _stage("TRIAGE", ticket_sync, slice_build, child_lane, triage_agent, clarify_accept, ask_clarify,
                     flow_step, critical_on, triage_done,
                     fast=(ticket_sync, slice_build, child_lane, flow_step, fit)),
    "EXPLORE": _stage("EXPLORE", skip_explore, search, judge_external, scouts, explore_done),
    "INVESTIGATE": _stage("INVESTIGATE", reproducer, hypotheses_done),
    "REPRODUCE": _stage("REPRODUCE", reproducer, leave_fast, no_repro, investigator, rerun_reproducer, local_ids,
                        repro_done),
    "ROOT-CAUSE": _stage("ROOT-CAUSE", reproducer, leave_fast, no_repro, investigator, rerun_reproducer,
                         root_cause_agent, behaviour_change, judge_behaviour, *_EXPLAIN, root_cause_done),
    "SPEC": _stage("SPEC", *_PLAN, ticket_sync, spec_done, fast=(explain_first, write_order, ticket_sync, handoff_done)),
    "HANDOFF": _stage("HANDOFF", *_PLAN, plan_md, costly, ticket_sync, handoff_done,
                      fast=(explain_first, write_order, ticket_sync, handoff_done)),
}
BESIDE = {}  # beside a running agent these stages only wait


# ---------- the ledger ----------

_HERE = "tempo_flow_plan"
RULES = {
    # section 2, after every stage
    **rules("AGENT", "references/after-stage.md", (
        ("2.1", "run the checker on the artifact the stage wrote"),
        ("2.2", "a checker FAIL: fix the structure, return it to the agent only for missing content, once"),
        ("2.3", "do not re-read artifacts for wording"),
        ("2.4", "a source found missing later raises MISSING-SOURCE before anything is decided from it"),
        ("2.5", "update the state with its commands only, with --to and --next on the log itself"),
        ("2.5.1", "on a PAUSE: line start no agent, record the results and the next action, then park"),
        ("2.6", "one progress line per milestone"),
        ("2.6.0", "a progress line holds no question"),
        ("2.6.0.1", "pass a GUARDS OFF: line on to Jorge as printed"),
        ("2.6.1", "say what a long agent does, and roughly how long, before it starts"),
        ("2.6.2", "answer a status ask from the state, without interrupting the agents"),
        ("2.7", "an agent's prompt is a file written before it starts, and its start is recorded"),
        ("2.7.0", "watch the background agents for a stall"),
        ("2.7.0.1", "a continuation of an agent is a prompt file and a start too"),
        ("2.7.1", "never write a prompt file through the shell"),
    )),
    # section 3 to 3.2
    **rules("CHECK", f"{_HERE}.triage_done", (
        ("3 Stages", "run the stages of the route, in order"),
        ("3.1 Route", "the next stage follows the flow, the lane and the report's kind"),
    )),
    **rules("CHECK", f"{_HERE}.flow_step", (("3.1 Flow", "the Task Card's Type decides the flow"),)),
    **rules("CHECK", f"{_HERE}._came_straight", (
        ("3.6 Child route", "only a child sent straight to HANDOFF has no Spec, pre-check or gate"),
    )),
    **rules("CHECK", f"{_HERE}._rewrite_explanation", (
        ("3.6.1 Rewrite", "after a change at the gate the explanation is rewritten, with no new stop"),
    )),
    **rules("CHECK", f"{_HERE}.slice_build", (
        ("3.1 Slice", "a slice of a split task goes to BUILD with its plan size, never to triage"),
    )),
    **rules("CHECK", f"{_HERE}.child_lane", (
        ("3.1 Child lane", "a workspace child is placed by the size and open decisions of its parent's plan"),
    )),
    **rules("CHECK", f"{_HERE}.triage_done", (("3.1 Child size", "a child keeps the lane its plan gave it"),)),
    **rules("CHECK", f"{_HERE}.ticket_sync", (
        ("3.1 Ticket sync", "a task with no parent runs the start sync before it goes on"),
    )),
    **rules("CHECK", f"{_HERE}.fit", (("3.1 Fast lane", "with the fast lane on, decide the fit before any agent"),)),
    **rules("CHECK", f"{_HERE}.triage_agent", (
        ("3.1 Call", "no Task Card: call triage"),
        ("3.1 Amend", "an answered clarification goes back to triage"),
    )),
    **rules("CHECK", f"{_HERE}.ask_clarify", (("3.1 Clarify", "Task Card questions are Jorge's gate"),)),
    **rules("CHECK", f"{_HERE}.clarify_accept", (
        ("3.1 Autopilot", "on autopilot only NEEDS-JORGE questions stop; the others take their recommendation"),
    )),
    **rules("CHECK", f"{_HERE}.critical_on", (("3.1 Critical", "a Critical card sets the state before the move"),)),
    **rules("AGENT", "references/plan.md", (
        ("3.1 Inputs", "what triage is given, and the ticket ledger's items"),
        ("3.1 Done-when", "a Done-when line set aside by an assumption goes back to triage as a question"),
        ("3.1 Critical later", "a later Critical call is Jorge's gate; only he turns it off"),
        ("3.2 Merge", "merge the scout files into context.md, each kind to its section"),
        ("3.2 Inputs", "what each scout is given"),
    )),
    **rules("CHECK", f"{_HERE}.skip_explore", (("3.2 S lane", "lane S has no Explore"),)),
    **rules("CHECK", f"{_HERE}.search", (("3.2 Search", "a script writes context.md first"),)),
    **rules("JUDGE", f"{_HERE}.judge_external", (
        ("3.2 External", "whether another service or ported code decides the result"),
    )),
    **rules("CHECK", f"{_HERE}.scouts", (
        ("3.2 M lane", "one CODE-PATHS scout only on a thin search"),
        ("3.2 L lane", "two scouts in one message"),
        ("3.2 Consumed behaviour", "that lens joins M, and replaces PATTERNS-AND-TESTS in L"),
        ("3.2 Retry", "a scout without its file is started once more"),
    )),
    **rules("CHECK", f"{_HERE}.explore_done", (("3.2 Missing lens", "a lens that failed twice is named in §6"),)),
    # 3.3 to 3.5, the bug flow
    **rules("CHECK", f"{_HERE}.reproducer", (
        ("3.3 One call", "one reproducer in mode BUG covers 3.3 to 3.5"),
        ("3.4 Call", "a missing repro.md calls the reproducer"),
    )),
    **rules("CHECK", f"{_HERE}.hypotheses_done", (("3.3 Log", "log each stage with its own document, in order"),)),
    **rules("CHECK", f"{_HERE}.investigator", (("3.3 Parts", "a reporter's answer reruns the hypotheses"),)),
    **rules("AGENT", "references/bug.md", (
        ("3.3 Reporter questions", "Jorge relays the questions; the PR body and the final message carry them"),
        ("3.3 Reporter answer", "record the reporter's words verbatim; past REPRODUCE, compare and do not change"),
        ("3.4 Inputs", "what the reproducer is given, and its worktree"),
        ("3.4 Local ids rename", "a local id in the test commit is renamed and the repro.md lines updated"),
        ("3.4 Repro guard", "the reproduction test is checked by its content, and only a review moves the hashes"),
        ("3.4 Old repro tests", "a lost or unmarked test content is Jorge's REPRO-TEST question"),
    )),
    **rules("JUDGE", f"{_HERE}.local_ids", (("3.4 Local ids", "the test commit names no local id"),)),
    **rules("CHECK", f"{_HERE}.repro_done", (("3.4 Guard check", "the guard passes before the repro is logged"),)),
    **rules("CHECK", f"{_HERE}.no_repro", (("3.4 Not reproduced", "NOT REPRODUCED raises NO-REPRO"),)),
    **rules("CHECK", f"{_HERE}.root_cause_agent", (("3.5 Sections", "NIL root cause calls the reproducer"),)),
    **rules("CHECK", f"{_HERE}.behaviour_change", (("3.5 Behaviour", "a behaviour change is Jorge's gate"),)),
    **rules("CHECK", f"{_HERE}.explain_write", (("3.5 Explain", "then the explanation, while pending"),)),
    # 3.6 SPEC
    **rules("CHECK", f"{_HERE}.architect_plan", (
        ("3.6 One plan", "one architect call writes the Spec and the orders"),
        ("3.6 Explain order", "with Explain pending: the Spec, its checks and gate, the explanation, then HANDOFF"),
        ("3.7 Call", "a bug, an S lane, a child and a Spec with no orders have a HANDOFF call of their own"),
    )),
    **rules("CHECK", f"{_HERE}.architect_orders", (("3.6 No orders", "a Spec with no orders gets them after"),)),
    **rules("AGENT", "references/plan.md", (
        ("3.6 Inputs", "what the architect is given for the plan"),
        ("3.6 Recommended NIL", "a D-n with no recommendation is raised, then the same agent writes the orders"),
        ("3.6 SPLIT", "a SPLIT reply follows the split rules after the gate"),
        ("3.6 AMEND", "the same architect fixes the Spec and the orders once, and folds in the LOW notes"),
        ("3.6 LOW only", "only LOW candidates: no AMEND, the file goes to the builders"),
        ("3.6 Gate message", "the gate opens with the cost lines; an answer that changes the plan is an AMEND"),
    )),
    **rules("CHECK", f"{_HERE}.judge_plan", (
        ("3.6 Log", "the Spec stays at SPEC until its checks and gate passed"),
        ("3.6 Check orders", "the orders are checked and costed before the gate and after an AMEND"),
        ("3.7 Criteria and scopes", "slice the criteria and check the scopes after every plan, at BUILD after each amend too"),
    )),
    **rules("JUDGE", f"{_HERE}.judge_plan", (
        ("3.6 Re-size", "a lane M plan too large or risky rises to L at SPEC or HANDOFF, unless Jorge set it; no child is sized"),
        ("3.7 S raised", "a lane S plan too large or risky rises to M, after HANDOFF or an amend, unless Jorge set the lane"),
        ("3.7 Verification", "a §5 line that runs a platform target or a build goes back to the architect"),
    )),
    **rules("CHECK", f"{_HERE}.plan_return", (("3.6 Return", "a failed check goes back to the architect"),)),
    **rules("CHECK", f"{_HERE}.precheck", (
        ("3.6 Pre-check", "lane L always, lane M with a state model, once, features only"),
    )),
    **rules("CHECK", f"{_HERE}.precheck_amend", (("3.6 Pre-check AMEND", "a HIGH or MEDIUM is amended once"),)),
    **rules("CHECK", f"{_HERE}.gate_spec", (("3.6 Gate", "lane L always, lane M with an open decision"),)),
    **rules("JUDGE", f"{_HERE}.judge_answer", (
        ("3.6 Gate answer", "an answer that changes the plan goes to the architect in AMEND mode"),
    )),
    **rules("JUDGE", f"{_HERE}.judge_behaviour", (
        ("3.5 Behaviour answer", "an answer that asks for another fix reruns the root cause"),
    )),
    **rules("CHECK", f"{_HERE}._pattern", (("3.6 Pattern task", "a SIBLING: plan in lane M is a pattern task"),)),
    **rules("CHECK", f"{_HERE}.handoff_done", (
        ("3.7 Written", "a feature's plan call wrote the orders"),
        ("3.7 SPLIT", "a split plan goes to SLICES"),
    )),
    **rules("AGENT", "references/plan.md", (
        ("3.7 Inputs", "what the architect is given for HANDOFF, with the ledger, limits and bars"),
        ("3.7 Child", "a child's HANDOFF reads the parent's plan slice and context"),
        ("3.7 QA limits", "plans are written against the QA limits, and builders are given them"),
        ("3.7 Output", "one order per builder, with scopes that do not overlap"),
        ("3.7 Waves", "waves follow DEPENDS ON; only a (start) dependency waits"),
        ("3.7 Bug order", "a bug has one order, and it forbids edits to the reproduction test"),
    )),
    **rules("CHECK", f"{_HERE}.precheck", (("3.7 Re-size after", "a rise to L owes the pre-check and the gate"),)),
    **rules("REFUSE", "tempo_state.start_sync_missing", (
        ("3.7 Entering BUILD", "no move to BUILD while the start sync is due and not recorded"),
    )),
    **rules("CHECK", f"{_HERE}.costly", (("3.7 COSTLY", "a COSTLY question of an S lane or a bug stops first"),)),
    # 3.6.1 and 4.4.1, explain.md
    **rules("CHECK", f"{_HERE}.plan_md", (("3.6.1 PLAN-ONLY", "no stop of its own: GATE-PLAN carries it"),)),
    **rules("CHECK", f"{_HERE}.explain_first", (
        ("3.6.1 When", "once, before HANDOFF: before the plan call of a bug or an S lane"),
        ("3.6.1 Scout", "an S feature with no context.md calls a PATTERNS-AND-TESTS scout first"),
    )),
    **rules("CHECK", f"{_HERE}.explain_ask", (
        ("3.6.1 GATE-SPEC", "one stop with GATE-SPEC when that one stops for Jorge"),
        ("3.6.1 GATE-EXPLAIN", "otherwise GATE-EXPLAIN, on autopilot too"),
        ("3.6.1 Done", "never raised twice"),
    )),
    **rules("AGENT", "references/explain.md", (
        ("3.6.1 Write", "about 150 plain words: what is there, what is built, the choices"),
        ("3.6.1 Already in the app", "say first that the app has it, and recommend reuse"),
        ("3.6.1 Answer", "record Jorge's reply; a change amends the plan and raises the gate again"),
        ("4.4.1", "the stop sends explain.md, opens no dialog, and only Jorge's own reply answers it"),
    )),
    # 3.13 and 3.14, plan-only.md
    **rules("CHECK", f"{_HERE}.plan_md", (("3.13 plan.md", "a PLAN-ONLY run writes plan.md from the orders"),)),
    **rules("CHECK", f"{_HERE}.handoff_done", (("3.13 Stop", "log to PLANNED, then raise GATE-PLAN"),)),
    **rules("AGENT", "references/plan-only.md", (
        ("3.13 Route", "run to the finished orders, create no order worktree and do not build"),
        ("3.13 Bug", "REPRODUCE and ROOT-CAUSE stay: they commit only a test"),
        ("3.13 Split", "keep the architect's plan.md, register no slice"),
        ("3.14 Start", "resume with build starts from PLANNED"),
        ("3.14 Base", "sync the base, and pre-check the plan against a moved head"),
        ("3.14 Ticket", "check merged-already and the card before anything is built"),
        ("3.14 Not planned", "build approves a plan only at stage PLANNED"),
        ("3.14 Continue", "clear the wait, sync, set BUILD or SLICES"),
        ("3.14 Older plan", "an older plan is built as it is"),
    )),
    # 3.1.1, fast-lane.md
    **rules("CHECK", f"{_HERE}.fit", (("3.1.1 Fit", "the session writes the Task Card and judges the fit"),)),
    **rules("CHECK", f"{_HERE}.write_order", (("3.1.1 Brief", "the session writes wo-01.md; no architect"),)),
    **rules("CHECK", f"{_HERE}.leave_fast", (
        ("3.1.1 Move at repro", "NOT REPRODUCED or a behaviour change moves to lane M"),
    )),
    **rules("PRINT", f"{_HERE}.fast_steps", (
        ("3.1.1 Move at review", "a confirmed HIGH, or a block after one fix, moves to lane M"),
    )),
    **rules("AGENT", "references/fast-lane.md", (
        ("3.1.1 Agents", "one builder and one reviewer, a bug's reproducer first"),
        ("3.1.1 Fit conditions", "clear, small, not sensitive or Critical, one repo, no open question"),
        ("3.1.1 Criteria lines", "each criterion has its Test and Live parts"),
        ("3.1.1 Build", "one builder, a LAST integrate, then the review"),
        ("3.1.1 Limits", "the size limits are checked after each integrate"),
        ("3.1.1 Review", "one reviewer, one fix, one narrow re-review"),
        ("3.1.1 Criteria", "a script runs the criteria; qa takes what it cannot"),
        ("3.1.1 Move to M", "the work is kept and the task owes M's lenses"),
    )),
    # section 9, split-tasks.md
    **rules("AGENT", "references/split-tasks.md", (
        ("9.1", "a task splits when the architect replies SPLIT"),
        ("9.2", "one slice per 1 to 3 orders, in slice folders"),
        ("9.2.1", "log plan.md to SLICES; the start sync runs once, at the parent"),
        ("9.3", "each slice in order, as a child task"),
        ("9.4", "a slice starts from the one below and is re-stacked when it moves"),
        ("9.4.1", "base drift is checked before each slice's integrate"),
        ("9.4.2", "the parent writes the ticket ledger"),
        ("9.5", "update the tracker after every child stage"),
        ("9.6", "integrate, review, QA and ship the whole on the parent"),
    )),
}
