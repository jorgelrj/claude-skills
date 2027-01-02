#!/usr/bin/env python3
"""TEMPO next: the one next action of a task, read from its stored state (docs/tempo-engine-design.md, section 3).

  tempo_next.py <task dir> [--json]

Prints, one line each: `TASK: <id>  <dir>`, `STAGE:`, `ACTION: <kind> <code>`, one `DO:` per step, `THEN:` and `WHY:`.
--json prints the same as one object with the keys task, dir, stage, action, do (a list), then and why.
It only reads: no state changes, no event is written and no session is registered, so a second run prints the same.
tempo_flow.py decides. Exit 0 an action was printed; 1 the folder holds no task; 2 the state cannot be read (the store
is busy or broken, old files wait for import, or no Python may open the store), with one line on stderr, and on a usage
error. Import it: held() -> {section: file under references/}. Standard library only.
"""
import argparse
import copy
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempo_python  # noqa: E402
if __name__ == "__main__":  # on a fixed Python, before anything else
    if not (tempo_python.helps() or tempo_python.switch(required=False)):
        print(tempo_python.refusal(), file=sys.stderr)
        sys.exit(2)
import tempo_facts  # noqa: E402
import tempo_flow  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

SCRIPTS = Path(__file__).resolve().parent
SKILL = SCRIPTS.parent
HEADING = re.compile(r"^(?:#+ )?(\d+(?:\.\d+)*) ", re.M)


def held():
    """{section: the file under references/ that holds it}: the first, in name order, with a line that starts with the
    section's number, as a heading or not. A section that SKILL.md holds itself is not in it."""
    out = {}
    for path in sorted((SKILL / "references").glob("*.md")):
        for number in HEADING.findall(path.read_text(encoding="utf-8")):
            out.setdefault(number, path.name)
    return out


def _ready(state):
    """The ids of the follow-ups whose PRs have all merged."""
    state = tempo_state.migrate(copy.deepcopy(dict(state)))
    return [f["id"] for f in state["followups"] if tempo_state.followup_ready(state, f)]


def _children(children):
    """The parent's children{} with the status and stage each child's own state holds now: the parent's record of them
    is as old as its last `child` or `tracker`."""
    out = {}
    for name, c in children.items():
        folder = c.get("folder")
        if folder and not c.get("dropped"):
            try:
                own = tempo_state.read_stored(folder) or tempo_state.read_by_marker(folder)
            except (tempo_state.StoreError, OSError):
                own = {}  # named as not ended: asked itself, it says why it cannot be read
            if own is not None:
                c = {**c, "status": own.get("status"), "stage": own.get("stage")}
        out[name] = c
    return out


def answer(folder):
    """The answer for the task in `folder`, None when it holds none. Only calls that record nothing are made: `read`,
    `show`, `load`, `register` and `is_task` of tempo_state.py write."""
    d = tempo_state._place(folder)[2]  # where the state is read from: from a linked worktree, the main checkout's
    state = tempo_state.read_stored(d) or tempo_state.read_by_marker(d)  # the second: a task that was moved
    claimed = state is None and tempo_state.claimed(d)
    if state is None and not claimed:
        return None
    if state and state.get("children"):
        state = {**state, "children": _children(state["children"])}
    return tempo_flow.next_action(state, {
        **(tempo_facts.gather(state, d) if state else {}),
        "dir": d.as_posix(), "label": d.name, "claimed": claimed, "scripts": SCRIPTS.as_posix(),
        "skill": SKILL.as_posix(), "held": held(), "ready": _ready(state) if state else []})


def text(a):
    return "\n".join([f"TASK: {a['task']}  {a['dir']}", f"STAGE: {a['stage']}", f"ACTION: {a['action']}",
                      *(f"DO: {x}" for x in a["do"]), f"THEN: {a['then']}", f"WHY: {a['why']}"])


def _stop(line, code):
    print(tempo_flow.one(line), file=sys.stderr)
    return code


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        found = answer(a.dir)
    except tempo_state.NotImported as e:
        return _stop(f"NOT IMPORTED: {e}", 2)
    except (tempo_state.StoreError, OSError) as e:
        return _stop(f"tempo_next: the state cannot be read: {e}", 2)
    if found is None:
        return _stop(f"tempo_next: {a.dir} holds no task", 1)
    print(json.dumps(found, ensure_ascii=False) if a.json else text(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
