#!/usr/bin/env python3
"""TEMPO guard: the one PreToolUse hook for Bash. It runs the checks of guard_spawn.py and guard_push.py in one Python
process and prints one JSON object, or nothing: Claude Code ignores all of an output that holds two.

A deny of either check denies, the push reason first when both do; their systemMessages are joined, each said once. A
check that cannot be imported or that crashes lets the command through as before, is named in a systemMessage with why,
and does not stop the other one. A check that needs the store on a Python that may not open it starts this file again on
the recorded fixed one: that run does both checks, and only what it printed is passed on. Claude Code ends a hook after
the `timeout` of hooks.json and runs the command; DEADLINE_S ends this one before that, with what is decided by then and
the name of the guard that did not finish. A process that is cancelled all the same is told by tempo_state.py
(`GUARDS OFF:`).
"""
import contextlib
import importlib
import io
import json
import os
import sys
import threading

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
CHECKS = (("spawn guard", "guard_spawn"), ("push guard", "guard_push"))  # in the order they run
ORDER = ("push guard", "spawn guard")  # in the order they speak
DEADLINE_S = 12.0  # below the hook's 15 s in hooks.json
RERUN_S = 10.0  # for the run again on a fixed Python, its probe included
RERUN_DEADLINE_S = 8.0  # that run's own deadline: it has to print before this one stops it
AGAIN = "TEMPO_PYTHON_SWITCH"  # set for the run again (tempo_python.MARK)


def combine(decided, broke, late):
    """The one object for what the checks said (`decided`: name to object or None), what crashed (`broke`: name and
    error) and the guards that did not finish (`late`); None for nothing to say."""
    said = [decided[name] for name in ORDER if decided.get(name)]
    denies = [o["hookSpecificOutput"] for o in said if "hookSpecificOutput" in o]
    messages = [o["systemMessage"] for o in said if o.get("systemMessage")]
    for name, error in broke:
        why = " ".join(f"{type(error).__name__}: {error}".split())[:300]
        messages.append(f"TEMPO guard: the {name} is off for this command, because it crashed: {why}")
    messages += [f"TEMPO guard: the {name} is off for this command, because it did not finish in time." for name in late]
    out = {}
    if messages:
        out["systemMessage"] = " ".join(dict.fromkeys(messages))
    if denies:
        out["hookSpecificOutput"] = {**denies[0], "permissionDecisionReason":
                                     " ".join(d["permissionDecisionReason"] for d in denies)}
    return out or None


def main():
    try:
        raw = sys.stdin.read()
    except Exception:
        return 0
    out, held = sys.stdout, io.StringIO()  # only a run again writes while the checks run: it is held until the end
    decided, broke, speaking = {}, [], threading.Lock()

    def say(text):
        out.write(text)
        out.flush()

    def answer(late=()):
        found = combine(dict(decided), list(broke), late)
        if found:
            say(json.dumps(found) + "\n")

    def too_late():
        if speaking.acquire(blocking=False):
            answer([name for name, _ in CHECKS if name not in decided])
            os._exit(0)

    timer = threading.Timer(RERUN_DEADLINE_S if os.environ.get(AGAIN) else DEADLINE_S, too_late)
    timer.daemon = True
    timer.start()
    again = None
    with contextlib.redirect_stdout(held):
        for name, module in CHECKS:
            try:
                decided[name] = importlib.import_module(module).check(raw, broke, RERUN_S)
            except Exception as e:
                broke.append((name, e))
                decided[name] = None
            except BaseException as e:
                tempo_state = sys.modules.get("tempo_state")
                if not (tempo_state and isinstance(e, tempo_state.Reran)):
                    raise
                again = e
                break
    speaking.acquire()  # never comes back once too_late() speaks: that one ends the process
    timer.cancel()
    if again:  # that run did both checks
        say(held.getvalue())
        return again.code
    answer()
    return 0


if __name__ == "__main__":
    sys.exit(main())
