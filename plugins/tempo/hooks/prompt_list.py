#!/usr/bin/env python3
"""TEMPO UserPromptSubmit hook: what waits on the person, at the moment they write.

- Back after half an hour without a prompt in any session of this machine: the whole waiting list, once, as the
  `tempo_dash.py waiting` lines (a systemMessage for the person, context for the model).
- This session's own open questions (tempo_asks.py add): the model is told which ones this message may answer.
- A message that says something is merged or approved, while TEMPO records PRs of this repo as open: the model is told to
  check them on GitHub, and to correct the person first when one is still open.

It asks nothing over the network and never changes the prompt. A fleet worker, a headless session and a background task's
notice are no person: nothing is printed or noted. On a Python that may not open the store it runs again on the recorded
one. Any error prints nothing, so the prompt goes on.
"""
import json
import os
import re
import sys
import threading
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "orchestrator" / "scripts"
CLAIM = re.compile(r"\b(?:merged|approved|landed|shipped|all done)\b", re.I)
MAX_PRS = 8
LIST_S = 2.5  # seconds the list may take to build: hooks.json ends the hook after 5


def fresh():
    """The items of the waiting list as they are now; None when that fails or takes longer than LIST_S: the stored rows are
    the same list as it was last brought in line."""
    got = []

    def look():
        try:
            import tempo_dash
            got.append(tempo_dash.waiting(check=False)["items"])
        except Exception:  # noqa: BLE001
            pass

    worker = threading.Thread(target=look, daemon=True)
    worker.start()
    worker.join(LIST_S)
    return got[0] if got else None


def main():
    raw = sys.stdin.read()
    data = json.loads(raw or "{}")
    prompt = str(data.get("prompt") or "")
    if os.environ.get("TEMPO_FLEET") or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk") \
            or prompt.lstrip().startswith("<task-notification>"):
        return
    sys.path.insert(0, str(SCRIPTS))
    import tempo_state
    cwd = str(data.get("cwd") or os.getcwd())
    with tempo_state.short_waits():
        try:
            if tempo_state.hook_dirs(0, raw) is None:
                return
        except tempo_state.Reran:
            return
        import tempo_asks
        gone = tempo_state.person_here()
        found, block, notes = tempo_state.asks(), "", []
        if gone is not None and gone >= tempo_asks.AWAY_S:
            items = fresh()
            block = tempo_asks.block(tempo_asks.rows(found) if items is None else items)
            if block:
                notes.append("TEMPO: the person is back after a while and was shown this list of what waits on them:\n" + block)
        for a in tempo_asks.asked_by(data.get("session_id"), found):
            notes.append(f"TEMPO: you asked {a['id']}: {a['item'].get('question') or a['item']['what']} If this message answers it, run "
                         f"`python3 {(SCRIPTS / 'tempo_asks.py').as_posix()} close {a['id']} --answer \"<the words>\"`.")
        if CLAIM.search(prompt):
            import tempo_dash
            looks = tempo_dash.live_cache()
            prs = [f"{url} ({task})" for url, task in tempo_asks.recorded_open(cwd)
                   if (looks.get(url) or {}).get("state") not in tempo_dash.CLOSED]
            if prs:
                more = f" and {len(prs) - MAX_PRS} more" if len(prs) > MAX_PRS else ""
                notes.append(f"TEMPO: these PRs of this repo are recorded as open: {', '.join(prs[:MAX_PRS])}{more}. If the person says that "
                             f"such a PR is merged or that all are, run `python3 {(SCRIPTS / 'tempo_asks.py').as_posix()} check --repo "
                             f"\"{Path(cwd).as_posix()}\"` before you act on it. When it prints an `OPEN:` line, say first which PR is still open.")
    out = {}
    if block:
        out["systemMessage"] = "TEMPO: " + block
    if notes:
        out["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": "\n".join(notes)}
    if out:
        print(json.dumps(out))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(0)
