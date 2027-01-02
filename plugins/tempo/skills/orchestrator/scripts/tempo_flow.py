"""TEMPO flow: what a task does next, decided from its stored state (docs/tempo-engine-design.md, section 4).

It does no input or output and imports only tempo_say, tempo_flow_gates and the four modules of stage rules, which do
none either, so each rule is tested with a made-up state. tempo_next.py gathers the facts and prints the answer. A stage in their
STAGES is answered by its rule; any other one is read from the sections it names.

next_action(state, facts) -> {"task", "dir", "stage", "action", "do": [str], "then", "why"}. `state` is the stored
state, None for a claimed folder; a key it lacks reads as unknown. `facts`: `dir` (absolute posix path), `label` (the
folder's name), `claimed`, `scripts` and `skill` (absolute posix paths), `held` ({section: file under references/}),
`ready` (ids of the follow-ups whose PRs have all merged); a stage rule also reads the facts of tempo_facts.gather.
"""
import shlex
from pathlib import PurePath

import tempo_flow_build
import tempo_flow_gates
import tempo_flow_plan
import tempo_flow_review
import tempo_flow_ship
from tempo_say import Rule, flat, in_task, one, rules, state_cmd

ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}

# The orchestrator SKILL.md sections each stage runs under.
SECTIONS = {
    "TRIAGE": ["3.1"], "EXPLORE": ["3.2"], "INVESTIGATE": ["3.3"], "REPRODUCE": ["3.4"], "ROOT-CAUSE": ["3.5"],
    "SPEC": ["3.6", "3.7"], "HANDOFF": ["3.7"], "PLAN": ["6.5"], "PLANNED": ["3.13", "3.14"], "SLICES": ["9"],
    "BUILD": ["3.8"], "INTEGRATE": ["3.9"], "REPOS": ["6.6"], "JOINT-QA": ["6.7"],
}
# The sections that left SKILL.md: a file under references/ holds what is left of each, so no answer names them in it.
REMOVED = {"3.1", "3.1.1", "3.2", "3.3", "3.4", "3.5", "3.6", "3.6.1", "3.7", "3.8", "3.9", "3.10", "3.10.7", "3.11",
           "3.12", "3.12.1", "3.12.2", "3.12.3", "3.13", "3.14", "9", "10", "11"}
# Stages whose answer also names a file the sections of their stage cite.
FILES = {"PLANNED": ("plan-only.md",), "SLICES": ("split-tasks.md",)}
# The stages after the integrate: their rules are for one repo, so a workspace parent there is sent to its own file.
LATE = ("REVIEW", "QA", "SHIP", "CI-WAIT")
# Report-only flows run under their own sections, whatever the stage name (/tempo:qa, /tempo:investigate).
FLOW_SECTIONS = {"QA": ["12"], "INV": ["13"]}


def _ledger(*ledgers):
    """The ledgers as one; ValueError on a number that two of them hold."""
    out = {}
    for ledger in ledgers:
        twice = sorted(out.keys() & ledger.keys())
        if twice:
            raise ValueError(f"a rule is in two ledgers: {', '.join(twice)}")
        out.update(ledger)
    return out


_MODULES = (tempo_flow_plan, tempo_flow_build, tempo_flow_review, tempo_flow_ship)
STAGES = _ledger(*(m.STAGES for m in _MODULES))
BESIDE = _ledger(*(m.BESIDE for m in _MODULES))

# The ledger of the rules that left SKILL.md: a cited number that is found here is still a rule.
RULES = _ledger(*(m.RULES for m in _MODULES),
    rules("AGENT", "references/start.md", (
        ("1.6.2", "pick a slug for the task"),
        ("1.6.3", "pick the change's Conventional Commits type"),
        ("1.7", "take the branch names from `names`, never invent one"),
        ("1.7.0", "stop on a duplicate of the ticket's work"),
        ("1.7.0.1", "stop when the ticket's work is merged already"),
        ("1.7.1", "the task branch follows the repo's own convention"),
        ("1.7.2", "`tempo/` branches are local and are never pushed"),
        ("1.7.3", "two languages are in play and never mix"),
        ("1.7.3.1", "talk with Jorge in the language he writes in"),
        ("1.7.3.2", "write for the project in its configured languages"),
        ("1.7.3.3", "every agent prompt states the language"),
        ("1.7.3.4", "a workspace parent and its children use their own repo's language"),
        ("1.7.3.5", "a report issue on the TEMPO repo is in English"),
        ("1.8", "pass each command as `cmd` prints it"),
        ("1.9", "create the state with `init` and its flags"),
        ("1.9.1", "run the ticket sync `start` after `init`"),
        ("1.9.2", "keep a snapshot of the ticket"),
        ("1.10", "sync the ticket only where the tracker says `sync:`"),
        ("1.10.1", "sync `start` when the task starts"),
        ("1.10.2", "sync `pr` after the PR opens"),
        ("1.10.2.1", "`merged` is run by the land script alone"),
        ("1.10.2.2", "with a ledger, the `pr` move follows the cards"),
        ("1.10.3", "show what the sync printed"),
    )),
    rules("PRINT", "tempo_flow.agent_lines", (
        ("7", "after a restart, set the agents in flight going again"),
        ("7.1", "read the agents of the task and of every child that has not ended"),
        ("7.2", "message each agent by its id"),
        ("7.3", "start an agent that cannot be reached from its prompt file"),
        ("7.4", "restart without asking, and say which agents were restarted"),
    )),
    rules("PRINT", "hooks/reorient.py", (
        ("7.5", "after a compaction, read the sections and the state again"),
    )))


def _agent(name, *rows):
    return rules("AGENT", f"references/{name}", rows)


def _said(*rows):
    """A rule whose words a row of another first words holds."""
    return rules("DROP", "NIL", rows)


# The rules of 3.10 to 3.12.3 and sections 10 and 11 that stay with an agent, those the store refuses, and those a row
# of a stage module holds under other words.
LATE_RULES = _ledger(
    _agent("review.md",
           ("3.10", "the review of a task"),
           ("3.10.4 Depth", "the depth comes from the lane, the lenses from review-rules"),
           ("3.10.4 Bug flow", "the correctness reviewer runs the sibling sweep"),
           ("3.10.4 The SPEC reviewer", "a FULL round gets the order checks"),
           ("3.10.4 Its last line", "what is left open goes to pr.md"),
           ("3.10.4 A NEW", "a NEW finding of the HIGH check goes to the lens that owns it"),
           ("3.10.5.2", "a small fix goes to the builder, without the architect"),
           ("3.10.5.2.1", "a STATE fix is a design change"),
           ("3.10.5.3", "otherwise the architect amends first"),
           ("3.10.5.4", "back to BUILD for those orders only"),
           ("3.10.6.0", "a fix after the PR is open is a normal commit"),
           ("3.10.6.3", "only Jorge's own words reopen review past the limit")),
    _agent("pr-changes.md", ("3.10.7", "findings after the PR is open are a review round")),
    _agent("qa.md",
           ("3.11", "the QA of a task"),
           ("3.11 Docs sweep", "collect the confirmed DOCS findings not yet fixed"),
           ("3.11 Docs delivery", "the docs a task made stale are delivered with it"),
           ("3.11 A lost session", "the delivery is resumed from the Next action"),
           ("3.11 QA not PASS", "apply nothing, then check again what the fix touched"),
           ("3.11 Other layers", "a workspace's and a package's docs have their own call"),
           ("3.11 Then status once more", "what is left goes to pr.md; keep the EARLIER count"),
           ("3.11 QA checks each criterion", "each criterion is shown working at its depth"),
           ("3.11 Kinds of not-PASS", "which not-PASS goes where"),
           ("3.11 A BLOCKED criterion", "a BLOCKED criterion never ships"),
           ("3.11 S feature lane", "the S lane runs QA at the same bar"),
           ("3.11 QA docs notes", "a QA docs note is a LOW DOCS finding with an owner")),
    _agent("ship.md",
           ("3.12", "the ship of a task"),
           ("3.12 Doc-only move", "which moves after QA keep its pass"),
           ("3.12 QA evidence", "evidence goes outward in the QA comment only"),
           ("3.12 Assumptions", "assumptions stand at the top of the PR body"),
           ("3.12 Ticket lines not built", "a line not built is named at the top of the body"),
           ("3.12 Autopilot decisions", "autopilot's decisions are listed in the body"),
           ("3.12 pr.md is the internal record", "pr.md section 7 never goes into the body"),
           ("3.12 Task branch name", "a pushed tempo/ branch is renamed with a new PR"),
           ("3.12 More PRs", "another PR of the task is recorded and watched")),
    _agent("ci-rounds.md",
           ("3.12.1 2.5", "a conflict with the base: the update by rebase"),
           ("3.12.1 2.7", "the steps of a CI round"),
           ("3.12.1 2.8", "what a review or a comment gets")),
    _agent("pr-watch.md",
           ("3.12.1", "the watch of a PR; green and quiet ends the task"),
           ("3.12.1.2.1", "what GREEN means for the task"),
           ("3.12.1.2.3", "a stuck check: fix its name or raise CI-STUCK"),
           ("3.12.1.2.4", "an error of gh raises CI-STUCK"),
           ("3.12.1.2.5", "a conflict with the base follows ci-rounds.md"),
           ("3.12.1.2.6", "a closed PR raises CI-STUCK"),
           ("3.12.1.2.8", "a review or comments follow ci-rounds.md"),
           ("3.12.1.4", "outward text holds for fix commits and comments"),
           ("3.12.1.5", "services stay stopped until an agent needs one"),
           ("3.12.2", "the QA report goes on the PR"),
           ("3.12.2.1.1", "the post is written into the Next action before a push"),
           ("3.12.2.2.1", "a LEAK line is rewritten"),
           ("3.12.2.2.2", "a MISSING or SKIPPED file is named"),
           ("3.12.2.2.3", "an ERROR about the report posts nothing"),
           ("3.12.2.3", "post, and go on when gh fails twice"),
           ("3.12.2.4", "one comment for each round, never edited"),
           ("3.12.2.5", "no evidence on a branch, gist or release"),
           ("3.12.2.6", "a workspace task posts the joint report")),
    _agent("several-prs.md", ("3.12.3", "a task with more than one PR")),
    _agent("teardown.md",
           ("10", "a task cleans up after itself"),
           ("10.1", "every process a task started stops with it"),
           ("10.2", "what TEMPO started is known, not guessed"),
           ("10.3", "when teardown runs, and what it stops"),
           ("10.4", "the abort and failure commands"),
           ("10.6", "which teardown lines Jorge is told"),
           ("10.7", "agents never detach"),
           ("10.7.1", "a shell left behind is stopped"),
           ("10.8", "a shared stack is not the task's"),
           ("10.9", "leftovers go to /tempo:sweep"),
           ("11", "the end of a task"),
           ("11.3", "TEMPO never runs distill, apply or docs by itself")),
    rules("REFUSE", "tempo_state.qa_review_miss", (("3.11 Reviewed head", "no move to QA with a lens or code unreviewed"),)),
    rules("REFUSE", "tempo_state.ship_qa_miss", (("3.12 SHIP SHALL NOT run", "no move to SHIP with no passing QA"),)),
    _said(("3.10.4 The previous round head", "held by 3.10.4 Prompt"),
          ("3.10.4 Call one reviewer", "held by 3.10.4 Prompt and 3.10.4 Model"),
          ("3.12 Write pr.md", "held by 3.12 pr.md"),
          ("3.12 Bodies go in files", "held by 3.12 Body file"),
          ("3.12 Run the dupes check", "held by 3.12 Dupes"),
          ("3.12 IF pushing", "held by 3.12 Push failure"),
          ("3.12 state set stage DONE", "held by 3.12 Done")),
)
RULES = _ledger(RULES, LATE_RULES)



def sections(s):
    secs = list(FLOW_SECTIONS.get(s.get("flow")) or SECTIONS.get(s.get("stage"), []))
    if s.get("explain") and s.get("stage") in ("SPEC", "HANDOFF", "TRIAGE", "EXPLORE", "ROOT-CAUSE"):
        secs.append("3.6.1")
    if s.get("mode") == "PLAN-ONLY" and "3.13" not in secs:
        secs.append("3.13")
    if s.get("autopilot"):
        secs.append("4.5")
    return secs


def references(s, secs, held):
    """The files under references/ this task goes on with: what every stage is followed by, its sections' own, those
    its stage cites, and those its state calls for."""
    out = ["after-stage.md", *(held.get(x, "") for x in secs)]
    if s.get("flow") not in FLOW_SECTIONS:
        out += FILES.get(s.get("stage"), ())
    if s.get("flow") == "WORKSPACE" and s.get("stage") in LATE:
        out += ["workspaces.md", *(["pr-watch.md"] if s.get("stage") == "CI-WAIT" else [])]
    if s.get("stage") == "CI-WAIT" and not (s.get("next") or "").startswith("CI-WAIT: watch"):
        out.append("ci-rounds.md")
    if s.get("fast"):
        out.append("fast-lane.md")
    if s.get("below"):
        out.append("stacked.md")
    if s.get("brief"):
        out.append("brief.md")
    if len(s.get("prs") or []) > 1:
        out.append("several-prs.md")
    return [x for x in dict.fromkeys(out) if x]


def has_rule(s):
    """Whether the stage of the task is answered by a rule, not by the text it names."""
    flow, stage = s.get("flow"), s.get("stage")
    return stage in STAGES and flow not in FLOW_SECTIONS and not (flow == "WORKSPACE" and stage in LATE)


def _reading(state, facts, secs):
    """`<SKILL.md> §a and §4[, <file>]`: what to read for the sections `secs`."""
    named = [f"§{x}" for x in secs if x not in REMOVED]
    named = f"{', '.join(named)} and §4" if named else "§4"
    files = "".join(f", {facts['skill']}/references/{x}" for x in references(state, secs, facts["held"]))
    return f"{facts['skill']}/SKILL.md {named}{files}"


def agent_lines(state, dir, scripts):
    """One line for each agent in flight, then the rule for them all; [] with none (orchestrator 7)."""
    out = []
    for aid, rec in (state.get("agents") or {}).items():
        label = one(rec.get("label") or aid)
        head = f"agent {label} ({one(aid)})"
        output = in_task(rec["output"], dir) if rec.get("output") else None
        head += f", output {output}" if output else ", no output file stored"
        if label.startswith("verifier"):
            out.append(f"{head}: follow step 6.2.2 of commands/resume.md")
            continue
        start = state_cmd({"scripts": scripts}, "agent", shlex.quote(dir), "start")
        prompt = one(rec.get("prompt") or "")
        if not prompt:
            new = "start a new agent with a prompt written for it (none is stored)"
        elif PurePath(prompt).name != f"{label}.md" and PurePath(prompt).name.startswith(f"{label}-"):
            new = (f"start a new agent with {dir}/prompts/{label}.md and then {in_task(prompt, dir)}, plus the line "
                   "\"An earlier agent began this. Read `git log <start>..HEAD` and `git status` in your worktree and "
                   "go on from what is there.\"")
        else:
            new = f"start a new agent with its prompt file {in_task(prompt, dir)}"
        write = f" Write {output}." if output else ""
        out.append(f"{head}: in the session that started it, also after a compaction, wait for its reply. After a "
                   "session restart send it \"The session restarted. Continue from where you stopped and finish with "
                   f"the reply your prompt asks for.{write}\" When it cannot be reached, {new}, and replace the entry "
                   f"with `{start}`.")
    if out:
        out.append("do this without asking, and tell the user in one line which agents were restarted")
    return out


def _child_line(state, facts):
    """[the line that asks each child that has not ended in turn], [] with none (orchestrator 7.1)."""
    open_ = [shlex.quote(PurePath(c["folder"]).as_posix()) for c in (state.get("children") or {}).values()
             if c.get("folder") and not c.get("dropped") and c.get("status") not in ENDED and c.get("stage") != "DONE"]
    if not open_:
        return []
    command = shlex.quote(f"{facts['scripts']}/tempo_next.py")
    return [f"ask each child in turn with `python3 {command} <folder>`: {', '.join(open_)}"]


def _claimed(facts):
    quoted = shlex.quote(facts["dir"])
    init = state_cmd(facts, "init", quoted, "--task", shlex.quote(facts["label"]),
                      '--flow <FEATURE|BUG> --mode <FULL|PLAN-ONLY> --title \'<request, one line>\' '
                      "--base-branch <base branch> --base-commit <the HEAD line of the base sync> "
                      "--task-branch <task branch> --review-limit <limits.review_rounds> "
                      "--review-extensions <limits.review_extensions> --qa-limit <limits.qa_rounds>")
    do = [f"read {facts['skill']}/references/start.md, 1.6.2 to 1.10.3, first (names, duplicates, the optional flags)",
          init,
          "fill --title inside its single quotes (not the double quotes 1.9 shows) and write each single quote of the "
          "request as '\\'', so that no text of the request runs in the shell",
          "a workspace task: 6.2 of references/workspaces.md; an investigation: 13.3 of references/investigation.md; "
          "a QA task: 12.4 of references/standalone-qa.md; a workspace child: add --parent (6.6.4 of "
          "references/workspaces.md)",
          "the request is in the conversation that claimed the folder: when this session does not hold it, ask for it"]
    then = "the command records itself; then do 1.9.1 and 1.9.2 of references/start.md"
    return "RUN init", do, then, "the folder is claimed and holds no state"


def _followups(state, facts, ready):
    quoted = shlex.quote(facts["dir"])
    held, skill = facts["held"], facts["skill"]

    def file(sec, name):
        return f"{skill}/references/{held.get(sec) or name}"

    do = [f"follow-up {one(f['id'])}, {'its PRs have merged' if f.get('after') else 'ready (it waits on no PR)'}: "
          f"{one(f.get('text') or '')}"
          for f in state.get("followups") or [] if f.get("id") in ready]
    do.append(f"read {file('3.12.3', 'several-prs.md')} (3.12.3) and {file('3.10.7', 'pr-changes.md')} (3.10.7): do "
              "each as 3.12.3 step 4 says, after 3.10.7 step 0")
    then = f"{state_cmd(facts, 'followup', quoted, 'done')} <F-n>"
    return "READ followup", do, then, "the task is DONE and a follow-up it owes is ready"


def _ended(state, facts, status):
    task = facts["label"]
    code = status.lower() if status in ENDED else "done"
    if code == "done" and facts["ready"]:
        return _followups(state, facts, facts["ready"])
    why = f"the status is {status}" if status in ENDED else f"the stage is DONE, status {one(status)}"
    if code == "done":
        do = [f"nothing. A later change is a new session: /tempo:feature --onto {task} <change>"]
    elif code == "dropped":
        do = [f"nothing. `/tempo:resume {task} revive` brings it back"]
        why += f"; the stored reason: {one((state.get('dropped') or {}).get('why') or 'none')}"
    else:
        do = [f"nothing. `/tempo:resume {task}` is the way back"]
        why += f"; the stored reason: {one(state.get('next') or 'none')}"
    return f"DONE {code}", do, "NIL", why


def _paused(state, facts):
    at = (state.get("paused") or {}).get("at")
    do = [f"nothing until `/tempo:resume {facts['label']}` goes on", *agent_lines(state, facts["dir"], facts["scripts"])]
    return "WAIT paused", do, "NIL", "the task is paused" + (f" since {one(at)}" if at else "")


def _waiting(state, facts):
    dir = facts["dir"]
    quoted = shlex.quote(dir)
    clear = state_cmd(facts, "wait", quoted, "--clear")
    name = one(state.get("waiting") or "")
    agents = agent_lines(state, dir, facts["scripts"])
    if state.get("stage") == "CI-WAIT" and name == "pr.md":
        do = [clear, f"then watch the PR: read {facts['skill']}/references/pr-watch.md, 3.12.1 step 1, and ask again",
              *agents]
        return ("RUN wait-clear", do, "ask again: the PR is watched",
                "stage CI-WAIT waits on pr.md, left by an older TEMPO: no question is open")
    file = in_task(name, dir) if name else None
    base = name.rsplit("/", 1)[-1]
    question = state.get("wait_kind") not in ("pause", "external")
    do = [state_cmd(facts, "wait", quoted)]
    if question:
        do.append((f"the question is in {file}: " if file else "") + tempo_flow_gates.message(state, facts, base))
    if state.get("explain"):
        where = facts["held"].get("3.6.1")
        do.append("the stop carries the explanation: §3.6.1 of " +
                  (f"{facts['skill']}/references/{where}" if where else f"{facts['skill']}/SKILL.md"))
    if question and file and state.get("autopilot"):
        do += _judged_again(state, facts, file, base)
    if state.get("flow") in FLOW_SECTIONS:
        do.append(f"read {_reading(state, facts, sections(state))}")
    if base.startswith("esc-"):
        record = f"record the answer in {file} §6 Answer"
    elif base == "explain.md":
        record = f"record the answer in {file} §4"
    else:
        record = f"record the answer in {file}" if file else "record the answer"
    why = "the task waits on Jorge" + ("" if file else ", and no file is stored with the wait")
    return "ASK waiting", [*do, *agents], f"{record}, then {clear}", why


def _judged_again(state, facts, file, base):
    """What autopilot may do with a question that waits; nothing for one that only Jorge answers."""
    if state.get("explain") or state.get("flow") in FLOW_SECTIONS \
            or base == "plan.md" and state.get("mode") == "PLAN-ONLY":
        return []
    command = f"python3 {shlex.quote(facts['scripts'] + '/tempo_asks.py')} critical {shlex.quote(file)}"
    return [command,
            "autopilot is on: only `CRITICAL: NO` lets the recommendation be taken, never for a GATE-CLARIFY question: "
            f"record it as {facts['skill']}/references/autopilot.md 4.5.2 and 4.5.3 say, with its decide, after the wait "
            "is cleared. With any other result the question stays Jorge's"]


def _in_flight(state, facts, stage, agents):
    """A moved stage with agents in flight: what its rule allows beside them, else wait."""
    workspace = state.get("flow") == "WORKSPACE"  # its stage rules only name its file
    beside = BESIDE[stage](state, facts) if stage in BESIDE and not workspace else None
    children = _child_line(state, facts)
    if beside:
        action, do, then, why = beside
        return action, [*do, *agents, *children], then, why
    do = [*agents, *children]
    if workspace:
        do += STAGES[stage](state, facts)[1]
    log = state_cmd(facts, "log", shlex.quote(facts["dir"]), "<STAGE> <artifact> <PASS|FAIL|BLOCKED>")
    then = f"record each reply ({log}, `wo` or `agent done`), then ask again"
    return "WAIT agents", do, then, f"{len(state['agents'])} agent(s) in flight, and no step goes on beside them"


def _running(state, facts, stage):
    dir = facts["dir"]
    agents = agent_lines(state, dir, facts["scripts"])
    stop = tempo_flow_gates.open_stop(state, facts)
    if stop:
        action, do, then, why = stop
        if state.get("flow") in FLOW_SECTIONS:
            do = [*do, f"read {_reading(state, facts, sections(state))}"]
        return action, [*do, *agents], then, why
    if not agents:
        gated = tempo_flow_gates.gate_plan(state, facts)
        if gated:
            return gated
    if has_rule(state):
        answer = _in_flight(state, facts, stage, agents) if agents else STAGES[stage](state, facts)
        action, do, then, why = answer
        if action.startswith(("READ", "WAIT agents")):
            return answer
        rules_of_every_step = (f"read {facts['skill']}/references/after-stage.md once in this session: its rules hold "
                               "for every step")
        return action, [*do, rules_of_every_step], then, why
    reading = _reading(state, facts, sections(state))
    step = one(state.get("next") or "")
    stored = f"the stored Next action: \"{step}\""
    rule = f"the engine has no rule for stage {stage} yet"
    log = state_cmd(facts, "log", shlex.quote(dir), "<STAGE> <artifact> <PASS|FAIL|BLOCKED>")
    if agents:
        beside = f"read {reading}: a step they allow beside a running agent goes on now; " + \
                 (stored if step else "no Next action is stored")
        do = [*agents, beside, *_child_line(state, facts)]
        then = f"record each reply as the section says ({log}, `wo` or `agent done`)"
        return "WAIT agents", do, then, f"{len(state['agents'])} agent(s) in flight; {rule}"
    if step:
        go = f"go on from {stored}"
    elif state.get("log"):
        newest = " | ".join(one(x) for x in state["log"][-1])
        go = ("no Next action is stored; the newest log entry is the finished step: "
              f"{newest}. Go on to what the section names for that result, and do not run that stage again")
    else:
        go = "no Next action and no log entry are stored: start the stage from its section"
    do = [f"read {reading}, then {go}", *_child_line(state, facts)]
    return "READ section", do, f"as the section says ({log} --to <next stage> --next \"<step>\")", rule


def next_action(state, facts):
    """The answer for one task. The first that holds: claimed, ended, paused, waiting, an open stop, agents in flight, the
    gate of the plan, the stage."""
    state = state or {}
    stage, task = "NIL", facts["label"]
    if facts["claimed"]:
        kind = _claimed(facts)
    else:
        stage, task = one(state.get("stage") or "NIL"), one(state.get("task") or facts["label"])
        status = state.get("status") or "RUNNING"
        if status in ENDED or stage == "DONE":
            kind = _ended(state, facts, status)
        elif state.get("paused"):
            kind = _paused(state, facts)
        elif status == "WAITING-ON-JORGE":
            kind = _waiting(state, facts)
        else:
            kind = _running(state, facts, stage)
    action, do, then, why = kind
    return {"task": flat(task), "dir": flat(facts["dir"]), "stage": stage, "action": action,
            "do": [flat(x) for x in do], "then": flat(then), "why": flat(why)}
