#!/usr/bin/env python3
"""TEMPO Notification hook (`permission_prompt`): a permission prompt nobody answered for two minutes is on the waiting list.

Claude Code sends that notification once a prompt was open for about six seconds and nobody typed. hooks.json runs this
script with `async`, so nothing waits for it. It looks every few seconds whether the prompt is still open
(tempo_asks.prompt_open) and ends without a word once it is not. After two minutes it writes the prompt into the store
(tempo_asks.add_prompt) and has it alerted. The row is closed by the first look at the list after the answer.

It prints nothing and decides nothing: TEMPO never approves or refuses a prompt. A fleet worker (its BLOCKED status covers
its prompts), a headless session and a folder without TEMPO are left out. Any error ends it.
"""
import json
import os
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "orchestrator" / "scripts"
SEEN_S = 6  # the notification comes this long after the prompt
OPEN_S = 120  # a prompt is on the list from this age on
LOOK_S = 10


def in_tempo(cwd):
    """Whether `cwd`, a folder above it or its repo's main checkout has a `.tempo`. The one in the home folder is the store's."""
    import tempo_procs
    home, here = Path.home().resolve(), Path(cwd).resolve()
    return any(d != home and (d / ".tempo").is_dir() for d in (here, *here.parents, Path(tempo_procs.repo_id(cwd)).parent))


def main():
    if sys.platform == "win32" and hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    raw = sys.stdin.read()
    data = json.loads(raw or "{}")
    if data.get("notification_type") != "permission_prompt" or not data.get("session_id") or os.environ.get("TEMPO_FLEET") \
            or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return
    sys.path.insert(0, str(SCRIPTS))
    cwd = str(data.get("cwd") or os.getcwd())
    if not in_tempo(cwd):
        return
    import tempo_asks
    import tempo_state
    again = os.environ.get("TEMPO_HOOK_END")  # the same hook on the recorded Python: the wait is over
    since = time.time() - (OPEN_S if again else SEEN_S)
    item = tempo_asks.prompt_item(data["session_id"], data.get("transcript_path"), cwd, since)
    while not again and time.time() < since + OPEN_S:
        time.sleep(max(0.0, min(LOOK_S, since + OPEN_S - time.time())))
        if tempo_asks.prompt_open(item) is False:
            return
        if tempo_asks.next_prompt(item):  # answered, and the session shows its next prompt: that one has two minutes of its own
            since = item["since"] = time.time()
    try:
        if tempo_state.hook_dirs(0, raw, 20) is None:
            return
    except tempo_state.Reran:
        return
    if tempo_asks.add_prompt(item):
        tempo_asks.spawn_sync()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(0)
