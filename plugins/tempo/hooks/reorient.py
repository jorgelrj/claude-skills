#!/usr/bin/env python3
"""TEMPO SessionStart hook for `compact`: after the conversation is compacted, name the orchestrator sections to re-read.

Compaction keeps a summary of the conversation, not the orchestrator skill's rules for the stage a task is in. A run
that goes on from the summary alone can skip a check the stage owes. This hook adds one context note per open task:
its stage and status, the orchestrator SKILL.md sections that stage runs under (plus §4, gates and escalations), the
files under references/ (after-stage.md, and those that hold what its sections cite), the command that shows its state,
the tempo_next.py command that prints its one next action, and its next action. A stage that tempo_next.py has a rule
for names no section: the session is sent to that command. The sections and files are those of tempo_flow.py, the only
place that holds the Sections map. A claimed folder with no state gets a line with the
tempo_next.py command when this session registered it.

Which tasks: the open ones this session registered (tempo_procs.py's session registry); when it has none, the open
ones under the .tempo/ folders of the working directory and the folders above it. An ended task (DONE, FAILED,
ABORTED) gets no note, and a claimed folder that only lies in the checkout gets none either.

It also shows what waits on the person, so that a question asked before the compaction is not lost with it: the waiting
list as its stored rows have it (tempo_asks.py), at most five, to the person and to the model, and the campaign this
session watches with its watch command. Not in a fleet worker, which has one task. No open task and nothing that waits:
prints nothing.

It reads only the store, through tempo_state.py and tempo_asks.py, and writes nothing. On a Python that may not
open the store it runs again on the recorded one. A folder whose state cannot be read is left out. Any other error, a
store that cannot be read too, prints nothing, so the session goes on: the guards say that they are off. hooks.json runs it with the matcher `compact`, beside the matcher-less check_update.py entry, which also
fires on compact: each prints its own JSON, and Claude Code shows both.
"""
import json
import os
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
SKILL = PLUGIN / "skills" / "orchestrator" / "SKILL.md"
REFERENCES = SKILL.parent / "references"
NEXT = SCRIPTS / "tempo_next.py"
ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}

MAX_TASKS = 5


def access():
    sys.path.insert(0, str(SCRIPTS))
    import tempo_flow  # noqa: F401 - here, so that the functions below only fetch them
    import tempo_next  # noqa: F401 - main() calls this before it reads stdin: on Windows its import sets the encoding
    import tempo_state
    return tempo_state


def load(d):
    """The state of the task in `d`; None for no task, and for one whose state cannot be read."""
    tempo_state = access()
    try:
        return tempo_state.read_stored(d) or tempo_state.read_by_marker(d)  # the second: a task that was moved
    except tempo_state.StoreError:
        return None


def claimed(d):
    """Whether `d` is a claimed folder with no state; False too for one that cannot be read."""
    tempo_state = access()
    try:
        return tempo_state.claimed(d)
    except tempo_state.StoreError:
        return False


def checkout_tasks(cwd):
    """The folders under .tempo/ in cwd and every folder above it, nearest first."""
    out = []
    for p in [cwd, *cwd.parents]:
        root = p / ".tempo"
        if root.is_dir():
            out += sorted(c for c in root.iterdir() if c.is_dir())
    return out


def open_tasks(cwd, raw):
    """[(folder, state)] of the open tasks to name: the session's, else those of the checkouts above `cwd`. The state
    is None for a claimed folder of the session's own list."""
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
            if not s:
                if not (mine and claimed(d)):
                    continue
            elif (s.get("status") or "RUNNING") in ENDED or s.get("stage") == "DONE":
                continue
            out.append((d, s))
            if len(out) == MAX_TASKS:
                break
        return out


def note(d, s, held):
    """The line of one task. `held`: tempo_next.held(). `s` is None for a claimed folder."""
    import tempo_flow
    command = f"`python3 {shlex.quote(NEXT.as_posix())} {shlex.quote(d.as_posix())}`"
    if s is None:
        return (f"- {d.name} ({d.as_posix()}): claimed, with no state yet. Run {command}: it prints the `init` that is "
                "owed. The request is in this conversation.")
    moved = s.get("stage") in tempo_flow.STAGES and s.get("flow") not in tempo_flow.FLOW_SECTIONS
    secs = [] if moved else tempo_flow.sections(s)
    named = [f"§{x}" for x in secs if x not in tempo_flow.REMOVED]
    where = [] if moved else [f"{', '.join(named)} and §4" if named else "§4"]
    where += [(REFERENCES / x).as_posix() for x in tempo_flow.references(s, secs, held)]
    line = (f"- {s.get('task') or d.name} ({d.as_posix()}): stage {s.get('stage')}, status {s.get('status')}. "
            f"Re-read {', '.join(where)}, and run `python3 {(SCRIPTS / 'tempo_state.py').as_posix()} show {d.as_posix()}`, "
            f"before the next step. Then run {command} and do the one action it prints.")
    if s.get("status") == "WAITING-ON-JORGE" and s.get("waiting"):
        line += f" It waits on Jorge: {(d / s['waiting']).as_posix()}; "
        line += "that command says how to ask again." if moved else "ask again only as §4.2 says."
    elif s.get("next"):
        line += f" Next action: {s['next']}"
    return line


def waiting(session, raw):
    """(the block of the waiting list or "", the notes for the model) of a session that is no fleet worker."""
    if os.environ.get("TEMPO_FLEET"):
        return "", []
    tempo_state = access()
    import tempo_asks
    with tempo_state.short_waits():
        if tempo_state.hook_dirs(0, raw) is None:
            return "", []
        found, notes = tempo_state.asks(), []
        block = tempo_asks.block(tempo_asks.rows(found), MAX_TASKS)
        if block:
            notes.append("TEMPO: this waits on the person, over every session of this machine. Keep it in mind, and name what this session "
                         "asked and has no answer for:\n" + block)
        mine = [a["id"] for a in tempo_asks.asked_by(session, found)]
        if mine:
            notes.append(f"This session asked {', '.join(mine)}: close each with `python3 {(SCRIPTS / 'tempo_asks.py').as_posix()} close <id> "
                         "--answer \"<the words>\"` once it is answered.")
        for name, w in tempo_state.records("watcher", "campaign:", unreadable=[]).items():
            cid = name.partition(":")[2]
            rec = tempo_state.record("campaign", cid) if session and w and w.get("session") == session else None
            if rec and rec.get("state") not in ("DONE", "PARTIAL", "STOPPED"):
                notes.append(f"This session runs the campaign {cid}: read commands/campaign.md step 10 of {PLUGIN.as_posix()} again, and "
                             f"keep `python3 {(SCRIPTS / 'tempo_campaign.py').as_posix()} status {cid} --wait` running in the background. "
                             "Its first lines say what is still open.")
    return block, notes


def main():
    tempo_state = access()  # before stdin is read: see access()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    if data.get("source", "compact") != "compact":
        return
    cwd = Path(data.get("cwd") or os.getcwd())
    try:
        tasks = open_tasks(cwd, raw)
        import tempo_next
        held = tempo_next.held() if tasks else {}  # once per run: it reads every file under references/
        lines = [note(d, s, held) for d, s in tasks]
    except tempo_state.Reran:
        return
    try:
        block, notes = waiting(data.get("session_id"), raw)
    except Exception:  # noqa: BLE001 - the notes on the tasks still go out
        block, notes = "", []
    text = ("TEMPO: the conversation was compacted while these TEMPO tasks are open. The summary does not carry the "
            f"orchestrator's rules: re-read what each line names, the sections of {SKILL.as_posix()} among them (and §0 for the script paths), "
            "before you act on a task you are running here. Ignore a task another session runs. Agents in flight keep running: "
            "a compaction is not a restart, so send them no message for it.\n" + "\n".join(lines))
    text = "\n".join([*([text] if lines else []), *notes])
    if text:
        print(json.dumps({**({"systemMessage": "TEMPO: " + block} if block else {}),
                          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
