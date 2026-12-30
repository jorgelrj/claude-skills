"""TEMPO say: what the engine's stage rules share to word an answer (docs/tempo-engine-design.md, section 4).

It does no input or output and imports no TEMPO module. An answer is (action, do, then, why). `facts` holds `dir`
(the task folder, absolute posix path), `scripts` and `skill` (absolute posix paths). Text a task holds is put on one
line with `one` or `flat`, and quoted with shlex when it goes into a command. JUDGES: {name of a judgement code: its
choices}, what `tempo_state.py judge` takes.
"""
import os
import shlex
from pathlib import PurePath
from typing import NamedTuple

JUDGES = {
    "search": ("found", "thin"),
    "external": ("yes", "no"),
    "local-ids": ("clean", "reworded"),
    "plan": ("ok", "raise", "keep", "return"),
    "scope": ("pass", "fix", "amend"),
    "deviation": ("none", "amended", "fixed"),
    "drift": ("none", "rebased", "skipped"),
    "integrate": ("script", "agent"),
    "lane-limits": ("s", "m"),
    "repro-guard": ("pass", "fail"),
    "round-kind": ("full", "narrow"),
    "card-news": ("none", "stop", "handled"),
    "loop-limit": ("round", "ship", "plan", "drop"),
    "fix-chain": ("plan", "cut", "ship"),
    "reading": ("plan", "keep"),
    "gate-pr": ("ship", "round", "stop"),
    "known-risks": ("recorded",),
    "docs-status": ("none", "owed"),
    "docs-fix": ("done", "left"),
    "docs-deliver": ("ok", "fallback", "failed"),
    "audit": ("pass", "fix", "high", "stop", "accepted"),
    "ship-audit": ("pass", "fix", "high", "stop", "accepted"),
    "fold": ("done", "skipped"),
    "pushed": ("yes", "local"),
    "qa-comment": ("posted", "failed", "off"),
    "after-pr": ("done",),
    "ci-verdict": ("green", "merged", "closed", "stuck", "error", "conflict", "red", "review"),
    "ci-round": ("done", "rerun", "stuck"),
    "children-watch": ("started",),
}


class Rule(NamedTuple):
    kind: str  # CHECK, REFUSE, PRINT, JUDGE, AGENT or DROP (design section 5)
    where: str  # what holds the rule now
    words: str  # the rule in short


def rules(kind, where, rows):
    """{number: Rule} of the ledger rows (number, words)."""
    return {number: Rule(kind, where, words) for number, words in rows}


def one(value):
    """Stored text on one line, so that none of it can pass for a line of the answer."""
    return " ".join(str(value).split())


def flat(value):
    """`value` with its line breaks as spaces; its other spacing stays."""
    return " ".join(value.splitlines())


def script(facts, name):
    """`python3 <path of the script name>`, quoted for a shell."""
    return f"python3 {shlex.quote(facts['scripts'] + '/' + name)}"


def state_cmd(facts, *words):
    """A tempo_state.py command; a word that holds stored text is quoted by the caller."""
    return " ".join([script(facts, "tempo_state.py"), *words])


def architect_runs(runs):
    """The architect's runs that ended: each is a plan call that wrote or changed orders."""
    return [r for r in runs if str(r.get("label") or "").startswith("architect") and r["end"] is not None]


def plan_checks(facts, orders, code, raise_to):
    """(do, then) of the checks of the orders after an architect call, at HANDOFF and at BUILD (3.7). `raise_to`: the
    lane a re-size may move the task to, None where the lane is not sized again."""
    q = shlex.quote
    choices = ("ok", "raise", "keep", "return") if raise_to else ("ok", "keep", "return")
    do = [f"{script(facts, 'tempo_spec_slice.py')} {q(facts['dir'])}",
          f"{script(facts, 'tempo_spec_slice.py')} {q(facts['dir'])} --check",
          f"{script(facts, 'tempo_cost.py')} {q(facts['dir'])}"]
    do += [f"{one(key)} changes: {one(', '.join(order.get('files') or [])) or 'NIL'}"
           for key, order in sorted(orders.items())]
    do += [f"check the orders and their §5 lines{' and the re-size of the lane' if raise_to else ''} "
           f"({facts['skill']}/references/plan.md 3.7)",
           f"a source the architect reports missing: {facts['skill']}/references/after-stage.md 2.4"]
    verdict = "ok: all holds. return: a SLICE: FAIL, a bad cost line or a §5 line goes back to the architect. "
    if raise_to:
        verdict += (f"raise: {state_cmd(facts, 'set', q(facts['dir']), '--lane', q(raise_to))} and write the reason to "
                    f"{facts['dir']}/lane.md. ")
    do.append(verdict + "keep: Jorge set the lane, so write `Lane <lane> kept (set by Jorge): <reason>` in "
              f"{facts['dir']}/lane.md")
    then = state_cmd(facts, "judge", q(facts["dir"]), code, q(f"<{'|'.join(choices)}>"), "--why", q("<reason>"))
    return do, then


def in_task(path, dir):
    """A stored path as an absolute one: it is relative to the task folder, or, from `.tempo/` on, to the checkout."""
    path = one(path)
    if os.path.isabs(path):
        return PurePath(path).as_posix()
    checkout, found, _ = dir.rpartition("/.tempo/")
    path = PurePath(path).as_posix()
    return f"{checkout}/{path}" if found and path.startswith(".tempo/") else f"{dir}/{path}"


def unplaced(state, facts, missing):
    """The answer when a fact that a stage rule needs is unknown: the stored Next action is quoted, nothing is guessed."""
    step = one(state.get("next") or "")
    if step:
        go = f"go on from the stored Next action: \"{step}\""
    else:
        go = f"no Next action is stored: read the state with {state_cmd(facts, 'show', shlex.quote(facts['dir']))}"
    log = state_cmd(facts, "log", shlex.quote(facts["dir"]), "<STAGE> <artifact> <PASS|FAIL|BLOCKED>")
    then = f"record the step ({log} --to <next stage> --next \"<step>\")"
    why = f"the engine cannot place the step: unknown fact(s): {', '.join(one(x) for x in missing)}"
    return "READ unplaced", [go], then, why


def to_lane_m(state, facts, reasons):
    """The answer that moves a task out of the fast lane to lane M, with its work kept."""
    said = "; ".join(one(x) for x in reasons)
    do = [state_cmd(facts, "set", shlex.quote(facts["dir"]), "--lane M --fast off"),
          f"tell the user in one line, and write it to {facts['dir']}/lane.md: \"Lane S → M: {said}\""]
    return "RUN to-lane-m", do, "the command records itself", f"the fast lane does not hold: {said}"
