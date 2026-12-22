#!/usr/bin/env python3
"""TEMPO SessionStart hook for `compact`: after the conversation is compacted, name the orchestrator sections to re-read.

Compaction keeps a summary of the conversation, not the orchestrator skill's rules for the stage a task is in. A run
that goes on from the summary alone can skip a check the stage owes. This hook adds one context note per open task:
its stage and status, the orchestrator SKILL.md sections that stage runs under (plus §2, after every stage, and §4,
gates and escalations), its state.md and its next action.

Which tasks: the open ones this session registered (tempo_procs.py's session registry); when it has none, the open
ones under the .tempo/ folders of the working directory and the folders above it. An ended task (DONE, FAILED,
ABORTED) gets no note. No open task: prints nothing.

It reads only state.json files and the session registry, and writes nothing. Any error prints nothing, so the session
goes on. hooks.json runs it with the matcher `compact`, beside the matcher-less check_update.py entry, which also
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


def load(d):
    try:
        s = json.loads((Path(d) / "state.json").read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else None
    except (OSError, ValueError):
        return None


def session_tasks():
    """The task folders this session registered (tempo_procs.py), or [] when it registered none."""
    try:
        sys.path.insert(0, str(SCRIPTS))
        import tempo_procs
        owner = tempo_procs.find_owner()
        f = tempo_procs.SESSIONS / f"{owner}.json"
        if not owner or not f.is_file():
            return []
        return [Path(d) for d in json.loads(f.read_text(encoding="utf-8")) if isinstance(d, str)]
    except Exception:
        return []


def checkout_tasks(cwd):
    """Task folders under .tempo/ in cwd and every folder above it, nearest first."""
    out = []
    for p in [cwd, *cwd.parents]:
        root = p / ".tempo"
        if root.is_dir():
            out += sorted(c for c in root.iterdir() if (c / "state.json").is_file())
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
            f"Re-read {where}§2 and §4, and {(d / 'state.md').as_posix()}, before the next step.")
    if s.get("status") == "WAITING-ON-JORGE" and s.get("waiting"):
        line += f" It waits on Jorge: {(d / s['waiting']).as_posix()}; ask again only as §4.2 says."
    elif s.get("next"):
        line += f" Next action: {s['next']}"
    return line


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        data = {}
    if data.get("source", "compact") != "compact":
        return
    cwd = Path(data.get("cwd") or os.getcwd())
    seen, lines = set(), []
    for d in session_tasks() or checkout_tasks(cwd):
        key = os.path.realpath(d)
        if key in seen:
            continue
        seen.add(key)
        s = load(d)
        if not s or (s.get("status") or "RUNNING") in ENDED or s.get("stage") == "DONE":
            continue
        lines.append(note(Path(d), s))
        if len(lines) == MAX_TASKS:
            break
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
