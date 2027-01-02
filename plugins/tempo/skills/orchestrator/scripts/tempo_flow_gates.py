"""TEMPO flow, stops: how a question for Jorge is raised, judged, accepted and asked (docs/tempo-engine-design.md).

It does no input or output and imports only tempo_say. An answer is (action, do, then, why), as in the stage modules,
which raise every stop with raise_stop or gate. A stop's file is esc-<N>.md, spec.md (GATE-SPEC), plan.md (GATE-PLAN)
or explain.md (GATE-EXPLAIN). Whether autopilot may take its recommendation is the verdict of tempo_asks.critical,
which tempo_facts reads into `open_stop` and `gates`; in doubt the question is Jorge's.

raise_stop(state, facts, code, kind, words, why, file): a stage rule raises a stop.
open_stop(state, facts): the newest escalation that was written and neither waited on nor accepted, else None.
gate(state, facts, code, kind, file, words, why): GATE-SPEC or GATE-PLAN that is due, else None.
gate_plan(state, facts): the gate of plan.md at PLANNED, or at PLAN of a workspace task, else None.

A DO line that starts with a command is that command alone, so it can be run as printed.
"""
import re
import shlex
from pathlib import PurePosixPath

from tempo_say import one, script, state_cmd, unplaced

q = shlex.quote

ALWAYS_ASK = ("GATE-CLARIFY", "GATE-EXPLAIN")
REPORT_FLOWS = ("QA", "INV")
CODES = ("DATA real data lost or migrated; SECRETS secrets, accounts or money; ACCESS permissions opened; HIGH a HIGH "
         "finding shipped; SCOPE scope added or dropped (a deploy, a force-push or a deleted remote branch too); SOURCE "
         "a missing source")


def autopilot_rule(facts, number):
    """Where the autopilot rule `number` is, for a stage module to name."""
    return f"{facts['skill']}/references/autopilot.md {number}"


def _always(state, kind):
    """Whether only Jorge answers this kind here, whatever the file says: no verdict is asked for it."""
    return (kind in ALWAYS_ASK or state.get("flow") in REPORT_FLOWS
            or kind == "GATE-PLAN" and state.get("mode") == "PLAN-ONLY"
            or kind in ("GATE-SPEC", "GATE-PLAN") and bool(state.get("explain")))


def _cmd(facts, verb, *words):
    return state_cmd(facts, verb, q(facts["dir"]), *words)


def _task(state, facts):
    return one(state.get("task") or facts["label"])


def message(state, facts, file):
    """The line that says what Jorge is sent after `wait`."""
    reply = f"/tempo:resume {_task(state, facts)} <answer> later"
    head = "send Jorge one message of its own: the TEMPO WAITING: line that wait printed last, copied as is, then "
    if file == "explain.md":
        return (f"{head}explain.md §1 to §3 as written and \"Reply yes to build it this way, tell me what to change, or "
                f"{reply}.\"; open no dialog ({facts['skill']}/references/explain.md 4.4.1)")
    none = (" (when §5 of the file is NIL, say that nothing is recommended and ask for a letter, in place of \"Reply "
            "yes to accept\")") if file.startswith("esc-") else ""
    return (f"{head}the question, the lettered options, the recommendation and \"Reply yes to accept, or {reply}.\"{none} "
            f"(§4.2 step 3 of {facts['skill']}/SKILL.md)")


def _record(facts, file):
    """How the answer to the stop of `file` is recorded."""
    where = f"{file} §6 Answer" if file.startswith("esc-") else f"{file} §4" if file == "explain.md" else file
    return (f"record the answer in {where}, then {_cmd(facts, 'wait', '--clear')} (§4.3 of "
            f"{facts['skill']}/SKILL.md)")


def _write(facts, kind, file, recommended=True):
    """[the step that writes an escalation]; a gate's document is its question and is there already."""
    if not file.startswith("esc-"):
        return []
    what = ("with a recommended option and its Critical: line, which says what that option does" if recommended else
            "with no recommendation: its §5 is NIL and its line reads Critical: NO-RECOMMENDATION")
    return [f"write {facts['dir']}/{file} from its template, kind {kind}, {what} "
            f"({facts['skill']}/references/gates.md 4.1; §4.2 step 1 of {facts['skill']}/SKILL.md)"]


def _wait_steps(state, facts, file):
    steps = [_cmd(facts, "wait", q(file)), message(state, facts, file)]
    if state.get("explain") and file in ("spec.md", "plan.md"):
        steps.append("the stop carries the explanation: the message opens with explain.md §1 to §3, then gives the cost "
                     "lines and the document; no dialog is opened, and his answer answers both "
                     f"({facts['skill']}/references/explain.md 3.6.1 and 4.4.1)")
    return steps


def _asked(state, facts, code, kind, words, why, file, recommended=True):
    do = [*words, *_write(facts, kind, file, recommended), *_wait_steps(state, facts, file)]
    return f"ASK {code}", do, _record(facts, file), why


def raise_stop(state, facts, code, kind, words, why, file="esc-<N>.md", recommended=True):
    """The answer of a stage rule that stops. On autopilot, a kind that is not always asked is only written: the next
    ask judges its file. `recommended` False: nothing is recommended, so the file is coded NO-RECOMMENDATION."""
    if state.get("autopilot") and not _always(state, kind):
        return "RUN stop-file", [*words, *_write(facts, kind, file, recommended)], "then ask again", why
    return _asked(state, facts, code, kind, words, why, file, recommended)


def _why_not(entry, always):
    """Why a stop is Jorge's though autopilot is on, None when its recommendation may be taken."""
    if always:
        return "this kind is always asked"
    if not entry or not entry.get("judged"):
        return "its kind or its verdict cannot be read"
    found = entry.get("critical")
    return f"{found[0]}: {one(found[1])}" if found else None


def _accept_rules(facts, file):
    """What the session checks before it takes a recommendation the script let pass."""
    auto = f"{facts['skill']}/references/autopilot.md"
    return [f"the script found nothing on the critical list ({CODES}) in {file}. IF the recommended choice does "
            f"something on it, THEN correct the Critical: line to that code and ask again ({auto} 4.5.1 step 3)",
            "a stand-in is not a recommendation: when the only options replace something the request, the ticket or a "
            f"linked doc names as the source, raise MISSING-SOURCE instead ({auto} 4.5.1.1)"]


def _decide(facts, kind, question, source):
    return _cmd(facts, "decide", kind, "--question", q(question), "--choice", q("<the recommended option>"), "--why",
                q("<its reason>"), "--instead-of", q("<the best option not taken>"), "--if-wrong",
                q("<what changes if the choice turns out wrong>"), "--from", q(source))


def _yes(facts):
    return (f"then do what Jorge's yes would do, a raised limit included ({facts['skill']}/references/autopilot.md "
            "4.5.2 and 4.5.3); leave --instead-of and --if-wrong out only when the stop has a single option")


def open_stop(state, facts):
    """The answer for the Open stop of the fact `open_stop`; None without one, and `READ unplaced` when it could not be
    read. A fact that is not there at all says there is none."""
    if "open_stop" in facts and facts["open_stop"] is None:
        return unplaced(state, facts, ["open_stop"])
    stop = facts.get("open_stop")
    if not stop:
        return None
    name, kind = one(stop["file"]), stop.get("kind")
    why = f"{name} holds a question that was not asked"
    reason = None
    if state.get("autopilot"):
        reason = _why_not(stop, bool(kind) and _always(state, kind))
        if reason is None:
            do = [*_accept_rules(facts, f"{facts['dir']}/{name}"),
                  f"fill {name} §6 Answer with \"Autopilot: accepted (<letter>), <date>\"",
                  _decide(facts, kind, "<the question>", name),
                  "when the file holds several open questions (a COSTLY stop has up to three D-n), run one decide for "
                  "each, its --question starts with that question's tag, and §6 names the letter of each", _yes(facts)]
            return "RUN accept-stop", do, "then ask again", f"autopilot takes the recommendation of {name}"
        why = f"{why}, and it is Jorge's: {reason}"
    return "ASK stop", _wait_steps(state, facts, name), _record(facts, name), why


# ---------- the gates ----------

def _first_plan_run(facts):
    runs = facts.get("runs")
    if runs is None:
        return None, False
    return min((r["position"] for r in runs if str(r.get("label") or "").startswith("architect")), default=None), True


def _owed(state, kind, file, open_):
    """The open D-n that the accepts of this gate leave open. An accept whose `from` is `<spec.md or plan.md> D-n` settles
    that D-n alone; any other accept of the gate settles the whole document. No question is read."""
    marked = set()
    for made in state.get("decisions") or []:
        if str(made.get("kind")).upper() != kind:
            continue
        mark = re.fullmatch(r"(spec\.md|plan\.md) (D-\d+)", str(made.get("from") or ""))
        if not mark:
            return []
        if mark[1] == file:
            marked.add(mark[2])
    return [d for d in open_ if d not in marked]


def gate(state, facts, code, kind, file, words, why):
    """GATE-SPEC or GATE-PLAN of the document `file`: `RUN accept-gate` on autopilot, else the question; None once it is
    answered. Jorge's answer settles it, autopilot's once no D-n is owed."""
    decided = facts.get("decided")
    since, known = _first_plan_run(facts)
    if decided is None or not known:
        return unplaced(state, facts, ["decided" if decided is None else "runs"])
    if "gates" in facts and facts["gates"] is None:
        return unplaced(state, facts, ["gates"])
    got = decided.get(kind)
    if got and since is not None and got["position"] <= since:
        got = None
    if got and got["by"] == "jorge":
        return None
    entry = (facts.get("gates") or {}).get(file)
    open_ = (entry or {}).get("open") or []
    owed = _owed(state, kind, file, open_)
    if got and not owed:
        return None
    then = "an answer that changes the plan goes to the architect in AMEND mode"
    if state.get("autopilot"):
        reason = _why_not(entry, _always(state, kind))
        if reason is None:
            do = [*words, *_accept_rules(facts, f"{facts['dir']}/{file}")]
            if owed:
                do += [_decide(facts, kind, f"{d}: <the question>", f"{file} {d}") for d in owed]
            else:
                do.append(_decide(facts, kind, f"approve {file}", file))
            do += [_yes(facts), "a recommendation that the document does not already say goes to the architect in "
                                "AMEND mode"]
            return "RUN accept-gate", do, "each command records itself; then ask again", f"autopilot accepts {kind}"
        why = f"{why}; on autopilot it is still Jorge's: {reason}"
    action, do, record, why = _asked(state, facts, code, kind, words, why, file)
    return action, do, f"{record}; {then}", why


def gate_plan(state, facts):
    """The gate of plan.md, when the task stands before it: at PLANNED, or a workspace task at PLAN."""
    stage, workspace = state.get("stage"), state.get("flow") == "WORKSPACE"
    if not (stage == "PLANNED" or workspace and stage == "PLAN"):
        return None
    files = facts.get("files")
    if files is None:
        return unplaced(state, facts, ["files"]) if "files" in facts else None
    if "plan.md" not in files:
        return None
    checker = PurePosixPath(facts["skill"]).parent / "document-standard" / "scripts" / "check_doc.py"
    where = "workspaces.md 6.5" if workspace else "plan-only.md 3.13"
    words = [f"python3 {q(str(checker))} {q(facts['dir'] + '/plan.md')}",
             f"{script(facts, 'tempo_cost.py')} {q(facts['dir'])}",
             f"the message opens with the cost lines, then gives the plan ({facts['skill']}/references/{where})"]
    answer = gate(state, facts, "gate-plan", "GATE-PLAN", "plan.md", words, "the plan waits on its gate")
    if answer is None or answer[0] == "READ unplaced":
        return answer
    if state.get("explain") and "explain.md" not in files:  # the gate carries it, in every mode
        do = [f"write {facts['dir']}/explain.md from its template, from task.md, context.md and plan.md "
              f"({facts['skill']}/references/explain.md 3.6.1)", f"python3 {q(str(checker))} {q(facts['dir'] + '/explain.md')}"]
        return "RUN explain", do, "then ask again", "the plan gate carries the explanation, which is not written"
    if workspace and stage == "PLAN" and state.get("mode") == "PLAN-ONLY":  # a campaign counts a plan at PLANNED
        do = [*words[:2], "a finding of either goes back to the architect once first "
                          f"({facts['skill']}/references/workspaces.md 6.5)",
              _cmd(facts, "set", "--stage PLANNED")]
        return "RUN plan-done", do, "then ask again", "a PLAN-ONLY workspace plan is moved to PLANNED before its gate"
    return answer
