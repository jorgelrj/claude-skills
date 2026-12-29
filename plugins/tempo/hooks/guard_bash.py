#!/usr/bin/env python3
"""TEMPO guard: the one PreToolUse hook for Bash and PowerShell. It runs the checks of guard_spawn.py and guard_push.py in one Python
process and prints one JSON object, or nothing: Claude Code ignores all of an output that holds two.

The push check runs first and its deny is final: it is printed at once and the spawn check is not started, so that no
command the spawn check is slow on takes the push deny with it (a long regex holds the GIL, and then no timer fires).
Without a push deny the spawn check runs too; their systemMessages are joined, each said once. A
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
import time

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
CHECKS = (("push guard", "guard_push"), ("spawn guard", "guard_spawn"))  # in the order they run and speak
DEADLINE_S = 12.0  # below the hook's 15 s in hooks.json
RERUN_S = 10.0  # for the run again on a fixed Python, its probe included
AGAIN = "TEMPO_PYTHON_SWITCH"  # set for the run again (tempo_python.MARK)
END = "TEMPO_HOOK_END"  # for that run: the time.time() by which it has to have printed (tempo_python.rerun_hook)


def combine(decided, broke, late):
    """The one object for what the checks said (`decided`: name to object or None), what crashed (`broke`: name and
    error) and the guards that did not finish (`late`); None for nothing to say."""
    said = [decided[name] for name, _ in CHECKS if decided.get(name)]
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
        out["hookSpecificOutput"] = denies[0]  # one at most: main() stops at a push deny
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

    deadline = DEADLINE_S
    if os.environ.get(AGAIN) and os.environ.get(END):  # what the first run has left for this one
        deadline = max(min(float(os.environ[END]) - time.time(), DEADLINE_S), 0.1)
    end = time.monotonic() + deadline
    timer = threading.Timer(deadline, too_late)
    timer.daemon = True
    timer.start()
    again = None
    with contextlib.redirect_stdout(held):
        for name, module in CHECKS:
            try:
                limit = max(min(RERUN_S, end - time.monotonic() - 0.5), 0.1)
                decided[name] = importlib.import_module(module).check(raw, broke, limit)
            except Exception as e:
                broke.append((name, e))
                decided[name] = None
            except BaseException as e:
                tempo_state = sys.modules.get("tempo_state")
                if not (tempo_state and isinstance(e, tempo_state.Reran)):
                    raise
                again = e
                break
            if "hookSpecificOutput" in (decided[name] or {}):  # final: nothing later may cost it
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
