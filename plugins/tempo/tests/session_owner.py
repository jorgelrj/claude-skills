"""The session files a test writes so that a hook it runs sees its task, whichever owner the hook finds.

A hook asks tempo_procs.find_owner(): the Claude Code process above it, else the inherited TEMPO_OWNER. Which of the
two that is can change in the middle of a test. A long suite started through tempo_run.py runs in a detached worker,
and once the front call returns there is no Claude Code process above it any more. So a test registers its task for
both owners it can see.
"""
import json
import subprocess
import sys
from pathlib import Path

PROCS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_procs.py"


def owners(env):
    """The owners a hook run with `env` can find, now or later."""
    found = subprocess.run([sys.executable, str(PROCS), "owner"], capture_output=True, text=True,
                           env=env).stdout.strip()
    return {o for o in (found, env.get("TEMPO_OWNER", "")) if o.isdigit() and int(o)}


def register(cache, tasks, env):
    """Write the session file of each owner: the task folders `tasks`, under the TEMPO_CACHE `cache`."""
    sessions = Path(cache) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    for owner in owners(env):
        (sessions / f"{owner}.json").write_text(json.dumps([str(t) for t in tasks]), encoding="utf-8")


def spread(cache, env):
    """Give every owner what a command such as `claim` registered for the one it found. Nothing when it registered
    none, so a test of that registration still fails without it."""
    tasks = [t for f in sorted((Path(cache) / "sessions").glob("*.json"))
             for t in json.loads(f.read_text(encoding="utf-8"))]
    if tasks:
        register(cache, list(dict.fromkeys(tasks)), env)
