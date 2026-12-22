#!/usr/bin/env python3
"""TEMPO guard: the judging agents write only their own documents.

PreToolUse hook for Write and Edit. The reviewer, verifier, QA and investigator have the Write tool for their
reports, and their rules say they never edit source; nothing enforced it. In a TEMPO session (see
guard_spawn.py) this hook denies a Write or Edit by one of the roles in ALLOWED to any path outside
its globs. The globs are matched against the part of the path after `.tempo/<task id>/` (any task
id). Claude Code names the calling subagent in `agent_type` (`tempo:reviewer`); the main session
(the orchestrator) has none, and roles not in ALLOWED (builders, architect, ...) pass. Bash is not
read: a judge that writes a file through the shell is not stopped here.

Outside TEMPO sessions it does nothing. Any error in the hook lets the write through.
"""
import fnmatch
import json
import os
import sys

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "orchestrator", "scripts")
# role -> globs under .tempo/<task id>/ (fnmatch: * also matches /). An empty list: no writes at all.
ALLOWED = {
    "reviewer": ["review/*"],
    "verifier": ["findings*"],
    "qa": ["qa*"],
    "scout": ["explore/*"],
    "investigator": ["hypotheses.md", "investigation.md"],  # read-only: it answers, it never fixes (orchestrator 3.3, 13)
}


def denied(agent_type, path, cwd=""):
    """The role whose rule refuses this path, or None."""
    prefix, _, role = (agent_type or "").rpartition(":")
    if prefix != "tempo" or role not in ALLOWED:
        return None
    full = os.path.realpath(os.path.join(cwd or os.getcwd(), path)).replace(os.sep, "/")
    _, sep, rest = full.rpartition("/.tempo/")
    sub = rest.partition("/")[2] if sep else ""
    if sub and any(fnmatch.fnmatchcase(sub, g) for g in ALLOWED[role]):
        return None
    return role


def in_session():
    sys.path.insert(0, SCRIPTS)
    import tempo_procs
    owner = tempo_procs.find_owner()
    f = tempo_procs.SESSIONS / f"{owner}.json"
    if not owner or not f.exists():
        return False
    return any(tempo_procs.task_status(d)[0] not in tempo_procs.ENDED | {"GONE", "UNKNOWN"}
               for d in json.loads(f.read_text(encoding="utf-8")))


def main():
    try:
        data = json.load(sys.stdin)
        path = (data.get("tool_input") or {}).get("file_path") or ""
        role = path and denied(data.get("agent_type"), path, data.get("cwd") or "")
        if not role or not in_session():
            return 0
    except Exception:
        return 0
    where = " or ".join(f".tempo/<task-id>/{g}" for g in ALLOWED[role]) or "nowhere: reply with your findings instead"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            f"TEMPO guard: the {role} judges and never edits; it writes only {where}. "
            f"{path} is outside that. Put what you found in your own document. Do not ask the user."
        ),
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
