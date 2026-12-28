"""The sessions a test registers so that a hook it runs sees its task, whichever owner the hook finds.

A hook asks tempo_procs.find_owner(): the Claude Code process above it, else the inherited TEMPO_OWNER. Which of the
two that is can change in the middle of a test. A long suite started through tempo_run.py runs in a detached worker,
and once the front call returns there is no Claude Code process above it any more. So a test registers its task for
both owners it can see.
"""
import subprocess
import sys
from pathlib import Path

import state_seed
import tempo_state

PROCS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_procs.py"


def owners(env):
    """The owners a hook run with `env` can find, now or later."""
    found = subprocess.run([sys.executable, str(PROCS), "owner"], capture_output=True, text=True,
                           env=env).stdout.strip()
    return {o for o in (found, env.get("TEMPO_OWNER", "")) if o.isdigit() and int(o)}


def register(cache, tasks, env):
    """Register for each owner the task folders `tasks`, in the store of the TEMPO_CACHE `cache`."""
    for owner in owners(env):
        state_seed.seed_session(int(owner), tasks, cache=cache)


def spread(cache, env):
    """Give every owner what a command such as `claim` registered for the one it found. Nothing when it registered
    none, so a test of that registration still fails without it."""
    with state_seed._in(cache):
        tasks = [d for s in tempo_state.sessions() for d in s["dirs"]]
    if tasks:
        register(cache, list(dict.fromkeys(tasks)), env)
