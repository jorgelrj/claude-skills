#!/usr/bin/env python3
"""TEMPO SessionStart hook for `compact`: after the conversation is compacted, name the orchestrator sections to re-read.

Compaction keeps a summary of the conversation, not the orchestrator skill's rules for the stage a task is in. A run
that goes on from the summary alone can skip a check the stage owes. This hook adds one context note per open task:
its stage and status, the orchestrator SKILL.md sections that stage runs under (plus §2, after every stage, and §4,
gates and escalations), the command that shows its state and its next action.

Which tasks: the open ones this session registered (tempo_procs.py's session registry); when it has none, the open
ones under the .tempo/ folders of the working directory and the folders above it. An ended task (DONE, FAILED,
ABORTED) gets no note. No open task: prints nothing.

It reads only task states and the session registry, through tempo_state.py, and writes nothing. On a Python that may not
open the store it runs again on the recorded one. A folder whose state cannot be read is left out. Any other error, a
store that cannot be read too, prints nothing, so the session goes on: the guards say that they are off. hooks.json runs it with the matcher `compact`, beside the matcher-less check_update.py entry, which also
fires on compact: that one prints a top-level systemMessage, this one hookSpecificOutput.additionalContext, so the two
never set the same key.
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
SKILL = PLUGIN / "skills" / "orchestrator" / "SKILL.md"
ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}

# The orchestrator SKILL.md sections each stage runs under.
SECTIONS = {
    "TRIAGE": ["3.1"], "EXPLORE": ["3.2"], "INVESTIGATE": ["3.3"], "REPRODUCE": ["3.4"], "ROOT-CAUSE": ["3.5"],
    "SPEC": ["3.6"], "HANDOFF": ["3.7"], "PLAN": ["6.5"], "PLANNED": ["3.13", "3.14"], "SLICES": ["9"],
    "BUILD": ["3.8"], "INTEGRATE": ["3.9"], "REVIEW": ["3.10"], "QA": ["3.11"], "SHIP": ["3.12"],
    "CI-WAIT": ["3.12.1"], "REPOS": ["6.6"], "JOINT-QA": ["6.7"],
}
# Report-only flows run under their own sections, whatever the stage name (/tempo:qa, /tempo:investigate).
FLOW_SECTIONS = {"QA": ["12"], "INV": ["13"]}
MAX_TASKS = 5


def access():
    sys.path.insert(0, str(SCRIPTS))
    import tempo_state
    return tempo_state


def load(d):
    """The state of the task in `d`; None for no task, and for one whose state cannot be read."""
    tempo_state = access()
    try:
        return tempo_state.read_stored(d) or tempo_state.read_by_marker(d)  # the second: a task that was moved
    except tempo_state.StoreError:
        return None


def checkout_tasks(cwd):
    """The folders under .tempo/ in cwd and every folder above it, nearest first."""
    out = []
    for p in [cwd, *cwd.parents]:
        root = p / ".tempo"
        if root.is_dir():
            out += sorted(c for c in root.iterdir() if c.is_dir())
    return out


def open_tasks(cwd, raw):
    """[(folder, state)] of the open tasks to name: the session's, else those of the checkouts above `cwd`."""
    tempo_state = access()
    import tempo_procs
    with tempo_state.short_waits():
        mine = tempo_state.hook_dirs(tempo_procs.find_owner(), raw)
        if mine is None:
            return []
        seen, out = set(), []
        for d in [Path(d) for d in mine] or checkout_tasks(cwd):
            key = os.path.realpath(d)
            if key in seen:
                continue
            seen.add(key)
            s = load(d)
            if not s or (s.get("status") or "RUNNING") in ENDED or s.get("stage") == "DONE":
                continue
            out.append((d, s))
            if len(out) == MAX_TASKS:
                break
        return out


def sections(s):
    secs = list(FLOW_SECTIONS.get(s.get("flow")) or SECTIONS.get(s.get("stage"), []))
    if s.get("overlap"):  # review and QA run beside the integrate (3.9.1)
        secs += [x for x in ("3.10", "3.11") if x not in secs]
    if s.get("explain") and s.get("stage") in ("SPEC", "HANDOFF", "TRIAGE", "EXPLORE", "ROOT-CAUSE"):
        secs.append("3.6.1")
    if s.get("mode") == "PLAN-ONLY" and "3.13" not in secs:
        secs.append("3.13")
    if s.get("autopilot"):
        secs.append("4.5")
    return secs


def note(d, s):
    secs = sections(s)
    where = ", ".join(f"§{x}" for x in secs) + (" and " if secs else "")
    line = (f"- {s.get('task') or d.name} ({d.as_posix()}): stage {s.get('stage')}, status {s.get('status')}. "
            f"Re-read {where}§2 and §4, and run `python3 {(SCRIPTS / 'tempo_state.py').as_posix()} show {d.as_posix()}`, "
            "before the next step.")
    if s.get("status") == "WAITING-ON-JORGE" and s.get("waiting"):
        line += f" It waits on Jorge: {(d / s['waiting']).as_posix()}; ask again only as §4.2 says."
    elif s.get("next"):
        line += f" Next action: {s['next']}"
    return line


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    if data.get("source", "compact") != "compact":
        return
    cwd = Path(data.get("cwd") or os.getcwd())
    tempo_state = access()
    try:
        lines = [note(d, s) for d, s in open_tasks(cwd, raw)]
    except tempo_state.Reran:
        return
    if not lines:
        return
    text = ("TEMPO: the conversation was compacted while these TEMPO tasks are open. The summary does not carry the "
            f"orchestrator's rules: re-read the named sections of {SKILL.as_posix()} (and §0 for the script paths) "
            "before you act on a task you are running here. Ignore a task another session runs.\n" + "\n".join(lines))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
