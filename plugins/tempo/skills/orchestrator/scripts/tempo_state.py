#!/usr/bin/env python3
"""TEMPO task state: the only access to the control state of a task.

The state lives in the store (tempo_db.py); `show` renders it in the layout of the state template. No state.json,
state.md or events.jsonl is written. A command first imports the old files that wait; `watch`, `db` and a call with
the private option `--no-import` do not, and old files not imported yet make those exit 4 with NOT IMPORTED.
Every command that changes state also adds one event, the history tempo_dash.py shows.
A command changes a task in one transaction of the store, so parallel commands never lose a change. What is slow (git,
`ps`, config and `gh` calls) is read before it, and read again when the task changed meanwhile.
Times come from this machine's clock, never from the caller.

Usage: tempo_state.py <command> <task-dir> [args]
  claim     <tempo-root> [--id KEY [--more]] (reserve a task folder atomically and print its ID. Without --id: the
                                              next T-NNN after the highest one in <tempo-root>, safe when tasks
                                              start in parallel. With --id: that folder; exit 3 and EXISTS when it
                                              is already there, so the caller resumes it. A folder with no state
                                              whose claiming Claude session no longer runs is taken over. --more: when KEY
                                              already holds a task, claim KEY-2, KEY-3 ... instead, another
                                              task on the same ticket, linked to its ledger, tempo_ticket.py)
  init      <dir> --task ID --flow FEATURE|BUG|WORKSPACE|QA|INV --title T --base-branch B --base-commit H
            [--task-branch NAME] [--mode FULL|PLAN-ONLY] [--parent DIR] [--review-limit N] [--qa-limit N]
            [--review-extensions N] [--autopilot] [--ci-limit N] [--explain]
            [--pr-base B] [--below COMMIT:BRANCH:URL]... [--draft] [--from ID] [--fast [--keep-lane]]
            [--brief PATH] [--no-sync]
                                                 (--pr-base: this run's PR base (`--base`, orchestrator 1.0.5), shown
                                                  by `show` in §1; unset, SHIP uses the config's pr.base. --draft: the
                                                  PR opens as a draft and the task never enters CI-WAIT (1.0.6); refused on
                                                  a WORKSPACE flow or with --parent.
                                                  --below: unmerged work the task builds on, shown in §1 as
                                                  `Builds on:`; the options tempo_base.py pick prints (1.0.9).
                                                  --from: the investigation task this one builds on (1.0.8).
                                                  --brief: the brief.md, or its folder, the task was started from;
                                                  stored absolute, shown in §1 as `Brief:`, refused like --from.
                                                  --fast: the task runs the fast lane (1.0.10), one repo, never a
                                                  child task or plan-only; --keep-lane: Jorge set lane S himself.
                                                  --no-sync: the task writes nothing to its ticket (1.0.12),
                                                  shown in §1 as `Ticket sync off:`; refused with flow QA or INV.
                                                  Flow QA (/tempo:qa) starts at stage QA and flow INV
                                                  (/tempo:investigate) at INVESTIGATE; each moves only to DONE:
                                                  they report and never build, orchestrator 12 and 13.
                                                  Under a tempo_fleet.py worker, $TEMPO_FLEET is kept as `fleet`:
                                                  the fleet finds the worker's task folder by it)
  set       <dir> [--lane L] [--stage S] [--status S] [--next TEXT] [--mode M] [--title T]
            [--flow FEATURE|BUG]                 (only at TRIAGE, between these two: the Task Card's Type decides)
            [--task-branch B] [--base-commit H] [--pr URL] [--review-limit N] [--review-extensions N] [--ci-limit N]
            [--autopilot on|off] [--critical on|off [--gate ANSWER]] [--pattern on|off] [--review-hold off]
            [--draft on|off] [--from ID] [--fast on|off]
            [--no-sync on]                       (turn the task's ticket writes off; nothing turns them on again)
            [--linked on|off]                    (tempo_base.py link sets it: the PR is in one GitHub stack with those below)
            [--base-branch B] [--pr-base B] [--below COMMIT:BRANCH:URL]...
                                                 (the options tempo_base.py below prints once the work under the task
                                                  moved; an empty --pr-base or --below clears it)
            [--explain on|off]                   (on while --explain waits for Jorge's answer: a FULL task cannot
                                                  enter BUILD or a later stage until it is off, orchestrator 3.6.1)
                                                 (DONE clears the agents still listed in flight, and the next
                                                  action unless --next comes with it. --pr logs SHIP when the last
                                                  log entry is not SHIP. Stage DONE and status DONE, FAILED or
                                                  ABORTED tear the task down: every process it started stops, see
                                                  tempo_procs.py. --stage other than DONE on a DONE, FAILED or
                                                  ABORTED task needs --status (RUNNING reopens it). --critical on
                                                  or off past TRIAGE needs --gate with Jorge's answer, which the state
                                                  keeps.
                                                  --stage SHIP is refused (exit 1, nothing written) when the task has
                                                  no passing QA on its task branch, as check 3 of tempo_audit.py
                                                  reads it: an accept of check 3 at the head's tree passes it. A task
                                                  with flow_rules below 3, a QA or INV task, a workspace parent and a
                                                  PLAN-ONLY one are not asked)
            (a task with no parent enters BUILD, SLICES or REPOS from an earlier stage, in FULL mode, only once
             the ticket sync `start` ran: `tempo_config.py sync start --task <dir>` records it, see `synced`.
             Refused while the config says the request's ticket syncs on start and none is recorded. Orchestrator
             1.9.1)
            (--stage QA, and `log --to QA`, are refused while a review lens the task owes never ran in a FULL round, or
             code of the task branch changed after the newest reviewed head: `reviews` without the order checks. An
             accept of that head (`decide --accept-audit 6`) lets it through. Not on flow QA or a workspace parent)
            (--fast off after TRIAGE needs lane M or L, in the same command or before. --stage QA and SHIP, and `log --to`
             them, are refused while a task of the fast lane breaks one of its limits, see tempo_lane.py, unless
             --keep-lane was given. Orchestrator 3.1.1)
            (--base-commit is refused on flow INV, whose answers hold at the commit it was read at, orchestrator
             13.3; --draft on is refused on a WORKSPACE flow or a task with a parent, orchestrator 1.0.6)
            (DONE with a PR still OPEN prints `ONTO: /tempo:feature --onto <task> <change>`, the line the final message
             gives for a later change: nothing watches the PR from there on)
  drop      <dir> --why T [--evidence E]... [--guard G]... [--child DIR]... [--by sweep|jorge] [--expect STATUS]
                                                 (ends the task as DROPPED, keeping its stage: the drop record `dropped`
                                                  in the state, the wait and next action cleared, OPEN follow-ups
                                                  DROPPED, a full teardown. Refused with `REFUSED: <reason>` and nothing
                                                  written when there is no --why, the task is DONE or DROPPED, --expect
                                                  differs from its status, or a live Claude session other than the
                                                  caller's lists the folder, unless a --guard starts with `session
                                                  running`. `set --status RUNNING` revives it; `set --status DROPPED`
                                                  is refused)
  pr        <dir> add URL [--base B] [--checkout DIR] [--depends-on URL]... | merged URL | closed URL | list
                                                 (the task's pull requests, in one repo or several: `prs`,
                                                  each with repo, number, base branch, the local checkout the CI script
                                                  runs in, depends_on (PRs that must merge first) and state OPEN, MERGED
                                                  or CLOSED. `set --pr URL` still records the main PR, the first entry,
                                                  and `pr` stays its URL. `add` is an upsert by URL; `merged` and
                                                  `closed` record what CI-WAIT saw and print each follow-up that became
                                                  ready. `list` prints one `PR:` line each. Orchestrator 3.12.3)
  pr        <dir> watches [all] | quiet URL --data JSON
                                                 (for tempo_ci.py --task, as JSON: `prs`, the OPEN ones, or `all`, with their checkout
                                                  and CI files, and `config`, how to run tempo_config.py;
                                                  `quiet` records what a green and quiet PR showed: at,
                                                  head, notes, base_red)
  pr        <dir> refresh                        (one `gh pr view` per PR not recorded MERGED or CLOSED, plus `gh pr
                                                  checks` for each OPEN one (tempo_ci.py snapshot): records MERGED
                                                  or CLOSED when GitHub says so. Prints
                                                  `REFRESH: <url> <old> -> <new>`, `REFRESH: <url> <state> (unchanged)` or
                                                  `UNVERIFIED: <url>: <gh error>` (the state stays), then each follow-up
                                                  that became ready. Writes nothing when nothing changed. /tempo:cleanup)
  followup  <dir> add --text T [--after URL]... | done F-n | drop F-n --why TEXT | list [--ready]
                                                 (work that waits on a PR merging, such as moving a dependency pin:
                                                  `followups`, shown by `show` in §1. `set --stage DONE`
                                                  and `--status DONE` are refused while one is OPEN, unless
                                                  --leave-open comes with it: the task ends with it named)
  synced    <dir> start|pr|merged [--result TEXT]
                                                 (record that the ticket sync for the event ran, with what it
                                                  printed. tempo_config.py sync --task runs it; shown by `show` in §1)
  watch     <dir> --file F [--agent ID] [--idle S] [--poll S] [--grace S]
                                                 (wait on a background agent: prints STALL when F, the task's events and
                                                  every tempo_run run of the task were quiet --idle seconds (default
                                                  900), GONE when F is deleted, DONE when `agent done` took ID off the
                                                  in-flight list; exits 0 at a STALL, and --grace seconds (default 60) after the
                                                  last DONE or GONE. While the task waits on Jorge it holds these lines and
                                                  its exit. It exits without a word once the task has ended or the Claude
                                                  process that started it is gone. Never stops anything)
  decide    <dir> KIND --question Q --choice C --why W [--from FILE] [--not-a-source WHY]
            [--instead-of OTHER --if-wrong COST] [--session-pick]
                                                 (record a decision autopilot accepted; writes decisions.md.
                                                  With --from an esc-N.md, spec.md or plan.md, tempo_asks.py
                                                  critical judges that file, and only the critical list is
                                                  refused, and a --choice that is not the recommended
                                                  option. Without one it refuses the kinds that need an esc file,
                                                  LOOP-LIMIT when the last log is a QA FAIL at the limit, a second
                                                  FIX-CHAIN and a COSTLY
                                                  decision (kind COSTLY, the word in the question or choice, or
                                                  a D-n the --from file marks COSTLY, for a GATE-SPEC or
                                                  GATE-PLAN any COSTLY D-n in spec.md or plan.md, an esc file of kind
                                                  COSTLY). Always refused: a NEEDS-JORGE question, a blank --choice
                                                  or --why, and a question that reads like a missing source unless
                                                  --not-a-source. --session-pick: the answer came from the session
                                                  that runs the campaign or batch, not from Jorge. --instead-of and --if-wrong come together: the
                                                  reading not taken and what changes if the choice is wrong)
  decide    <dir> --supersede D-n --gate ANSWER  (an AUDIT found D-n should have stopped, and Jorge answered that
                                                  stop, or accepted the decision as it is (AUDIT (b)): mark D-n
                                                  superseded by his answer. The line stays, marked)
  decide    <dir> --accept-audit 3|4|6 --hash H --gate ANSWER
                                                 (Jorge accepted an AUDIT mismatch that is not a decision (AUDIT (b)):
                                                  check 3, QA, with H the head's tree; check 4, the repro guard, with
                                                  H the head's test source hash (its blob when the guard fell back to it); check 6, the reviews, with H the head
                                                  commit. A later audit passes that check at that hash only, so a
                                                  new head is checked again; check 6 also passes a head
                                                  that differs from the accepted one in docs only, or not
                                                  at all (a fold))
  decide    <dir> SMALL-ASK --from "3.12 check 6" --accept-audit 6 --hash H --question Q --choice C --why W
            [--repo R] [--order-check]
                                                 (autopilot accepts check 6 at head H, orchestrator 4.5.2: it re-runs
                                                  the review audit and refuses unless it FAILs only on UNREVIEWED
                                                  files that are each ADDS-ONLY or BOOKKEEPING, with no lens
                                                  MISSING (the order check on when --order-check or the config's
                                                  limits.order_check says so); refused on a workspace task, parent
                                                  or child. Then writes the D-n and an A-n that names it)
  reviews   <dir> --head H [--repo R] [--order-check] [--record] [--accepts DIR ...]
                                                 (the review audit, tempo_audit.py check 6: whether every review
                                                  lens the task owes ran, and whether the newest reviewed head
                                                  covers H. Owed lenses come from the lane, pattern, Critical and
                                                  slice flags as they are now (review-rules §2, 2.2), and security
                                                  from tempo_sensitive.py on the diff (a task whose state has
                                                  flow_rules 2 or more): only a FULL
                                                  round with every owed lens clears a debt; NARROW, ci and qa
                                                  rounds owe their own lenses and clear nothing. A lens ran when
                                                  review/<lens>-<round>.md exists and an `agent start` wrote it
                                                  under an agent id this machine's subagent metadata knows, or
                                                  knew: `agent start|done` and `reviews --record` keep each id the
                                                  metadata names in `agents_seen`, so a review outlives
                                                  Claude Code's cleanup of old sessions.
                                                  --order-check: each order marked `wo WO-NN --check owed` also
                                                  owes review/order-NN.md. Prints MISSING: and UNREVIEWED:
                                                  lines, a `RESOLUTION: BOOKKEEPING|ADDS-ONLY|REWRITES <path> | why`
                                                  line per unreviewed file (its change against the reviewed head:
                                                  ADDS-ONLY keeps every reviewed line, byte for byte and in order,
                                                  and is, in each conflict, the task's side then the lines the base
                                                  inserted there, whole (a conflict where the base changed or removed
                                                  lines, or any other order, is REWRITES); BOOKKEEPING
                                                  alone runs BARS: NONE), on FAIL `AUTOPILOT: ACCEPTABLE` (only such files, no lens
                                                  missing) or `AUTOPILOT: ASK (why)`,
                                                  then REVIEWS: OK|ACCEPTED|FAIL; exit 1 on FAIL. ACCEPTED:
                                                  a check-6 accept of H in this folder, in each --accepts folder, or
                                                  in the workspace parent its --parent names (a workspace AUDIT
                                                  records accepts on the parent, orchestrator 6.8). Read-only
                                                  unless --record, which keeps the result with the task
                                                  (`review_audit`, the dashboard's chip) and as an event)
  log       <dir> STAGE ARTIFACT PASS|FAIL|BLOCKED [--to STAGE] [--next TEXT]
                                                  (--to and --next move the stage and set the next step in the same
                                                   write, so a crash never leaves the log without its next step;
                                                   --to DONE is refused: `set` ends a task.
                                                   --to SHIP is refused as `set --stage SHIP` is, without a passing QA;
                                                   a log of SHIP with no --to stays free;
                                                   logging findings-rN.md raises the review count to N (a FAIL
                                                   whose every HIGH or MEDIUM not left open is INTRODUCED BY a fix
                                                   still counts, and is kept in `review_fix_only`, which `show`
                                                   §4 and the LIMIT and HARD STOP lines report apart), and
                                                   qa-rN.md under QA or CI-WAIT (qa-joint-rN.md under JOINT-QA) the QA count; a QA
                                                   or joint QA FAIL past the limit prints the line `bump` prints, and exit 0;
                                                   records start and end, closes the agent that wrote ARTIFACT
                                                   (EXPLORE also closes the scouts, REVIEW the round's reviewers);
                                                   the same stage and artifact again right after extends that entry;
                                                   warns when STAGE is not the current stage)
  bump      <dir> review|qa|reissue|ci [--hold] [--next TEXT]
                                                  (exit 1: past the limit, raise LOOP-LIMIT;
                                                   exit 2: past limit + extensions, HARD STOP; a plain review bump
                                                   refused there gives the count back, so `review-limit <count + 1>`
                                                   gives exactly one more round. --next sets the next step in the
                                                   same write when the round counts, {n} replaced by the new count
                                                   (a CI round: no crash gap between the count and its next step).
                                                   review: --hold (a round counted before its fix: an integrate
                                                   FAIL, findings after the PR) and exit 1 hold the count for the
                                                   round; the next plain bump takes it, prints HELD, exits 0 and
                                                   counts nothing. `set --review-hold off` drops it (Jorge shipped).
                                                   A plain review bump while the round it counted (or took held) has
                                                   not started (no reviewer `agent start`, no review/*-rN.md, no
                                                   findings-rN.md) reuses it: prints REUSED, exits 0, counts nothing.
                                                   ci counts CI-WAIT fix rounds; past --ci-limit it exits 1 and keeps the count: raise CI-STUCK.
                                                   Its event holds `count`, the counter as stored after the command,
                                                   and `refused`, the exit code (0, 1 or 2);
                                                   A DONE task set RUNNING again starts at no rounds used; the numbers go on)
  overlap   <dir> --head H                       (the integrate of H is still running and its review starts beside it,
                                                  orchestrator 3.9.1. Until INTEGRATE is logged PASS with a report whose
                                                  TREE lines all name H (never an integration-docs-* one), `log` of REVIEW,
                                                  QA, SHIP or CI-WAIT, `set --stage` to one of them, BUILD or DONE,
                                                  `log --to BUILD`, `set --pr` and `bump review --hold` are refused.
                                                  A drop, FAILED or ABORTED keeps it for a revive. `log ... INTEGRATE <report> FAIL`
                                                  voids what ran on H: the review and QA files written since move to
                                                  void/<H>/ and the review count is given back. Another head voids
                                                  the open one first; the same head again changes nothing)
  wo        <dir> WO-NN [--worktree P] [--branch B] [--status S] [--check owed|no]
                                                 (an order issued again after DONE starts a new timed run)
  wait      <dir> ESC-FILE | --clear            (a wait stops the task's services: tempo_procs.py teardown --services-only,
                                                 and prints, last, the line the question to Jorge starts with:
                                                 TEMPO WAITING: <task> <stage> <task dir>/<ESC-FILE>).
                                                 A new wait sets waiting_since and wait_kind (--kind question|external|pause;
                                                 else external for pr.md at CI-WAIT, else question) and starts tempo_notify.py
                                                 alert, detached; --clear removes them and notified_via, and starts close.
                                                 --clear is refused while the esc file has an empty §6 Answer.
                                                 --refused WHY: the answer does not count: the same question is asked again
                                                 as a new wait of the same kind, and WHY goes to Jorge with it
  notified  <dir> --seq N --step S --channel C --result R
                                                 (tempo_notify.py's record of one send: notified_via and an event; prints
                                                 `stale` and records nothing when the task no longer waits on seq N)
  wait      <dir>                              (print that line again for the open wait, changing nothing: a reminder
                                                 repeats it. Exit 1 when the task waits on nothing)
  agent     <dir> start ID --label L --output PATH [--prompt FILE]
                                                 (refuses a label or output with an unfilled placeholder)
  agent     <dir> done ID
  judge     <dir> CODE CHOICE --why TEXT       (record a judgement the engine asked for, in `judgements`. CODE is
                                                  <name> or <name>:<subject>, the subject a head, round or PR (as in
                                                  audit:abc1234 or card-news:r1); tempo_say.py JUDGES holds the names
                                                  and their choices. Refused on an ended task, with nothing written)
  child     <dir> NAME --folder DIR            (register a child task: a repo of a workspace task, or a slice S-n)
  child     <dir> NAME --drop                  (mark a child dropped from the plan: CHILD-STOPPED (b), orchestrator
                                                6.6.9. It stays listed as DROPPED; the parent's later steps skip it)
  pause     <dir>                              (a fleet worker parks on `tempo_fleet.py pause`: writes `paused`
                                                  {pause, at, by}, keeps status RUNNING, stops the services the task
                                                  and its children started, keeps the worktrees, prints `PAUSED:`.
                                                  Refused on a child (the line names the parent to park),
                                                  unless RUNNING, while an agent of the task or of a child is
                                                  in flight, while the Next action is NIL, at stage CI-WAIT on
                                                  a line a resume would not continue, and while the whole task
                                                  only watches its CI (no child has other work).
                                                  With no pause left in the fleet record it prints that it was
                                                  withdrawn and the Next action)
  pause     <dir> --clear                      (the resume side, run on every resume: removes `paused`. On a task
                                                  with no parent it takes one fleet message off the record's
                                                  `wakes_due` and then keeps the pause. With none due (a resume by
                                                  hand) a parked task's pause goes when the worker is PAUSED, or when
                                                  it is that one and no fleet wake answered it; it stays on a WAITING
                                                  worker and when it is newer)
            (under a fleet worker whose record carries a pause, `init`, `log`, `set`, `agent`, `wo`, `bump` and
             `child` print a last line `PAUSE: ...`, unless the task ended or waits on Jorge. Orchestrator 2.5.1)
  tracker   <dir>                              (refresh children from their state, write tracker.md)
  show      <dir> [--json]
Exit 0 ok, 1 error, 3 claim: the folder exists.
"""
import argparse
import contextlib
import datetime as dt
import difflib
import errno
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
import uuid
from collections import Counter
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # run as a command: `import tempo_state` elsewhere means this module, not a second copy
    sys.modules.setdefault("tempo_state", sys.modules[__name__])
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_db  # noqa: E402
from tempo_db import shown  # noqa: E402,F401 - for the scripts that may not import tempo_db
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402
import tempo_say  # noqa: E402
import tempo_sensitive  # noqa: E402
import tempo_ticket  # noqa: E402
from tempo_fence import quoted, section  # noqa: E402,F401
from tempo_db import NotImported, StoreError, utc_text  # noqa: E402,F401  (callers get them from here)

if __name__ == "__main__":  # tempo_import imports this module by name: it must get this one, not a second copy
    sys.modules.setdefault("tempo_state", sys.modules[__name__])


def teardown(d, services_only):
    """Stop what the task started (orchestrator section 10). Never fails the state change."""
    try:
        lines, bad = tempo_procs.teardown(d, services_only=services_only, quiet=True)
        for line in lines:
            print(line)
        # a process line has two spaces after its label, so one labelled "profile" is not taken for a folder
        folders = sum(1 for line in lines if re.match(r"FAILED: \S+ profile (?! )", line))
        if bad - folders > 0:
            print(f"TEARDOWN: {bad - folders} process(es) could not be stopped; run /tempo:sweep", file=sys.stderr)
        if folders:
            print(f"TEARDOWN: {folders} browser profile folder(s) could not be deleted; see each FAILED profile line "
                  "and delete the folder by hand", file=sys.stderr)
    except Exception as e:
        print(f"TEARDOWN: error {e}; run /tempo:sweep", file=sys.stderr)

STAGES = ["TRIAGE", "EXPLORE", "INVESTIGATE", "REPRODUCE", "ROOT-CAUSE", "SPEC", "HANDOFF", "PLAN",
          "PLANNED", "SLICES", "BUILD", "INTEGRATE", "REVIEW", "QA", "SHIP", "CI-WAIT", "REPOS", "JOINT-QA", "DONE"]
# Stages where code is built: --explain (orchestrator 3.6.1) must be answered before a FULL task enters one.
BUILT_STAGES = {"BUILD", "SLICES", "REPOS", "INTEGRATE", "REVIEW", "QA", "SHIP", "CI-WAIT", "JOINT-QA"}
# The stages a task with no parent starts building in: the ticket sync `start` runs before it enters one (1.9.1).
START_STAGES = {"BUILD", "SLICES", "REPOS"}
# Flows that report and build nothing (orchestrator 12, 13): the stage they start in, and the only stages they reach.
REPORT_FLOWS = {"QA": ("QA", {"QA", "DONE"}), "INV": ("INVESTIGATE", {"INVESTIGATE", "DONE"})}
STATUSES = ["RUNNING", "WAITING-ON-JORGE", "FAILED", "ABORTED", "DONE", "DROPPED"]
ENDED = ("DONE", "FAILED", "ABORTED", "DROPPED")
RESULTS = ["PASS", "FAIL", "BLOCKED"]
WO_STATUSES = ["ISSUED", "BUILDING", "DONE", "BLOCKED"]
WAIT_KINDS = ["question", "external", "pause"]  # what a wait is for: the notifier words and paces each one
# A label or output left with a template hole: "scout-", "explore/.md", "<LENS>".
UNFILLED = re.compile(r"<[A-Za-z_-]+>|\{[A-Za-z_]+\}|[-_/]$|(^|/)\.md$|[-_]\.md$")
# Stops that need an esc file, which tempo_asks.critical judges (orchestrator 4.5.1). Without one, decide refuses them, a
# LOOP-LIMIT while the last log is a QA FAIL at the limit and a second FIX-CHAIN. It always refuses a NEEDS-JORGE question, a blank choice or reason, and a question
# that reads like a source the ticket names could not be opened: a stand-in for it is not a decision.
# The small asks autopilot answers without an esc file (orchestrator 4.5.2): kind SMALL-ASK, --from the section.
SMALL_ASKS = ("0.11.2", "1.2.1", "1.2.2", "1.4", "3.8 step 2")
# The one AUDIT mismatch autopilot accepts (#198): check 6 at a head whose unreviewed files are all ADDS-ONLY or
# BOOKKEEPING. Kind SMALL-ASK --from this, always with --accept-audit 6 --hash <head>: decide re-runs the review audit.
AUTO_ACCEPT_FROM = "3.12 check 6"
STOP_KINDS = {"GATE-EXPLAIN", "NO-REPRO", "BEHAVIOUR-CHANGE", "OUT-OF-ORDER-DECISION", "HARD-TO-UNDO", "MISSING-SOURCE", "GATE-PR", "CI-STUCK", "CHILD-STOPPED", "REPRO-TEST", "AUDIT", "ASK", "COSTLY"}
# A decision marked COSTLY (orchestrator 4.5.1, architect SPEC 3.3): a D-n line of the --from file that carries the marker,
# or an esc file whose §2 Kind is COSTLY. Autopilot takes it only from a file that tempo_asks.critical let pass.
COSTLY_LINE = re.compile(r"^\s*[-*]\s*((?:D|Q)-\d+)\b.*\bCOSTLY:", re.M)
COSTLY_WORD = re.compile(r"\bCOSTLY\b")
MISSING_SOURCE = re.compile(
    r"not (found|available|accessible|visible|reachable)|\b40[134]\b|no access|access denied|"
    r"can(not|'t|\u2019t) (open|access|find|fetch|see)|missing (source|asset|attachment|design|prototype|file|image|icon)|"
    r"(asset|attachment|prototype|design|figma)s? (is |are )?(missing|unavailable)|only (an )?(older|newer|other) version",
    re.IGNORECASE)


def waiting_line(d, st):
    """The first line of every message that asks Jorge something (orchestrator 4.2 step 3): fixed, so a person or a
    watcher reading the session tells a question from a progress line."""
    return f"TEMPO WAITING: {st['task']} {st['stage']} {(d / st['waiting']).as_posix()}"


def now():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def minutes(start, end):
    try:
        f = "%Y-%m-%d %H:%M"
        return int((dt.datetime.strptime(end, f) - dt.datetime.strptime(start, f)).total_seconds() // 60)
    except (TypeError, ValueError):
        return None


def log_line(e):
    if len(e) == 4:  # entries from before 0.7.0 carry the end time only
        return " | ".join(e)
    start, end, stage, artifact, result = e
    m = minutes(start, end)
    return f"{start} → {end[11:]} ({m} min) | {stage} | {artifact} | {result}" if m is not None else f"{end} | {stage} | {artifact} | {result}"


def wo_line(k, v):
    took = ""
    if v.get("started"):
        m = minutes(v["started"], v.get("finished") or now())
        earlier = [minutes(a, b) for a, b in v.get("runs", [])]
        if m is not None:
            took = f" | {v['started'][11:]}, {m} min{'' if v.get('finished') else ' so far'}"
            if earlier:
                took += f" (run {len(earlier) + 1}; earlier runs {' + '.join(str(x) for x in earlier if x is not None)} min)"
    return f"{k} | {v.get('worktree') or 'TBD'} | {v.get('branch') or 'TBD'} | {v.get('status') or 'ISSUED'}{took}"


PR_URL = re.compile(r"^(?:https?://[^/]+/)?([^/\s]+/[^/\s]+)/pull/(\d+)")


def pr_entry(url, base=None, checkout=None, depends_on=(), state="OPEN"):
    """One entry of `prs`: where the PR is (repo, number), what it targets, and what must merge before it."""
    m = PR_URL.match(str(url).strip())
    repo, number = (m.group(1), int(m.group(2))) if m else (None, int(re.search(r"(\d+)\s*$", str(url)).group(1)) if re.search(r"(\d+)\s*$", str(url)) else None)
    return {"url": str(url), "main": False, "repo": repo, "number": number, "key": f"{repo.replace('/', '-')}-{number}" if repo else f"pr-{number}",
            "base": base, "checkout": checkout, "depends_on": list(depends_on), "state": state}


def below_entries(values):
    """The `--below <commit>:<branch>:<PR url>` options of tempo_base.py pick and below; an empty one is none at all."""
    out = []
    for v in filter(None, values):
        head, _, rest = v.partition(":")
        branch, _, url = rest.partition(":")
        if not re.fullmatch(r"[0-9a-f]{7,64}", head) or not branch:
            sys.exit(f"tempo_state: --below {v}: give <commit>:<branch>:<PR url>, as tempo_base.py prints it")
        out.append({"branch": branch, "head": head, "url": url or "-"})
    return out


def migrate(s):
    """A state written before several PRs per task: `pr` becomes the first entry of `prs`; `pr` stays the main PR's URL."""
    if "prs" not in s:
        s["prs"] = [{**pr_entry(s["pr"], base=s.get("base_branch")), "main": True}] if isinstance(s.get("pr"), str) and s["pr"] else []
    if s["prs"] and not any(e.get("main") for e in s["prs"]) and s.get("pr"):  # a list written before the main flag
        for e in s["prs"]:
            e["main"] = e["url"] == s["pr"]
    s.setdefault("followups", [])
    return s


def main_pr(s):
    return next((e for e in s["prs"] if e.get("main")), None)


def find_pr(s, url):
    """The entry for URL; `12` and `#12` match the one entry with that number (none when two PRs share it)."""
    u = str(url).strip()
    n = u.lstrip("#")
    hit = [e for e in s["prs"] if e["url"] == u or (n.isdigit() and str(e.get("number")) == n)]
    return hit[0] if len(hit) == 1 else None


CLOSED_AGAIN, CLOSED_FOR = 6 * 3600, 14 * 86400  # seconds: how often, and for how long, a closed PR is looked at again


def note_closed(s, e, state):
    """Keep in `landing.closed` when tempo_land.py looks again at a PR that closed unmerged: it may be opened again and
    merge. Called before its new state is written. Whether anything changed."""
    seen, now_, url = dict((s.get("landing") or {}).get("closed") or {}), time.time(), e["url"]
    had = seen.pop(url, None)
    if state == "CLOSED":
        if had and now_ < had["next"] or not had and e.get("state") == "CLOSED":  # not due, or closed under an older TEMPO
            return False
        seen[url] = {"next": now_ + CLOSED_AGAIN, "until": had["until"] if had else now_ + CLOSED_FOR}
    elif not had:
        return False
    here = {k: v for k, v in (s.get("landing") or {}).items() if k != "closed"} | ({"closed": seen} if seen else {})
    if here:
        s["landing"] = here
    else:
        s.pop("landing", None)
    return True


def record_pr(s, e, state):
    """Record that the PR entry merged or closed. A new merge is pending until tempo_land.py landed it, so the scheduled
    run finishes what a session that died after this left."""
    note_closed(s, e, state)
    if state == "MERGED" and e.get("state") != "MERGED":
        s["landing"] = {**{k: v for k, v in (s.get("landing") or {}).items() if k != "done"}, "pending": True}
    e["state"] = state


def followup_ready(s, f):
    return f["status"] == "OPEN" and all((find_pr(s, u) or {}).get("state") == "MERGED" for u in f.get("after", []))


# The Next actions a task may park on at stage CI-WAIT (and never one with `post QA`, written before its push). Each
# must be continued by `commands/resume.md` 4.2 without loss: add a line here only with its way back there.
CI_WAIT_PARKS_RE = re.compile(r"^(?:CI round \d+:|CI-WAIT: update PR|CI-WAIT: read the PR reviews|CI-WAIT: follow-up F-)"
                              r"|AUDIT answered ->")
PAUSE_LINE_AFTER = ("init", "log", "set", "agent", "wo", "bump", "child")  # the commands a worker steps with


def top_folder(d, st):
    """The folder of the top task above this one, following `parent` (itself with none). A relative `parent` is read
    as given, else from the child's repo root; a parent that is no task is the top. None on a loop."""
    cur = Path(d).resolve()
    seen = {cur}
    while st.get("parent"):
        par = Path(st["parent"])
        cands = [par] if par.is_absolute() else [par, cur.parent.parent / par]
        cur = next((c for c in cands if is_task(c)), par).resolve()
        if cur in seen:
            return None
        seen.add(cur)
        st = read(cur)
        if st is None:
            break
    return cur


def own_record(d, st, strict=False):
    """(key, record) of this task's fleet record, else None. The key is the state's `fleet` (`init` writes it); the
    record counts only when it is this task's (a child's: its top task's), so an old task or a test run never reads
    another worker's record. Any error reads as none; `strict`: a store that cannot be read raises."""
    try:
        key = st.get("fleet")
        if not key:
            return None
        rec = record("fleet", key)
        if rec is None:
            return None
        own = top_folder(d, st)
        if own is None:
            return None
        if rec.get("task_dir"):
            mine = Path(rec["task_dir"]).resolve() == own
        else:
            mine = own.parent == (Path(rec["cwd"]) / ".tempo").resolve()
        return (key, rec) if mine else None
    except StoreError:
        if strict:
            raise
        return None
    except Exception:
        return None


def pause_request(d, st, strict=False):
    """(key, pause, record) when this task's fleet record asks it to pause, else None."""
    got = own_record(d, st, strict)
    return (got[0], got[1]["pause"], got[1]) if got and got[1].get("pause") else None


def asked_by(by):
    return "the user" if by == "you" else f"campaign {str(by).split(':', 1)[-1]}"


def parks_in(d, st):
    """The folder whose `pause` parks the worker: a child's is its top task's, the only `paused` the fleet reads."""
    return (st.get("parent") and top_folder(d, st)) or Path(d)


def print_pause_line(d, st):
    if st.get("status") in ENDED or st.get("status") == "WAITING-ON-JORGE":
        return
    got = pause_request(d, st)
    if got:
        print(f"PAUSE: asked by {asked_by(got[1].get('by'))}. Start no new agent, let those in flight finish, record "
              f"their results and the Next action, then run `pause {parks_in(d, st).as_posix()}` (orchestrator 2.5.1)")


def archived(folder):
    """Whether `folder`, as it is given or as it resolves, lies in a .tempo/archive/: a link may lead into one or, as a
    linked `.tempo` does, out of it. A walk over a task's children leaves such a child out: it was put
    away. Its parent's link follows it there, so `read` still finds it."""
    return any((".tempo", "archive") in zip(parts, parts[1:-1])
               for parts in (Path(os.path.abspath(folder)).parts, Path(folder).resolve().parts))


def live_children(st, path="", seen=None):
    """(name by path as `a/S-1`, folder, state or None) of each child at every level that is not dropped, nor under
    a dropped one; a folder is listed once."""
    seen = set() if seen is None else seen
    out = []
    for name, c in (st.get("children") or {}).items():
        if c.get("dropped") or not c.get("folder") or archived(c["folder"]):
            continue
        folder = Path(c["folder"]).resolve()
        if folder in seen:
            continue
        seen.add(folder)
        cs = read(c["folder"])
        out.append((path + name, c["folder"], cs))
        if cs:
            out += live_children(cs, f"{path}{name}/", seen)
    return out


def pause_refusal(d, st):
    """Why the task may not park now, else None."""
    import tempo_fleet  # only here: it imports more than a state command needs
    if st.get("parent"):
        return (f"this is a child task and its parent parks, once no child has an agent in flight: run "
                f"`pause {parks_in(d, st).as_posix()}`")
    if st["status"] != "RUNNING":
        return f"the task is {st['status']}, not RUNNING"
    kids = live_children(st)
    flying = [v["label"] for v in st["agents"].values()]
    flying += [f"{name}: {v['label']}" for name, _, cs in kids if cs for v in (cs.get("agents") or {}).values()]
    if flying:
        return f"agents still in flight: {', '.join(flying)}; let them finish and record them"
    for who, t in [("", st)] + [(f"child {name}: ", cs) for name, _, cs in kids if cs and cs.get("status") == "RUNNING"]:
        if not t.get("next"):
            return f"{who}the Next action is NIL; record the exact next step (`set --next`)"
    watching = work = False
    for who, t in [("", st)] + [(f"child {name}: ", cs) for name, _, cs in kids if cs and cs.get("status") == "RUNNING"]:
        line = str(t.get("next") or "")
        if t.get("stage") != "CI-WAIT" or ("post QA" not in line and CI_WAIT_PARKS_RE.search(line)):
            work = True
        elif tempo_fleet.watch_parked(t) or (who and line.startswith("Workspace 6.8")):
            watching = True
        else:
            return (f"{who}a resume would watch again and lose the Next action `{line}`: finish that step first")
    if watching and not work:
        return "the task only watches its CI: keep the watch, do not park"
    return None


def pause_task(d, st):
    why = pause_refusal(d, st)
    if why:
        print(f"tempo_state: pause refused: {why}", file=sys.stderr)
        return 1
    # the request and the top folder are resolved before the transaction: reading them may run git
    req, parked = pause_request(d, st, strict=True), {}
    if req:
        def forget_wake(rec):  # read again in the write: a `resume` may have withdrawn the pause
            if not rec.get("pause"):
                return False
            # forget the last wake: after an answer the task parks for the same id again, and the supervisor
            # would take this park as already woken
            rec.update(woke_pause=None, updated=time.time())
            parked.update(rec["pause"])

        def mark(s):
            change_record("fleet", req[0], forget_wake)
            if not parked:
                return False
            s["paused"] = {"pause": parked.get("at"), "at": now(), "by": parked.get("by")}

        st = _changed(d, mark, {"ev": "pause", "state": f"{st['stage']}/{st['status']}"}, number=st.number)
    if not parked:
        print(f"NOT PAUSED: the pause was withdrawn; go on. Next action: {st['next']}")
        return 0
    for folder in [d] + [Path(f) for _, f, _ in live_children(st)]:  # a services stop skips RUNNING children
        teardown(folder, services_only=True)
    print(f"PAUSED: {d.as_posix()}  asked by {asked_by(st['paused']['by'])}. Write one line and end your turn")
    return 0


def clear_pause(d, st):
    mark = st.get("paused")
    # every resume runs this, parked or not, so the fleet's message is taken off; a child's never touches the record
    own, kept = None if st.get("parent") else own_record(d, st, strict=True), False
    if own:
        import tempo_fleet
        kept = tempo_fleet.on_clear(own[0], mark.get("pause") if mark else None)
    if mark:
        st = _changed(d, lambda s: s.pop("paused", None),
                      {"ev": "pause", "clear": True, "state": f"{st['stage']}/{st['status']}"})
    print(f"{state_line(d, st)}  {'pause mark cleared' if mark else 'nothing to clear'}")
    if kept:
        print(f"STATE: the pause stays, since a fleet message brought this turn; `tempo_fleet.py resume {own[0]}` "
              f"lifts it")
    print_pause_line(d, st)
    return 0


def state_line(d, st):
    """The line a command prints after a change."""
    return f"STATE: {d.as_posix()}  STAGE: {st['stage']}  STATUS: {st['status']}"


def load(d):
    st = read(d)
    if st is None:
        sys.exit(f"tempo_state: {Path(d)} is not a task. Run `init`.")
    return migrate(st)


def _changed(d, fn, event=None, number=None):
    """`change` for a command: its write counts also when nothing differs, and a folder that lost its task ends it."""
    new = change(d, fn, event=event, number=number, written=True)
    if new is None:
        raise StoreError(f"{d}: it holds no task any more")
    return new


def shown_pr(s):
    """The PR `show` names first: the main one, else the first listed (PRs added before any `set --pr`)."""
    return s.get("pr") or next((e["url"] for e in s.get("prs", [])), None)


def pr_line(e):
    return (f"Pull request (also): {e['url']} | repo {e.get('repo') or 'NIL'} | base {e.get('base') or 'NIL'} | {e.get('state', 'OPEN')}"
            + (f" | depends on {', '.join(e['depends_on'])}" if e.get("depends_on") else ""))


def pr_after(f):
    return f" after {', '.join(f['after'])} merge{'s' if len(f['after']) == 1 else ''}" if f.get("after") else ""


def landing_lines(s):
    """What tempo_land.py finished after the merge, for `show`."""
    here = s.get("landing") or {}
    return ([f"Landed: {here['done']}"] if here.get("done") else []) + [f"Left after the merge: {x}" for x in here.get("left") or []]


def render(s):
    L = [f"# Task State: {s['task']}",
         f"Flow: {s['flow']} · Lane: {s.get('lane') or 'TBD'} · Mode: {s.get('mode', 'FULL')}"
         f"{' · Autopilot: ON' if s.get('autopilot') else ''}{' · Critical' if s.get('critical') else ''}"
         f"{' · Pattern' if s.get('pattern') else ''}{' · Fast' if s.get('fast') else ''}{' · Lane kept (set by Jorge)' if s.get('keep_lane') else ''}{' · Explain: PENDING' if s.get('explain') else ''} · Owner: orchestrator",
         "Rendered by tempo_state.py. Do not edit.", ""]

    def section(n, title, items):
        L.append(f"## {n} {title}")
        L.extend(f"- {text}" for text in (items or ["NIL"]))
        L.append("")

    section(1, "Task", [
        s['title'].rstrip('.'),
        f"Started: {s['started']}",
        f"Base branch: {s['base_branch']} at {s['base_commit']}",
        f"Task branch: {s.get('task_branch') or 'NIL'}",
        f"Parent: {s.get('parent') or 'NIL'}",
    ] + ([f"PR base: {s['pr_base']}"] if s.get("pr_base") else [])
      + [f"Builds on: {x['branch']} at {x['head']} ({x['url']}), not merged yet" + ("" if x["branch"] == s["base_branch"] else "; merged in")
         for x in s.get("below") or []]
      + (["Draft PR: yes (watched as a draft; Jorge marks it ready)"] if s.get("draft") else [])
      + ([f"From: {s['from']}"] if s.get("from") else [])
      + ([f"Brief: {s['brief']}"] if s.get("brief") else [])
      + ([f"Pull request: {shown_pr(s)}"] if shown_pr(s) else [])
      + [pr_line(e) for e in s.get("prs", []) if e["url"] != shown_pr(s)]
      + [f"Follow-up {f['id']} [{f['status']}]{pr_after(f)}: {f['text']}" + (f" (dropped: {f['why']})" if f.get("why") else "") for f in s.get("followups", [])]
      + (["Ticket sync off: --no-sync"] if s.get("no_sync") else [])
      + ([("Ticket sync: " + ", ".join(f"{k} at {v['at']}" for k, v in s["synced"].items()))] if s.get("synced") else [])
      + landing_lines(s))
    section(2, "Stage", [f"Current: {s['stage']}", f"Status: {s['status']}"]
            + ([f"Integrate running on {s['overlap']['head']}: its review and QA count only once it passes"]
               if s.get("overlap") else [])
            + ([f"Dropped: {s['dropped']['why']}"] if s.get("dropped") else [])
            + ([f"Paused: at {s['paused']['at']}, asked by {asked_by(s['paused']['by'])}"] if s.get("paused") else []))
    section(3, "Stage log", [log_line(e) for e in s["log"]] +
            [f"{g['at']} | {g['stage']} | GATE {g['gate']} | Jorge: {g['answer']}" for g in s.get("gates", [])] +
            ([f"{s['stage']} running since {s['stage_since']}"] if s.get("stage_since") and s["status"] == "RUNNING" else []))
    c = s["counters"]
    section(4, "Loop counters", [f"Review rounds: {c['review']} of {c['review_limit']}{fix_only_note(c)}. Extensions: {c.get('review_extensions', 1)}"
                                 f"{'. Round counted, not yet reviewed' if c.get('review_held') else ''}",
                                 f"QA rounds: {c['qa']} of {c['qa_limit']}",
                                 f"Document re-issues: {c['reissue']}"] +
            ([f"CI rounds: {c.get('ci', 0) - c.get('ci_base', 0)} of {c['ci_limit']}"] if c.get("ci_limit") else []) +
            ([audit_line(s["review_audit"])] if s.get("review_audit") else []))
    section(5, "Work orders", [wo_line(k, v) for k, v in sorted(s["work_orders"].items())])
    section(6, "Waiting on Jorge", [s["waiting"]] if s.get("waiting") else [])
    section(7, "Next action", [s["next"]] if s.get("next") else [])
    section(8, "Agents in flight", [f"{k} | {v['label']} | {v['output']} | {v.get('prompt') or 'NIL'} | started {v['started']}"
                                    for k, v in s["agents"].items()])
    section(9, "Child tasks", [f"{k} | {v['folder']} | {'DROPPED' if v.get('dropped') else v.get('stage') or 'TBD'} | {v.get('status') or 'TBD'} | {v.get('pr') or 'NIL'}"
                               + child_time(v) for k, v in s["children"].items()])
    return "\n".join(L).rstrip() + "\n"


def sync_due(d, st, target, mode):
    """Whether moving to `target` asks the config if the ticket's start sync is due: a call of another process."""
    return not (target not in START_STAGES or st.get("parent") or st.get("no_sync") or mode != "FULL" or st["stage"] in BUILT_STAGES
                or st["stage"] == "DONE" or "start" in (st.get("synced") or {})
                or Path(d).resolve().parent.name != ".tempo")


def start_sync_missing(d, st, target, mode):
    """The refusal when a task with no parent moves from a stage before the build into BUILD, SLICES or REPOS
    while its ticket's start sync is due and not recorded (orchestrator 1.9.1); else None. A task coming back
    from DONE or a later stage is not checked: it built before, and a start sync now would move its ticket back."""
    if not sync_due(d, st, target, mode):
        return None
    d = Path(d).resolve()
    root = d.parent.parent  # the task folder is <repo or workspace>/.tempo/<task-id>
    try:
        out = tempo_procs.cfg(root, "sync", "start", "--text", st["title"], "--check")
    except Exception as e:  # no config tool here, or a config that does not resolve: the sync could not run either
        why = (getattr(e, "stderr", None) or getattr(e, "stdout", None) or str(e) or type(e).__name__).strip().splitlines()
        print(f"WARNING: the ticket sync start was not checked: {(why or [type(e).__name__])[-1][:200]}", file=sys.stderr)
        return None
    if not out.startswith("SYNC: DUE"):
        return None
    q = shlex.quote  # a title can hold $, ` or quotes: the command is pasted into a shell as it is
    return (f"tempo_state: the ticket sync `start` has not run for {st['task']} ({out.strip()}). Run "
            f"`<cfg> sync start --repo {q(root.as_posix())} --text {q(st['title'])} --task {q(d.as_posix())}` "
            f"(orchestrator 1.9.1), then move to {target} again")


def flow_refuses(st, target):
    """The refusal when a report-only flow (QA, INV) would move to a stage it never reaches; else None."""
    allowed = REPORT_FLOWS.get(st.get("flow"), (None, None))[1]
    if not target or allowed is None or target in allowed:
        return None
    return (f"tempo_state: flow {st['flow']} reports and builds nothing: its stages are {' and '.join(sorted(allowed))}, "
            f"not {target} (orchestrator 12, 13)")


WORKSPACE_DRAFT = ("tempo_state: --draft is not for a workspace task or its children: each child PR opens draft "
                   "and 6.8 marks it ready after the joint QA and audit (orchestrator 1.0.6, 6.6.7)")


def child_time(v):
    if not v.get("started"):
        return ""
    end = v.get("ended") or now()
    m = minutes(v["started"], end)
    return f" | {v['started'][11:]} → {end[11:]} ({m} min{'' if v.get('status') == 'DONE' else ' so far'})" if m is not None else ""


def render_decisions(s):
    L = [f"# Autopilot decisions: {s['task']}",
         "Rendered by tempo_state.py. Do not edit. Each line is a stop TEMPO answered with its own",
         "recommendation instead of asking Jorge. Review them at the pull request.", "",
         "## 1 Decisions"]
    L.extend(f"- D-{n} | {e['at']} | {e['kind']} | {e['question']} | Chose: {e['choice']}"
             + (f" | Instead of: {e['instead_of']} | If wrong: {e['if_wrong']}" if e.get("instead_of") else "")
             + f" | Why: {e['why']}"
             + (f" | From: {e['from']}" if e.get("from") else "")
             + (" | Picked by: the session that runs the campaign or batch, not Jorge" if e.get("by") == "session" else "")
             + (f" | SUPERSEDED {e['superseded']['at']}: Jorge answered: {e['superseded']['gate']}" if e.get("superseded") else "")
             for n, e in enumerate(s.get("decisions", []), 1))
    if not s.get("decisions"):
        L.append("- NIL")
    if s.get("audit_accepts"):
        L += ["", "## 2 Accepted audit mismatches"]
        L.extend(f"- A-{n} | {e['at']} | check {e['check']} | {ACCEPT_HASH[e['check']]} {e['hash']} | "
                 + (f"Autopilot accepted (D-{e.get('decision')}): {e['gate']}" if e.get("by") == "autopilot"
                    else f"Jorge answered: {e['gate']}") for n, e in enumerate(s["audit_accepts"], 1))
    return "\n".join(L) + "\n"


ACCEPT_HASH = {"3": "tree", "4": "blob", "6": "head"}  # what an accepted AUDIT check's hash names (4: the test source hash the guard compared, or the blob it fell back to)


def tracker(d, s):
    """Write tracker.md from the children of `s`, read inside the change of the parent, so that an older reading never
    overwrites a newer one."""
    rows = ["# Tracker " + s["task"], "", f"Generated {now()} by tempo_state.py from each child's state. Do not edit.", "",
            "| Repo or slice | Stage | Status | Pull request | Next action |", "|---|---|---|---|---|"]
    for repo, ch in s["children"].items():
        folder = ch["folder"]  # no folder: dropped before it was registered
        cs = read_stored(folder) if folder else None
        if cs:
            ends = [e[-4] for e in cs.get("log", []) if len(e) == 5]
            ch.update(stage=cs["stage"], status=cs["status"], pr=cs.get("pr"), next=cs.get("next"),
                      started=cs.get("started"), ended=(ends[-1] if ends and cs["status"] == "DONE" else None))
        rows.append(f"| {repo} | {'DROPPED' if ch.get('dropped') else ch.get('stage') or 'NOT STARTED'} | {ch.get('status') or '-'} | {ch.get('pr') or '-'} | {ch.get('next') or '-'} |")
    (Path(d) / "tracker.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


def adopted(text, name, at):
    """The state of a state.md written before 0.3.0, of the task folder `name`. `at` stands for a time it does not
    give."""
    def grab(pat, default=None):
        m = re.search(pat, text, re.M)
        return m.group(1).strip() if m else default
    s = new_state(task=grab(r"^TASK STATE\s+(\S+)", name), flow=grab(r"^FLOW:\s*(\S+)", "FEATURE"),
                  title=grab(r"^1\.1\s+(.*?)\.?$", "Task"), base_branch=grab(r"Base branch:\s*(\S+) at", "NIL"),
                  base_commit=grab(r"Base branch:\s*\S+ at\s*([0-9a-f]+)", "NIL"))
    s["started"] = grab(r"Started:\s*(.*?)\.?$", at)
    s["stage_since"] = at
    s["lane"] = grab(r"LANE:\s*(\S+)")
    s["stage"] = grab(r"Current:\s*([A-Z-]+)", "TRIAGE")
    s["status"] = grab(r"Status:\s*([A-Z-]+)", "RUNNING")
    s["log"] = [list(map(str.strip, m.group(1).split("|"))) for m in re.finditer(r"^4\.\d+\s+(\d{4}-.*)$", text, re.M)]
    s["log"] = [x for x in s["log"] if len(x) == 4]
    m = re.search(r"Review rounds:\s*(\d+) of (\d+)", text)
    if m: s["counters"].update(review=int(m.group(1)), review_limit=int(m.group(2)))
    m = re.search(r"Extensions:\s*(\d+)", text)
    if m: s["counters"]["review_extensions"] = int(m.group(1))
    m = re.search(r"QA rounds:\s*(\d+) of (\d+)", text)
    if m: s["counters"].update(qa=int(m.group(1)), qa_limit=int(m.group(2)))
    for m in re.finditer(r"^6\.\d+\s+(WO-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*$", text, re.M):
        s["work_orders"][m.group(1)] = {"worktree": m.group(2), "branch": m.group(3), "status": m.group(4)}
    nxt = grab(r"^8\.1\s+(.*)$")
    s["next"] = None if nxt in (None, "NIL") else nxt
    w = grab(r"^7\.1\s+(.*)$")
    s["waiting"] = None if w in (None, "NIL") else w
    return s


def new_state(task, flow, title, base_branch, base_commit, task_branch=None, mode="FULL", parent=None,
              review_limit=3, qa_limit=3, review_extensions=1, autopilot=False, ci_limit=0):
    s = {"version": 1, "task": task, "flow": flow, "lane": None, "mode": mode, "title": title,
            "started": now(), "stage_since": now(), "base_branch": base_branch, "base_commit": base_commit,
            "task_branch": task_branch, "parent": parent, "pr": None, "prs": [], "followups": [],
            "stage": REPORT_FLOWS.get(flow, ("TRIAGE",))[0], "status": "RUNNING",
            "log": [], "counters": {"review": 0, "review_limit": review_limit, "review_extensions": review_extensions,
                         "qa": 0, "qa_limit": qa_limit, "reissue": 0},
            "work_orders": {}, "waiting": None, "next": None, "agents": {}, "children": {},
            "autopilot": autopilot, "decisions": []}
    if ci_limit:  # only a task that waits on CI carries the counter, so older readers see the state they know
        s["counters"].update(ci=0, ci_limit=ci_limit)
    return s


def activity(d, path):
    """The newest mtime among the agent's output file, the task's state and events and its runs; now while a run is
    live, and while the store cannot be read, which says nothing about the agent."""
    try:
        times, seen = [os.path.getmtime(path), touched(d)], events(d)
    except StoreError:
        return time.time()
    for e in seen:
        if e.get("ev") != "run" or not e.get("dir"):
            continue
        run = Path(e["dir"])
        try:
            opts = json.loads((run / "opts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # a run folder the OS cleaned up long ago
        if not (run / "result.txt").exists() and tempo_os.alive(opts.get("pid")):
            return time.time()  # a test run may print nothing for many minutes
        if opts.get("log") and os.path.exists(opts["log"]):
            times.append(os.path.getmtime(opts["log"]))
    return max(times)


def watch(d, items, idle, poll, grace=60):
    """Watch one or more (live output file, agent id or None) until one stalls or every one has ended, then `grace`
    seconds more. While the task waits on Jorge it prints nothing and does not end: its exit wakes the session, which
    would write over the question. It ends without a word once the task has ended or its Claude process is gone."""
    start, seen, left, held, ended = time.time(), set(), list(items), [], 0
    owner = tempo_procs.find_owner()
    owner = owner if tempo_os.alive(owner) else 0  # an inherited mark can name a process that ended long ago
    while True:
        if owner and not tempo_os.alive(owner):
            return 0
        try:
            st, asked = read(d), False
        except StoreError:
            st, asked = None, True  # a question may be open
        if st is not None:
            if st.get("status") in ENDED:
                return 0
            asked = st.get("status") == "WAITING-ON-JORGE"
        flight = None if st is None else st.get("agents", {})  # unreadable for a moment: nobody is done
        waits, looked = [], time.time()  # one look for all: of items as quiet as each other the first listed stalls
        for item in list(left):
            path, agent = item
            if agent and flight is not None:  # done once the state took the id it saw in flight off the list
                if agent in flight:
                    seen.add(agent)
                elif agent in seen:
                    held.append(f"DONE: {path}")
                    left.remove(item)
                    ended = looked
                    continue
            try:
                last = max(activity(d, path), start)
            except FileNotFoundError:  # only the output file's getmtime raises it
                held.append(f"GONE: {path}")
                left.remove(item)
                ended = looked
                continue
            quiet = looked - last
            if quiet >= idle and asked:
                waits.append(poll)
                continue
            if quiet >= idle:
                if held:
                    print("\n".join(held))
                print(f"STALL: {path} unchanged for {int(quiet)}s and no test run active")
                rest = [p for p, _ in left if p != path]
                if rest:
                    print(f"UNWATCHED: {' '.join(rest)}  (start a new watcher for them)")
                return 0
            waits.append(idle - quiet)
        if held and not asked:
            print("\n".join(held), flush=True)
            held = []
        if not left:
            if not asked and looked - ended >= grace:
                return 0
            waits.append(poll if asked else grace - (looked - ended))
        time.sleep(min(poll, max(0.1, min(waits))))


def fix_only_note(c):
    """` (<n> failed only on fix-introduced findings)` when review rounds did, else '' (#201). The rounds still count."""
    n = len(c.get("review_fix_only") or [])  # a task from before 0.46.7 lacks the key
    return f" ({n} failed only on fix-introduced findings)" if n else ""


def failed_on_fixes_only(path):
    """True when every finding a FAIL findings file fails on (a §2 HIGH or MEDIUM not left open in §5) is marked
    INTRODUCED BY the last round's fix (review-rules 4.7): the round failed on the fix, not on the design (#201)."""
    try:
        text = path.read_text()
    except OSError:
        return False
    left = set(re.findall(r"^-\s*(F-\d+)\b", section(text, 5), re.M))
    failing = [f for f in re.split(r"^###\s+", section(text, 2), flags=re.M)[1:]
               if re.match(r"(F-\d+):\s*(HIGH|MEDIUM)\b", f) and re.match(r"F-\d+", f).group(0) not in left]
    return bool(failing) and all("INTRODUCED BY" in f for f in failing)


def past_limit(c, counter):
    """(exit code, line) when a loop counter is past its limit, else (0, None)."""
    lim = c.get(counter + "_limit")
    if counter == "ci":  # CI rounds have no extensions: past the limit, escalate
        used = c["ci"] - c.get("ci_base", 0)
        return (1, f"LIMIT: ci rounds {used} of {lim}; raise CI-STUCK") if lim and used > lim else (0, None)
    ext = c.get("review_extensions", 1) if counter == "review" else 0  # tasks from before 0.4.0 lack the key
    if lim and c[counter] > lim + ext:
        return 2, (f"HARD STOP: {counter} rounds {c[counter]} of {lim} plus {ext} extensions"
                   f"{fix_only_note(c) if counter == 'review' else ''}; ship open findings as known risks")
    if lim and c[counter] > lim:
        return 1, f"LIMIT: {counter} rounds {c[counter]} of {lim}{fix_only_note(c) if counter == 'review' else ''}; raise LOOP-LIMIT"
    return 0, None


# What `overlap` holds back until the integrate it runs beside has passed (orchestrator 3.9.1).
OVERLAP_HELD = {"REVIEW", "QA", "SHIP", "CI-WAIT", "DONE"}


def overlap_files(d):
    """{relative path: mtime} of the review and QA files of a task. Order checks and doc proposals are not the
    head's: they stay."""
    found = [*d.glob("findings-*.md"), *d.glob("qa-r*.md"), *d.glob("review/*.md")]
    return {f.relative_to(d).as_posix(): f.stat().st_mtime_ns for f in found
            if not f.name.startswith(("order-", "docs-delivery-"))}


def report_refuses(d, head, artifact):
    """Why `artifact` cannot pass the open integrate of `head`, or None: it has to be a code integrate's report
    whose runs (`TREE: <sha>`) were all on that head. An earlier round's integration.md names an earlier one."""
    path = Path(artifact) if Path(artifact).is_absolute() else d / artifact
    if path.name.startswith("integration-docs-"):
        return f"{path.name} is a no-code integrate's report"
    try:
        trees = re.findall(r"\bTREE:?\s+([0-9a-f]{7,40})\b", path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return f"there is no {path.name}"
    if not trees:
        return f"{path.name} names no run's TREE"
    other = [t for t in trees if not (t.startswith(head) or head.startswith(t))]
    return f"{path.name} ran on {other[0]}, another head" if other else None


def void_overlap(d, st):
    """The integrate of the overlap's head did not pass: what ran beside it counts for nothing. Its files move to
    void/<head>/ and the review count goes back to what it was, so the integrate FAIL counts as it always did."""
    o = st.pop("overlap", None)
    if not o:
        return None
    moved = [k for k, v in overlap_files(d).items() if o["files"].get(k) != v]
    root, n = d / "void" / o["head"][:12], 1
    while root.exists():
        n += 1
        root = d / "void" / f"{o['head'][:12]}-{n}"
    for name in moved:
        to = root / name
        to.parent.mkdir(parents=True, exist_ok=True)
        tempo_os.replace(d / name, to)
    c = st["counters"]
    if o.get("took"):
        rounds = [x for x in c.pop("review_fix_only", []) if x != c["review"]]
        if rounds:
            c["review_fix_only"] = rounds
        c.pop("review_open", None)
        if o["took"] == "held":
            c["review_held"] = True
        else:
            c["review"] -= 1
            c.pop("review_held", None)
    return f"VOID: the review and QA of {o['head']} count for nothing ({len(moved)} files moved to void/); run them again on the new head"


# The rules a task started with, kept by `init`. 2: sensitive code owes a security review. 3: a move to SHIP needs a
# passing QA. No key: an older task, which finishes with the checks it started with.
FLOW_RULES = 3
GATE_FILES = {"GATE-SPEC": "spec.md", "GATE-PLAN": "plan.md"}


def costly_source(d, question, source, kind=""):
    """Why a decision is COSTLY (orchestrator 4.5.1), or None. Reads the --from file in the task folder when it is one:
    a D-n (or a Task Card §6 Q-n) the question names whose line there carries `COSTLY:`, a COSTLY line that holds the question's words, or an
    esc file whose §2 Kind is COSTLY. A GATE-SPEC or GATE-PLAN also reads its own `spec.md` or `plan.md`, whatever
    --from says: a COSTLY D-n there makes the gate the COSTLY stop (orchestrator 4.1), so autopilot takes none of its
    decisions (4.5.2)."""
    def read(f):
        try:
            return f.read_text(encoding="utf-8") if f and f.is_file() else ""
        except OSError:
            return ""
    tok = (source or "").strip().split()[0] if (source or "").strip() else ""
    f = Path(d) / tok if tok and "/" not in tok.strip("./") else None
    text = read(f)
    if text and re.match(r"esc-\d+\.md$", f.name):
        m = re.search(r"^##\s+2\s+Kind\s*\n+\s*(.*)$", text, re.M)
        if m and COSTLY_WORD.search(m.group(1)):
            return f"{f.name} is a COSTLY escalation"
    elif text:
        marked = {m.group(1): m.group(0) for m in COSTLY_LINE.finditer(text)}
        named = set(re.findall(r"\b[DQ]-\d+\b", question or "")) & set(marked)  # a Task Card Q-n too (4.5.2)
        if named:
            return f"{', '.join(sorted(named))} in {f.name} is marked COSTLY"
        q = " ".join((question or "").split()).lower()
        if len(q) >= 12 and any(q in " ".join(line.split()).lower() for line in marked.values()):
            return f"the question is a COSTLY line of {f.name}"
    gate = GATE_FILES.get(kind.upper())
    if gate:
        marked = [m.group(1) for m in COSTLY_LINE.finditer(read(Path(d) / gate)) if m.group(1).startswith("D-")]
        if marked:
            return (f"a {kind.upper()} while {', '.join(sorted(set(marked), key=lambda x: int(x[2:])))} in {gate} "
                    "is marked COSTLY (the gate carries the COSTLY stop)")
    return None


# The review audit (`reviews`, tempo_audit.py check 6). Lens files are review/<lens>-<round>.md, lowercase.
FULL_LENSES = {"QUICK": ["correctness"], "STANDARD": ["correctness", "spec"], "DEEP": ["correctness", "security", "spec"],
               "SLICE": ["correctness"]}
LANE_DEPTH = {"S": "QUICK", "M": "STANDARD", "L": "DEEP"}
LENSES = ("correctness", "security", "spec")
ROUND_FILE = re.compile(r"^findings-(?:r(\d+)|ci-(\d+)-review|qa-(\d+))\.md$")
DIFF_LINE = re.compile(r"^\s*-\s*Diff:\s*`?([0-9a-fA-F]{4,64})`?\s*\.\.\.?\s*`?([0-9a-fA-F]{4,64})`?", re.M)
FIX_LINE = re.compile(DIFF_LINE.pattern.replace("Diff:", "Fix diff:"), re.M)
NO_CODE = re.compile(r"(\.(md|markdown|txt|rst|png|jpe?g|gif|svg|webp)$|(^|/)LICENSE[^/]*$)", re.IGNORECASE)
# Not production code: test files (tempo_config.py TEST_GLOBS), what a test folder holds (helpers, fixtures,
# snapshots) and CI configuration. A CI round whose fix diff touches only these runs no review (orchestrator 3.12.1 step 5).
CI_FILE = re.compile(r"^\.github/workflows/|^\.circleci/|^\.buildkite/|^\.gitlab-ci\.ya?ml$|^\.travis\.ya?ml$"
                     r"|^azure-pipelines\.ya?ml$|^bitbucket-pipelines\.ya?ml$|(^|/)Jenkinsfile$")
NOT_PRODUCTION = re.compile("(" + tempo_sensitive.TESTS + "|" + CI_FILE.pattern + ")")
# Where Claude Code keeps subagent metadata: the session's own config dir, which CLAUDE_CONFIG_DIR may move (#284).
SUBAGENTS = os.environ.get("TEMPO_SUBAGENTS") or str(
    Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects")


# A guard process that Claude Code ended at its time limit: the call ran with no check, and only the transcript says so
# (an entry whose attachment has the type hook_cancelled, timedOut and the hook's command).
GUARD_COMMAND = re.compile(r"hooks[/\\]guard_(?:bash|write|push|spawn)\.py")


def unchecked_calls(session):
    """How many tool calls of the Claude Code session `session` ran with a TEMPO guard cancelled for taking too long, by
    its transcript and those of its subagents. What cannot be read, or has another form, counts as none."""
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    calls = set()
    for path in (*projects.glob(f"*/{session}.jsonl"), *projects.glob(f"*/{session}/subagents/**/*.jsonl")):
        try:
            with open(path, "rb") as f:
                for line in f:
                    if b'"hook_cancelled"' not in line:  # a transcript holds tens of MB: parse only what may count
                        continue
                    try:
                        a = json.loads(line)["attachment"]
                        if a["type"] == "hook_cancelled" and a["timedOut"] is True and GUARD_COMMAND.search(a["command"]):
                            calls.add(a["toolUseID"])
                    except (ValueError, KeyError, TypeError):
                        pass
        except OSError:
            pass
    return len(calls)


def say_guards_off():
    """Once per session, one line on stderr when commands or edits of it ran unchecked. It never fails the command it
    follows."""
    try:
        session = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", session):
            return
        mark = Path(os.environ.get("TEMPO_CACHE") or Path.home() / ".cache" / "tempo") / "guards-off" / session
        if mark.exists():
            return
        count = unchecked_calls(session)
        if not count:
            return
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        print(f"GUARDS OFF: {count} {'command or edit' if count == 1 else 'commands or edits'} of this session ran "
              "unchecked, because a TEMPO guard took longer than its time limit and Claude Code ran the call without it.",
              file=sys.stderr)
    except Exception:
        pass


def note_runs(d):
    """Record the task's agent runs, and print their total once it is DONE. It never fails the command it follows, and
    stops reading after a second (three at the end); the next look goes on from there."""
    try:
        import tempo_usage  # inside: it imports this module
        with short_waits():
            status = load(d)["status"]
            tempo_usage.look(d, 3.0 if status in ENDED else 1.0)
            if status == "DONE":
                for task in tempo_usage.totals(d):
                    print(tempo_usage.total_line(task))
    except Exception as e:
        print(f"RUNS: not recorded, the next look does it: {tempo_db.shown(str(e))}", file=sys.stderr)


def depth_of(d, st):
    if re.search(r"-s\d+$", Path(d).name) and st.get("parent"):
        return "SLICE"  # a slice of a split task (orchestrator 9.3): the parent's review runs the other lenses
    if st.get("pattern"):
        return "QUICK"
    return LANE_DEPTH.get(st.get("lane") or "", "STANDARD")


def owed_full(d, st, sensitive=False):
    """(depth, the lenses a FULL round owes). `sensitive`: the reviewed change holds something tempo_sensitive.py names."""
    depth = depth_of(d, st)
    owed = list(FULL_LENSES[depth])
    if (st.get("critical") or sensitive) and depth != "SLICE" and "security" not in owed:  # review-rules 2.2
        owed.insert(1, "security")
    return depth, owed


def owed_narrow(d, st, prev, sensitive):
    """The lenses a NARROW round owes (review-rules 2.1.1): CORRECTNESS, SECURITY when its fix diff is `sensitive`, and
    each lens with a confirmed finding in review round `prev` (None for a CI or QA round, which has none before it)."""
    want = ["correctness", *(["security"] if sensitive else [])]
    before = Path(d) / f"findings-r{prev}.md"
    if prev is not None and before.is_file():
        text = section(before.read_text(encoding="utf-8", errors="replace"), 2)
        for lens in re.findall(r"^###\s+F-\d+:.*?Lens:\s*([A-Za-z, -]+)", text, re.M):
            want += [x for x in re.findall(r"[a-z-]+", lens.lower()) if x in LENSES and x not in want]
    return want


def sensitive_in(repo, base, head):
    """`<CODE> <first path>` of what makes base..head sensitive (`... and <n> more` codes), or ''. A git error counts."""
    try:
        hits = tempo_sensitive.find(repo, base, head)
    except tempo_sensitive.Fail as e:
        return f"unknown ({e})"
    first = {}
    for code, path, *_ in hits:
        first.setdefault(code, path)
    return ", ".join(f"{c} {first[c]}" for c in tempo_sensitive.codes(hits))


def answered(path):
    """Whether an escalation's §6 Answer holds something. A file with no such section (not of the template) counts as one."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    if not re.search(r"^##\s+6\s", text, re.M):
        return True
    said = section(text, 6).strip()
    return bool(said) and not re.fullmatch(r"[-*\s]*(?:NIL\.?|\{\{.*\}\})", said, re.S | re.I)


def dropped(d):
    """The AC tags taken out of scope: a definition reads `- [AC-n] DROPPED (esc-N.md, <date>). Was: ...`, and that escalation
    has its answer. A copy of the criterion in another document may still stand (orchestrator 4.2 step 1.1.2)."""
    out, d = set(), Path(d)
    for p in (d / "spec.md", d / "repro.md", d / "plan.md", *sorted(d.glob("wo-*.md"))):
        for tag, esc in re.findall(r"^\s*(?:[-*]|\d+\.)\s+\[(AC-\d+)\]\W*DROPPED\b[^\n]*?\b(esc-\d+\.md)", p.read_text(encoding="utf-8", errors="replace"), re.M) if p.is_file() else ():
            if (d / esc).is_file() and answered(d / esc) and not re.search(r"Autopilot: accepted|\bsession pick\b", section((d / esc).read_text(encoding="utf-8", errors="replace"), 6), re.I):
                out.add(tag)
    return out


def known_agent(aid, cache={}):
    """True when the subagent metadata Claude Code keeps on this machine names this agent id; None when this machine
    keeps none at all (nothing to check against). Claude Code deletes old sessions' transcripts and metadata (about
    30 days by default), so an id this check saw once is kept in `agents_seen` (remember_agents) and
    counts as known after the cleanup."""
    if "all" not in cache:
        import glob
        cache["all"] = {Path(f).name[6:-10] for f in glob.glob(os.path.join(SUBAGENTS, "*", "*", "subagents", "agent-*.meta.json"))}
    if not cache["all"]:
        return None
    return str(aid) in cache["all"]


def remember_agents(st, ids):
    """Keep in `agents_seen` each id the subagent metadata names now (agent start and done, and
    `reviews --record`): the audit trusts the record once the metadata is cleaned up. An older reviewer event's id
    carries its lens after a space (`<agent id> <lens>`): the agent id is its first word, as the metadata names it."""
    seen = set(st.get("agents_seen") or [])
    words = {str(i).split()[0] for i in ids if str(i).strip()}
    new = {i for i in words if i not in seen and known_agent(i)}
    if new:
        st["agents_seen"] = sorted(seen | new)


def started_agents(d):
    """Every agent id an `agent start` event of the task names."""
    out = []
    for e in events(d):
        if e.get("ev") == "agent" and e.get("action") == "start" and e.get("id"):
            out.append(str(e["id"]))
    return out


def git(repo, *args):
    import subprocess
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, encoding="utf-8", errors="surrogateescape")
    return r.stdout if r.returncode == 0 else None


def changes(repo, a, b, path):
    """The +/- lines a range makes to one path, without line numbers: the task's own edit, wherever the base moved it."""
    out = git(repo, "diff", "--no-color", "-U0", a, b, "--", path) or ""
    return [x for x in out.splitlines() if x[:1] in "+-" and not x.startswith(("+++", "---"))]


def blob_lines(repo, ref, path):
    """The lines of <ref>:<path>, byte for byte with their line endings (no textconv, no filter, no whitespace rule);
    None when the path is not a file there, "binary" when it holds a NUL byte."""
    import subprocess
    if not ref:
        return None
    r = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{ref}:{path}"], capture_output=True)
    if r.returncode != 0:
        return None
    return "binary" if b"\0" in r.stdout else r.stdout.splitlines(keepends=True)


def kept_in_order(old, new):
    """True when every line of old is in new, in the same order: new is old with lines inserted and nothing else."""
    it = iter(new)
    return all(any(x == y for y in it) for x in old)


MERGE_MARK = 31  # conflict markers this long are never a line of the file


def merge_file(ours, base, theirs, *opts):
    """`git merge-file -p` of three line lists with git's own merge diff (histogram, as ort uses; a git older than 2.44
    rejects the option, and then the default is used): the CompletedProcess, its returncode the number of conflicts
    (0: clean), or None when git failed."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for n, lines in (("ours", ours), ("base", base), ("theirs", theirs)):
            Path(tmp, n).write_bytes(b"".join(lines))
            names.append(str(Path(tmp, n)))
        for alg in (["--diff-algorithm=histogram"], []):
            r = subprocess.run(["git", "merge-file", "-p", *alg, *opts, *names], capture_output=True)
            if not (alg and (r.returncode == 129 or b"diff-algorithm" in r.stderr)):
                break
    return None if r.returncode < 0 or r.returncode > 127 else r


def merge3(ours, base, theirs):
    """`git merge-file --diff3` of three line lists (no conflict trimming, so each side is its own hunk as the base
    or the task wrote it): a list of ("plain", lines) and ("conflict", ours, base, theirs) segments, or None when git
    cannot merge them or a side does not end in a newline (its last line would run into a marker)."""
    if any(x and not x[-1].endswith(b"\n") for x in (ours, base, theirs)):
        return None
    r = merge_file(ours, base, theirs, "--diff3", f"--marker-size={MERGE_MARK}")
    if r is None:
        return None
    segs, plain, side, cur = [], [], None, {}
    for line in r.stdout.splitlines(keepends=True):
        mark = line[:MERGE_MARK + 1]
        if mark == b"<" * MERGE_MARK + b" " and side is None:
            segs.append(("plain", plain)); plain, side, cur = [], "ours", {"ours": [], "base": [], "theirs": []}
        elif mark == b"|" * MERGE_MARK + b" " and side == "ours":
            side = "base"
        elif line.rstrip(b"\r\n") == b"=" * MERGE_MARK and side == "base":
            side = "theirs"
        elif mark == b">" * MERGE_MARK + b" " and side == "theirs":
            segs.append(("conflict", cur["ours"], cur["base"], cur["theirs"])); side = None
        elif side:
            cur[side].append(line)
        else:
            plain.append(line)
    if side:
        return None
    segs.append(("plain", plain))
    return segs


def task_first_merge(reviewed, rbase, now_base):
    """(lines, None) for the one resolution ADDS-ONLY allows: the merge of the base into the reviewed file where, in
    every conflict, the base's side only inserts lines at a point (it removes or changes no line of the merge base)
    and the resolution is the task's side, then the base's inserted lines whole. (None, why) otherwise: a conflict
    where the base changed or removed lines, or a merge git cannot do, is never ADDS-ONLY (#198 review)."""
    segs = merge3(reviewed, rbase, now_base)
    if segs is None:
        return None, "git cannot merge it line by line (a file without a final newline, say)"
    out = []
    for seg in segs:
        if seg[0] == "plain":
            out += seg[1]
        elif seg[2]:
            return None, "the base changed or removed lines where the task changed them"
        else:
            out += seg[1] + seg[3]
    return out, None


def carried(repo, rbase, rhead, now_base, head, path):
    """Whether H's file is the reviewed change applied to the new base with no conflict: True when merging the reviewed
    file onto the base's file (from rbase) is clean and gives H's file byte for byte, False when it conflicts or gives
    another file, None when a side is missing or binary (the caller keeps its own test). A change carried to another
    place (both sides appended at a file's end, resolved base first) is not the reviewed change (#206)."""
    old, cur, b_old, b_new = (blob_lines(repo, r, path) if r else None for r in (rhead, head, rbase, now_base))
    if old is None or cur is None or "binary" in (old, cur, b_old, b_new):
        return None
    r = merge_file(b_new or [], b_old or [], old)  # no newline guard: only the exit code and the bytes count here
    if r is None:
        return None
    return r.returncode == 0 and r.stdout == b"".join(cur)


# How a file changed since the newest reviewed head (AUDIT check 6, #198). Only the first two let autopilot
# accept the head (orchestrator 4.5.2): neither removes, moves or edits a line the review saw.
RESOLUTION_CLASSES = ("BOOKKEEPING", "ADDS-ONLY", "REWRITES")
ACCEPTABLE_CLASSES = ("BOOKKEEPING", "ADDS-ONLY")


def resolution_class(repo, path, rbase, rhead, now_base, head):
    """(class, why) for one UNREVIEWED path.
    BOOKKEEPING: the path alone runs `bars` NONE (docs text and images, LICENSE, the docs home's .acks.json,
      gates.no_code_paths; never a gates.full_paths file): the audit would pass it if it were the only change.
    ADDS-ONLY: the file at the reviewed head is kept whole and in order at H, byte for byte (an indent, a line ending,
      a moved, edited or dropped line breaks it), each line H adds is one the base added to that file
      (rbase..now_base, as a multiset), and H is task_first_merge: in every conflict the base only inserted lines
      (it changed or removed no line there), and the resolution is the task's side, then the base's lines whole.
      Any other order, a base line inside a reviewed hunk, or a conflict where the base changed lines is REWRITES:
      a base-first resolution can put the base's `return` before the task's guard.
    REWRITES: anything else, a file missing or binary on either side included."""
    try:
        if tempo_procs.cfg(repo, "bars", "--paths", path).startswith("BARS: NONE"):
            return "BOOKKEEPING", "no code: alone it runs BARS: NONE"
    except Exception:
        pass
    old, new = blob_lines(repo, rhead, path), blob_lines(repo, head, path)
    if old is None or new is None:
        return "REWRITES", f"{'not in the reviewed head' if old is None else 'deleted'}"
    if "binary" in (old, new):
        return "REWRITES", "binary file"
    from collections import Counter
    if not kept_in_order(old, new):
        gone = sum((Counter(old) - Counter(new)).values())
        return "REWRITES", (f"removes or changes {gone} of the {len(old)} reviewed lines" if gone
                            else "moves reviewed lines")
    added = Counter(new) - Counter(old)
    b_old, b_new = blob_lines(repo, rbase, path) if rbase else None, blob_lines(repo, now_base, path) if now_base else None
    by_base = (Counter(b_new) if isinstance(b_new, list) else Counter()) - (Counter(b_old) if isinstance(b_old, list) else Counter())
    own = sum((added - by_base).values())
    if own:
        return "REWRITES", f"adds {own} line{'s' if own > 1 else ''} the base did not add"
    want, why = task_first_merge(old, b_old if isinstance(b_old, list) else [], b_new if isinstance(b_new, list) else [])
    if want is None:
        return "REWRITES", why
    if new != want:
        return "REWRITES", ("is not the task's side then the base's inserted lines, whole, in each conflict (a base line "
                            "first, inside a reviewed hunk, split or out of order)")
    n = sum(added.values())
    return "ADDS-ONLY", (f"keeps all {len(old)} reviewed lines in order and adds {n} line{'s' if n != 1 else ''}, "
                         f"each one the base added")


def order_check_on(repo):
    """limits.order_check as the repo's config resolves it; True when the config cannot be read (the stricter audit)."""
    try:
        return json.loads(tempo_procs.cfg(repo, "resolve"))["config"]["limits"].get("order_check", True) is not False
    except Exception:
        return True


def autopilot_verdict(result, missing, unreviewed, classes):
    """'ACCEPTABLE' when check 6 failed only on files whose resolution is ADDS-ONLY or BOOKKEEPING, else 'ASK (<why>)'."""
    if result != "FAIL":
        return None
    if missing:
        return "ASK (a review lens is missing)"
    bad = [p for p in unreviewed if (classes.get(p) or ("",))[0] not in ACCEPTABLE_CLASSES]
    if not unreviewed or bad:
        return f"ASK ({' '.join(bad) or 'no file to classify'}: not ADDS-ONLY or BOOKKEEPING)"
    return "ACCEPTABLE"


def accept_sources(d, st, extra=()):
    """(folder, state) pairs whose check-6 accepts count for this task: its own, each `--accepts` folder, and a
    workspace parent (`--parent` folder) when it resolves. A workspace AUDIT (orchestrator 6.8) records the accepts on
    the parent, while check 6 runs on each child's folder."""
    out, seen = [(Path(d), st)], {Path(d).resolve()}
    cands = [Path(x) for x in extra]
    if st.get("parent"):
        par = Path(st["parent"])
        cands += [par] if par.is_absolute() else [par, Path(d).resolve().parent.parent / par]
    for c in cands:
        try:
            if c.resolve() in seen or not is_task(c):
                continue
            other = read(c)
        except OSError:
            continue
        if other is None:
            continue
        if c not in [Path(x) for x in extra] and other.get("flow") != "WORKSPACE":
            continue  # only a workspace parent's accepts count by the --parent link (a split parent ships itself)
        seen.add(c.resolve())
        out.append((c, other))
    return out


def review_name(e):
    """The review file name (`correctness-r2`, `order-01`) an `agent start` event wrote, or None. The output path
    `review/<name>.md` says it (orchestrator 2.7). A task started before 2.7 named it recorded the Agent tool's live
    output file instead: then the label says it (`reviewer-<name>`), and a label with an empty lens
    (`reviewer--r2`) takes the lens from the last word of the id (`<agent id> correctness`)."""
    m = re.search(r"(?:^|/)review/([^/]+)\.md$", str(e.get("output") or ""))
    if m:
        return m.group(1)
    m = re.match(r"^reviewer-(.*)$", str(e.get("label") or ""))
    if not m:
        return None
    name, words = m.group(1), str(e.get("id") or "").split()
    if name.startswith("-"):
        lens = words[-1].lower() if len(words) > 1 else ""
        return f"{lens}{name}" if lens in LENSES else None
    return name if re.match(r"^(?:(?:correctness|security|spec)-(?:r|ci|qa)\d+|order-\d+)$", name) else None


def no_bars(repo, paths):
    """Whether `bars` prints NONE for a change of these paths. None when tempo_config.py could not say, which counts
    as code."""
    try:
        return tempo_procs.cfg(repo, "bars", "--paths", *paths).startswith("BARS: NONE")
    except Exception:
        return None


def same_code(repo, accepted, head):
    """Whether H holds the code of the accepted commit: that commit, or one that differs from it in nothing or only in
    what `bars` calls no code (the SHIP fold rewrites the commits and keeps the tree; the docs delivery adds docs)."""
    if head.startswith(accepted):
        return True
    full = commit_of(repo, accepted)
    paths = changed_paths(repo, full, head) if full else None
    return paths is not None and (not paths or bool(no_bars(repo, paths)))


def changed_paths(repo, a, b):
    """The paths that differ between two commits, as git holds them (no quoting, a rename as both its names); None when
    git cannot say."""
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", a, b)
    return None if out is None else [p for p in out.split("\0") if p]


def entry(repo, ref, path):
    """The mode and blob of a path at a commit, '' when it is not there."""
    return git(repo, "ls-tree", "--full-tree", ref, "--", path) or ""


def same_change(repo, rbase, rhead, now_base, head, path):
    """Whether the task's change to `path`, which differs between the reviewed head and H, is the one the round
    reviewed, on another base: the same mode change and the same lines, merged onto the new base as they were."""
    b_old, old, b_new, new = (entry(repo, r, path) for r in (rbase, rhead, now_base, head))
    if b_old == b_new:
        return False  # the base did not touch it, so the task did

    def mode(e):
        return e.split(" ")[0]

    def blob(e):  # `<mode> <type> <id>\t<path>`
        return e.split("\t")[0].split(" ")[-1]

    if mode(new) != (mode(b_new) if mode(old) == mode(b_old) else mode(old)):
        return False
    was = changes(repo, rbase, rhead, path)
    if was != changes(repo, now_base, head, path):
        return False
    merged = carried(repo, rbase, rhead, now_base, head, path)
    if was:
        return merged is not False
    # no lines (a binary file, an empty one, a mode alone): the task changed no content, or git merges it to H's
    return bool(merged) or (blob(old) == blob(b_old) and blob(new) == blob(b_new))


def commit_of(repo, ref):
    """The full hash of the commit `ref` names in `repo`, or ''."""
    return (git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") or "").strip()


def review_audit(d, st, head, repo, order_check, accepts_from=()):
    """(result, missing, unreviewed, notes, classes). result is OK, FAIL or ACCEPTED; classes maps each unreviewed
    path to (BOOKKEEPING|ADDS-ONLY|REWRITES, why), resolution_class."""
    d = Path(d)
    missing, notes, classes = [], [], {}
    if st.get("flow") == "WORKSPACE" or st.get("mode") == "PLAN-ONLY":
        return "OK", [], [], [f"no review owed ({'workspace parent' if st.get('flow') == 'WORKSPACE' else 'plan-only'})"], {}
    full_head = (git(repo, "rev-parse", "--verify", "--quiet", f"{head}^{{commit}}") or "").strip()
    if not full_head:
        sys.exit(f"tempo_state: reviews: {head} is not a commit in {repo}")
    starts = {}  # output path suffix review/<name>.md -> agent ids that wrote it
    for e in events(d):
        if e.get("ev") == "agent" and e.get("action") == "start":
            name = review_name(e)
            if name:
                starts.setdefault(f"review/{name}.md", []).append(str(e.get("id")))
    unverified = []

    def ran(name):
        """'' when review/<name>.md was written by a started reviewer this machine knows, else why not."""
        if not (d / "review" / f"{name}.md").is_file():
            return "no review file"
        ids = starts.get(f"review/{name}.md")
        if not ids:
            return "no agent start wrote it"
        recorded = set(st.get("agents_seen") or [])
        seen = [True if i in recorded or i.split()[0] in recorded else known_agent(i.split()[0]) for i in ids]
        if any(s is None for s in seen):
            unverified.append(name)
            return ""
        return "" if any(seen) else f"agent {', '.join(ids)} unknown to this machine"

    rounds = []  # (order, tag, kind, findings path, text)
    for f in d.glob("findings-*.md"):
        m = ROUND_FILE.match(f.name)
        if not m:
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        if m.group(1):
            k = re.search(r"Kind:\s*(FULL|NARROW)", section(text, 1))
            tag, kind = f"r{m.group(1)}", (k.group(1) if k else "FULL")
        else:
            tag, kind = (f"ci{m.group(2)}" if m.group(2) else f"qa{m.group(3)}"), "NARROW"
        rounds.append((f.stat().st_mtime, tag, kind, f, text))
    rounds.sort(key=lambda r: (r[0], r[1]))
    depth, owed = owed_full(d, st)
    full = [i for i, r in enumerate(rounds) if r[2] == "FULL"]

    def range_of(kind, text):
        """What a round reviewed: a FULL one its whole diff, whatever fix came before it; a NARROW one its fix diff."""
        m = (kind != "FULL" and FIX_LINE.search(section(text, 1))) or DIFF_LINE.search(section(text, 1))
        return m.groups() if m else ("", "")

    # Sensitive code owes the security lens (review-rules 2.2), in a task that started with the rule. One look at the whole
    # change; only when it holds something is each round's own diff looked at, since a fix may have brought it in.
    asks = {}  # round index -> what makes its diff sensitive
    if int(st.get("flow_rules") or 1) >= 2 and depth != "SLICE":
        base = st.get("base_commit")
        base = commit_of(repo, base) if base not in (None, "", "NIL") else ""
        whole = sensitive_in(repo, (git(repo, "merge-base", base, full_head) or "").strip() or base, full_head)
        if whole:
            asks = {i: sensitive_in(repo, *range_of(rounds[i][2], rounds[i][4])) for i in range(full[-1] if full else 0, len(rounds))}
            if not full or not any(asks.values()):  # no round's diff shows it: the FULL round owes it
                asks[full[-1] if full else -1] = whole
    if not full:
        owed = owed_full(d, st, bool(asks.get(-1)))[1]
        missing.append(f"r1 {' '.join(owed)} (no FULL review round{'; sensitive: ' + asks[-1] if asks.get(-1) else ''})")
    start = full[-1] if full else len(rounds)
    since = rounds[start][0] if full else 0
    # A round whose reviewers wrote files after the newest FULL round, with no findings file, is not a finished review.
    named = {r[1] for r in rounds}
    for f in sorted((d / "review").glob("*.md")) if (d / "review").is_dir() else []:
        m = re.match(r"^(?:correctness|security|spec)-(r\d+|ci\d+|qa\d+)\.md$", f.name)
        if m and m.group(1) not in named and f.stat().st_mtime >= since:
            named.add(m.group(1))
            missing.append(f"{m.group(1)} findings (review files but no findings file)")
    for i in range(start, len(rounds)):
        _, tag, kind, f, text = rounds[i]
        if kind == "FULL":
            want = owed_full(d, st, bool(asks.get(i)))[1]
        else:
            want = owed_narrow(d, st, int(tag[1:]) - 1 if tag.startswith("r") else None, asks.get(i))
        listed = re.search(r"^\s*-\s*Lenses:\s*(.*)$", section(text, 1), re.M)
        for lens in re.findall(r"[A-Za-z]+", listed.group(1)) if listed else []:
            if lens.lower() in LENSES and lens.lower() not in want:
                want.append(lens.lower())  # a lens the findings name was reviewed: its file has to exist
        for lens in want:
            why = ran(f"{lens}-{tag}")
            if why:
                missing.append(f"{tag} {lens} ({why}{'; sensitive: ' + asks[i] if lens == 'security' and asks.get(i) else ''})")
        if (d / "review" / f"check-{tag}.md").is_file() and (why := ran(f"check-{tag}")):  # it dropped or kept a HIGH
            missing.append(f"{tag} the check of its HIGH findings ({why})")
    if order_check:
        for wo in sorted(k for k, v in (st.get("work_orders") or {}).items() if v.get("check") == "owed"):
            n = re.search(r"(\d+)$", wo)
            why = ran(f"order-{n.group(1)}") if n else "bad order id"
            if why:
                missing.append(f"order {wo} ({why})")
    if unverified:
        notes.append(f"AGENTS: UNVERIFIED for {', '.join(unverified)} (no subagent metadata on this machine)")
    # The newest reviewed head covers H, or what changed since is the base's or no code.
    heads = []
    for _, tag, _, f, text in rounds:
        m = DIFF_LINE.search(section(text, 1))
        if m:
            b = (git(repo, "rev-parse", "--verify", "--quiet", f"{m.group(2)}^{{commit}}") or "").strip()
            base = (git(repo, "rev-parse", "--verify", "--quiet", f"{m.group(1)}^{{commit}}") or "").strip()
            if b:
                heads.append((tag, base, b))
    unreviewed = []
    if not heads:
        if rounds:
            unreviewed = [f"(no findings file names a head in {repo})"]
    elif not any(h == full_head for _, _, h in heads):
        def ancestor(a, b):
            return git(repo, "merge-base", "--is-ancestor", a, b) is not None

        now_base = commit_of(repo, st.get("base_commit")) if st.get("base_commit") not in (None, "", "NIL") else ""
        on_line = [(i, x) for i, x in enumerate(heads) if ancestor(x[2], full_head)]
        if on_line:  # the closest reviewed ancestor of H; a tie goes to the newest round
            def distance(ix):
                return int(git(repo, "rev-list", "--count", f"{ix[1][2]}..{full_head}") or 10 ** 9), -ix[0]
            tag, rbase, rhead = min(on_line, key=distance)[1]
        else:  # H was rebased: no reviewed head is on its line, and the newest round is the last reviewed state.
            tag, rbase, rhead = heads[-1]
            # The base H stands on: the recorded one, or where H meets the base branch when that is newer (an UPDATE
            # whose `set --base-commit` never ran), so a file the base alone changed is never the task's.
            bb = str(st.get("base_branch") or "")
            for ref in ([f"origin/{bb}", bb] if bb and bb != "NIL" else []):
                mb = (git(repo, "merge-base", full_head, ref) or "").strip() if commit_of(repo, ref) else ""
                if mb and mb != full_head and (not now_base or (mb != now_base and ancestor(now_base, mb))):
                    now_base = mb
            # The round's own base is where its head left the base line, whatever its Diff line names.
            if now_base:
                rbase = (git(repo, "merge-base", rhead, now_base) or "").strip() or rbase
        now_base = now_base or rbase
        paths = changed_paths(repo, rhead, full_head) or []
        moved = [p for p in paths if not (rbase and same_change(repo, rbase, rhead, now_base, full_head, p))]
        code = moved
        if moved:
            none = no_bars(repo, moved)
            if none:
                code = []
            elif none is None:
                code = [p for p in moved if not NO_CODE.search(p)]
                if code:
                    notes.append("doc-only test by file type only (tempo_config.py bars did not run)")
            else:  # by name a text file may be docs or not (requirements.txt): `bars` says which
                code = [p for p in moved if not (NO_CODE.search(p) and no_bars(repo, [p]))]
        ci = sorted(int(m.group(1)) for f in d.glob("findings-ci-*.md") if (m := re.match(r"^findings-ci-(\d+)\.md$", f.name)))
        if code and ci:  # a CI round reviews only a fix diff that touches production code (orchestrator 3.12.1 step 5)
            skipped = [p for p in code if NOT_PRODUCTION.search(p)]
            code = [p for p in code if not NOT_PRODUCTION.search(p)]
            if skipped:
                notes.append(f"not production code, changed in CI rounds ({', '.join(f'ci{n}' for n in ci)}) that owe no review: {' '.join(skipped)}")
        if code:
            shown = {p: p.encode("utf-8", "replace").decode("utf-8") for p in code}  # a name that is not UTF-8
            unreviewed = list(shown.values())
            notes.append(f"newest reviewed head: {rhead[:12]} ({tag})")
            if on_line:
                try:
                    since = (git(repo, "log", "--format=%H", f"{rhead}..{full_head}", "--", *code) or "").split()
                except OSError:  # more paths than a Windows command line takes: the files are named, the commits not
                    since = []
                if since:
                    notes.append(f"unreviewed commits: {' '.join(c[:12] for c in since)}")
            classes = {shown[p]: resolution_class(repo, p, rbase, rhead, now_base, full_head) for p in code}
    result = "FAIL" if missing or unreviewed else "OK"
    if result == "FAIL":
        for src, sst in accept_sources(d, st, accepts_from):
            acc = [n for n, e in enumerate(sst.get("audit_accepts") or [], 1)
                   if e.get("check") == "6" and same_code(repo, str(e.get("hash")).lower(), full_head)]
            if acc:
                result = "ACCEPTED"
                where = "decisions.md" if src == Path(d) else f"{(src / 'decisions.md').as_posix()}"
                who = "autopilot" if (sst["audit_accepts"][acc[-1] - 1] or {}).get("by") == "autopilot" else "Jorge"
                notes.append(f"accepted by {who}: A-{acc[-1]} in {where}")
                break
    return result, missing, unreviewed, notes, classes


def review_repo(d, repo):
    if repo:
        return Path(repo)
    d = Path(d).resolve()
    return d.parent.parent if d.parent.name == ".tempo" else Path.cwd()


def task_head(d, branch):
    """(repo, head) of the task branch; (the first repo tried, "") when none has it."""
    # The checkout as the path spells it, then where the command runs: a `.tempo` that is a link belongs to the
    # checkout that has it, and `review_repo` gives the one it leads to.
    spelt = Path(os.path.abspath(d)).parent
    repos = [*([spelt.parent] if spelt.name == ".tempo" else []), Path.cwd(), review_repo(d, None)]
    return next(((r, h) for r in repos if (h := commit_of(r, f"refs/heads/{branch}"))), (repos[0], ""))


def lane_miss(d, st, target):
    """The refusal when a task of the fast lane would enter QA or SHIP with a change too large or too risky for it."""
    if not st.get("fast") or target not in ("QA", "SHIP"):
        return None
    import tempo_lane  # only here: it imports this module
    repo, head = task_head(d, st.get("task_branch"))
    why = tempo_lane.broken(d, st, repo, head) if head else []
    return why and (f"tempo_state: the fast lane does not fit this change any more: {'; '.join(why)}\nMove the task with its work kept: "
                    f"`set {Path(d).as_posix()} --lane M --fast off`, then run what lane M owes (orchestrator 3.1.1 step 7).")


def qa_review_miss(d, st):
    """The refusal when a task would enter QA while a review lens it owes never ran in a full round, or code changed
    after the newest reviewed head (#342); else None. It is the review audit SHIP runs, on the task branch, without the
    order checks. QA of someone else's branch (flow QA) and a workspace parent owe no review."""
    if st.get("flow") in REPORT_FLOWS or st.get("flow") == "WORKSPACE" or st.get("mode") == "PLAN-ONLY":
        return None
    branch = st.get("task_branch")
    if branch in (None, "", "NIL"):
        return ("tempo_state: QA needs a reviewed head, and the state names no task branch: record it with "
                f"`set {Path(d).as_posix()} --task-branch <branch>` first")
    repo, head = task_head(d, branch)
    if not head:
        return (f"tempo_state: QA needs a reviewed head, and {repo.as_posix()} has no branch {branch}: run this in "
                "the task's repo, or correct the branch with `set --task-branch`")
    result, missing, unreviewed, notes, _ = review_audit(d, st, head, repo, False)
    if result != "FAIL":
        return None
    said = [f"MISSING: {m}" for m in missing] + ([f"UNREVIEWED: {' '.join(unreviewed)}"] if unreviewed else [])
    return "\n".join([f"tempo_state: {branch} at {head[:12]} is not reviewed, so QA does not start:", *said,
                      *(f"NOTE: {n}" for n in notes),
                      "Run the review round first (orchestrator 3.10; past the limit 3.10.6.2)." if not missing else
                      "Run a FULL review round with every owed lens first (orchestrator 3.10), or raise AUDIT: "
                      f"Jorge can accept this head with `decide {Path(d).as_posix()} --accept-audit 6 --hash {head} "
                      "--gate '<his answer>'`"])


def ship_qa_miss(d, st):
    """The refusal when a task would enter SHIP with no passing QA on its task branch, else None: what check 3 of the
    audit accepts (tempo_audit.check_qa). A task from before flow_rules 3 finishes with the checks it started with."""
    if (int(st.get("flow_rules") or 1) < 3 or st.get("flow") in REPORT_FLOWS or st.get("flow") == "WORKSPACE"
            or st.get("mode") == "PLAN-ONLY"):
        return None
    branch = st.get("task_branch")
    if branch in (None, "", "NIL"):
        return ("tempo_state: SHIP needs a passing QA, and the state names no task branch: record it with "
                f"`set {Path(d).as_posix()} --task-branch <branch>` first")
    repo, head = task_head(d, branch)
    if not head:
        return (f"tempo_state: SHIP needs a passing QA, and {repo.as_posix()} has no branch {branch}: run this in "
                "the task's repo, or correct the branch with `set --task-branch`")
    import tempo_audit  # only here: it imports this module
    why = tempo_audit.qa_miss(d, repo, head)
    if not why:
        return None
    tree = (git(repo, "rev-parse", f"{head}^{{tree}}") or "").strip() or "<tree>"  # check 3 is accepted at the tree
    return (f"tempo_state: {branch} at {head[:12]} has no passing QA, so it does not move to SHIP: {why}\n"
            "Run QA (`references/qa.md` 3.11), or, when Jorge accepts this head as it is: "
            f"`decide {Path(d).as_posix()} --accept-audit 3 --hash {tree} --gate '<his answer>'`")


def audit_line(a):
    what = "; ".join([f"MISSING {m}" for m in a.get("missing", [])] + ([f"UNREVIEWED {', '.join(a['unreviewed'])}"] if a.get("unreviewed") else []))
    return f"Review audit: {a['result']} at {str(a.get('head'))[:12]} ({a['at']})" + (f": {what}" if what else "")


def print_audit(result, missing, unreviewed, notes, classes=None):
    classes = classes or {}
    for m in missing:
        print(f"MISSING: {m}")
    if unreviewed:
        print(f"UNREVIEWED: {' '.join(unreviewed)}")
    for p in unreviewed:
        if p in classes:
            print(f"RESOLUTION: {classes[p][0]} {p} | {classes[p][1]}")
    for n in notes:
        print(f"NOTE: {n}")
    verdict = autopilot_verdict(result, missing, unreviewed, classes)
    if verdict:
        print(f"AUTOPILOT: {verdict}")
    print(f"REVIEWS: {result}")


LOCAL_ID = re.compile(r"^T-(\d+)")


def ticket_title(task, title):
    """The title with the task's own ticket key first when another key, or none, leads it: the tracker moves the ticket that a
    title names first, and "using the helper of AV-1" in the title of AV-2 is not its ticket."""
    title = title or ""
    m = re.match(r"([A-Z][A-Z0-9_]*-\d+|\d+)(?:-\d+)?$", task or "")
    if not m or LOCAL_ID.match(task):
        return title
    key = m.group(1)
    named = re.search(r"(?:#|/issues/)(\d+)" if key.isdigit() else r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9_]*-\d+)(?!\w)", title)
    if named and named.group(1) == key:
        return title
    return f"{'#' if key.isdigit() else ''}{key} {title}".rstrip()


# what a start itself leaves in its claimed folder before `init`, beside the Marker (orchestrator 1.3, 1.7.0)
START_FILES = ("docs.txt", "bases.txt", "dupes-ok.txt")


def _only_the_claims(p, row, locks):
    """Whether the folder at `p` is the one the claim `row` made and holds no file but a start's own, so that removing
    it takes nothing a person put there. `locks`: the lock files of an older TEMPO, which are its own too."""
    try:
        if not _holds(row, _read_marker(p)):
            return False  # made again, or another task's
        part = re.compile(rf"\.{re.escape(MARKER)}\.\d+\.tmp")  # a Marker a kill left half written
        with os.scandir(p) as found:
            return all((e.name == MARKER or e.name in (*START_FILES, *locks) or part.fullmatch(e.name))
                       and e.is_file(follow_symlinks=False) for e in found)
    except (OSError, StoreError):
        return False


def orphaned(folder):
    """A folder a claim left without a state, whose claiming Claude session no longer runs (#131), and in which there
    is nothing but what that start wrote."""
    folder = Path(folder)
    if is_task(folder) or (folder / "state.md").exists():
        return False
    holder, relative, p = _place(folder)
    with _backend().read() as db:
        row = _row_at(db, holder, relative)
        if not row or row["status"] != CLAIMED:
            return False
        note = _attrs(db, row["uid"]).get("claim") or {}
    if _there(p):
        import tempo_import  # inside: it imports this module at the top
        if tempo_import.holds_old(p):  # an older plugin writes in it: it is no leftover
            return False
        if not _only_the_claims(p, row, (*tempo_import.LOCKS, tempo_import.CLAIM_LOCK)):
            return False
    return _claim_ended(note)


def _claim_ended(note):
    """Whether the session that claimed is gone. Owner 0 (no session found) never counts: that start may still be
    going."""
    owner = note.get("owner") or 0
    return owner > 0 and not tempo_procs.alive(owner, note.get("start"), tempo_procs.start_table([owner]))


def _claim_note(owner):
    start = tempo_procs.start_table([owner]).get(owner, {}).get("start") if owner > 0 else None
    return {"claimed": now(), "pid": os.getpid(), "owner": owner, "start": start}


def _claim_row(db, holder, relative, label, key, note):
    """Make the CLAIMED row of a folder, with its note in the attribute `claim`, which `create` drops. Returns
    (its uid, its checkout's)."""
    uid, checkout = _uid(), _checkout(db, holder, key)
    _insert(db, "tasks", {"uid": uid, "checkout_uid": checkout, "folder": relative, "label": label,
                          "status": CLAIMED})
    _set_attr(db, uid, "claim", note)
    _claim_refs(db, uid, checkout, relative)
    _link(db, note["owner"], note["start"], uid)
    return uid, checkout


def _unclaim(db, uid, checkout_uid, folder):
    """Take back a row `_claim_row` made for a folder that turned out to be someone else's: what it took over as
    references names the place again."""
    place, task = {"$place": [checkout_uid, folder]}, _json({"$task": uid})
    for table, keys in _REF_ROWS:
        for row in db.all(f"SELECT {', '.join(keys)}, value FROM {table} WHERE value LIKE ?", (f"%{task}%",)):
            if task in row["value"]:
                values = {"value": row["value"].replace(task, _json(place))}
                if table == "campaign_nodes":
                    values["task_uid"] = None
                _update(db, table, {name: row[name] for name in keys}, values)
    for child in db.all("SELECT uid FROM tasks WHERE parent_uid = ?", (uid,)):
        _set_attr(db, child["uid"], "parent", place)
        _update(db, "tasks", {"uid": child["uid"]}, {"parent_uid": None}, step=0)
    _delete(db, "session_tasks", {"task_uid": uid})
    _delete(db, "attrs", {"owner_uid": uid})
    _delete(db, "tasks", {"uid": uid})


def _mark_claim(folder, uid):
    _write_marker(folder, uid)
    tempo_db._at("claim-marker")
    _confirm_after_commit(uid)


def _confirm_after_commit(uid):
    """`_confirm` once a claim or a task is committed: a busy store never turns what was done into a refusal, and the
    next read of the folder records it."""
    with contextlib.suppress(StoreError):
        _confirm({"uid": uid, "marked_at": None})


def _claim_key(root, key, owner):
    """Claim <root>/<key>. The row is committed before the folder is made, so a kill at any point leaves what the next
    claim finds. Returns whether this call claimed it."""
    holder, relative, p = _place(root / key)
    _follow_checkout(holder)
    remote = _key_for(holder)

    def held(db):
        row = _row_at(db, holder, relative)
        return row, (_attrs(db, row["uid"]).get("claim") if row and row["status"] == CLAIMED else None)

    for _ in range(TRIES):
        with _backend().read() as db:
            row, note = held(db)
        there = _there(p)
        if row and row["status"] == CLAIMED:
            # a folder that is gone after its Marker was written was deleted, so no claim is being made of it
            if not (row["marked_at"] and not there) and not orphaned(p):
                return False
        elif there:
            return False  # a task, or a folder someone made
        mine = _claim_note(owner)
        aside = p.parent / f".{p.name}.orphan-{os.getpid()}"
        with _backend().write() as db:
            now_row, now_note = held(db)
            if (now_row and (now_row["uid"], now_row["status"]), now_note) != (row and (row["uid"], row["status"]), note):
                continue  # another claim came first: judge what it left
            if row and row["status"] == CLAIMED:  # the takeover of an ended session's claim
                try:
                    if there:
                        p.rename(aside)
                except OSError:
                    return False
                uid = row["uid"]
                _set_attr(db, uid, "claim", mine)
                _update(db, "tasks", {"uid": uid}, {"marked_at": None})  # its folder is not made yet
                _link(db, mine["owner"], mine["start"], uid)
            else:
                if _there(p):
                    return False
                if row:  # the recorded task's folder was deleted
                    _update(db, "tasks", {"uid": row["uid"]}, {"replaced_at": _stamp()})
                uid, _ = _claim_row(db, holder, relative, p.name, remote, mine)
        tempo_db._at("claim-row")
        p.mkdir(parents=True, exist_ok=True)
        tempo_db._at("claim-folder")
        _mark_claim(p, uid)
        shutil.rmtree(aside, ignore_errors=True)
        return True
    return False


def _claim_next(root, owner):
    """Claim the next free T-NNN under `root`: above every folder there and every row of the checkout."""
    holder = _place(root / "T-000")[0]
    _follow_checkout(holder)
    remote = _key_for(holder)
    with _backend().read() as db:
        labels = [r["label"] for r in db.all(
            "SELECT t.label FROM tasks t JOIN checkouts c ON c.uid = t.checkout_uid "
            "WHERE c.machine_id = ? AND c.path = ?", (_machine(db), str(holder)))]
    used = [int(m.group(1)) for name in [*(e.name for e in root.iterdir()), *labels] if (m := LOCAL_ID.match(name or ""))]
    n = max(used, default=0)
    while True:
        n += 1
        tid = f"T-{n:03d}"
        holder, relative, p = _place(root / tid)
        if os.path.lexists(p):
            continue
        note = _claim_note(owner)
        with _backend().write() as db:
            if _row_at(db, holder, relative):
                continue
            uid, checkout = _claim_row(db, holder, relative, tid, remote, note)
        tempo_db._at("claim-row")
        try:
            p.mkdir(parents=True)
        except FileExistsError:
            with _backend().write() as db:
                _unclaim(db, uid, checkout, relative)
            continue
        tempo_db._at("claim-folder")
        _mark_claim(p, uid)
        return tid


def _claim_task(folder, owner):
    """The CLAIMED row and Marker of a folder that is there: what a claim leaves. The test helpers use it."""
    holder, relative, p = _place(folder)
    _follow_checkout(holder)
    remote, note = _key_for(holder), _claim_note(owner)
    with _backend().write() as db:
        here = _row_at(db, holder, relative)
        if here and here["status"] == CLAIMED:
            uid = here["uid"]
            _set_attr(db, uid, "claim", note)
        else:
            if here:
                _update(db, "tasks", {"uid": here["uid"]}, {"replaced_at": _stamp()})
            uid, _ = _claim_row(db, holder, relative, p.name, remote, note)
    _mark_claim(p, uid)


def claim(root, key=None, owner=0):
    """Reserve <root>/<id>/. Returns (id, created).

    Two sessions that look at the same moment both see T-004 as free; only one gets the row of T-004 committed, and the
    other moves on to T-005. Folders with any T-NNN prefix (a T-003-s1 slice, a T-002-wo-01 worktree) count as taken,
    so no old id comes back.
    """
    _require_import()
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if key:
        return key, _claim_key(root, key, owner)
    return _claim_next(root, owner), True


def claim_more(root, key, owner=0):
    """Another task on a ticket that already has one (#162): KEY-2, KEY-3 ... The first free suffix, claimed atomically.
    Returns (id, created). Only a folder KEY that holds a state counts as a task to follow; one a live session is
    still starting (no state) stays an EXISTS."""
    first, created = claim(root, key, owner)
    if created or not is_task(Path(root) / key):
        return first, created
    n = 2
    while True:
        tid, created = claim(root, f"{key}-{n}", owner)
        if created:
            return tid, True
        if not is_task(Path(root) / tid):
            return tid, False  # another session is starting this one right now
        n += 1


def start_notifier(d, what, seq):
    """Start `tempo_notify.py alert|close <dir> --seq N` and return at once: `wait` never blocks on a channel. Nothing it
    does or prints reaches this command's output, and an error starting it is swallowed. TEMPO_NOTIFY=0: no notifier;
    TEMPO_NOTIFY_SYNC=1: it runs to its end first (tests)."""
    if os.environ.get("TEMPO_NOTIFY") == "0":
        return
    args = [sys.executable, str(Path(__file__).resolve().with_name("tempo_notify.py")), what, str(d), "--seq", str(seq)]
    try:
        if os.environ.get("TEMPO_NOTIFY_SYNC") == "1":
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        else:
            tempo_os.spawn(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def drop_refusal(why):
    print(f"REFUSED: {why}", file=sys.stderr)
    return 1


def live_session(folders):
    """True when a live Claude session other than the caller's own lists one of the task folders `folders`
    (tempo_procs.register): the check of `drop`, on the task and its child folders."""
    found = sessions() if folders else []
    if not found:
        return False
    table = tempo_procs.snapshot()
    me, here = tempo_procs.find_owner(table), {Path(x).resolve() for x in folders}
    for s in found:
        if s["pid"] == me or not tempo_procs.is_claude(s["pid"], table):
            continue
        try:
            if any(Path(x).resolve() in here for x in s["dirs"]):
                return True
        except (OSError, ValueError):
            continue
    return False


# ---------- the store: the access functions ----------
#
# Every other script gets control state from these functions and never sees a connection. A path of this machine is
# never a key or a reference in the store: a task is its uid, and a folder that is no task yet is its checkout's uid and
# a relative folder.

LEVEL = 5  # the number of import groups this plugin knows, stored on session and watcher rows
CLAIMED = "CLAIMED"  # the status of a task row whose folder is claimed and holds no state yet
TRIES = 4  # how often what another process changed meanwhile is read again: once and three more times
MARKER = ".task"
_ITEMS = ("log", "work_orders", "agents", "children", "prs", "followups", "decisions", "gates", "synced",
          "audit_accepts")  # one row of task_items per entry
_COLUMNS = {"flow": str, "stage": str, "status": str, "wait_seq": int}  # the keys that are columns of the task's row
_MISSING = object()


class TaskState(dict):
    """A task's state. `written`: when it was last written, epoch seconds, read in the same snapshot as the state, so a
    write in between cannot pair an old status with a new time. An attribute, so it is in no JSON output."""
    written = None


class Kind(NamedTuple):
    table: str
    keys: tuple  # the columns that identify a row on one machine
    exported: bool
    group: "str | None"  # its import group; None when the key says it
    missing: str  # what a change of a missing record does: "none" gives None, "make" makes the row


KINDS = {
    "fleet": Kind("fleets", ("name",), True, "fleet", "none"),
    "campaign": Kind("campaigns", ("label",), True, "campaign", "none"),
    "watcher": Kind("watchers", ("name",), True, None, "make"),
    "usage": Kind("usage", ("config_dir",), True, "fleet", "make"),
    "usd": Kind("worker_usd", ("fleet_name",), True, "fleet", "make"),
    "ledger": Kind("fleet_ledger", ("position",), True, "fleet", "none"),
    "wait": Kind("waits", ("task_uid",), True, "notify", "make"),
    "held": Kind("held_events", ("position",), True, "notify", "none"),
    "digest": Kind("digests", ("scope",), True, "notify", "make"),
    "claims": Kind("claims", ("record", "claim_key"), True, "run", "make"),
    "lease": Kind("leases", ("name",), False, None, "none"),
}


def _backend(leases=False):
    return tempo_db.open_backend(tempo_db.location(leases))


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _loads(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError) as e:
        raise StoreError(f"a stored value cannot be read: {e}") from e


def _same(a, b):
    if a is _MISSING or b is _MISSING:
        return a is b
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _stamp():
    return tempo_db.utc_text(time.time())


def _uid():
    return uuid.uuid4().hex


def _machine(db):
    """The machine id the store recorded when it was made: every row and lease written into it carries that one,
    whatever environment the writer has, so it is what "this machine's" means."""
    return db.one("SELECT machine_id FROM schema_info WHERE id = 1")["machine_id"]


def _insert(db, table, values, at=None):
    """`at` is the row's `updated_at`, for a row that holds what was written earlier; only the import passes one."""
    row = {**values, "machine_id": _machine(db), "updated_at": at or _stamp(), "revision": 1}
    db.run(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def _update(db, table, where, values, step=1, at=None):
    """Change one row in place, so that columns a newer plugin added stay. `step` 0 fills a row made just before."""
    values = {**values, "updated_at": at or _stamp()}
    sets = ", ".join(f"{name} = ?" for name in values)
    found = " AND ".join(f"{name} = ?" for name in where)
    db.run(f"UPDATE {table} SET {sets}, revision = revision + {int(step)} WHERE {found}",
           (*values.values(), *where.values()))


def _delete(db, table, where):
    found = " AND ".join(f"{name} = ?" for name in where)
    return db.run(f"DELETE FROM {table} WHERE {found}", tuple(where.values()))


# ---------- what is not imported, and what is gone ----------

def import_command(*more):
    """`db import-files` as a person can paste it, with the arguments `more`."""
    import tempo_import  # inside: it imports this module at the top
    return tempo_import._command(*more)


def start_import(where=None):
    """Import the old files that wait, before a command does anything else: `where` is the task folder or checkout the
    command names. An import prints its lines; old files written since are only warned about. A live older process ends
    the command with exit 4, a mismatch with exit 5."""
    import tempo_import  # inside: it imports this module at the top
    try:
        lines, warning = tempo_import.start(where, tempo_import.GROUPS)
    except tempo_import.Stopped as e:
        print("\n".join(map(tempo_db.shown, e.lines)), file=sys.stderr)
        raise SystemExit(e.code) from e
    except OSError as e:
        raise StoreError(str(e)) from e
    for line in lines:
        print(line)
    if warning:  # not on stdout: a command's output may be read as JSON
        print(warning, file=sys.stderr)
    sys.stdout.flush()


def import_waits(group):
    """Whether the group's old files wait for their import."""
    import tempo_import
    return tempo_import.pending(group)

def _require_import(folder=None):
    """The one place that raises NotImported for the tasks group: while its old files wait for the import, or, with
    `folder`, for a folder that holds old files and that the store does not know."""
    import tempo_import  # inside: it imports this module at the top
    if folder is None:
        count = tempo_import.waiting("tasks")
        where = f"tasks, {count} old files" if count else None
    else:
        where = folder if tempo_import.holds_task(folder) else None
    if where:
        raise _not_imported(where) if folder is None else _folder_not_imported(folder)


def require_import(*groups):
    """For a script that lists, before it reads any: raise NotImported for the first of `groups` whose old files wait,
    so that it never answers with an empty list. Without an argument it asks for `tasks`."""
    for group in groups or ("tasks",):
        if group == "tasks":
            _require_import()
        else:
            import tempo_import  # inside: it imports this module at the top
            count = tempo_import.waiting(group)
            if count:
                raise _not_imported(f"{group}, {count} old files")


def not_imported_exit(run):
    """What `run` returns, for a script that never starts the import: records that are not imported end it with their
    line and exit 4, a store that cannot be used with its line and exit 5."""
    try:
        return run()
    except NotImported as e:
        print(f"NOT IMPORTED: {e}", file=sys.stderr)
        return 4
    except StoreError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 5


def _not_imported(where):
    import tempo_import
    return NotImported(f"{where}: run {tempo_import._command()}")


def _folder_not_imported(folder):
    """NotImported for a folder with old files that the store does not know. One that no import takes is given its
    reason and no command."""
    import tempo_import
    why = tempo_import.refused(folder)
    if why:
        return NotImported(f"{folder}: {why}")
    where = tempo_import.only_there(_place(folder)[0])
    return NotImported(f"{folder}: {f'in {where} ' if where else ''}run {tempo_import._command()}")


def never_taken(folder):
    """Why no import takes a task from `folder`, else None."""
    import tempo_import
    return tempo_import.never_taken(folder)


def require_no_old(folder):
    """Raise NotImported for a folder that holds old files, which may be all there is of its task."""
    import tempo_import
    if tempo_import.holds_old(folder):
        raise _folder_not_imported(folder)


def _there(path, folder=True):
    """Whether something is at `path`, with `folder` a folder. Only "no such file" and "not a directory" mean that it is
    gone: what cannot be asked for, such as below a folder that may not be entered, is there."""
    try:
        info = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return not folder or stat.S_ISDIR(info.st_mode)


class _Closed(StoreError):
    """A task folder that cannot be asked about: a list goes on without it, and nothing of it is moved or marked."""


def _same_folder(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError as e:
        raise _Closed(f"{a}: {e}") from e


# ---------- places: checkouts, repos and Markers ----------

def _main_checkout(holder):
    """The main checkout of the linked git worktree `holder`, else None. Read from git's files, so that it may be asked
    inside a transaction."""
    dot = holder / ".git"
    try:
        if not dot.is_file():
            return None
        named = re.match(r"gitdir:\s*(.+)", dot.read_text(encoding="utf-8"))
        gitdir = (holder / named.group(1).strip()).resolve()
        common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, ValueError, AttributeError):
        return None
    return common.parent if common.name == ".git" and common.parent != holder else None


_TOPS = {}  # {real path: the `.tempo` of a checkout, a link that leads there}: what an import found


def _spelt(path):
    """(checkout folder, relative folder) of a task folder named by its real path, as the checkout whose `.tempo` leads
    there spells it, else None."""
    p = Path(os.path.abspath(path))
    if not _TOPS or ".tempo" in p.parts[:-1]:
        return None
    top = p.parent.parent if p.parent.name == "archive" else p.parent
    link = _TOPS.get(os.path.realpath(top))
    return link and (link.parent, (Path(".tempo") / p.relative_to(top)).as_posix())


def _place(path):
    """(checkout folder, relative folder, task folder) of `path`: the checkout holds the nearest `.tempo` above it. In a
    linked worktree, a folder with no Marker of its own stands for the main checkout's task of the same place."""
    given = Path(os.path.expanduser(path)).absolute()
    for p in (given, Path(os.path.realpath(given))):  # as named first: a `.tempo` that is a link belongs to the checkout that has it
        at = max((i for i, part in enumerate(p.parts[:-1]) if part == ".tempo"), default=None)
        rest = os.path.normpath(os.path.join(*p.parts[at:])) if at else ""
        if rest.split(os.sep)[0] == ".tempo" and os.sep in rest:
            holder, folder = Path(*p.parts[:at]).resolve(), Path(rest).as_posix()
            break
    else:
        holder, folder = _spelt(p) or (p.parent, p.name)
    p = holder / folder
    main = _main_checkout(holder)
    if main and not _there(p / MARKER, False) and _there(main / folder / MARKER, False):
        import tempo_import  # inside: it imports this module at the top
        if not tempo_import.holds_old(p):  # a folder with old files of its own is a task of its own
            holder, p = main, main / folder
    return holder, folder, p


def _read_marker(folder):
    try:
        text = tempo_os.read_text(folder / MARKER)
    except tempo_os.Unreadable as e:
        raise _Closed(str(e)) from e
    return (text or "").strip() or None


def _holds(row, marker):
    """Whether the folder of the task `row`, with this Marker (None: it has none), is still that task's. With none it is
    only while the Marker was never seen written, as a kill after the commit leaves it; after that, such a folder is one
    that was made again."""
    return marker == row["uid"] or (marker is None and not row["marked_at"])


def _confirm(row, limit=None):
    """Record that the task's Marker is written. Bookkeeping, so it sets this column alone: a new `updated_at` or
    `revision` would make an export taken before differ from the row."""
    if not row["marked_at"]:
        with (_backend() if limit is None else tempo_db.open_backend(tempo_db.location(), limit)).write() as db:
            db.run("UPDATE tasks SET marked_at = ? WHERE uid = ?", (_stamp(), row["uid"]))


def _confirm_if_free(row):
    """`_confirm` for a call that may only be reading: a busy store is not waited for, and a later one records it."""
    with contextlib.suppress(StoreError):
        _confirm(row, 0.2)


def _write_marker(folder, uid):
    try:
        tempo_os.replace_text(folder / MARKER, uid + "\n")
    except OSError as e:
        raise StoreError(f"{folder / MARKER}: {e}") from e


def _repo_key_of(url):
    """The repo key of a remote's URL, as host/path without scheme, user, password, port 22 or `.git`. None for a remote
    that is a folder of this machine."""
    url = url.strip()
    if "://" in url:
        try:
            split = urllib.parse.urlsplit(url)
            host, path, port = split.hostname, split.path, split.port
        except ValueError:
            return None
        if split.scheme == "file":
            return None
    else:
        scp = re.match(r"^(?:[^@/\\]+@)?([^/\\:]{2,}):(.*)$", url)  # two characters: C:\ is a drive
        if not scp:
            return None
        host, path, port = scp.group(1), scp.group(2), None
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4].rstrip("/")
    if not host or not path:
        return None
    return f"{host.lower()}{'' if port in (None, 22) else f':{port}'}/{path}"


def _remote_key(holder):
    """The repo key of the `origin` remote (else the first one) of the repo `holder` is in, or None. Runs git, so never
    inside a transaction."""
    def git(*args):
        env = {k: v for k, v in os.environ.items() if k not in tempo_procs.GIT_PICKS_REPO}
        try:
            r = subprocess.run(["git", "-C", str(holder), *args], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=10, stdin=subprocess.DEVNULL, env=env)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return r.stdout if r.returncode == 0 else ""

    for d in (holder, *holder.parents):
        if (d / ".git").exists():
            names = git("remote").split()
            if not names:
                return None
            return _repo_key_of(git("remote", "get-url", "origin" if "origin" in names else names[0]))
        if (d / ".tempo" / "workspace.yaml").is_file():
            break
    return None


def _key_for(holder):
    """The remote's key to give the checkout `holder`, None when it needs none or has none. Ask before a write."""
    with _backend().read() as db:
        row = db.one("SELECT r.repo_key FROM checkouts c JOIN repos r ON r.uid = c.repo_uid "
                     "WHERE c.machine_id = ? AND c.path = ?", (_machine(db), str(holder)))
    if row and not row["repo_key"].startswith("local:"):
        return None
    return _remote_key(holder)


def _checkout(db, holder, key, moved_from=None):
    """The uid of the checkout row of `holder`, made when there is none. `key` is its remote's, None for none.
    `moved_from` is the repo of a checkout that is gone from where it was: one with no remote stays that repo."""
    machine = _machine(db)
    row = db.one("SELECT uid, repo_uid FROM checkouts WHERE machine_id = ? AND path = ?", (machine, str(holder)))
    if row:
        repo = db.one("SELECT repo_key FROM repos WHERE uid = ?", (row["repo_uid"],))
        if key and repo["repo_key"].startswith("local:"):  # it gained a remote
            other = db.one("SELECT uid FROM repos WHERE repo_key = ?", (key,))
            if other:
                _update(db, "checkouts", {"uid": row["uid"]}, {"repo_uid": other["uid"]})
                if not db.one("SELECT uid FROM checkouts WHERE repo_uid = ?", (row["repo_uid"],)):
                    _delete(db, "repos", {"uid": row["repo_uid"]})
            else:
                _update(db, "repos", {"uid": row["repo_uid"]}, {"repo_key": key})
        return row["uid"]
    found = db.one("SELECT uid FROM repos WHERE repo_key = ?", (key,)) if key else None
    repo_uid = found["uid"] if found else None
    main = _main_checkout(holder)
    if not key and main:  # a worktree is of its main checkout's repo
        repo_uid = db.one("SELECT repo_uid FROM checkouts WHERE uid = ?",
                          (_checkout(db, main, None),))["repo_uid"]
    if not key and not repo_uid:
        repo_uid = moved_from
    if not repo_uid:
        repo_uid = _uid()
        try:
            kind = "workspace" if (holder / ".tempo" / "workspace.yaml").is_file() else "local"
        except OSError:  # a folder that may not be entered
            kind = "local"
        _insert(db, "repos", {"uid": repo_uid, "repo_key": key or f"{kind}:{_uid()}"})
    db.run("INSERT INTO machines (uid, machine_id, updated_at, revision) VALUES (?, ?, ?, 1) ON CONFLICT (uid) "
           "DO NOTHING", (machine, machine, _stamp()))
    uid = _uid()
    _insert(db, "checkouts", {"uid": uid, "repo_uid": repo_uid, "path": str(holder)})
    return uid


def _repo_key_at(db, repo_uid):
    return db.one("SELECT repo_key FROM repos WHERE uid = ?", (repo_uid,))["repo_key"]


def _move_checkout(row, holder):
    """When the checkout folder of the task `row` is gone and `holder`, which holds that task now, has no checkout row,
    the row takes this folder, and with it every task and reference of it. False when that does not hold, or `holder`
    is a repo with another remote."""
    if _there(row["path"]):
        return False
    key = _remote_key(holder)
    with _backend().write() as db:
        machine = _machine(db)
        repo = _repo_key_at(db, row["repo_uid"])
        if row["checkout_machine"] != machine or (key != repo and not repo.startswith(("local:", "workspace:"))) \
                or db.one("SELECT uid FROM checkouts WHERE machine_id = ? AND path = ?", (machine, str(holder))) \
                or not db.one("SELECT uid FROM checkouts WHERE uid = ? AND path = ?",
                              (row["checkout_uid"], row["path"])):
            return False
        _update(db, "checkouts", {"uid": row["checkout_uid"]}, {"path": str(holder)})
        _checkout(db, holder, key)  # a repo with no remote may have gained one
    return True


def _follow_checkout(holder):
    """Find a moved checkout from the Markers under `holder`, while it has no checkout row, before anything else is
    looked up or made there: a new task would otherwise give it a second row, and a second repo."""
    if not _there(holder / ".tempo"):
        return
    with _backend().read() as db:
        if db.one("SELECT uid FROM checkouts WHERE machine_id = ? AND path = ?", (_machine(db), str(holder))):
            return
    for pattern in ("*/" + MARKER, "archive/*/" + MARKER):
        for found in sorted((holder / ".tempo").glob(pattern)):
            try:
                marker = _read_marker(found.parent)
            except StoreError:
                continue  # that task's own calls report it
            with _backend().read() as db:
                row = _row(db, marker) if marker else None
            if row and row["folder"] == found.parent.relative_to(holder).as_posix() and _move_checkout(row, holder):
                return


# the columns that identify a row of each table that stores references
_REF_ROWS = (("attrs", ("owner_uid", "name")), ("task_items", ("task_uid", "kind", "item_key")),
             ("campaign_nodes", ("campaign_uid", "node_key")))


def _claim_refs(db, uid, checkout_uid, folder):
    """The references recorded while this place held no task name the task from now on, so that they follow it."""
    old, new = _json({"$place": [checkout_uid, folder]}), _json({"$task": uid})
    owners = set()
    for table, keys in _REF_ROWS:
        rows = db.all(f"SELECT {', '.join(keys)}, value FROM {table} WHERE value LIKE ?", (f"%{old}%",))
        for row in rows:
            if old not in row["value"]:  # LIKE is wider than the text asked for
                continue
            where = {name: row[name] for name in keys}
            owners.add(row[keys[0]])
            if table == "attrs" and row["name"] == "parent":
                _delete(db, table, where)
                _update(db, "tasks", {"uid": row["owner_uid"]}, {"parent_uid": uid}, step=0)
                continue
            values = {"value": row["value"].replace(old, new)}
            if table == "campaign_nodes":
                values["task_uid"] = uid
            _update(db, table, where, values)
    # a wait ledger imported without a task, the newest of this place, is the task's from now on
    if not db.one("SELECT uid FROM waits WHERE task_uid = ?", (uid,)):
        for row in db.all("SELECT uid, value FROM waits WHERE task_uid IS NULL AND value LIKE ? "
                          "ORDER BY updated_at DESC", (f"%{old}%",)):
            if old in row["value"]:
                _update(db, "waits", {"uid": row["uid"]}, {"task_uid": uid, "value": row["value"].replace(old, new)})
                break
    for owner in owners - {uid}:  # their Change number; a fleet or campaign row for its own attributes
        for table in ("tasks", "fleets", "campaigns"):
            _update(db, table, {"uid": owner}, {})


# ---------- finding a task ----------

_ARCHIVE = ".tempo/archive/"


class NotThisFolder(StoreError):
    """The folder is not the task its Marker names: a copy of it, or a Marker the store does not know. A list leaves
    such a folder out and goes on."""


_TASK_ROW = ("SELECT t.uid, t.checkout_uid, t.folder, t.flow, t.stage, t.status, t.wait_seq, t.parent_uid, "
             "t.written_at, t.revision, t.replaced_at, t.marked_at, c.path, c.repo_uid, c.machine_id AS checkout_machine "
             "FROM tasks t JOIN checkouts c ON c.uid = t.checkout_uid ")


def _row(db, uid):
    return db.one(_TASK_ROW + "WHERE t.uid = ?", (uid,))


def _row_at(db, holder, folder):
    return db.one(_TASK_ROW + "WHERE c.machine_id = ? AND c.path = ? AND t.folder = ? AND t.replaced_at IS NULL",
                  (_machine(db), str(holder), folder))


def _folder_of(row):
    return Path(row["path"]) / row["folder"]


def _locate(path):
    """(task folder, task row) of `path`, the row None when it is no task. The row is that of its place, checked against
    the Marker; else the Marker's, whose place is then recorded. A Marker the store does not know and a copy of a task's
    folder are refused."""
    holder, folder, p = _place(path)
    _follow_checkout(holder)
    if not _there(p):
        return p, None
    with _backend().read() as db:
        here = _row_at(db, holder, folder)
    marker = _read_marker(p)  # after the row: a Marker is recorded as written only once it is there
    if marker is None:
        if not here or here["marked_at"]:
            _require_import(p)  # old files there are a task the store does not know, not the lack of one
            return p, None  # no task, or a folder that was made again
        _write_marker(p, here["uid"])  # a kill came between the commit and the Marker
        _confirm_if_free(here)
        return p, here
    if here and here["uid"] == marker:
        _confirm_if_free(here)
        return p, here
    with _backend().read() as db:
        marked = _row(db, marker)
    if not marked:
        raise NotThisFolder(f"{p}: its Marker names task {marker}, which this store does not hold: run `db load <export>` "
                         "with an export that holds it")
    old = _folder_of(marked)
    there = _there(old)
    if there and _same_folder(old, p):
        # a task of a checkout whose `.tempo` is a link, stored by its real path, goes to its place in that checkout
        astray = folder.startswith(".tempo/") and not marked["folder"].startswith(".tempo/")
        if not marked["replaced_at"] and not astray:
            _confirm_if_free(marked)
            return p, marked  # the same folder spelt differently
    elif there and _read_marker(old) == marker:
        raise NotThisFolder(f"{p}: this folder is a copy of the task in {old}: use the original folder")
    elif folder == marked["folder"] and not marked["replaced_at"] and _move_checkout(marked, holder):
        _confirm_if_free(marked)
        with _backend().read() as db:
            return p, _row(db, marker)
    return p, _move(marker, holder, folder, p)


def _move(uid, holder, folder, p):
    """Record the task's new place: it was moved, and so also comes back from having been marked replaced."""
    key = _key_for(holder)
    with _backend().write() as db:
        row = _row(db, uid)
        gone = None
        if not _there(row["path"]):
            old = db.one("SELECT repo_key FROM repos WHERE uid = ?", (row["repo_uid"],))
            if old["repo_key"].startswith(("local:", "workspace:")):
                gone = row["repo_uid"]
        known = db.one("SELECT uid FROM checkouts WHERE machine_id = ? AND path = ?", (_machine(db), str(holder)))
        checkout = _checkout(db, holder, key, gone)
        if not known and folder.startswith(".tempo/") and not row["folder"].startswith(".tempo/"):
            import tempo_import  # inside: it imports this module at the top
            _set_attr(db, checkout, tempo_import._LINKED, _stamp())  # no import looked at the rest of its `.tempo`
        _take_place(db, row, checkout, holder, folder, {"label": p.name, "replaced_at": None,
                                                        "machine_id": _machine(db),
                                                        "marked_at": row["marked_at"] or _stamp()})
        if checkout != row["checkout_uid"]:  # the rest of the old checkout that is here now comes along
            came = [uid]
            for other in db.all(_TASK_ROW + "WHERE t.checkout_uid = ? AND t.uid <> ? AND t.replaced_at IS NULL",
                                (row["checkout_uid"], uid)):
                moved, old = holder / other["folder"], _folder_of(other)
                try:
                    comes = _there(moved) and _read_marker(moved) == other["uid"] \
                        and not (_there(old) and _read_marker(old) == other["uid"])  # else it is a copy
                except _Closed:
                    continue  # it cannot be told: the row stays where it is
                if comes:
                    _take_place(db, other, checkout, holder, other["folder"], {})
                    came.append(other["uid"])
            _carry_refs(db, came, row, checkout)
        return _row(db, uid)


def _take_place(db, row, checkout, holder, folder, more):
    """Move the task `row` to `folder` of the checkout row `checkout`, whose folder is `holder`."""
    here = _row_at(db, holder, folder)
    if here and here["uid"] != row["uid"]:  # its Marker is no longer there
        _update(db, "tasks", {"uid": here["uid"]}, {"replaced_at": _stamp()})
    _update(db, "tasks", {"uid": row["uid"]}, {"checkout_uid": checkout, "folder": folder, **more})
    _claim_refs(db, row["uid"], checkout, folder)


def _carry_refs(db, uids, old, checkout):
    """The references the moved tasks `uids` hold to a folder of their old checkout (`old`, a task row of it) that is no
    task and is not there point at the same folder of the new one."""
    start = '{"$place": [' + _json(old["checkout_uid"]) + ", "
    place = re.compile(re.escape(start) + r'("(?:[^"\\]|\\.)*")\]\}')

    def turn(found):
        folder = json.loads(found.group(1))
        if _there(Path(old["path"]) / folder) or _row_at(db, old["path"], folder):
            return found.group(0)
        return _json({"$place": [checkout, folder]})

    for table, keys in _REF_ROWS:
        owner = keys[0]
        if table == "campaign_nodes":
            continue
        for uid in uids:
            for row in db.all(f"SELECT {', '.join(keys)}, value FROM {table} WHERE {owner} = ?", (uid,)):
                value = place.sub(turn, row["value"])
                if value != row["value"]:
                    _update(db, table, {name: row[name] for name in keys}, {"value": value})


# ---------- references between folders ----------

def _can_be_asked(p):
    """Whether `p` is a folder whose Marker can be asked for: it is there, and nothing on the way to it, itself included,
    is closed to this user."""
    try:
        if not p.is_dir():
            return False
        os.lstat(p / MARKER)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _ref(db, value, base=None, cwd=True):
    """A folder as it is stored: the task it names, else its checkout and relative folder. `base` is the task folder a
    relative one may be read from, after the working folder unless `cwd` is False; a relative one that names no task is
    kept as it is."""
    if not isinstance(value, str) or not value:
        return value
    path = Path(value)
    for candidate in [path] if path.is_absolute() or base is None else [path, base.parent.parent / path][not cwd:]:
        holder, folder, p = _place(candidate)
        row = _row_at(db, holder, folder)
        if _can_be_asked(p):  # one that cannot is kept as one that is not there
            try:
                marker = _read_marker(p)
            except StoreError:  # so is one whose Marker cannot be read: the calls of that folder report it
                pass
            else:
                if not row or not _holds(row, marker):
                    row = _row(db, marker) if marker else None
        if row:
            return {"$task": row["uid"]}
    if not path.is_absolute():
        return value
    holder, folder, _ = _place(path)
    return {"$place": [_checkout(db, holder, None), folder]}


def _deref(db, value):
    """A stored folder as this machine's absolute path."""
    if isinstance(value, dict) and set(value) == {"$task"}:
        row = _row(db, value["$task"])
        return str(_folder_of(row)) if row else None
    if isinstance(value, dict) and set(value) == {"$place"}:
        checkout, folder = value["$place"]
        row = db.one("SELECT path FROM checkouts WHERE uid = ?", (checkout,))
        return str(Path(row["path"]) / folder) if row else None  # as a lost task: a partial load can leave it out
    return value


def _as_stored(db, value, stored, name):
    """`value` to write over the JSON text `stored`. A folder whose task or checkout is not in the store reads as None:
    what named it stays, unless the folder is given anew."""
    if isinstance(value, dict) and name in value and value[name] is None:
        before = _loads(stored)
        before = before.get(name) if isinstance(before, dict) else None
        if isinstance(before, dict) and _deref(db, before) is None:
            return {**value, name: before}
    return value


def _with(entry, name, turn):
    """`entry` with its key `name` turned by `turn`, as it is when it has none."""
    return {**entry, name: turn(entry[name])} if isinstance(entry, dict) and name in entry else entry


# ---------- the rows of a task ----------

def _attrs(db, owner):
    return {r["name"]: _loads(r["value"])
            for r in db.all("SELECT name, value FROM attrs WHERE owner_uid = ? ORDER BY name", (owner,))}


def _set_attr(db, owner, name, value, at=None):
    where = {"owner_uid": owner, "name": name}
    old = db.one("SELECT value FROM attrs WHERE owner_uid = ? AND name = ?", (owner, name))
    if value is _MISSING:
        _delete(db, "attrs", where)
    elif not old:
        _insert(db, "attrs", {**where, "value": _json(value)}, at)
    elif not _same(_loads(old["value"]), value):
        _update(db, "attrs", where, {"value": _json(value)}, at=at)


def _load(db, row):
    """The state of a task row, as today's dict."""
    found = _attrs(db, row["uid"])
    for name in _COLUMNS:
        if row[name] is not None:
            found[name] = row[name]
    if row["parent_uid"]:
        found["parent"] = _deref(db, {"$task": row["parent_uid"]})
    elif "parent" in found:
        found["parent"] = _deref(db, found["parent"])
    items = {}
    for r in db.all("SELECT kind, item_key, value FROM task_items WHERE task_uid = ? ORDER BY position", (row["uid"],)):
        items.setdefault(r["kind"], []).append((r["item_key"], _loads(r["value"])))
    for name in _ITEMS:
        shape = found.get(name)
        if shape in ({"$items": "list"}, {"$items": "dict"}):
            entries = items.get(name, [])
            if name == "children":
                entries = [(k, _with(v, "folder", lambda f: _deref(db, f))) for k, v in entries]
            found[name] = dict(entries) if shape["$items"] == "dict" else [v for _, v in entries]
    usual = list(new_state("", "", "", "", ""))
    state = TaskState((k, found[k]) for k in [*usual, *sorted(set(found) - set(usual))] if k in found)
    state.written = tempo_db.epoch_seconds(row["written_at"]) if row["written_at"] else None
    state.number = row["revision"]
    return state


def _write_items(db, uid, folder, kind, old, new, at=None, cwd=True):
    """Write the entries of one list or dict that differ. An entry that stays keeps its row."""
    def stored(value):
        if kind == "children":
            value = _with(value, "folder", lambda f: _ref(db, f, folder, cwd))
        return _json(value)

    rows = db.all("SELECT item_key, position FROM task_items WHERE task_uid = ? AND kind = ? ORDER BY position",
                  (uid, kind))

    def where(key):
        return {"task_uid": uid, "kind": kind, "item_key": key}

    def add(key, position, value):
        _insert(db, "task_items", {**where(key), "position": position, "value": stored(value)}, at)

    if isinstance(new, dict):
        before = old if isinstance(old, dict) else {}
        known = {r["item_key"] for r in rows}
        for key in known - set(new):
            _delete(db, "task_items", where(key))
        last = max((r["position"] for r in rows), default=-1)
        for key, value in new.items():
            if key not in known:
                last += 1
                add(key, last, value)
            elif not _same(before.get(key, _MISSING), value):
                if kind == "children":
                    row = db.one("SELECT value FROM task_items WHERE task_uid = ? AND kind = ? AND item_key = ?",
                                 (uid, kind, key))
                    value = _as_stored(db, value, row["value"], "folder")
                _update(db, "task_items", where(key), {"value": stored(value)})
        return
    before = old if isinstance(old, list) else []
    after = new if isinstance(new, list) else []
    texts = [[json.dumps(x, sort_keys=True) for x in entries] for entries in (before, after)]
    pairs = [None] * len(after)  # the row each new entry takes, and whether its value stays
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, *texts, autojunk=False).get_opcodes():
        for i, j in zip(range(i1, i2), range(j1, j2)):
            pairs[j] = rows[i], tag == "equal"
    taken = {p[0]["item_key"] for p in pairs if p}
    for row in rows:
        if row["item_key"] not in taken:
            _delete(db, "task_items", where(row["item_key"]))
    number = max((int(r["item_key"]) for r in rows if r["item_key"].isdigit()), default=-1)
    position = -1
    for value, pair in zip(after, pairs):
        if not pair:
            number, position = number + 1, position + 1
            add(str(number), position, value)
            continue
        row, stays = pair
        position = max(row["position"], position + 1)
        changes = {} if stays else {"value": stored(value)}
        if position != row["position"]:
            changes["position"] = position
        if changes:
            _update(db, "task_items", where(row["item_key"]), changes)


def _apply(db, uid, folder, old, new, at=None, cwd=True):
    """Write the keys that differ between two states. Returns (the columns of the task's row to set, whether anything
    differs). `cwd`: as in _ref."""
    columns, differs = {}, False
    for name in dict.fromkeys([*new, *old]):
        a, b = old.get(name, _MISSING), new.get(name, _MISSING)
        if _same(a, b):
            continue
        differs = True
        if name in _ITEMS:
            shapes = [{"$items": "list"} if isinstance(x, list) else {"$items": "dict"} if isinstance(x, dict) else x
                      for x in (a, b)]
            _write_items(db, uid, folder, name, a, b, at, cwd)
            _set_attr(db, uid, name, shapes[1], at)
        elif name in _COLUMNS:
            fits = type(b) is _COLUMNS[name]
            columns[name] = b if fits else None
            _set_attr(db, uid, name, _MISSING if fits else b, at)
        elif name == "parent":
            ref = b if b is _MISSING else _ref(db, b, folder, cwd)
            task = isinstance(ref, dict) and "$task" in ref
            columns["parent_uid"] = ref["$task"] if task else None
            _set_attr(db, uid, name, _MISSING if task else ref, at)
        else:
            _set_attr(db, uid, name, b, at)
            if name == "fleet":
                fleet = db.one("SELECT uid FROM fleets WHERE machine_id = ? AND name = ? AND replaced_at IS NULL",
                               (_machine(db), str(b))) if isinstance(b, str) else None
                columns["fleet_uid"] = fleet["uid"] if fleet else None
    return columns, differs


def _plain(state):
    """A state as JSON gives it back, so that a tuple equals a list."""
    copy = TaskState(json.loads(_json(state)))
    copy.written = getattr(state, "written", None)
    copy.number = getattr(state, "number", None)
    return copy


def _add_event(db, uid, event):
    last = db.one("SELECT MAX(position) AS n FROM events WHERE task_uid = ?", (uid,))["n"]
    at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    _insert(db, "events", {"task_uid": uid, "position": 0 if last is None else last + 1,
                           "value": _json({"at": at, **event})})


# ---------- task state ----------

def read(dir):
    """The state of the task in `dir`, or None when the folder is no task, or is claimed and has no state yet."""
    _require_import()
    _, row = _locate(dir)
    if not row:
        return None
    with _backend().read() as db:
        row = _row(db, row["uid"])
        return None if row["status"] == CLAIMED else _load(db, row)


def read_stored(dir):
    """`read` from the store and the Marker alone, for a transaction: no `git`, and nothing is recorded. None also for a
    task found at a place the store has not recorded, which a `read` of its folder records."""
    _require_import()
    holder, folder, p = _place(dir)
    if not _there(p):
        return None
    with _backend().read() as db:
        row = _row_at(db, holder, folder)
        if not row:
            _require_import(p)  # old files there are a task the store does not know, not the lack of one
            return None
        marker = _read_marker(p)
        if row["status"] == CLAIMED or not _holds(row, marker):
            return None
        return _load(db, row)


def claimed(dir):
    """Whether `dir` is claimed and holds no state yet. It reads as `read_stored` does and records nothing."""
    _require_import()
    holder, folder, p = _place(dir)
    if not _there(p):
        return False
    with _backend().read() as db:
        row = _row_at(db, holder, folder)
        return bool(row) and row["status"] == CLAIMED and _holds(row, _read_marker(p))


def read_by_marker(dir):
    """For a hook: the state of the task that the Marker of `dir` names, at a place the store has not recorded, as after
    a move. None with no Marker, for a task the store does not hold or that has no state, and for a copy of a task's
    folder. It reads only."""
    _require_import()
    _, _, p = _place(dir)
    marker = _read_marker(p)
    if not marker:
        return None
    with _backend().read() as db:
        row = _row(db, marker)
        if not row or row["status"] == CLAIMED:
            return None
        old = _folder_of(row)
        if _there(old) and not _same_folder(old, p) and _read_marker(old) == marker:
            return None
        return _load(db, row)


def is_task(dir):
    """Whether `dir` has a state, also one that cannot be read, such as old files the store does not know."""
    _require_import()
    try:
        _, row = _locate(dir)
    except NotImported:
        return True
    if not row:
        return False
    with _backend().read() as db:
        return _row(db, row["uid"])["status"] != CLAIMED


def create(dir, state, event=None, owner=0):
    """Make the task in `dir`, the only way to make one: its folder, rows and Marker. A claimed one is opened. None,
    and nothing written, when the folder holds a task already. `owner`: the session that works on it, linked with it."""
    _require_import()
    p, row = _locate(dir)
    if row and row["status"] != CLAIMED:
        return None
    holder, folder, p = _place(p)
    key = _key_for(holder)
    with _backend().read() as db:
        old = _row_at(db, holder, folder)
    # the row of a task that is gone from here: its folder deleted, or deleted and made again
    deleted = old["uid"] if old and (not _there(p) or not _holds(old, _read_marker(p))) else None
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise StoreError(f"{p}: {e}") from e
    new = _plain(state)
    start = tempo_procs.start_table([owner]).get(owner, {}).get("start") if owner > 0 else None
    with _backend().write() as db:
        here = _row_at(db, holder, folder)
        if here and here["uid"] == deleted:
            _update(db, "tasks", {"uid": deleted}, {"replaced_at": _stamp()})
            here = None
        if here and here["status"] != CLAIMED:
            return None
        made = not here
        if here:
            uid, old, checkout = here["uid"], _load(db, here), here["checkout_uid"]
        else:
            uid, old, checkout = _uid(), {}, _checkout(db, holder, key)
            _insert(db, "tasks", {"uid": uid, "checkout_uid": checkout, "folder": folder, "label": p.name})
        columns, _ = _apply(db, uid, p, old, new)
        written = _stamp()
        _update(db, "tasks", {"uid": uid}, {**columns, "written_at": written}, step=0 if made else 1)
        _claim_refs(db, uid, checkout, folder)
        _link(db, owner, start, uid)
        _note_wait(db, uid, old, new)
        if event is not None:
            _add_event(db, uid, event)
    _write_marker(p, uid)
    _confirm_after_commit(uid)
    new.written = tempo_db.epoch_seconds(written)
    return new


class ChangedMeanwhile(Exception):
    """The task changed since the read a caller took its Change number from."""


def change(dir, fn, event=None, number=None, written=False):
    """Change a task in one transaction: fn(state) edits it in place (returning False writes nothing), only the rows
    that differ are written, and `event` (a dict, or a list of them that fn may fill) is added with them. None, without a
    call of fn, when the folder is no task or is only claimed. With a `number` that is no longer the task's Change
    number, fn is not called and ChangedMeanwhile is raised. `written`: count it as a write of the state also when nothing differs."""
    _require_import()
    p, row = _locate(dir)
    if not row or row["status"] == CLAIMED:
        return None
    with _backend().write() as db:
        row = _row(db, row["uid"])
        if number is not None and row["revision"] != number:
            raise ChangedMeanwhile(f"{p}: the task changed")
        old = _load(db, row)
        new = _plain(old)
        if fn(new) is False:
            return old
        new = _plain(new)
        columns, differs = _apply(db, row["uid"], p, old, new)
        if differs or written:
            stamp = _stamp()
            _update(db, "tasks", {"uid": row["uid"]}, {**columns, "written_at": stamp})
            new.written = tempo_db.epoch_seconds(stamp)
            new.number = row["revision"] + 1
            _note_wait(db, row["uid"], old, new)
        for one in [event] if isinstance(event, dict) else event or []:
            _add_event(db, row["uid"], one)
    return new


def events(dir):
    _require_import()
    _, row = _locate(dir)
    if not row:
        return []
    with _backend().read() as db:
        return [_loads(r["value"])
                for r in db.all("SELECT value FROM events WHERE task_uid = ? ORDER BY position", (row["uid"],))]


def stored_events(dir):
    """`events` of the task `read_stored` finds: no `git`, and nothing is recorded. [] for no task there."""
    _require_import()
    holder, folder, p = _place(dir)
    if not _there(p):
        return []
    with _backend().read() as db:
        row = _row_at(db, holder, folder)
        if not row or row["status"] == CLAIMED or not _holds(row, _read_marker(p)):
            return []
        return [_loads(r["value"])
                for r in db.all("SELECT value FROM events WHERE task_uid = ? ORDER BY position", (row["uid"],))]


def is_machine_store(folder):
    """Whether the store in `folder` is this machine's: at the default place or at the one the machine file names,
    whatever TEMPO_CACHE says. It looks at names alone and opens no store."""
    named = tempo_db._read_machine_file().get("state_db")
    mine = [tempo_db._default_location()]
    if isinstance(named, dict) and named.get("location"):
        mine.append(Path(named["location"]).expanduser())
    return any(tempo_db._same(Path(folder) / "tempo.db", own) or tempo_db._same(folder, own.parent) for own in mine)


def stored_tasks():
    """[(folder, events)] of every task in the store that has events, one whose folder is gone too. It reads through a
    read-only connection, so no schema is brought up to date and no row is written."""
    store = _backend()
    store._refuse_affected()
    with tempo_db._judged(store._path), store._open_file() as con:
        tasks = con.execute("SELECT t.uid, c.path, t.folder FROM tasks t JOIN checkouts c ON c.uid = t.checkout_uid "
                            "ORDER BY t.uid").fetchall()
        found = {}
        for uid, value in con.execute("SELECT task_uid, value FROM events ORDER BY task_uid, position"):
            found.setdefault(uid, []).append(_loads(value))
    return [(Path(path) / folder, found[uid]) for uid, path, folder in tasks if uid in found]


def add_event(dir, /, **fields):
    _require_import()
    _, row = _locate(dir)
    if row:
        with _backend().write() as db:
            _add_event(db, row["uid"], fields)


def agent_runs(dir=None):
    """[{"label", "folder", "events", "runs"}] of the task in `dir`, or of every task with a recorded agent run, one whose
    folder is archived or gone too. `runs`: its rows of agent_runs as dicts, by start."""
    _require_import()
    where, args = "", ()
    if dir is not None:
        _, row = _locate(dir)
        if not row:
            return []
        where, args = " WHERE task_uid = ?", (row["uid"],)
    with _backend().read() as db:
        found = {}
        for r in db.all(f"SELECT * FROM agent_runs{where} ORDER BY started_at, agent_id", args):
            found.setdefault(r["task_uid"], []).append(r)
        out = []
        for uid, runs in found.items():
            row = {**_row(db, uid), **db.one("SELECT label FROM tasks WHERE uid = ?", (uid,))}
            events = db.all("SELECT value FROM events WHERE task_uid = ? ORDER BY position", (uid,))
            out.append({"label": row["label"], "folder": _folder_of(row), "runs": runs,
                        "events": [_loads(e["value"]) for e in events]})
    return out


def keep_agent_runs(dir, runs):
    """Store {agent id: {column: value}} for the task in `dir`: a new row, or the one that is there brought up to date."""
    _, row = _locate(dir)
    if not row or not runs:
        return
    with _backend().write() as db:
        for aid, values in runs.items():
            where = {"task_uid": row["uid"], "agent_id": aid}
            if db.one("SELECT agent_id FROM agent_runs WHERE task_uid = ? AND agent_id = ?", tuple(where.values())):
                _update(db, "agent_runs", where, values)
            else:
                _insert(db, "agent_runs", {**where, **values})


def touched(dir, procs=False):
    """Epoch seconds of the last write of the state or event, with `procs` also of a process row; 0.0 for no task."""
    _require_import()
    _, row = _locate(dir)
    if not row:
        return 0.0
    with _backend().read() as db:
        times = [_row(db, row["uid"])["written_at"]]
        for table in ("events", "procs") if procs else ("events",):
            times.append(db.one(f"SELECT MAX(updated_at) AS t FROM {table} WHERE task_uid = ?", (row["uid"],))["t"])
    return max((tempo_db.epoch_seconds(t) for t in times if t), default=0.0)


def last_end(dir):
    """Epoch seconds of the last command that ended the task; 0.0 when none did. Only `set` and `drop` end one
    (`_edit`), and each adds its event in the same transaction."""
    _require_import()
    _, row = _locate(dir)
    if not row:
        return 0.0
    with _backend().read() as db:
        rows = db.all("SELECT value, updated_at FROM events WHERE task_uid = ? ORDER BY position DESC", (row["uid"],))
    for r in rows:
        e = _loads(r["value"])
        if e.get("ev") == "drop" or e.get("ev") == "set" and (e.get("status") in ENDED or e.get("stage") == "DONE"):
            return tempo_db.epoch_seconds(r["updated_at"])
    return 0.0


def _standing(row):
    """Whether the folder recorded for the task `row` is there and still its own; the error when that cannot be told."""
    folder = _folder_of(row)
    if not _there(folder):
        return False
    try:
        return _holds(row, _read_marker(folder))
    except _Closed as e:
        return e


def _rows_in_use(db):
    return db.all(_TASK_ROW + "WHERE c.machine_id = ? AND t.replaced_at IS NULL ORDER BY c.path, t.folder",
                  (_machine(db),))


def _find_moved(holder, archive):
    """Locate each Marker under the checkout `holder` whose row is elsewhere, so that a list shows that task where it
    is. `archive`: look in .tempo/archive too."""
    for pattern in ("*/" + MARKER, *(("archive/*/" + MARKER,) if archive else ())):
        for found in sorted((holder / ".tempo").glob(pattern)):
            folder = found.parent
            try:
                marker = _read_marker(folder)
                if not marker:
                    continue
                with _backend().read() as db:
                    row = _row(db, marker)
                if row and not row["replaced_at"] and row["path"] == str(holder) \
                        and row["folder"] == folder.relative_to(holder).as_posix():
                    continue
                _locate(folder)
            except (NotThisFolder, _Closed):
                pass


def _look_for_moved(only):
    """Record the new place of each task found moved, in the checkout `only` or, None, in every one with a task that is
    not at its place."""
    if only:
        _follow_checkout(Path(only))
    with _backend().read() as db:
        rows = _rows_in_use(db)
        known = only and db.one("SELECT uid FROM checkouts WHERE machine_id = ? AND path = ?", (_machine(db), only))
    if only:
        here = [r for r in rows if r["path"] == only]
        _find_moved(Path(only), not known or not all(_standing(r) is True for r in here))
    else:
        for path in sorted({r["path"] for r in rows if _standing(r) is False}):
            _find_moved(Path(path), True)


def _listed_rows(db, only):
    """[(row, standing)] of the rows in use that a list shows: none under .tempo/archive/."""
    return [(row, _standing(row)) for row in _rows_in_use(db)
            if only in (None, row["path"]) and not row["folder"].startswith(_ARCHIVE)]


def _unknown_old(only):
    """[(folder, NotImported)] of the folders in .tempo/ that hold a task in old files and that the store does not
    know: in the checkout `only`, or in every one the store knows or the import skipped a file of. One whose files are
    not TEMPO's holds no task and is left out."""
    import tempo_import
    with _backend().read() as db:
        if only:
            holders = {Path(only)}
        else:
            machine = _machine(db)
            holders = {Path(r["path"]) for r in db.all("SELECT path FROM checkouts WHERE machine_id = ?", (machine,))}
            skipped = db.all("SELECT path FROM imported_files WHERE machine_id = ? AND state = 'skipped'", (machine,))
            holders |= {Path(r["path"]).parents[2] for r in skipped
                        if Path(r["path"]).name in tempo_import.DATA and Path(r["path"]).parents[1].name == ".tempo"}
    out = {}
    for holder in sorted(holders):
        try:
            names = sorted(os.listdir(holder / ".tempo"))
        except OSError:
            continue
        for name in names:
            folder = holder / ".tempo" / name
            if name == "archive" or not _there(folder) or not tempo_import.holds_task(folder):
                continue
            checkout, relative, p = _place(folder)
            with _backend().read() as db:
                if _row_at(db, checkout, relative):
                    continue
            try:
                if _read_marker(p):
                    continue  # it names a task: that one moved here, or this is a copy of its folder
            except _Closed:
                pass
            if not tempo_import.not_tempos(p):
                out[p] = _folder_not_imported(p)
    return list(out.items())


def tasks(checkout=None, unreadable=None):
    """[(folder, state)] of this machine's tasks whose folder is there, of the checkout `checkout` or of every one,
    the archived ones left out. A task found moved has its new place recorded first. `unreadable`: a list that gets
    (folder, error) for each folder whose state cannot be read, one with old files the store does not know among
    them; without it those are left out."""
    _require_import()
    only = None if checkout is None else str(Path(checkout).expanduser().resolve())
    _look_for_moved(only)
    out, bad = [], []
    with _backend().read() as db:
        for row, standing in _listed_rows(db, only):
            if row["status"] == CLAIMED or standing is False:
                continue
            try:
                if standing is not True:
                    raise standing
                out.append((_folder_of(row), _load(db, row)))
            except StoreError as e:
                bad.append((_folder_of(row), e))
    if unreadable is not None:
        unreadable += bad + _unknown_old(only)
    return out


def folders():
    """The task folders of this machine that are there, claimed ones too, none under .tempo/archive/."""
    _require_import()
    _look_for_moved(None)
    with _backend().read() as db:
        return [_folder_of(row) for row, standing in _listed_rows(db, None) if standing is not False]


def _is_gone(row):
    """A task whose folder is gone, in no list today: not one under .tempo/archive/, and not a claim whose folder is
    still being made."""
    return bool(row["marked_at"]) and not row["folder"].startswith(_ARCHIVE) and not _there(_folder_of(row))


def prune(under=None, write=True):
    """The task folders that are gone, each given once: its row is marked replaced. With `under` only that folder and
    those in it; with `write=False` they are only listed."""
    _require_import()
    _look_for_moved(None)
    under = None if under is None else Path(under).expanduser().resolve()

    def asked(row):
        folder = _folder_of(row)
        return _is_gone(row) and (under is None or under == folder or under in folder.parents)

    with _backend().read() as db:
        found = [row for row in _rows_in_use(db) if asked(row)]
    if not write or not found:
        return [_folder_of(row) for row in found]
    out = []
    with _backend().write() as db:
        for row in found:
            row = _row(db, row["uid"])  # another process may have given it since
            if not row["replaced_at"] and asked(row):
                _update(db, "tasks", {"uid": row["uid"]}, {"replaced_at": _stamp()})
                out.append(_folder_of(row))
    return out


# ---------- processes ----------

def _proc_rows(db, uid):
    return db.all("SELECT uid, position, value FROM procs WHERE task_uid = ? ORDER BY position", (uid,))


def procs(dir):
    """The process rows of a task, as procs.json held them and in its order."""
    _require_import()
    _, row = _locate(dir)
    if not row:
        return []
    with _backend().read() as db:
        return [_loads(r["value"]) for r in _proc_rows(db, row["uid"])]


def change_procs(dir, fn):
    """fn(rows) edits the list of process rows and its dicts in place (returning False writes nothing). A row it was
    given that is still in the list is updated, a new dict is inserted, one taken out is deleted. Returns the rows, or
    None when the folder is no task."""
    _require_import()
    _, task = _locate(dir)
    if not task:
        return None
    with _backend().write() as db:
        stored = _proc_rows(db, task["uid"])
        rows = [_loads(r["value"]) for r in stored]
        given = {id(value): (r, value) for r, value in zip(stored, rows)}
        if fn(rows) is False:
            return [_loads(r["value"]) for r in stored]
        position, kept, wrote = -1, set(), False
        for value in rows:
            old = None if id(value) in kept or id(value) not in given else given[id(value)][0]
            position = max(old["position"], position + 1) if old else position + 1
            pid = value.get("pid")
            columns = {"label": value.get("label"), "pid": pid if isinstance(pid, int) else 0,
                       "start_token": None if value.get("start") is None else str(value["start"]),
                       "position": position, "value": _json(value)}
            if not old:
                _insert(db, "procs", {"uid": _uid(), "task_uid": task["uid"], **columns})
                wrote = True
                continue
            kept.add(id(value))
            if old["position"] != position or not _same(_loads(old["value"]), value):
                _update(db, "procs", {"uid": old["uid"]}, columns)
                wrote = True
        for key, (r, _) in given.items():
            if key not in kept:
                _delete(db, "procs", {"uid": r["uid"]})
                wrote = True
        if wrote:  # the Change number; the state itself was not written
            _update(db, "tasks", {"uid": task["uid"]}, {})
    return rows


def sessions(ended=False):
    """[{"pid", "start", "version", "level", "dirs"}] of this machine's sessions that are not marked ended. Judge one
    with tempo_procs.alive(pid, start, tempo_procs.start_table([pid])). With `ended`, the ended ones too, and each row
    has "ended": whether it is one."""
    _require_import()
    out = []
    with _backend().read() as db:
        for s in db.all("SELECT uid, pid, start_token, plugin_version, level, ended_at FROM sessions "
                        "WHERE machine_id = ? ORDER BY pid", (_machine(db),)):
            if s["ended_at"] and not ended:
                continue
            found = db.all(_TASK_ROW + "JOIN session_tasks s ON s.task_uid = t.uid WHERE s.session_uid = ? "
                           "AND t.replaced_at IS NULL ORDER BY s.updated_at", (s["uid"],))
            out.append({"pid": s["pid"], "start": s["start_token"], "version": s["plugin_version"],
                        "level": s["level"], "dirs": [str(_folder_of(r)) for r in found]})
            if ended:
                out[-1]["ended"] = bool(s["ended_at"])
    return out


def end_session(owner, start, limit=1):
    """Set `ended_at` on the row of this machine's session with the pid `owner` and the start token `start`; nothing
    when there is none or it is ended already. It waits `limit` seconds for a busy store: the session-end hook
    calls it."""
    backend = tempo_db.open_backend(tempo_db.location(), limit)

    def running(db):
        rows = db.all("SELECT uid, start_token FROM sessions WHERE machine_id = ? AND pid = ? AND ended_at IS NULL",
                      (_machine(db), owner))
        return [s["uid"] for s in rows if s["start_token"] == start]

    with backend.read() as db:
        if not running(db):
            return
    with backend.write() as db:
        for uid in running(db):
            _update(db, "sessions", {"uid": uid}, {"ended_at": _stamp()})


# ---------- what a hook reads ----------

HOOK_WAIT = 1.0  # the seconds a hook waits for a busy store


class Reran(BaseException):
    """A hook ran again on a fixed Python, and that run printed the answer. `code`: its exit code. No Exception, so
    that no fail-open catch of a hook takes it."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@contextlib.contextmanager
def short_waits(until=None):
    """Every open of a store waits HOOK_WAIT for a busy one. For a hook, which Claude Code ends after a few seconds.
    until: a time.monotonic() that several such blocks share: each waits no longer than what is left of it."""
    before = tempo_db.open_backend.__defaults__
    tempo_db.open_backend.__defaults__ = (HOOK_WAIT if until is None else max(0.0, until - time.monotonic()),)
    try:
        yield
    finally:
        tempo_db.open_backend.__defaults__ = before


def hook_dirs(owner, raw, limit=None):
    """For a hook, at the point where it needs the store: the task folders of the session with pid `owner`, or None when
    no store was ever made, so there is nothing to read; that needs no SQLite. On a Python that may not open the store
    the hook runs again on the recorded one, with its input `raw` and `limit` seconds (None: tempo_python.HOOK_S), and Reran is raised. Raises StoreError when what the
    session has cannot be told. It imports nothing and writes no task row."""
    path = Path(tempo_db.location()["location"]).expanduser()
    if not os.path.lexists(path) and not tempo_db._is_named(path):
        import tempo_import  # inside: it imports this module at the top
        if owner and os.path.lexists(tempo_import._cache() / "sessions" / f"{owner}.json"):
            raise _not_imported("the list of this session's tasks")
        return None
    import tempo_python
    if not tempo_python.fixed():
        code = tempo_python.rerun_hook(raw, limit)
        if code is None:
            raise StoreError(f"{sys.executable} may not open the store, and no fixed Python that answers is recorded")
        raise Reran(code)
    return next((s["dirs"] for s in sessions() if s["pid"] == owner), []) if owner else []


def hook_off(error):
    """What a guard prints when it cannot read the store: it allows the call and says that it is off."""
    python = sys.executable if tempo_os.WINDOWS else "python3"
    command = shlex.join([python, str(Path(__file__).resolve()), "db", "status"])
    why = ("NOT IMPORTED: " if isinstance(error, NotImported) else "") + tempo_db.shown(str(error))
    return {"systemMessage": f"TEMPO guard is off, so this call was not checked: {why}. "
                             f"To see the state of the store, run: {command}"}


def _plugin_version():
    try:
        manifest = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"
        return json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None


def _linked(db, owner, start, task_uid):
    """(the session row of the process, None for none; whether it is linked to the task)."""
    found = db.all("SELECT uid, start_token, ended_at FROM sessions WHERE machine_id = ? AND pid = ?",
                   (_machine(db), owner))
    row = next((s for s in found if s["start_token"] == start), None)
    linked = row and db.one("SELECT task_uid FROM session_tasks WHERE session_uid = ? AND task_uid = ?",
                            (row["uid"], task_uid))
    return row, linked


def _link(db, owner, start, task_uid):
    """Record that the session with pid `owner` and start token `start` works on the task, inside a write."""
    if not owner or owner <= 0:
        return
    row, linked = _linked(db, owner, start, task_uid)
    uid = row["uid"] if row else _uid()
    if not row:
        # a pid used again: the process of an open row with another start is gone, and a guard would take that row
        for old in db.all("SELECT uid FROM sessions WHERE machine_id = ? AND pid = ? AND ended_at IS NULL",
                          (_machine(db), owner)):
            _update(db, "sessions", {"uid": old["uid"]}, {"ended_at": _stamp()})
        _insert(db, "sessions", {"uid": uid, "pid": owner, "start_token": start,
                                 "plugin_version": _plugin_version(), "level": LEVEL})
    elif row["ended_at"]:  # the same process after a clear: the tasks the conversation left are not its tasks
        _update(db, "sessions", {"uid": uid}, {"ended_at": None})
        _delete(db, "session_tasks", {"session_uid": uid})
        linked = None
    if not linked:
        _insert(db, "session_tasks", {"session_uid": uid, "task_uid": task_uid})


def register(dir, owner, limit=None):
    """Record that the session with pid `owner` works on the task in `dir`. Writes only when the session or the task is
    new to the store, or the session's row was marked ended. `limit`: the seconds to wait for a busy store."""
    _require_import()
    _, task = _locate(dir)
    if not task or not owner or owner <= 0:
        return
    start = tempo_procs.start_table([owner]).get(owner, {}).get("start")

    with _backend().read() as db:
        row, linked = _linked(db, owner, start, task["uid"])
    if row and linked and not row["ended_at"]:
        return
    with (_backend() if limit is None else tempo_db.open_backend(tempo_db.location(), limit)).write() as db:
        _link(db, owner, start, task["uid"])


# ---------- records ----------

_OWN_ROWS = ("fleet", "campaign")  # their keys are used again: the old row stays, marked replaced
_NUMBERED = ("ledger", "held")


def _kind(kind):
    spec = KINDS.get(kind)
    if not spec or not spec.exported:
        raise ValueError(f"no record kind {kind!r}")
    return spec


def _gate(kind, key):
    """(spec, group) of the record `key` of a kind."""
    spec = _kind(kind)
    group = spec.group
    if group is None:  # a watcher: the key says whose it is
        group = key.split(":", 1)[0]
        if group not in ("fleet", "campaign"):
            raise ValueError(f"a watcher's key starts with fleet or campaign, not {key!r}")
    return spec, group


def _where(kind, key):
    """The columns of the key `key`, None when it cannot name a row. A wait's is its folder's task."""
    spec = KINDS[kind]
    if kind == "wait":
        _, task = _locate(key)
        return {"task_uid": task["uid"]} if task else None
    if spec.keys == ("position",):
        return {"position": int(key)} if key.isdigit() else None
    if len(spec.keys) == 1:
        return {spec.keys[0]: key}
    parts = key.split("/", 1)
    return dict(zip(spec.keys, parts)) if len(parts) == 2 else None


def _data_file(kind, key):
    """The old file that holds the record `key` of a kind."""
    cache = _record_folder("fleet").parent
    if kind == "usage":
        return cache / "usage.json"
    if kind == "usd":
        return cache / "fleet" / "usd" / f"{key}.json"
    if kind == "ledger":
        return cache / "fleet" / "ledger.tsv"
    if kind in ("held", "digest"):
        return cache / "notify" / f"{kind}.json"
    if kind == "wait":
        return cache / "notify" / "waits" / f"{tempo_procs.tag(key)}.json"
    if kind == "claims":
        side, _, record = key.split("/", 1)[0].partition(":")
        name, _, repo = record.rpartition(".")
        if side == "campaign":
            return cache / "campaigns" / name / f"claims.{repo}.json"
        return cache / "fleet" / "claims" / f"{record}.json"
    return _record_path(kind, key)


_MANY = ("usage", "ledger", "held", "digest", "claims")  # a file holds many records: it is left behind for those the store lacks
_ONE_FILE = ("usage", "ledger", "held", "digest")  # one file for all keys, named by its own name


def _data_files(kind, sides):
    """[(key, file, unlisted)] of the old data files of a kind that are there. A kind with one file for all keys gives
    the file's name as the key, a claims file its record, and a wait the file's name, which does not tell its folder.
    `unlisted`: what is given is a folder that cannot be listed, so any key of the kind may be in it."""
    cache = _record_folder("fleet").parent
    if kind in _ONE_FILE:
        path = _data_file(kind, "")
        return [(path.name, path, False)] if _there(path, False) else []

    def names(folder):
        try:
            return sorted(os.listdir(folder))
        except (FileNotFoundError, NotADirectoryError):
            return []

    def records(folder, key, pattern=r"([^.].*)\.json"):
        try:
            found = names(folder)
        except OSError:
            return [(folder.name, folder, True)]
        return [(key(m), folder / m.group(0), False)
                for m in filter(None, (re.fullmatch(pattern, n) for n in found))]

    if kind == "fleet":
        return records(cache / "fleet", lambda m: m.group(1))
    if kind == "usd":
        return records(cache / "fleet" / "usd", lambda m: m.group(1))
    if kind == "wait":
        return records(cache / "notify" / "waits", lambda m: m.group(0))
    if kind == "watcher":
        return [found for side in sides for found in records(
            _record_folder(side), lambda m, side=side: f"{side}:{m.group(1)}" if m.group(1) else side,
            r"watcher(?:\.(.+))?\.state")]
    try:
        campaigns = names(cache / "campaigns")
    except OSError:
        campaigns, closed = [], [("campaigns", cache / "campaigns", True)]
    else:
        closed = []
    if kind == "campaign":
        return closed + [(i, cache / "campaigns" / i / "campaign.json", False) for i in campaigns
                         if _there(cache / "campaigns" / i / "campaign.json", False)]
    out = closed + records(cache / "fleet" / "claims", lambda m: f"fleet:{m.group(1)}")
    for i in campaigns:
        out += [(key if unlisted else f"campaign:{i}.{key}", path, unlisted) for key, path, unlisted in
                records(cache / "campaigns" / i, lambda m: m.group(1), r"claims\.(.+)\.json")]
    return out


def _lacking(kind, path, record, rows):
    """The keys of a file of many records that the store lacks, by `rows`, its rows in use; the file's own name, or its
    record, when it cannot be read. A numbered row has no key: it is named by the file and its number in it."""
    import tempo_import  # inside: it imports this module at the top
    held = tempo_import.records_in(kind, path, record)
    if held is None:
        return [record or path.name]
    if kind not in _NUMBERED:
        in_use = {key for key, _, _ in rows}
        return [key for key, _ in held if key not in in_use]
    have = Counter(json.dumps(rec, sort_keys=True) for _, _, rec in rows)
    out = []
    for number, (_, rec) in enumerate(held, 1):
        text = json.dumps(rec, sort_keys=True)
        if have[text]:
            have[text] -= 1
        else:
            out.append(f"{path.name}:{number}")
    return out


def _left_keys(kind, sides, prefix, rows, broken):
    """[(key, NotImported)] of what the old files of a kind hold and the store has no record in use for. `rows`: the
    store's rows in use; `broken`: the keys of those that cannot be read, which are in use all the same."""
    in_use = {key for key, _, _ in rows} | set(broken)
    if kind == "wait":  # a file is named by the folder's tag
        in_use = {f"{tempo_procs.tag(key)}.json" for key in in_use}
    out = []
    for key, path, unlisted in _data_files(kind, sides):
        if unlisted:  # whatever the prefix: it is never answered as empty
            found = [key]
        elif kind in _MANY:
            record = key if kind == "claims" else ""
            found = [k for k in _lacking(kind, path, record, rows)
                     if k not in in_use and (kind in _NUMBERED or k == path.name or k.startswith(prefix)
                                             or (k == record and prefix.startswith(record)))]
        elif key not in in_use and (kind == "wait" or key.startswith(prefix)):
            found = [key]
        else:
            continue
        out += [(k, _not_imported(path)) for k in found]
    return out


def _left_behind(kind, key):
    """Records left behind, one rule for every access (spec §4): raise NotImported while the data file of `key` is
    there and the store has no row in use for it, which the caller has found out. A file of many records counts only
    when it holds the key or cannot be read."""
    import tempo_import  # inside: it imports this module at the top
    path = _data_file(kind, key)
    if not _there(path, False):
        return
    if kind in _MANY:
        held = tempo_import.records_in(kind, path, key.split("/", 1)[0])
        if held is not None and key not in [k for k, _ in held]:
            return
    raise _not_imported(path)


def _rows_of(db, kind, where=None, unreadable=None):
    """[(key, uid, record)] of this machine's rows of a kind, those that match `where`. A record that cannot be read
    raises; with a list as `unreadable` it is left out and (key, error) goes there."""
    spec = KINDS[kind]
    wanted = {"machine_id": _machine(db), **(where or {})}
    found = " AND ".join(f"t.{name} = ?" for name in wanted)
    out = []

    def take(key, uid, load):
        try:
            out.append((key, uid, load()))
        except StoreError as e:
            if unreadable is None:
                raise
            unreadable.append((key, e))

    if kind in _OWN_ROWS:
        rows = db.all(f"SELECT t.uid, t.{spec.keys[0]} FROM {spec.table} t WHERE {found} AND t.replaced_at IS NULL "
                      f"ORDER BY t.{spec.keys[0]}", tuple(wanted.values()))
        for r in rows:
            take(r[spec.keys[0]], r["uid"], lambda: _load_own(db, kind, r["uid"]))
        return out
    if kind == "wait":
        newest = {}
        for r in db.all(f"SELECT t.uid, t.task_uid, t.value FROM waits t JOIN tasks k ON k.uid = t.task_uid "
                        f"WHERE {found} AND k.replaced_at IS NULL ORDER BY t.updated_at", tuple(wanted.values())):
            task = _row(db, r["task_uid"])
            newest[str(_folder_of(task))] = task, r
        for key in sorted(newest):
            task, r = newest[key]
            folder = _folder_of(task)
            try:  # one that may not be entered is not gone
                if not (_there(folder) and _holds(task, _read_marker(folder))):
                    continue
            except StoreError as e:
                if unreadable is None:
                    raise
                unreadable.append((key, e))
                continue
            take(key, r["uid"], lambda: _with(_loads(r["value"]), "dir", lambda f: _deref(db, f)))
        return out
    order = ", ".join(f"t.{name}" for name in spec.keys)
    rows = db.all(f"SELECT t.uid, t.value, {order} FROM {spec.table} t WHERE {found} ORDER BY {order}",
                  tuple(wanted.values()))
    for r in rows:
        take("/".join(str(r[name]) for name in spec.keys), r["uid"],
             lambda: None if r["value"] is None else _loads(r["value"]))
    return out


def _load_own(db, kind, uid):
    """A fleet or campaign record, which is one attribute per key."""
    rec = _attrs(db, uid)
    if kind == "fleet":
        return _with(rec, "task_dir", lambda f: _deref(db, f))
    if rec.get("nodes") == {"$nodes": True}:
        rec["nodes"] = {r["node_key"]: _with(_loads(r["value"]), "task_dir", lambda f: _deref(db, f)) for r in
                        db.all("SELECT node_key, value FROM campaign_nodes WHERE campaign_uid = ? ORDER BY position",
                               (uid,))}
    return rec


def _save_own(db, kind, key, uid, old, new, at=None):
    """Write the keys of a fleet or campaign record that differ; `uid` None makes its row. `at`: the rows'
    `updated_at`, only for the import."""
    spec = KINDS[kind]
    status = new.get("status" if kind == "fleet" else "state")
    status = status if isinstance(status, str) else None
    made = uid is None
    if made:
        uid = _uid()
        _insert(db, spec.table, {"uid": uid, spec.keys[0]: key, "status": status}, at)
    differs = False
    for name in dict.fromkeys([*new, *old]):
        a, b = old.get(name, _MISSING), new.get(name, _MISSING)
        if _same(a, b):
            continue
        differs = True
        if kind == "fleet" and name == "task_dir" and b is not _MISSING:
            b = _ref(db, b)
        if kind == "campaign" and name == "nodes":
            b = _write_nodes(db, uid, a if isinstance(a, dict) else {}, b, at)
        _set_attr(db, uid, name, b, at)
    if differs and not made:
        _update(db, spec.table, {"uid": uid}, {"status": status})


def _write_nodes(db, uid, old, new, at=None):
    """Write the nodes that differ, one row each. Returns what stands for `nodes` in the attributes."""
    after = new if isinstance(new, dict) else {}
    rows = {r["node_key"]: r["position"]
            for r in db.all("SELECT node_key, position FROM campaign_nodes WHERE campaign_uid = ?", (uid,))}
    for key in set(rows) - set(after):
        _delete(db, "campaign_nodes", {"campaign_uid": uid, "node_key": key})
    last = max(rows.values(), default=-1)
    for key, node in after.items():
        if key in rows and _same(old.get(key, _MISSING), node):
            continue
        if key in rows:
            row = db.one("SELECT value FROM campaign_nodes WHERE campaign_uid = ? AND node_key = ?", (uid, key))
            node = _as_stored(db, node, row["value"], "task_dir")
        stored = _with(node, "task_dir", lambda f: _ref(db, f))
        ref = stored.get("task_dir") if isinstance(stored, dict) else None
        status = node.get("status") if isinstance(node, dict) else None
        columns = {"status": status if isinstance(status, str) else None,
                   "task_uid": ref.get("$task") if isinstance(ref, dict) else None, "value": _json(stored)}
        if key in rows:
            _update(db, "campaign_nodes", {"campaign_uid": uid, "node_key": key}, columns)
        else:
            last += 1
            _insert(db, "campaign_nodes", {"campaign_uid": uid, "node_key": key, "position": last, **columns}, at)
    return {"$nodes": True} if isinstance(new, dict) else new


def _count_moves(kind, old, new):
    """`moves` counts status changes and is never cleared, so a watcher tells a record that moved from one that did
    not: a fleet record's `status`, a campaign's `state` and each of its nodes' `status`."""
    def count(before, after, name):
        changed = bool(before) and before.get(name) != after.get(name)
        after["moves"] = max(int(before.get("moves") or 0), int(after.get("moves") or 0)) + changed

    if kind == "fleet":
        count(old, new, "status")
        return
    count(old, new, "state")
    nodes = new.get("nodes")
    for key, node in (nodes.items() if isinstance(nodes, dict) else ()):
        count((old.get("nodes") or {}).get(key) or {}, node, "status")


def _extra_columns(db, kind, rec):
    """The columns beside the key and the value."""
    if kind == "watcher":
        pid, start = rec.get("pid"), rec.get("start")
        return {"pid": pid if isinstance(pid, int) else None, "start_token": None if start is None else str(start),
                "level": LEVEL}
    if kind == "wait":
        return {"wait_seq": rec.get("seq") if isinstance(rec.get("seq"), int) else None}
    if kind == "ledger":
        fleet = db.one("SELECT uid FROM fleets WHERE machine_id = ? AND name = ? AND replaced_at IS NULL",
                       (_machine(db), str(rec.get("key"))))
        return {"fleet_uid": fleet["uid"] if fleet else None}
    return {}


def _save_value(db, kind, where, uid, old, new, at=None, more=None):
    """Write a record that is one value; `uid` None makes its row. Only the import passes `at`, the row's
    `updated_at`, and `more`, columns that are not this version's own."""
    if uid is not None and _same(old, new):
        return
    stored = _with(new, "dir", lambda f: _ref(db, f)) if kind == "wait" else new
    columns = {"value": _json(stored), **_extra_columns(db, kind, new), **(more or {})}
    if uid is None:
        _insert(db, KINDS[kind].table, {"uid": _uid(), **where, **columns}, at)
    else:
        _update(db, KINDS[kind].table, {"uid": uid}, columns)


def records(kind, prefix="", unreadable=None):
    """{key: record} of this machine's records of a kind whose key starts with `prefix`, the numbered ones in the order
    of their list, the others by key. A record that cannot be read raises; with a list as `unreadable` it is left out
    and (key, error) goes there."""
    spec = _kind(kind)
    sides = [spec.group] if spec.group else \
        [side for side in ("fleet", "campaign") if side.startswith(prefix) or prefix.startswith(side)]
    for side in sides:
        require_import(side)
    if not sides:
        return {}
    bad = []
    with _backend().read() as db:
        rows = _rows_of(db, kind, unreadable=bad)
    broken = [key for key, _ in bad]
    found = {key: rec for key, _, rec in rows if key.startswith(prefix)}
    bad = [(key, e) for key, e in bad if key.startswith(prefix)] + _left_keys(kind, sides, prefix, rows, broken)
    if bad:
        if unreadable is None:
            raise bad[0][1]
        unreadable.extend(bad)
    return found if kind in _NUMBERED else {key: found[key] for key in sorted(found)}


def row_status(kind, key):
    """The status column of a fleet or campaign record, readable also when the record is not: None when the store has
    no row for the key."""
    _, group = _gate(kind, key)
    require_import(group)
    where = _where(kind, key)
    if where is None:
        return None
    with _backend().read() as db:
        row = _own_row(db, kind, where)
    return row["status"] if row else None


def set_row_status(kind, key, status):
    """Write the status column alone, without reading the record. True when there is a row."""
    _, group = _gate(kind, key)
    require_import(group)
    where = _where(kind, key)
    if where is None:
        return False
    with _backend().write() as db:
        row = _own_row(db, kind, where)
        if row:
            _update(db, KINDS[kind].table, {"uid": row["uid"]}, {"status": status})
    return bool(row)


def _own_row(db, kind, where):
    wanted = {"machine_id": _machine(db), **where}
    found = " AND ".join(f"{name} = ?" for name in wanted)
    return db.one(f"SELECT uid, status FROM {KINDS[kind].table} WHERE {found} AND replaced_at IS NULL",
                  tuple(wanted.values()))


def record(kind, key):
    _, group = _gate(kind, key)
    require_import(group)
    where = _where(kind, key)
    if where is not None:
        with _backend().read() as db:
            rows = _rows_of(db, kind, where)
        if rows:
            return rows[0][2]
    if kind not in _NUMBERED:
        _left_behind(kind, key)
    return None


def _left_wait(db, folder):
    """A copy of the newest wait record of a replaced task that had this folder: its receipt is still to be parked."""
    holder, rel, _ = _place(folder)
    found = db.one("SELECT w.value FROM waits w JOIN tasks t ON t.uid = w.task_uid JOIN checkouts c "
                   "ON c.uid = t.checkout_uid WHERE w.machine_id = ? AND c.path = ? AND t.folder = ? "
                   "AND t.replaced_at IS NOT NULL ORDER BY t.replaced_at DESC, w.updated_at DESC",
                   (_machine(db), str(holder), rel))
    return _with(_loads(found["value"]), "dir", lambda f: _deref(db, f)) if found else {}


def change_record(kind, key, fn, number=None):
    """Change a record in one transaction: fn(rec) edits it in place (returning False writes nothing). A missing fleet,
    campaign, ledger or held record gives None without a call of fn; any other one is made. `number`, for a `wait`: when
    it is no longer its task's Change number, fn is not called and ChangedMeanwhile is raised."""
    spec, group = _gate(kind, key)
    require_import(group)
    where = _where(kind, key)
    if where is None:
        if kind == "wait" or spec.missing == "none":
            return None
        raise ValueError(f"no key of a {kind} record: {key!r}")
    with _backend().write() as db:
        if number is not None and _row(db, where["task_uid"])["revision"] != number:
            raise ChangedMeanwhile(f"{key}: the task changed")
        found = next(iter(_rows_of(db, kind, where)), None)
        if not found and spec.missing == "none":
            if kind in _OWN_ROWS:
                _left_behind(kind, key)
            return None
        if found:
            _, uid, old = found
        else:
            uid, old = None, _left_wait(db, key) if kind == "wait" else {}
        rec = json.loads(_json(old if old is not None else {}))
        if fn(rec) is False:
            return old
        rec = json.loads(_json(rec))
        if kind in _OWN_ROWS:
            _count_moves(kind, old, rec)
            _save_own(db, kind, key, uid, old, rec)
        else:
            _save_value(db, kind, where, uid, old, rec)
    return rec


def new_record(kind, key, rec):
    """A new fleet or campaign record under `key`: one that is there is marked replaced and stays."""
    spec, group = _gate(kind, key)
    if kind not in _OWN_ROWS:
        raise ValueError(f"new_record is for {' and '.join(_OWN_ROWS)}, not {kind}")
    new = json.loads(_json(rec))
    require_import(group)
    _count_moves(kind, {}, new)
    with _backend().write() as db:
        rows = _rows_of(db, kind, _where(kind, key))
        if not rows:
            _left_behind(kind, key)
        for _, uid, _old in rows:
            _update(db, spec.table, {"uid": uid}, {"replaced_at": _stamp()})
        _save_own(db, kind, key, None, {}, new)
    return new


def add_record(kind, rec):
    """Add a row to the ledger or the held events. Returns its number, the highest of this machine plus one."""
    spec = _kind(kind)
    if kind not in _NUMBERED:
        raise ValueError(f"add_record is for {' and '.join(_NUMBERED)}, not {kind}")
    require_import(spec.group)
    with _backend().write() as db:
        last = db.one(f"SELECT MAX(position) AS n FROM {spec.table} WHERE machine_id = ?", (_machine(db),))["n"]
        number = 1 if last is None else last + 1
        _save_value(db, kind, {"position": number}, None, {}, json.loads(_json(rec)))
    return str(number)


def forget_record(kind, key):
    """Delete a record's row; True when there was one. Fleet, campaign and ledger rows are never deleted."""
    spec, group = _gate(kind, key)
    if kind in _OWN_ROWS or kind == "ledger":
        raise ValueError(f"a {kind} record is not deleted")
    require_import(group)
    where = _where(kind, key)
    if where is None:
        return False
    with _backend().write() as db:
        return _delete(db, spec.table, {"machine_id": _machine(db), **where}) > 0


# ---------- asks: what waits on a person, or on the session that runs the work ----------

def _waits_at(state):
    """The number of the wait a state is in, None for none."""
    if state.get("status") != "WAITING-ON-JORGE" or not state.get("waiting"):
        return None
    seq = state.get("wait_seq")
    return seq if isinstance(seq, int) else 0


def _note_wait(db, uid, old, new):
    """Every wait of a task is an ask from the moment it is written, and closed when it ends, in the same transaction."""
    seq = _waits_at(new)
    if seq == _waits_at(old):
        return
    for row in db.all("SELECT uid FROM asks WHERE task_uid = ? AND source = 'task' AND state = 'OPEN'", (uid,)):
        _update(db, "asks", {"uid": row["uid"]}, {"state": "CLOSED", "closed_at": _stamp()})
    if seq is not None:
        _put_ask(db, f"task|{uid}|{seq}", "task", new.get("wait_kind") or "question",
                 {"stage": new.get("stage"), "file": str(new["waiting"])}, uid, seq)


ASK_FLAP_S = 1800  # an ask that is back so soon after it was closed is the same one: its alert went out already


def ask_dismissed(key, why):
    """Whether a person took this PR, ended session or thing left after a merge off the list for good (tempo_asks.close)."""
    return bool(why) and key.startswith(("pr|", "gone|", "landing|"))


def _put_ask(db, key, source, kind, item, task_uid=None, seq=None, asked=None, again=False):
    """Write the ask `key` as open. One that is there keeps its number and what was sent for it. A closed one that comes
    back after ASK_FLAP_S, or with `again`, is a new need: it is alerted anew. One that a person dismissed stays closed."""
    row = db.one("SELECT uid, state, kind, closed_at, value FROM asks WHERE machine_id = ? AND source_key = ?", (_machine(db), key))
    if row:
        value = _loads(row["value"])
        if row["state"] != "OPEN" and ask_dismissed(key, value.get("why")):
            return
        after = {**value, "item": {**(value.get("item") or {}), **item}}
        if row["state"] != "OPEN":
            if again or not row["closed_at"] or time.time() - tempo_db.epoch_seconds(row["closed_at"]) > ASK_FLAP_S:
                after, asked = {"item": after["item"]}, None  # it waits from now on, however old its task is
            _update(db, "asks", {"uid": row["uid"]}, {"kind": kind, "state": "OPEN", "closed_at": None,
                                                     "asked_at": asked or _stamp(), "value": _json(after)})
        elif row["kind"] != kind or not _same(value, after):
            _update(db, "asks", {"uid": row["uid"]}, {"kind": kind, "value": _json(after)})
        return
    last = db.one("SELECT MAX(number) AS n FROM asks WHERE machine_id = ?", (_machine(db),))["n"]
    _insert(db, "asks", {"uid": _uid(), "number": (last or 0) + 1, "source_key": key, "source": source, "kind": kind,
                         "state": "OPEN", "task_uid": task_uid, "wait_seq": seq, "asked_at": asked or _stamp(),
                         "value": _json({"item": item})})


def asks(closed=False):
    """This machine's open asks by number, with `closed` the others too, one dict each: id (A-n), key, source, kind,
    state, asked (epoch seconds), item (what the list shows), sent (what the notifier sent), why (it was closed) and, for
    a task's wait, dir and seq. A wait that an older plugin ended without closing its ask is left out."""
    _require_import()
    out = []
    with _backend().read() as db:
        for r in db.all("SELECT a.number, a.source_key, a.source, a.kind, a.state, a.task_uid, a.wait_seq, a.asked_at, "
                        "a.value, t.status, t.wait_seq AS now_seq, t.replaced_at FROM asks a "
                        "LEFT JOIN tasks t ON t.uid = a.task_uid WHERE a.machine_id = ? ORDER BY a.number", (_machine(db),)):
            is_open, folder = r["state"] == "OPEN", None
            if not (is_open or closed):
                continue
            if r["source"] == "task":
                if is_open and (r["status"] != "WAITING-ON-JORGE" or (r["now_seq"] or 0) != r["wait_seq"] or r["replaced_at"]):
                    continue
                row = _row(db, r["task_uid"])
                folder = str(_folder_of(row).resolve()) if row else None
                if is_open and not (folder and os.path.isdir(folder)):
                    continue
            value = _loads(r["value"])
            out.append({"id": f"A-{r['number']}", "key": r["source_key"], "source": r["source"], "kind": r["kind"],
                        "state": r["state"], "asked": tempo_db.epoch_seconds(r["asked_at"]), "dir": folder,
                        "seq": r["wait_seq"], "item": value.get("item") or {}, "sent": value.get("sent") or {},
                        "why": value.get("why")})
    return out


def put_asks(found):
    """Write each of the asks `found` as open: {key, source, kind, item, asked, again}, or for a task's wait {dir, seq,
    kind, item, asked}, which is dropped when the task moved on. Returns nothing."""
    _require_import()
    placed = [(a, _locate(a["dir"])[1] if a.get("dir") else None) for a in found]
    with _backend().write() as db:
        for a, task in placed:
            asked = tempo_db.utc_text(a["asked"]) if a.get("asked") else None
            if not a.get("dir"):
                _put_ask(db, a["key"], a["source"], a["kind"], a["item"], asked=asked, again=bool(a.get("again")))
                continue
            now = db.one("SELECT status, wait_seq FROM tasks WHERE uid = ?", (task["uid"],)) if task else None
            if now and now["status"] == "WAITING-ON-JORGE" and (now["wait_seq"] or 0) == a["seq"]:
                _put_ask(db, f"task|{task['uid']}|{a['seq']}", "task", a["kind"], a["item"], task["uid"], a["seq"], asked)


def change_ask(key, fn):
    """Change the value of the ask `key` ({item, sent, why}) in one transaction: fn(value, state) edits it in place and
    returns the state it has from now on (OPEN or CLOSED), or None to write nothing. Whether there is such an ask."""
    _require_import()
    with _backend().write() as db:
        row = db.one("SELECT uid, state, value FROM asks WHERE machine_id = ? AND source_key = ?", (_machine(db), key))
        if not row:
            return False
        value = _loads(row["value"])
        state = fn(value, row["state"])
        if state:
            closing = {"closed_at": _stamp()} if state == "CLOSED" != row["state"] else {}
            _update(db, "asks", {"uid": row["uid"]}, {"state": state, "value": _json(value), **closing})
    return True


HERE_EVERY = 60  # seconds: a person's prompt so soon after the last noted one is not noted


def person_here():
    """Note that a person writes in a session of this machine now. Returns the seconds since the last time one did, None
    when none is known."""
    with _backend().read() as db:
        machine = _machine(db)
        last = _attrs(db, machine).get("person_at")
    gone = None if last is None else max(0.0, time.time() - tempo_db.epoch_seconds(last))
    if gone is None or gone >= HERE_EVERY:
        with _backend().write() as db:
            _set_attr(db, machine, "person_at", _stamp())
    return gone


# ---------- the old files: what records and the import share ----------
#
# Names and formats are those the scripts have always written. The paths under the cache come from tempo_procs at each
# call.

def _state_text(state):
    return json.dumps(state, indent=2, ensure_ascii=False) + "\n"


def _replace_file(path, text):
    """Write through a temporary file: a reader never sees a half-written one."""
    tempo_os.replace_text(path, text)


def _open_within(path, folder):
    """(descriptor, write time) of the regular file `path` inside `folder`, opened without blocking."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        if not os.path.realpath(path).startswith(os.path.join(os.path.realpath(folder), "")):
            raise OSError(errno.EACCES, "outside the task folder", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd, info.st_mtime


# ---------- the old files of records: only their paths, for what is left behind ----------

def _record_folder(side):
    return tempo_procs.HOME_CACHE / ("campaigns" if side == "campaign" else "fleet")


def _record_path(kind, key):
    if kind == "fleet":
        return _record_folder("fleet") / f"{key}.json"
    if kind == "campaign":
        return _record_folder("campaign") / key / "campaign.json"
    side, _, middle = key.partition(":")  # a watcher
    return _record_folder(side) / (f"watcher.{middle}.state" if middle else "watcher.state")


# ---------- leases ----------

_LEASE = re.compile(r"(heavy|check|run|hold|claims|ledger|fleet-watch|campaign-watch|campaign-stop):.+|admit|fleet-slots|landing")


def _lease_backend(name):
    if not _LEASE.fullmatch(name):
        raise ValueError(f"no lease name {name!r}")
    return _backend(leases=name.split(":", 1)[0] in ("heavy", "check", "admit", "run"))  # the run leases have a place of their own


def _start_table(pid):
    """tempo_procs.start_table of one pid, {} when the processes cannot be listed: a lease is taken all the same."""
    try:
        return tempo_procs.start_table([pid])
    except (OSError, RuntimeError):
        return {}


def _runs(pid, start, seen):
    """Whether the holder still runs. `seen` keeps the listing, so that processes are listed every 2 s at most. One that
    runs and cannot be listed counts as running."""
    if not tempo_os.alive(pid):
        return False
    if start is None:
        return True
    at, table = seen.get(pid, (None, None))
    if at is None or time.monotonic() - at >= 2:
        table = _start_table(pid)
        seen[pid] = time.monotonic(), table
    return pid not in table or tempo_procs.alive(pid, start, table)


def _holder(db, name):
    return db.one("SELECT uid, pid, start_token, value, updated_at FROM leases WHERE machine_id = ? AND name = ?",
                  (_machine(db), name))


_HELD = set()  # the uids of the leases this process holds now


def _left_over(row, start):
    """A row of this very process that no block holds any more: its release failed."""
    return row["pid"] == os.getpid() and row["start_token"] == start and row["uid"] not in _HELD


def _old_lock(name):
    """Whether a run of an older version holds the lock file of the run lease `name`. A plugin checkout's own cache
    has its own slots and names, so it asks no older one."""
    if name.split(":", 1)[0] not in ("heavy", "run"):
        return False
    if not os.environ.get("TEMPO_LOCK_DIR") and tempo_python.checkout(leases=True) is not None:
        return False
    import tempo_import  # inside: it imports this module at the top
    return tempo_import.old_lock_held(name)


def _take(backend, name, start, seen, pid, note=None):
    """The uid of the lease row when `name` is now held by `pid`, whose start token is `start`, else None."""
    with backend.read() as db:
        judged = _holder(db, name)
    if judged and not _left_over(judged, start) and _runs(judged["pid"], judged["start_token"], seen):
        return None
    if _old_lock(name):
        return None
    uid = _uid()
    with backend.write() as db:
        row = _holder(db, name)
        if (row and row["uid"]) != (judged and judged["uid"]):
            return None  # it is not the holder that was judged
        columns = {"uid": uid, "pid": pid, "start_token": start, "value": None if note is None else _json(note)}
        if row:
            _update(db, "leases", {"uid": row["uid"]}, columns)
        else:
            _insert(db, "leases", {**columns, "name": name})
    return uid


@contextlib.contextmanager
def lease(name, wait=None, note=None, pid=None):
    """Hold the lease `name` for the block: True, or False when `wait` seconds pass while another process holds it.
    `note`: a text that `leased` gives back. `pid`: the process of this machine that holds it, default this one."""
    backend = _lease_backend(name)
    pid = os.getpid() if pid is None else pid
    start = _start_table(pid).get(pid, {}).get("start")
    end = None if wait is None else time.monotonic() + wait
    seen = {}
    while True:
        uid = _take(backend, name, start, seen, pid, note)
        if uid or (end is not None and time.monotonic() >= end):
            break
        time.sleep(0.5 if end is None else min(0.5, max(end - time.monotonic(), 0)))
    if uid:
        _HELD.add(uid)
    try:
        yield uid is not None
    finally:
        if uid:
            _HELD.discard(uid)  # first: a release that fails leaves a row this process can take again
            with backend.write() as db:
                # nothing when another process has taken it over
                _delete(db, "leases", {"machine_id": _machine(db), "uid": uid})


def leased(name):
    """{"name", "pid", "start", "at", "note"} of the lease's live holder on this machine, else None."""
    with _lease_backend(name).read() as db:
        row = _holder(db, name)
    if not row or not _runs(row["pid"], row["start_token"], {}):
        return None
    return {"name": name, "pid": row["pid"], "start": row["start_token"],
            "at": tempo_db.epoch_seconds(row["updated_at"]), "note": _loads(row["value"]) if row["value"] else None}


def lease_command(action, name, pid):
    """`_lease take|release`: the lease of a process that is not this one and that outlives this command. 0, or 1 when
    another holds it."""
    backend = _lease_backend(name)
    if action == "take":
        start = _start_table(pid).get(pid, {}).get("start")
        return 0 if _take(backend, name, start, {}, pid) else 1
    with backend.write() as db:
        _delete(db, "leases", {"machine_id": _machine(db), "name": name, "pid": pid})
    return 0


def claims_command(action, record, card):
    """`_claims get|put`: the claims of one fleet worker or campaign. `put` reads the entry on stdin; null removes it."""
    if action == "get":
        found = records("claims", f"{record}/")
        print(_json({key.split("/", 1)[1]: entry for key, entry in found.items()}))
        return 0
    entry, key = json.load(sys.stdin), f"{record}/{card}"
    if entry is None:
        forget_record("claims", key)
    else:
        change_record("claims", key, lambda held: (held.clear(), held.update(entry)))
    return 0


# ---------- the db group: the store as a whole ----------
#

EXPORT_FORMAT = "tempo-export"


class _Stop(Exception):
    """A db command that ends without doing its work: what to say, and the exit code."""

    def __init__(self, line, code=1):
        super().__init__(line)
        self.code = code


def _newer(db, location):
    """Refuse a store with tables or columns this plugin does not know: it would leave them out."""
    version = db.one("SELECT version FROM schema_info WHERE id = 1")["version"]
    if version > tempo_db.SCHEMA:
        raise _Stop(f"REFUSED: {location}: the store is at schema {version} and this TEMPO knows schema "
                    f"{tempo_db.SCHEMA}: update TEMPO", 5)
    return version


def db_status(a):
    found = _backend().status()
    place = Path(found["location"])
    # a file where a folder of the place should be is no "no store yet": no write could make one there
    if not found["exists"] and any(os.path.lexists(p) and not os.path.isdir(p) for p in place.parents):
        tempo_db._check_place(place)
    print(f"STORE: {tempo_db.shown(found['location'])}")
    if not found["exists"]:
        print("  there is no store yet: the first write makes it")
    print(f"SCHEMA: version {found['version']}, min_plugin {found['min_plugin']}; this TEMPO knows schema "
          f"{tempo_db.SCHEMA}")
    print(f"JOURNAL: {found['journal_mode'] or '-'}, WAL size {found['wal_size']} bytes")
    print(f"PYTHON: {found['interpreter']}, SQLite {found['sqlite']}")
    if found["exists"]:
        with _backend().read() as db:
            print(f"GONE: {sum(map(_is_gone, _rows_in_use(db)))} tasks whose folder is gone")
            print(f"AGENT RUNS: {db.one('SELECT COUNT(*) AS n FROM agent_runs')['n']} recorded")
    import tempo_import
    for line in tempo_import.status_lines(None if found["exists"] else os.path.dirname(found["location"])):
        print(line)


def db_import_files(a):
    import tempo_import
    if not a.dry_run:
        tempo_db.location()  # a plugin checkout is refused before anything is read
    try:
        lines = tempo_import.run(skip=a.skip, dry_run=a.dry_run)
    except OSError as e:
        raise _Stop(f"REFUSED: {e}", 5) from e
    for line in lines:
        print(line)


def _names_the_flag(store, error):
    """The refusal of a damaged store by `db export`: it names `--partial` where that can read the store."""
    try:
        readable = tempo_db.header(store)["exists"]
    except StoreError:
        return error
    if not readable:
        return error
    return _Stop(f"REFUSED: {error}. `db export --partial <file>` saves what can still be read", 5)


def _incomplete(left_out):
    """The line that says what an export left out: how many rows, and up to 10 of them by table and key."""
    unknown = [f"{e['table']} (an unknown number of rows)" for e in left_out if e["key"] is None]
    known = [f"{e['table']} {e['key']}" for e in left_out if e["key"] is not None]
    count = f"{len(known)} row{'' if len(known) == 1 else 's'}"
    if unknown:
        count = f"{count} and an unknown number more" if known else "an unknown number of rows"
    named = unknown + known[:10] + ([f"and {len(known) - 10} more"] if len(known) > 10 else [])
    return tempo_db.shown(f"INCOMPLETE: left out: {count}: {', '.join(named)}")


def _marked_in(text):
    """The groups the export `text` records as imported; none when it cannot be read as one."""
    found = set()
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    try:
        for line in lines:
            value = json.loads(line)
            if value.get("table") == "imports":
                found.add(value["row"]["import_group"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()
    return found


def _refuse_waiting(marked=()):
    """`db new`, `db load` and `db export` wait for the import (AC-21). A store that is lost or damaged cannot say what
    it has imported: these commands are the way on from it. `marked`: the groups an export to load records as imported,
    as it does after a `db new` for a damaged store."""
    import tempo_import
    try:
        for group in (g for g in tempo_import.GROUPS if g not in marked):
            count = tempo_import.waiting(group)
            if count:
                raise _not_imported(f"{group}, {count} old files")
    except (tempo_db.Lost, tempo_db.Damaged):
        pass


def db_export(a):
    _refuse_waiting()
    store = _backend()
    try:
        found = tempo_db.header(store) if a.partial else store.status()
    except tempo_db.Damaged as e:
        raise _names_the_flag(store, e)
    if not found["exists"]:
        raise _Stop(f"REFUSED: there is no store at {found['location']}: nothing to export")
    out = Path(os.path.abspath(os.path.expanduser(a.file)))
    own = {os.path.realpath(found["location"] + suffix) for suffix in ("", "-wal", "-shm", ".making")}
    if os.path.realpath(out) in own:
        raise _Stop(f"REFUSED: {out} is the store itself")
    if tempo_db.kept_by_sqlite(out):
        raise _Stop(f"REFUSED: {out}: {tempo_db.SQLITE_NAMES}: name another file")
    met = tempo_db.machine_file_met(out)
    if met:
        raise _Stop(f"REFUSED: {out}: {met}: name another file")
    existed = os.path.lexists(out)
    left_out = []
    if a.partial:
        tables, left_out = store.salvage()
        version, machine = found["version"], found["machine_id"]
    else:
        try:
            with store.read() as db:  # one snapshot
                version = _newer(db, found["location"])
                machine = _machine(db)
                tables = {table: db.all(f"SELECT * FROM {table} ORDER BY {', '.join(spec.key)}")
                          for table, spec in tempo_db.TABLES.items()}
        except tempo_db.Damaged as e:
            raise _names_the_flag(store, e)
    counts = {table: len(tables[table]) for table in tempo_db.TABLES}
    lines = [_json({"table": table, "row": row}) for table in tempo_db.TABLES for row in tables[table]]
    header = {"format": EXPORT_FORMAT, "schema": version, "machine_id": machine, "time": _stamp(), "rows": counts}
    if a.partial:
        header.update(partial=True, left_out=left_out)
    part = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with open(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write("".join(line + "\n" for line in (_json(header), *lines)))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(part, 0o600)
            tempo_db._at("export-written")
            # the store may have moved to the output's path meanwhile
            now = (tempo_db.header(store) if a.partial else store.status())["location"]
            if os.path.realpath(out) in {os.path.realpath(now + suffix) for suffix in ("", "-wal", "-shm", ".making")}:
                raise _Stop(f"REFUSED: {out} is the store itself")
            _put_export(part, out, existed)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(part)
    except OSError as e:
        raise _Stop(f"REFUSED: {out}: {e}") from e
    print(f"EXPORTED: {len(lines)} rows of {tempo_db.shown(found['location'])} to {out}")
    if left_out:
        raise _Stop(_incomplete(left_out))
    why = a.partial and tempo_db.damage(store)
    if why:
        print(f"WARN: {tempo_db.shown(found['location'])}: the store is damaged ({why}): every row that could be "
              "read is in the file")


def _put_export(part, out, existed):
    """Put the written export in place. Of the files that are there, only an earlier export is replaced; one that was
    not there at the start is never replaced."""
    if existed:
        refused = f"REFUSED: {out} is no earlier export, so it is not replaced: name another file"
        try:
            if not stat.S_ISREG(os.stat(out).st_mode):  # a pipe would hold the read up for good
                raise _Stop(refused)
            with open(out, "rb") as f:
                header = json.loads(f.readline(1 << 26))  # `left_out` can be long
        except FileNotFoundError:
            existed = False  # it is gone by now
        except (OSError, ValueError, RecursionError) as e:
            raise _Stop(refused) from e
        else:
            if not isinstance(header, dict) or header.get("format") != EXPORT_FORMAT:
                raise _Stop(refused)
    if not existed:
        try:
            os.link(part, out)  # unlike a rename, it never replaces a file that came there meanwhile
            return
        except FileExistsError:
            pass
        except OSError:  # a file system without hard links
            if not os.path.lexists(out):
                tempo_os.replace(part, out)
                return
        raise _Stop(f"REFUSED: {out}: a file came there meanwhile")
    tempo_os.replace(part, out)


def _load_refused(file, reasons):
    shown = [f"- {r}" for r in reasons[:10]]
    if len(reasons) > 10:
        shown.append(f"and {len(reasons) - 10} more")
    return _Stop("\n".join([f"REFUSED: {file} is not loaded, nothing changed:", *shown]))


def _storable(value):
    """Whether a value of an export is one a column can hold."""
    if type(value) is int:
        return -2 ** 63 <= value < 2 ** 63
    if type(value) is str:
        return not any("\ud800" <= c <= "\udfff" for c in value)
    return value is None or type(value) is float


def _read_export(file, text):
    """({table: rows}, what a partial export left out) of the `text` of the export `file`, checked as a whole before
    anything is written to the store."""
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    foreign = _load_refused(file, ["it is not an export of `db export`"])
    try:
        header = json.loads(lines[0])
        if header["format"] != EXPORT_FORMAT or type(header["schema"]) is not int:
            raise foreign
        counts = {table: int(n) for table, n in header["rows"].items()}
        left_out = header.get("left_out", [])
        if not isinstance(left_out, list) or not all(isinstance(e["table"], str) and (
                e["key"] is None or isinstance(e["key"], str)) for e in left_out):
            raise foreign
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError) as e:
        raise foreign from e
    if header["schema"] > tempo_db.SCHEMA:
        raise _load_refused(file, [f"it has a newer schema ({header['schema']}) than this TEMPO knows "
                                   f"({tempo_db.SCHEMA}): update TEMPO"])
    if set(counts) - set(tempo_db.TABLES):
        raise foreign
    expected = sum(counts.values())
    rows, known = {table: [] for table in tempo_db.TABLES}, {t: set(tempo_db.columns(t)) for t in tempo_db.TABLES}
    for number, line in enumerate(lines[1:], 2):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError) as e:
            if number == len(lines):
                raise _load_refused(file, [f"it is cut short: expected {expected} rows, and line {number} is not "
                                           "complete"]) from e
            raise foreign from e
        table, row = (entry.get("table"), entry.get("row")) if isinstance(entry, dict) else (None, None)
        if (not isinstance(table, str) or table not in known or not isinstance(row, dict) or set(row) != known[table]
                or not all(map(_storable, row.values()))):
            raise foreign
        rows[table].append(row)
    wrong = [f"expected {counts.get(t, 0)} rows of {t}, found {len(found)}" for t, found in rows.items()
             if counts.get(t, 0) != len(found)]
    if wrong:
        total = sum(map(len, rows.values()))
        raise _load_refused(file, [f"it is cut short or changed: expected {expected} rows, found {total}", *wrong])
    return rows, left_out


# columns that record what a row's own machine has seen: a row gains them later with the same revision
_BOOKKEEPING = {"tasks": ("marked_at",)}


def _same_row(table, stored, row):
    return all(stored[name] == value for name, value in row.items() if name not in _BOOKKEEPING.get(table, ()))


def _load_rows(db, file, rows):
    """Add the rows the store misses. Raises with the reasons, so that the transaction writes nothing."""
    empty = not any(db.one(f"SELECT 1 AS x FROM {t} LIMIT 1") for t in tempo_db.TABLES if t != "machines")
    tasks = {r["uid"]: f"task {r['label']}" for r in rows["tasks"]}
    _merge_places(db, rows)
    _tie_links(db, rows)
    reasons, added = [], _merge_imports(db, rows)
    for table, spec in tempo_db.TABLES.items():
        for row in rows[table]:
            key = {name: row[name] for name in spec.key}
            of = tasks.get(row.get("uid") if table == "tasks" else row.get("task_uid", row.get("owner_uid")))
            said = f"{table} {'/'.join(map(str, key.values()))}{f' of {of}' if of else ''}"
            stored = db.one(f"SELECT * FROM {table} WHERE {' AND '.join(f'{n} = ?' for n in key)}",
                            tuple(key.values()))
            if stored and table == "machines":
                if empty:  # the file's row takes the place of the one the new store made for itself
                    _replace_row(db, table, key, row)
                continue
            if stored:
                if not _same_row(table, stored, row):
                    reasons.append(f"{said}: differs from the stored row with the same key")
                continue
            taken = None
            for cols, partial in spec.unique:
                if (partial and row[partial] is not None) or any(row[c] is None for c in cols):
                    continue
                where = [f"{c} = ?" for c in cols] + ([f"{partial} IS NULL"] if partial else [])
                if db.one(f"SELECT 1 AS x FROM {table} WHERE {' AND '.join(where)}", tuple(row[c] for c in cols)):
                    taken = cols
            if taken:
                same = "folder" if table == "tasks" else ", ".join(taken)
                reasons.append(f"{said}: the store holds another row with the same {same}")
                continue
            try:
                db.run(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values()))
                added += 1
            except StoreError as e:
                reasons.append(f"{said}: {e}")
    if reasons:
        raise _load_refused(file, reasons)
    return added


def _take_stored(db, rows, table, columns):
    """Take the rows of `table` that the store has under the same `columns` out of `rows`. Returns {the uid of the file's
    row: that of the stored one, which stays}."""
    same, kept = {}, []
    for row in rows[table]:
        stored = db.one(f"SELECT uid FROM {table} WHERE {' AND '.join(f'{c} = ?' for c in columns)}",
                        tuple(row[c] for c in columns))
        if stored:
            same[row["uid"]] = stored["uid"]
        else:
            kept.append(row)
    rows[table] = kept
    return same


def _merge_places(db, rows):
    """A repo, a checkout and an old file that both the store and the file have are one thing, whatever their uids: what
    an import made since the export is such a row. The stored one stays, and what the file ties to its own row is tied
    to the stored one."""
    repos = _take_stored(db, rows, "repos", ("repo_key",))
    for row in rows["checkouts"]:
        row["repo_uid"] = repos.get(row["repo_uid"], row["repo_uid"])
    checkouts = _take_stored(db, rows, "checkouts", ("machine_id", "path"))
    for table in ("tasks", "fleets", "campaigns"):
        for row in rows[table]:
            row["checkout_uid"] = checkouts.get(row["checkout_uid"], row["checkout_uid"])
    moved = [('{"$place": [' + _json(old) + ", ", '{"$place": [' + _json(new) + ", ")
             for old, new in checkouts.items() if old != new]
    for row in (row for table in rows.values() for row in table):
        if isinstance(row.get("value"), str):
            for old, new in moved:
                row["value"] = row["value"].replace(old, new)
    _take_stored(db, rows, "asks", ("machine_id", "source_key"))  # the store's own row says what was asked and sent since
    used = {(r["machine_id"], r["number"]) for r in db.all("SELECT machine_id, number FROM asks")}
    last = max([n for _, n in used] + [row["number"] for row in rows["asks"]], default=0)
    for row in rows["asks"]:  # a name, A-n, is that of one ask
        if (row["machine_id"], row["number"]) in used:
            last += 1
            row["number"] = last
    # an old file's stored row is the newer truth, and so are its attributes
    files = _take_stored(db, rows, "imported_files", ("machine_id", "path"))
    owners = {**repos, **checkouts}
    rows["attrs"] = [{**row, "owner_uid": owners.get(row["owner_uid"], row["owner_uid"])}
                     for row in rows["attrs"] if row["owner_uid"] not in files and row["name"] != "person_at"]


_PLACE = re.compile(r'\{"\$place": \["[^"]*", "(?:[^"\\]|\\.)*"\]\}')


def _tie_links(db, rows):
    """A link that one side stored as a place, while only the other side has the task there, names that task from now on,
    so that it follows the task. It is done here, where it is known which task is meant: once either has moved, it is not.
    A side that has both the link and the task keeps the link as it is: it means a folder that was made again. A stored
    row keeps its revision, for a row of the file is compared with it."""
    def places(tasks):
        return {_json({"$place": [r["checkout_uid"], r["folder"]]}): r["uid"] for r in tasks if r["replaced_at"] is None}

    def tied(value, tasks):
        """(`value` with its places turned into tasks, the last of those tasks or None)."""
        found = [uid for uid in map(tasks.get, _PLACE.findall(value)) if uid]
        turned = _PLACE.sub(lambda m: _json({"$task": tasks[m[0]]}) if m[0] in tasks else m[0], value)
        return turned, found[-1] if found else None

    stored = db.all("SELECT uid, checkout_uid, folder, replaced_at FROM tasks")
    ours, theirs = {r["uid"] for r in stored}, {r["uid"]: r for r in rows["tasks"]}
    here = places(r for r in stored if r["uid"] not in theirs)
    brought = places(r for uid, r in theirs.items() if uid not in ours)
    for table, keys in _REF_ROWS:
        kept, given = [], set()
        for row in rows[table]:
            given.add(tuple(row[k] for k in keys))
            row["value"], uid = tied(row["value"], here)
            if uid and table == "campaign_nodes":
                row["task_uid"] = uid
            if uid and table == "attrs" and row["name"] == "parent" and row["owner_uid"] in theirs:
                theirs[row["owner_uid"]]["parent_uid"] = uid
            else:
                kept.append(row)
        rows[table] = kept
        if not brought:
            continue
        for row in db.all(f"SELECT {', '.join(keys)}, value FROM {table} WHERE value LIKE ?", ('%{"$place": %',)):
            key = tuple(row[k] for k in keys)
            value, uid = tied(row["value"], brought)
            if not uid or key in given:
                continue
            where = " AND ".join(f"{k} = ?" for k in keys)
            if table == "attrs" and row["name"] == "parent" and row["owner_uid"] in ours:
                db.run(f"DELETE FROM attrs WHERE {where}", key)
                db.run("UPDATE tasks SET parent_uid = ? WHERE uid = ?", (uid, row["owner_uid"]))
            elif table == "campaign_nodes":
                db.run(f"UPDATE campaign_nodes SET value = ?, task_uid = ? WHERE {where}", (value, uid, *key))
            else:
                db.run(f"UPDATE {table} SET value = ? WHERE {where}", (value, *key))


def _merge_imports(db, rows):
    """A store that imported a group since the export was made holds its own row for it. The file's row is merged into
    that one and taken out of `rows`: the earlier time stays, and the Backup records of both. Returns how many records
    were added."""
    added, kept = 0, []
    for row in rows["imports"]:
        stored = db.one("SELECT uid, imported_at FROM imports WHERE machine_id = ? AND import_group = ?",
                        (row["machine_id"], row["import_group"]))
        if not stored:
            kept.append(row)
            continue
        if row["imported_at"] < stored["imported_at"]:
            _update(db, "imports", {"uid": stored["uid"]}, {"imported_at": row["imported_at"]})
        mine = {r["name"]: r["value"] for r in
                db.all("SELECT name, value FROM attrs WHERE owner_uid = ?", (stored["uid"],))}
        for attr in [x for x in rows["attrs"] if x["owner_uid"] == row["uid"]]:
            rows["attrs"].remove(attr)
            if attr["value"] in mine.values():
                continue
            name, number = attr["name"], 1
            while name in mine:  # another record of the same name: both stay
                number += 1
                name = f"{attr['name']}:{number}"
            values = {**attr, "owner_uid": stored["uid"], "name": name}
            db.run(f"INSERT INTO attrs ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                   tuple(values.values()))
            mine[name] = attr["value"]
            added += 1
    rows["imports"] = kept
    return added


def _replace_row(db, table, key, row):
    sets = [name for name in row if name not in key]
    db.run(f"UPDATE {table} SET {', '.join(f'{n} = ?' for n in sets)} WHERE {' AND '.join(f'{n} = ?' for n in key)}",
           (*(row[n] for n in sets), *key.values()))


def db_load(a):
    # read once: a pipe has nothing left for a second read
    try:
        text, unread = Path(a.file).expanduser().read_text(encoding="utf-8"), None
    except (OSError, UnicodeDecodeError, RuntimeError) as e:  # RuntimeError: ~ of an unknown user
        text, unread = "", e  # refused below, after what waits and the store are looked at
    _refuse_waiting(_marked_in(text))
    store = _backend()
    given_up = False  # the file at the default place leads nowhere, and is moved aside once the export is accepted
    try:
        found = store.status()
    except tempo_db.Lost:
        tempo_db.refuse_missing_folder(tempo_db.location()["location"])
        found = None
    except tempo_db.Damaged as e:
        if not tempo_db.given_up(e):
            raise
        found, given_up = None, True
    if found and found["exists"]:
        location = found["location"]
        with store.read() as db:
            _newer(db, location)
    if unread:
        raise _load_refused(a.file, [f"it cannot be read: {unread}"]) from unread
    rows, left_out = _read_export(a.file, text)
    again = 0
    if left_out:
        print(_incomplete(left_out))
        # a row the store lost can be what such a file holds: the next import judges the files anew, deleting none
        kept = [row for row in rows["imported_files"] if row["state"] != "imported"]
        again, rows["imported_files"] = len(rows["imported_files"]) - len(kept), kept
    if given_up:
        _move_aside()
    added = []

    def fill(db):
        added.append(_load_rows(db, a.file, rows))

    if found and found["exists"]:
        with store.write() as db:
            _newer(db, location)
            fill(db)
        location = store.status()["location"]  # the write went where the store is by then
    else:
        location = tempo_db.make(tempo_db.location(), fill)
    print(f"LOADED: {added[-1]} rows of {a.file} into {tempo_db.shown(location)}")
    if again:
        print(f"JUDGED AGAIN: old files recorded as imported and not yet deleted: {again}. The export does not vouch "
              "for them: `db import-files` reads them again and deletes none on its word")


def _move_aside():
    """Move the damaged store of the machine aside, and say under which name."""
    try:
        aside = tempo_db.set_aside(tempo_db.location()["location"])
    except tempo_db.Refused as e:
        raise _Stop(f"REFUSED: {e}") from e
    if aside:
        print(f"MOVED ASIDE: {tempo_db.shown(aside)}")


def db_new(a):
    _refuse_waiting()
    try:
        found = _backend().status()
        if found["exists"]:
            raise _Stop(f"REFUSED: there is a readable store at {found['location']}: `db new` makes one only where "
                        "none can be read")
    except tempo_db.Lost:
        tempo_db.refuse_missing_folder(tempo_db.location()["location"])
    except tempo_db.Damaged:  # one whose moved_to leads to no store is damaged where it lies, and still named
        _move_aside()
    print(f"NEW: {tempo_db.shown(tempo_db.make(tempo_db.location()))}, an empty store")


def _live_holders(db, table):
    """Why the store may not move now: another session, a supervisor or a lease of this machine that is running."""
    def runs(pid, start=None):
        if pid in table:
            return tempo_procs.alive(pid, start, table)
        return tempo_os.alive(pid)  # it started after the table was read

    machine, me = _machine(db), tempo_procs.find_owner(table)
    for s in db.all("SELECT pid, start_token FROM sessions WHERE machine_id = ? AND ended_at IS NULL", (machine,)):
        if s["pid"] != me and runs(s["pid"], s["start_token"]):
            return f"another live TEMPO session works with the store (pid {s['pid']}): close it first"
    for kind in ("fleet", "campaign"):
        for key, uid, _ in _rows_of(db, kind):
            pid = _attrs(db, uid).get("supervisor_pid")
            command = table.get(pid, {}).get("command")
            if type(pid) is int and runs(pid) and (tempo_os.WINDOWS or command is None or "_supervise" in command):
                return (f"a live supervisor of the {kind} {tempo_db.shown(key)} (pid {pid}) works with the store: "
                        "stop it first")
    for held in db.all("SELECT name, pid, start_token FROM leases WHERE machine_id = ?", (machine,)):
        if held["pid"] != os.getpid() and runs(held["pid"], held["start_token"]):
            return f"a live lease, {tempo_db.shown(held['name'])}, is held by pid {held['pid']}: wait for it to end"
    return None


def db_use(a):
    repo = Path(a.repo).expanduser().resolve()
    if not repo.is_dir():
        raise _Stop(f"REFUSED: {repo} is not a folder")
    store = _backend().status()  # the store itself first: one that cannot be read is refused whatever the repo says
    here = store["location"]
    try:
        wanted = json.loads(tempo_procs.cfg(repo, "state-db"))
    except subprocess.CalledProcessError as e:
        raise _Stop(f"REFUSED: the config of {repo} cannot be read:\n{(e.stdout + e.stderr).strip()}") from e
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise _Stop(f"REFUSED: the config of {repo} cannot be read: {e}") from e
    if wanted["location"] is None:
        print(f"NOTHING TO MOVE: the config of {repo} names no state.db.location. The store is at {tempo_db.shown(here)}")
        return
    target = os.path.abspath(os.path.expanduser(wanted["location"]))
    if "\0" not in target and os.path.realpath(target) == os.path.realpath(here):  # move() refuses such a one
        print(f"NOTHING TO MOVE: the store is already at {tempo_db.shown(here)}")
        return
    if os.environ.get("TEMPO_CACHE"):
        raise _Stop("REFUSED: TEMPO_CACHE is set, so the store in use is that cache's and not the machine's: unset it")
    table = tempo_procs.snapshot()
    python = sys.executable if tempo_os.WINDOWS else "python3"  # Windows may have no python3 on PATH
    again = [python, os.path.abspath(__file__), "db", "use", "--repo", str(repo)]
    kept = []
    try:
        done, start = tempo_db.move(tempo_db.location(), target, wanted.get("password_env"),
                                    lambda db: _live_holders(db, table), again, kept)
    except tempo_db.Refused as e:
        raise _Stop(f"REFUSED: {e}") from e
    finally:  # also of a move that was refused after it
        for name in kept:
            print(f"KEPT ASIDE: {tempo_db.shown(name)}")
    if done == "moved":
        print(f"MOVED: the store is at {target}. It was at {tempo_db.shown(start)}, which now sends every open there")
    elif done == "made":
        print(f"NEW: {target}, an empty store: there was none at {tempo_db.shown(start)}")
    else:
        print(f"NOTHING TO MOVE: the store is already at {target}")


DB_COMMANDS = {"status": db_status, "export": db_export, "load": db_load, "use": db_use, "new": db_new,
               "import-files": db_import_files}


def db_command(a):
    def refused(text):  # it may quote the store: a place it moved to, a row of an export
        print("\n".join(map(tempo_db.shown, str(text).split("\n"))), file=sys.stderr)

    import tempo_import
    try:
        DB_COMMANDS[a.action](a)
    except tempo_import.Stopped as e:  # its lines say it all
        refused(e)
        return e.code
    except _Stop as e:
        refused(e)
        return e.code
    except NotImported as e:
        refused(f"NOT IMPORTED: {e}")
        return 4
    except StoreError as e:
        refused(f"REFUSED: {e}")
        return 5
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    importing = argv[:1] != ["--no-import"]  # private: for the scripts that never start the import
    if not importing:
        del argv[0]
    try:
        return _run(argv, importing)
    except NotImported as e:
        print(f"NOT IMPORTED: {e}", file=sys.stderr)
        return 4
    except StoreError as e:
        print(f"REFUSED: {_said(e, argv)}", file=sys.stderr)
        return 5


def _said(error, argv):
    """The refusal of a task's command whose write could not get the store's lock in time (AC-4)."""
    cause = error.__cause__
    if argv[:1] != ["db"] and type(cause).__module__ == "sqlite3" \
            and tempo_db._busy(cause):
        return f"the TEMPO database {tempo_db.shown(tempo_db.location()['location'])} is busy"
    return str(error)


def _prepare(a, d, st):
    """What a command reads before its change, from the task as `st` has it: git, `ps`, config and `gh` calls, which no
    transaction may wait for, and reads of other tasks. A command that waited gives the change the Change number of
    `st`, so what came in meanwhile makes it read again."""
    slow = {}
    target = a.stage if a.cmd == "set" else a.to if a.cmd == "log" else None
    if target and sync_due(d, st, target, (a.cmd == "set" and a.mode) or st.get("mode", "FULL")):
        slow["sync"] = start_sync_missing(d, st, target, (a.cmd == "set" and a.mode) or st.get("mode", "FULL"))
    if target in ("QA", "SHIP"):  # as the state will be: a `set` can change what is owed in the same write
        new = {k: v for k in ("lane", "mode", "task_branch", "base_commit") if (v := getattr(a, k, None)) is not None}
        new.update({k: getattr(a, k) == "on" for k in ("critical", "pattern", "fast") if getattr(a, k, None)})
        refusal = qa_review_miss if target == "QA" else ship_qa_miss
        slow["review"] = lane_miss(d, {**st, **new}, target) or refusal(d, {**st, **new})
    if a.cmd == "set" and a.critical:
        slow["left_triage"] = any(not str(x.get("state", "TRIAGE/")).startswith("TRIAGE/") for x in events(d))
    if a.cmd == "pr" and a.action == "refresh":
        todo = [e for e in st["prs"] if e.get("state", "OPEN") not in ("MERGED", "CLOSED")]
        if todo:
            import tempo_ci  # only here: no other command needs gh
            slow["prs"] = tempo_ci.snapshot([(e["checkout"] if e.get("checkout") and Path(e["checkout"]).is_dir() else None,
                                              e["url"]) for e in todo])["prs"]
    if a.cmd == "reviews":
        slow["audit"] = review_audit(d, st, a.head, review_repo(d, a.repo), a.order_check, a.accepts)
        slow["agents"] = started_agents(d)
    if a.cmd == "decide" and a.accept_audit and a.kind:  # autopilot's check-6 accept (orchestrator 4.5.2, #198)
        if a.kind.upper() != "SMALL-ASK" or a.accept_audit != "6" or (a.source or "").strip() != AUTO_ACCEPT_FROM:
            sys.exit(f"tempo_state: autopilot accepts only an AUDIT check 6, as `decide <dir> SMALL-ASK --from "
                     f"\"{AUTO_ACCEPT_FROM}\" --accept-audit 6 --hash <head> --question ... --choice ... --why ...`. "
                     "Every other accept is Jorge's: --accept-audit N --hash H --gate '<his answer>', no KIND.")
        if not all((x or "").strip() for x in (a.question, a.choice, a.why)):
            sys.exit("tempo_state: decide needs --question, --choice and --why")
        if st.get("flow") == "WORKSPACE" or st.get("parent"):
            sys.exit("tempo_state: a workspace AUDIT (orchestrator 6.8), on the parent or on a child's head, is Jorge's "
                     "to accept: raise AUDIT and ask him.")
        repo = review_repo(d, a.repo)
        full = (git(repo, "rev-parse", "--verify", "--quiet", f"{(a.hash or '').strip()}^{{commit}}") or "").strip()
        if not full:
            sys.exit(f"tempo_state: --hash {a.hash!r} is not a commit in {repo}: check 6 is accepted at the head commit")
        # limits.order_check from the config itself: a missing --order-check must not hide a missing order check.
        result, missing, unreviewed, _, classes = review_audit(d, st, full, repo, a.order_check or order_check_on(repo))
        verdict = autopilot_verdict(result, missing, unreviewed, classes)
        if verdict != "ACCEPTABLE":
            sys.exit(f"tempo_state: autopilot does not accept check 6 at {full[:12]}: the review audit is "
                     f"{result}{', ' + verdict if verdict else ''} (orchestrator 4.5.1 AUDIT). Raise AUDIT and ask Jorge.")
        slow["accept"] = full, unreviewed, classes
    return slow


# what of `_prepare` waits for another process, so a change that came in meanwhile makes it run again
_WAITED = ("sync", "prs", "audit", "accept", "drop", "review")


def _sync_miss(d, st, target, mode, slow):
    """What `start_sync_missing` found before the change. ChangedMeanwhile when it was not asked and now would be."""
    if not sync_due(d, st, target, mode):
        return None
    if "sync" not in slow:
        raise ChangedMeanwhile(f"{d}: the task changed")
    return slow["sync"]


def _drop_checks(a, d, st):
    """The exit code of a `drop` that is refused, else None."""
    if not (a.why or "").strip():
        return drop_refusal("no --why")
    if st["status"] == "DONE":
        return drop_refusal("task is DONE")
    if st["status"] == "DROPPED":
        return drop_refusal("already DROPPED")
    if a.expect and st["status"] != a.expect:
        return drop_refusal(f"status changed to {st['status']}")
    kids = {k: c["folder"] for k, c in (st.get("children") or {}).items()
            if c.get("folder") and not archived(c["folder"])}
    waived = set()  # each `session running` guard is Jorge's yes past the one folder it names
    for g in a.guard:
        m = re.match(r"^child (\S+): ", g)
        if (g[m.end():] if m else g).startswith("session running"):
            if not m:
                waived.add(Path(d).resolve())
            elif m.group(1) in kids:
                waived.add(Path(kids[m.group(1)]).resolve())
    if live_session([x for x in [d, *kids.values()] if Path(x).resolve() not in waived]):
        return drop_refusal("guard: session running")
    return None


class _Outcome:
    """What one command's change leaves to do once it is committed."""

    def __init__(self):
        self.code = None  # the exit code of a command that ends at once after its change
        self.write = self.emit = True
        self.pause_line = False
        self.closed = None  # agent ids this command took off the in-flight list
        self.notify_job = None  # ("alert"|"close", wait_seq): the notifier this command starts once the state is saved
        self.note = None  # the limit line `log` prints after the STATE line
        self.extra = {}  # fields the event carries beyond the arguments (the old reason of a revive)
        self.agents = []  # one event per agent: every reader takes an `agent` event as one id with its label and output


def _edit(a, d, st, slow, out):
    """Make the command's change to `st`, inside its transaction: no git, `ps`, config or `gh` call here. Returns the
    exit code of a command that ends at once, else None."""
    if a.cmd == "notified":  # the notifier's record of one send (tempo_notify.py); a wait that moved on drops it
        if (st.get("status") != "WAITING-ON-JORGE" or not st.get("waiting")
                or int(st.get("wait_seq") or 0) != a.seq):
            print("stale")
            out.write, out.emit = False, False
            return 0
        st.setdefault("notified_via", []).append({"at": now(), "seq": a.seq, "step": a.step,
                                                  "channel": a.channel, "result": a.result})
        print("ok")
        return 0
    if a.cmd == "wait" and (a.file or a.clear) and st["status"] == "DROPPED":  # only the revive changes a dropped task
        sys.exit("tempo_state: the task is DROPPED; only Jorge's revive changes it: `set --status RUNNING`")
    if a.cmd == "drop":
        if st.get("waiting") and int(st.get("wait_seq") or 0):
            out.notify_job = ("close", int(st["wait_seq"]))
        dropped = [f for f in st["followups"] if f["status"] == "OPEN"]
        for f in dropped:
            f["status"], f["why"] = "DROPPED", f"task dropped: {a.why}"
        st["dropped"] = {"at": now(), "why": a.why, "by": a.by, "evidence": list(a.evidence), "guards": list(a.guard),
                         "followups": [f["id"] for f in dropped], "children": list(a.child)}
        for k in ("waiting_since", "wait_kind", "notified_via"):
            st.pop(k, None)
        st["waiting"], st["next"], st["agents"], st["status"] = None, None, {}, "DROPPED"
        st["counters"].pop("review_held", None)
        st["counters"].pop("review_open", None)
        out.extra.update(why=a.why)
    elif a.cmd == "set":
        if a.status == "DROPPED":
            sys.exit("tempo_state: DROPPED is written only by `drop --why TEXT`; `set --status RUNNING` revives a dropped task")
        if st["status"] == "DROPPED" and a.status != "RUNNING":
            sys.exit("tempo_state: the task is DROPPED; only Jorge's revive changes it: `set --status RUNNING`")
        if st["status"] == "DROPPED" and a.status == "RUNNING":  # the revive: its follow-ups come back, the record goes
            old = st.pop("dropped", None) or {}
            for f in st["followups"]:
                if f["id"] in old.get("followups", []) and f["status"] == "DROPPED":
                    f["status"] = "OPEN"
                    f.pop("why", None)
            out.extra.update(ev="revive", why=old.get("why"))
        past = st["stage"] != "TRIAGE" or any(e[-3] != "TRIAGE" for e in st["log"]) or slow.get("left_triage")  # `--stage TRIAGE` again does not reopen it
        if a.critical and (a.critical == "on") != bool(st.get("critical")) and past:  # either way: never dropped silently
            if not a.gate:
                sys.exit("critical after triage needs Jorge's gate: pass --gate '<his answer>'")
            st.setdefault("gates", []).append({"at": now(), "stage": st["stage"], "gate": f"critical {a.critical}", "answer": a.gate})
        if st["status"] in ENDED and a.stage and a.stage != "DONE" and a.status is None:  # a set on an ended task tears it down
            sys.exit(f"tempo_state: the task is {st['status']}; reopen it with --status RUNNING --stage {a.stage}")
        if a.flow and (past or st.get("flow") not in ("FEATURE", "BUG")):
            sys.exit(f"tempo_state: --flow is taken only at TRIAGE, of a FEATURE or a BUG task: this one is "
                     f"{st.get('flow')} at {st['stage']}")
        miss = a.stage and _sync_miss(d, st, a.stage, a.mode or st.get("mode", "FULL"), slow)
        if miss:
            sys.exit(miss)
        refused = flow_refuses(st, a.stage)
        if refused:
            sys.exit(refused)
        if a.draft == "on" and (st.get("parent") or st.get("flow") == "WORKSPACE"):
            sys.exit(WORKSPACE_DRAFT)
        if a.base_commit and st.get("flow") == "INV" and a.base_commit != st.get("base_commit"):
            sys.exit(f"tempo_state: flow INV keeps the base commit it was read at ({st.get('base_commit')}): `--from` "
                     "checks its answers against it (tempo_inv.py check), so a new base needs a new investigation "
                     "(orchestrator 13, resume 4.0.1)")
        if ((a.stage == "DONE" or a.status == "DONE") and st.get("status") == "WAITING-ON-JORGE"
                and st.get("waiting") == "pr.md" and st["stage"] != "CI-WAIT"):
            sys.exit("tempo_state: the task waits on Jorge at GATE-PR (pr.md, as TEMPO 0.54.0 or older left a --draft run "
                     "or a HIGH known risk): his words end it. On them (resume step 5) run `wait --clear` first, then "
                     "--stage CI-WAIT or DONE")
        if (a.stage == "DONE" or a.status == "DONE") and not a.leave_open:
            left = [f for f in st["followups"] if f["status"] == "OPEN"]
            if left:
                sys.exit("tempo_state: follow-up(s) still OPEN: " + "; ".join(f"{f['id']}{pr_after(f)}: {f['text']}" for f in left)
                         + ". Do them and `followup done`, drop them with `followup drop --why`, or end the task with --leave-open.")
        if a.pr and (not st["log"] or st["log"][-1][-3] != "SHIP"):  # only a FOLD logs SHIP (3.12): the PR is its record
            st["log"].append([st.get("stage_since") or st["started"], now(), "SHIP", "pr.md", "PASS"])
            st["stage_since"] = now()
        if a.stage and a.stage != st["stage"]:
            st["stage_since"] = now()
        if st["status"] == "DONE" and a.status == "RUNNING":  # reopened for a new change: its CI rounds start over, and
            if st["counters"].get("ci"):  # the count itself goes on, since it numbers the round files
                st["counters"]["ci_base"] = st["counters"]["ci"]
            for e in st["prs"]:
                e.pop("quiet", None)  # what the last watch saw is of the old change
        for k in ("flow", "lane", "stage", "status", "next", "mode", "title", "pr"):
            v = getattr(a, k)
            if v is not None:
                st[k] = v
        if a.pr:  # the main PR is the entry flagged main, whatever order PRs were added in; a new URL (a renamed branch) replaces it
            first, dupe = main_pr(st), find_pr(st, a.pr)
            if not (first and dupe is first):
                if dupe:  # already listed as an extra: it becomes the main one
                    st["prs"].remove(dupe)
                    new = dupe
                    if first:
                        first["main"] = False
                else:
                    new = pr_entry(a.pr, base=(first or {}).get("base") or st["base_branch"], checkout=(first or {}).get("checkout"))
                    if first:
                        st["prs"].remove(first)
                new["main"] = True
                st["prs"].insert(0, new)
            st["pr"] = main_pr(st)["url"]  # the `pr` field holds the entry's URL: `12` and `#12` never replace a full link
        if a.task_branch: st["task_branch"] = a.task_branch
        if a.base_branch: st["base_branch"] = a.base_branch
        if a.pr_base is not None:  # empty: the config's PR base again
            st["pr_base"] = a.pr_base or None
        if a.below is not None: st["below"] = below_entries(a.below)
        if a.base_branch and main_pr(st) and st["base_branch"] != main_pr(st).get("base"):
            main_pr(st)["base"] = st.get("pr_base") or st["base_branch"]
        if a.base_commit: st["base_commit"] = a.base_commit
        if a.review_limit is not None: st["counters"]["review_limit"] = a.review_limit
        if a.review_extensions is not None: st["counters"]["review_extensions"] = a.review_extensions
        if a.ci_limit is not None: st["counters"].update(ci=st["counters"].get("ci", 0), ci_limit=a.ci_limit)
        if a.autopilot: st["autopilot"] = a.autopilot == "on"
        if a.critical: st["critical"] = a.critical == "on"
        if a.pattern: st["pattern"] = a.pattern == "on"
        if a.fast == "off" and st.get("fast") and past and st.get("lane") not in ("M", "L"):
            sys.exit("tempo_state: a task leaves the fast lane for lane M or L: pass --lane M with --fast off (orchestrator 3.1.1 step 7)")
        if a.fast: st["fast"] = a.fast == "on"
        if a.lane in ("M", "L"): st.pop("fast", None)  # only an S lane is fast, whoever raised it
        if a.explain: st["explain"] = a.explain == "on"
        if a.no_sync: st["no_sync"] = True
        if a.draft: st["draft"] = a.draft == "on"
        if a.linked: st["linked"] = a.linked == "on"
        if a.from_task: st["from"] = a.from_task
        if a.stage in BUILT_STAGES and st.get("explain") and (a.mode or st.get("mode", "FULL")) == "FULL":
            sys.exit(f"tempo_state: --explain is pending: raise the stop that carries the explanation (GATE-EXPLAIN, GATE-SPEC or GATE-PLAN, orchestrator 4.4.1) and wait for "
                     f"Jorge's own reply before stage {a.stage}")
        held_back = (a.stage if a.stage in OVERLAP_HELD | {"BUILD"} else "DONE" if a.status == "DONE"
                     else "SHIP" if a.pr else None)  # `--pr` records SHIP in the stage log
        if st.get("overlap") and held_back:
            sys.exit(f"tempo_state: the integrate of {st['overlap']['head']} has not passed: log it before stage "
                     f"{held_back} (orchestrator 3.9.1)")
        if slow.get("review"):
            sys.exit(slow["review"])
        if a.review_hold or a.stage == "DONE" or a.status in ENDED:  # a finished task holds no round
            st["counters"].pop("review_held", None)
            st["counters"].pop("review_open", None)
        if a.status == "DONE" or a.stage == "DONE":
            st["stage"], st["status"] = "DONE", "DONE"
            st["waiting"] = None  # an ended task waits on nothing (an older version's merge wait)
            if a.next is None:
                st["next"] = None  # a finished task has no next action; one given with this command stays
            if any((e.get("state") or "OPEN") == "OPEN" for e in st["prs"]):  # nothing watches it from here on
                print(f"ONTO: /tempo:feature --onto {st['task']} <change>")
        if st["status"] in ENDED:
            if st["agents"]:
                print(f"CLEARED: {len(st['agents'])} agent(s) still listed in flight: {', '.join(v['label'] for v in st['agents'].values())}")
            out.closed = list(st["agents"])
            st["agents"] = {}
    elif a.cmd == "log":
        held_back = next((x for x in (a.stage, a.to) if x in OVERLAP_HELD), "BUILD" if a.to == "BUILD" else None)
        if st.get("overlap") and held_back and not (a.stage == "INTEGRATE" and a.result != "BLOCKED"):
            sys.exit(f"tempo_state: the integrate of {st['overlap']['head']} has not passed: log it before {held_back} "
                     "(orchestrator 3.9.1)")
        if a.stage == "INTEGRATE" and st.get("overlap"):
            if a.result == "FAIL":
                if a.to in OVERLAP_HELD:
                    sys.exit(f"tempo_state: a red integrate does not move on to {a.to} (orchestrator 3.9.1)")
            elif a.result == "PASS":
                why = report_refuses(d, st["overlap"]["head"], a.artifact)
                if why:
                    sys.exit(f"tempo_state: the integrate of {st['overlap']['head']} is still open: {why} "
                             "(orchestrator 3.9.1)")
                del st["overlap"]
        if a.stage != st["stage"]:
            print(f"WARNING: logging {a.stage} while the current stage is {st['stage']}. Its start time is when "
                  f"{st['stage']} began. Run `set --stage {a.stage}` when that stage starts, so its time is its own.",
                  file=sys.stderr)
        if a.stage == "REVIEW" and a.result == "PASS" and int(st.get("flow_rules") or 1) >= 2 and re.fullmatch(r"findings-r\d+\.md", Path(a.artifact).name):
            f = d / Path(a.artifact).name
            if f.is_file() and re.match(r"[-*\s]*FAIL\b", section(f.read_text(encoding="utf-8", errors="replace"), 6)):
                sys.exit(f"tempo_state: {f.name} §6 reads FAIL, so the round did not pass: log it as FAIL and fix what blocks "
                         "(orchestrator 3.10.5). At the hard stop log it as FAIL with `--to QA` (3.10.6.2).")
        prev = st["log"][-1][-4] if st["log"] else st["started"]  # end of the previous entry
        last = st["log"][-1] if st["log"] else None
        if last and len(last) == 5 and last[2] == a.stage and last[3] == a.artifact and st.get("stage_since") == last[1]:
            last[1], last[4] = now(), a.result  # the same stage redid its artifact (an amend): one entry
        else:
            st["log"].append([st.get("stage_since") or prev, now(), a.stage, a.artifact, a.result])
        st["stage_since"] = now()
        name = Path(a.artifact).name
        rnd = re.search(r"-r(\d+)\.md$", a.artifact)

        def done_with(out):
            o = Path(out or "")
            if o.name == name:
                return True
            if a.stage == "EXPLORE" and o.parent.name == "explore":  # context.md merges every scout
                return True
            if a.stage == "REVIEW" and rnd and o.parent.name == "review" and o.name.endswith(f"-r{rnd.group(1)}.md"):
                return True  # the round's findings close its reviewers
            return False
        out.closed = [k for k, v in st["agents"].items() if done_with(v.get("output"))]
        for aid in out.closed:
            st["agents"].pop(aid)  # its output is logged, so it is no longer in flight
        remember_agents(st, out.closed)
        if st["status"] in ENDED and a.to:
            sys.exit(f"tempo_state: the task is {st['status']}; reopen it with `set --status RUNNING --stage {a.to}`")
        st["next"] = a.next  # the caller sets the next step; a stale one never survives a log
        if a.to in BUILT_STAGES and st.get("explain") and st.get("mode", "FULL") == "FULL":
            sys.exit(f"tempo_state: --explain is pending: raise the stop that carries the explanation (GATE-EXPLAIN, GATE-SPEC or GATE-PLAN, orchestrator 4.4.1) and wait for "
                     f"Jorge's own reply before stage {a.to}")
        miss = a.to and _sync_miss(d, st, a.to, st.get("mode", "FULL"), slow)
        if miss:
            sys.exit(miss)
        refused = flow_refuses(st, a.to) or slow.get("review")
        if refused:
            sys.exit(refused)
        if a.to:
            st["stage"] = a.to
        if a.stage == "INTEGRATE" and a.result == "FAIL":
            out.note = void_overlap(d, st)  # after every refusal above: it moves files
        m = re.search(r"findings-r(\d+)\.md$", a.artifact)
        if a.stage == "REVIEW" and m:  # the findings file is the round's record; the counter never lags it
            st["counters"]["review"] = max(st["counters"]["review"], int(m.group(1)))
            st["counters"].pop("review_open", None)
            # A FAIL on fix-introduced findings only still counts; it is kept apart for whoever reads the limit (#201).
            n, fix_only = int(m.group(1)), set(st["counters"].get("review_fix_only") or [])
            art = Path(a.artifact)
            if a.result == "FAIL" and failed_on_fixes_only(art if art.is_absolute() else d / art):
                fix_only.add(n)
            else:
                fix_only.discard(n)  # the same round logged again (an amend) after its findings changed
            if fix_only:
                st["counters"]["review_fix_only"] = sorted(fix_only)
            else:
                st["counters"].pop("review_fix_only", None)  # absent unless a round did: older readers see the keys they know
        m = re.search(r"(^|/)qa-(joint-)?r(\d+)\.md$", a.artifact)
        if m and a.stage in (("JOINT-QA",) if m.group(2) else ("QA", "CI-WAIT")):  # nothing bumps qa (3.11, 6.7): the report counts, a CI round's too (3.12.1)
            c = st["counters"]
            c["qa"] = max(c["qa"], int(m.group(3)))
            if (a.stage in ("QA", "JOINT-QA") and a.result == "FAIL" and c.get("qa_limit") and c["qa"] >= c["qa_limit"]
                    and st.get("flow") not in REPORT_FLOWS):  # a /tempo:qa FAIL is its report, not a loop to stop  # 3.11, 6.7: QA stops at the limit
                out.note = f"LIMIT: qa rounds {c['qa']} of {c['qa_limit']}; raise LOOP-LIMIT"
    elif a.cmd == "bump":
        c = st["counters"]
        if a.hold and a.counter != "review":
            sys.exit("tempo_state: --hold is for the review counter only")
        o = st.get("overlap")
        if o and a.hold:
            sys.exit(f"tempo_state: log the integrate of {o['head']} first: a FAIL gives this review's count back, then "
                     "`bump review --hold` counts the FAIL (orchestrator 3.9.1)")
        if a.counter == "review" and not a.hold and c.pop("review_held", False):  # the round's count was taken already
            c["review_open"] = c["review"]
            if o:
                o["took"] = "held"
            print(f"HELD: review round {c['review']} was counted already; review it")
            out.extra.update(count=c["review"], refused=0)
            out.pause_line = True
            return 0
        if a.counter == "review" and not a.hold and c.get("review_open") == c["review"] and not _round_started(d, c["review"]):
            # the session died after the bump and before the reviewers started: resume runs 3.10.1 again
            print(f"REUSED: review round {c['review']} was counted and never started; review it")
            out.extra.update(count=c["review"], refused=0)
            out.pause_line = True
            return 0
        if a.counter == "review":
            c.pop("review_open", None)
        c[a.counter] = c.get(a.counter, 0) + 1  # a task from before 0.27.0 has no ci key
        code, line = past_limit(c, a.counter)
        if a.counter == "review" and (a.hold or code == 1):  # LOOP-LIMIT (a) or (c), or a fix, runs this round next
            c["review_held"] = True
        elif a.counter == "review" and not code:  # open until its first reviewer starts
            c["review_open"] = c["review"]
        if o and a.counter == "review" and code != 2:  # a red integrate takes this count back
            o["took"] = "new"
        if code:
            if a.counter == "ci" or (a.counter == "review" and code == 2 and not a.hold):
                c[a.counter] -= 1  # no round ran: `ci-limit` or `review-limit <count + 1>` then gives exactly one more
            out.extra.update(count=c[a.counter], refused=code)
            print(line)
            out.pause_line = True
            return code
        out.extra.update(count=c[a.counter], refused=0)
        if a.next:
            st["next"] = a.next.replace("{n}", str(c[a.counter]))
    elif a.cmd == "overlap":
        head = a.head.strip()
        if not re.fullmatch(r"[0-9a-f]{7,40}", head):
            sys.exit(f"tempo_state: overlap --head takes a commit hash, not '{head}'")
        if (st.get("overlap") or {}).get("head") != head:
            out.note = void_overlap(d, st)
            st["overlap"] = {"head": head, "files": overlap_files(d), "took": None}
    elif a.cmd == "wo":
        cur = st["work_orders"].setdefault(a.wo, {})
        if "DONE" in (a.status, cur.get("status")):
            cur["built"] = True  # stays through a later fix; `runs` also counts an order that was only BLOCKED
        for k in ("worktree", "branch", "status", "check"):
            if getattr(a, k): cur[k] = getattr(a, k)
        if a.status in ("ISSUED", "BUILDING") and cur.get("finished"):
            cur.setdefault("runs", []).append([cur["started"], cur["finished"]])  # a fix run after DONE, or one that was BLOCKED
            cur["started"] = now()
        if a.status in ("ISSUED", "BUILDING") and not cur.get("started"):
            cur["started"] = now()
        if a.status in ("DONE", "BLOCKED"):
            cur["finished"] = now()
            nn = re.search(r"\d+$", a.wo)  # its report is in: the builder is no longer in flight
            done = [k for k, v in st["agents"].items() if nn and Path(v.get("output") or "").name == f"report-{nn.group()}.md"]
            for aid in done:
                st["agents"].pop(aid)
            remember_agents(st, done)
            out.closed = done or None
        elif a.status:
            cur.pop("finished", None)
    elif a.cmd == "wait":
        if a.clear:
            if re.fullmatch(r"esc-\d+\.md", Path(st.get("waiting") or "").name) and not answered(d / st["waiting"]):
                sys.exit(f"tempo_state: {st['waiting']} has no answer: write it in its §6 Answer first, then clear the wait "
                         "(orchestrator 4.3)")
            if st.get("waiting") and int(st.get("wait_seq") or 0):
                out.notify_job = ("close", int(st["wait_seq"]))
            for k in ("waiting_since", "wait_kind", "notified_via", "refused"):
                st.pop(k, None)
            st["waiting"], st["status"] = None, "RUNNING"
        elif a.file:
            same = st.get("status") == "WAITING-ON-JORGE" and st.get("waiting") == a.file
            if not same or a.refused:
                # a new question (or the same file asked again after an answer): the fleet tells them apart by it
                st["wait_seq"] = int(st.get("wait_seq") or 0) + 1
                at = os.environ.get("TEMPO_NOTIFY_NOW", "")  # the notifier's test clock stamps the wait too
                st["waiting_since"] = at if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", at) else now()
                st["wait_kind"] = a.kind or (same and st.get("wait_kind")) or ("external" if a.file == "pr.md" and st.get("stage") == "CI-WAIT" else "question")
                st.pop("notified_via", None)  # the history of an earlier question is not this one's
                st.pop("refused", None)
                if a.refused:
                    st["refused"] = a.refused
                out.notify_job = ("alert", st["wait_seq"])
            st["waiting"], st["status"] = a.file, "WAITING-ON-JORGE"
        else:
            sys.exit("tempo_state: wait needs a file or --clear")  # an empty FILE: a bare `wait` returned earlier
    elif a.cmd == "decide" and a.accept_audit and a.kind:  # autopilot's check-6 accept (orchestrator 4.5.2, #198)
        full, unreviewed, classes = slow["accept"]
        st.setdefault("decisions", []).append({"at": now(), "kind": "SMALL-ASK", "question": a.question, "choice": a.choice,
                                               "why": a.why, "from": AUTO_ACCEPT_FROM})
        st.setdefault("audit_accepts", []).append({
            "at": now(), "check": "6", "hash": full, "by": "autopilot", "decision": len(st["decisions"]),
            "gate": "; ".join(f"{classes[p][0]} {p}" for p in unreviewed)})
        (d / "decisions.md").write_text(render_decisions(st), encoding="utf-8")
    elif a.cmd == "decide" and a.accept_audit:
        if not (re.fullmatch(r"[0-9a-f]{7,64}", (a.hash or "").strip()) and (a.gate or "").strip()):
            sys.exit("tempo_state: --accept-audit needs --hash <tree or blob> and --gate '<Jorge's answer>'")
        st.setdefault("audit_accepts", []).append({"at": now(), "check": a.accept_audit, "hash": a.hash.strip(),
                                                   "gate": a.gate})
        (d / "decisions.md").write_text(render_decisions(st), encoding="utf-8")
    elif a.cmd == "decide" and a.supersede:
        m, ds = re.fullmatch(r"D-(\d+)", a.supersede.strip()), st.get("decisions", [])
        if not (m and 1 <= int(m.group(1)) <= len(ds)):
            sys.exit(f"tempo_state: no decision {a.supersede}: decisions.md lists D-1 to D-{len(ds)}")
        if not (a.gate or "").strip():
            sys.exit("tempo_state: --supersede needs --gate '<Jorge's answer>': only his answer overrides a decision")
        ds[int(m.group(1)) - 1]["superseded"] = {"at": now(), "gate": a.gate}
        (d / "decisions.md").write_text(render_decisions(st), encoding="utf-8")
    elif a.cmd == "decide":
        if not (a.kind and a.question is not None and a.choice is not None and a.why is not None):
            sys.exit("tempo_state: decide needs KIND, --question, --choice and --why (or --supersede D-n --gate ANSWER)")
        kind = a.kind.upper()
        asked = re.match(r"(?:esc-\d+|spec|plan)\.md\b", (a.source or "").strip())
        judged = bool(asked) and (d / asked.group(0)).is_file() and (
            asked.group(0).startswith("esc-") or GATE_FILES.get(kind) == asked.group(0))  # another kind may only quote them
        if judged:
            import tempo_asks
            found = tempo_asks.critical(d / asked.group(0))
            if found:
                sys.exit(f"tempo_state: only Jorge answers {asked.group(0)}: {tempo_asks.CRITICAL[found[0]]} ({found[1]}) "
                         f"(orchestrator 4.5.1). Run `wait`, and ask him.")
            other = tempo_asks.not_recommended(d / asked.group(0), a.choice, a.question)
            if other:
                sys.exit(f"tempo_state: only the recommended option is taken without Jorge ({other}) (orchestrator 4.5.1). Name "
                         f"the D-n in --question when the file has more than one, or run `wait` and ask him.")
        elif a.session_pick:
            sys.exit("tempo_state: --session-pick needs --from the esc-N.md, spec.md or plan.md that was answered")
        elif kind in STOP_KINDS:
            sys.exit(f"tempo_state: autopilot does not accept {kind} without its esc file (orchestrator 4.5.1). Write it, name "
                     f"it with --from, and `tempo_asks.py critical` judges whether Jorge must answer.")
        last, c = (st["log"] or [[None] * 3])[-1], st["counters"]
        qa_limit = last[-3] in ("QA", "JOINT-QA") and last[-1] == "FAIL" and c.get("qa_limit") and c["qa"] >= c["qa_limit"]
        refuse = ("a LOOP-LIMIT from QA without its esc file" if not judged and kind == "LOOP-LIMIT" and qa_limit else
                  "the second FIX-CHAIN without its esc file" if not judged and kind == "FIX-CHAIN" and any(
                      x["kind"].upper() == "FIX-CHAIN" for x in st.get("decisions", [])) else
                  "a NEEDS-JORGE question" if "NEEDS-JORGE" in f"{a.question} {a.choice}".upper() else
                  "an option without a recommendation" if not (a.choice.strip() and a.why.strip()) else None)
        if kind == "SMALL-ASK" and (a.source or "").strip() not in SMALL_ASKS:
            sys.exit(f"tempo_state: a SMALL-ASK needs --from naming its section: one of {', '.join(SMALL_ASKS)} "
                     f"(orchestrator 4.5.2; \"{AUTO_ACCEPT_FROM}\" only with --accept-audit 6 --hash <head>). "
                     "Any other stop is its own kind, with its esc file, spec.md or plan.md.")
        if refuse:
            sys.exit(f"tempo_state: autopilot does not accept {refuse} (orchestrator 4.5.1). Write the esc file, "
                     f"run `wait`, and ask Jorge.")
        costly = None if judged else ("a COSTLY decision" if COSTLY_WORD.search(f"{a.question} {a.choice}") else None) or costly_source(d, a.question, a.source, kind)
        if costly:
            sys.exit(f"tempo_state: autopilot does not accept {costly} (orchestrator 4.5.1): the wrong reading costs "
                     "data, access or a contract. Write the esc file of kind COSTLY and name it with --from: `tempo_asks.py critical` judges it.")
        if not a.not_a_source and MISSING_SOURCE.search(f"{a.question} {a.choice}"):
            sys.exit("tempo_state: this reads like a missing source (orchestrator 4.5.1.1). A stand-in for something "
                     "the ticket names is not a decision: raise MISSING-SOURCE and ask Jorge. If the missing thing is "
                     "not a source of truth (a git-ignored local file, a tool), pass --not-a-source \"<why>\".")
        e = {"at": now(), "kind": a.kind, "question": a.question, "choice": a.choice, "why": a.why, "from": a.source}
        if a.session_pick:
            e["by"] = "session"
        if a.instead_of or a.if_wrong:
            if not ((a.instead_of or "").strip() and (a.if_wrong or "").strip()):
                sys.exit("tempo_state: --instead-of and --if-wrong come together: the reading not taken, and what changes if wrong")
            e.update(instead_of=a.instead_of, if_wrong=a.if_wrong)
        st.setdefault("decisions", []).append(e)
        (d / "decisions.md").write_text(render_decisions(st), encoding="utf-8")
    elif a.cmd == "agent":
        if a.action == "start":
            starts = []
            for word in a.id:
                label, sep, aid = word.rpartition("=")
                if sep:  # tempo_prompt.py wrote prompts/<label>.json with the output path beside the prompt
                    try:
                        rec = json.loads((d / "prompts" / f"{label}.json").read_text(encoding="utf-8"))
                        starts.append((aid, rec["label"], rec["output"], rec["prompt"]))
                    except (OSError, ValueError, KeyError):
                        sys.exit(f"tempo_state: agent start: no prompts/{label}.json; write the prompt with tempo_prompt.py, "
                                 "or pass the id alone with --label and --output")
                else:
                    starts.append((aid, a.label, a.output, a.prompt))
            if any(not (label and output) for _, label, output, _ in starts) or (len(starts) > 1 and any("=" not in w for w in a.id)):
                sys.exit("tempo_state: agent start needs --label and --output for one id, or <label>=<id> for each of several")
        for aid, label, output, prompt in starts if a.action == "start" else []:
            hole = [x for x in (label, output) if UNFILLED.search(x)]
            if hole:
                sys.exit(f"tempo_state: agent start: '{hole[0]}' has an unfilled part (a lens, a number). "
                         "Pass the agent's real label and output path, e.g. --label scout-CODE-PATHS "
                         "--output .tempo/T-001/explore/CODE-PATHS.md")
            if label.startswith("reviewer-") and not re.search(r"(?:^|/)review/[^/]+\.md$", output):
                sys.exit(f"tempo_state: agent start: a reviewer's --output is the review file it writes "
                         f"(review/<lens>-r<N>.md, review/order-<NN>.md), not '{output}': the review audit "
                         "(`reviews`, AUDIT check 6) reads it there. The Agent tool's live output file goes "
                         "to `watch --file` (orchestrator 2.7.0)")
            st["agents"][aid] = {"label": label, "output": output, "prompt": prompt, "started": now()}
            out.agents.append({"id": aid, "label": label, "output": output, **({"prompt": prompt} if prompt else {})})
            n = st["counters"].get("review_open")
            if n and re.search(rf"(^|/)(review/[^/]+-r{n}|findings-r{n})\.md$", output):
                st["counters"].pop("review_open")  # the round's first reviewer started
        if a.action == "done":
            for aid in a.id:
                st["agents"].pop(aid, None)
                out.agents.append({"id": aid})
        remember_agents(st, [w.rpartition("=")[2] for w in a.id])
    elif a.cmd == "judge":
        name, colon, subject = a.code.partition(":")
        choices = tempo_say.JUDGES.get(name)
        allowed = (f"the choices of {name}: {', '.join(choices)}" if choices else
                   "the codes and their choices: "
                   + "; ".join(f"{k}: {', '.join(v)}" for k, v in tempo_say.JUDGES.items()))
        refused = (f"no judgement '{name}'" if not choices else
                   f"'{a.code}' is not <name> or <name>:<subject>" if colon and not re.fullmatch(r"[\w@.-]+", subject) else
                   f"'{a.choice}' is no choice of it" if a.choice not in choices else
                   "judge needs --why with the reason" if not (a.why or "").strip() else
                   f"the task is {st['status']}" if st["status"] in ENDED or st["stage"] == "DONE" else None)
        if refused:
            sys.exit(f"tempo_state: {refused}; {allowed}")
        st.setdefault("judgements", {})[a.code] = {"choice": a.choice, "why": a.why, "at": now()}
    elif a.cmd == "child":
        if a.drop:
            # a blocks-start dependent of a stopped child may never have been registered: list it as dropped
            st["children"].setdefault(a.repo, {"folder": None, "stage": None, "status": None, "pr": None})["dropped"] = True
        elif not a.folder:
            sys.exit("tempo_state: child needs --folder, or --drop")
        else:
            st["children"][a.repo] = {"folder": str(Path(a.folder).resolve()), "stage": None, "status": None, "pr": None,
                                      **({"dropped": True} if st["children"].get(a.repo, {}).get("dropped") else {})}
        tracker(d, st)
    elif a.cmd == "pr":
        if a.action == "refresh":
            changed = []
            for e in [e for e in st["prs"] if e.get("state", "OPEN") not in ("MERGED", "CLOSED")]:
                got = slow.get("prs", {}).get(e["url"]) or {"error": "not read (added while this command ran)"}
                old_state = e.get("state", "OPEN")
                if got.get("error"):
                    print(f"UNVERIFIED: {e['url']}: {got['error']}")
                elif got.get("state") in ("MERGED", "CLOSED") and got["state"] != old_state:
                    record_pr(st, e, got["state"])
                    changed.append(e["url"])
                    print(f"REFRESH: {e['url']} {old_state} -> {e['state']}")
                else:
                    print(f"REFRESH: {e['url']} {old_state} (unchanged)")
            if not st["prs"]:
                print("PR: NIL")
            if not changed:
                out.write, out.emit = False, False
                return 0
            for f in st["followups"]:
                if followup_ready(st, f):
                    print(f"READY: {f['id']}{pr_after(f)}: {f['text']}")
            print(state_line(d, st))
            return 0
        if not a.url:
            sys.exit(f"tempo_state: pr {a.action} needs the PR's URL")
        e = find_pr(st, a.url)
        if a.action == "add":
            if not PR_URL.match(a.url.strip()):
                sys.exit(f"tempo_state: pr add needs the PR's full URL (https://github.com/<owner>/<repo>/pull/<n>), got {a.url!r}")
            for u in a.depends_on:
                if not find_pr(st, u):
                    sys.exit(f"tempo_state: --depends-on {u}: not one of the task's PRs; add it first")
            if e:
                if a.base: e["base"] = a.base
                if a.checkout: e["checkout"] = a.checkout
                e["depends_on"] = sorted(set(e["depends_on"]) | {find_pr(st, u)["url"] for u in a.depends_on})
            else:
                e = pr_entry(a.url, base=a.base, checkout=a.checkout, depends_on=[find_pr(st, u)["url"] for u in a.depends_on])
                st["prs"].append(e)
        else:
            if not e:
                sys.exit(f"tempo_state: {a.url} is not one of the task's PRs (`pr list`)")
            if a.action == "quiet":
                try:
                    e["quiet"] = {"at": now(), **json.loads(a.data or "{}")}
                except (ValueError, TypeError) as why:
                    sys.exit(f"tempo_state: pr quiet needs --data with a JSON object: {why}")
            else:
                record_pr(st, e, "MERGED" if a.action == "merged" else "CLOSED")
        print(f"PR: {e['url']}  STATE: {e['state']}  PRS: {len(st['prs'])}")
        for f in st["followups"]:
            if followup_ready(st, f):
                print(f"READY: {f['id']}{pr_after(f)}: {f['text']}")
    elif a.cmd == "followup":
        if a.action == "add":
            if not a.text:
                sys.exit("tempo_state: followup add needs --text")
            urls = []
            for u in a.after:
                e = find_pr(st, u)
                if not e:
                    sys.exit(f"tempo_state: --after {u}: not one of the task's PRs; `pr add` it first")
                urls.append(e["url"])
            f = {"id": f"F-{len(st['followups']) + 1}", "text": a.text, "after": urls, "status": "OPEN"}
            st["followups"].append(f)
        else:
            f = next((x for x in st["followups"] if x["id"] == a.id), None)
            if not f:
                sys.exit(f"tempo_state: no follow-up {a.id!r} (`followup list`)")
            if a.action == "drop":
                if not a.why:
                    sys.exit("tempo_state: followup drop needs --why")
                f["why"] = a.why
            f["status"] = "DONE" if a.action == "done" else "DROPPED"
        print(f"FOLLOWUP: {f['id']}  STATUS: {f['status']}{pr_after(f)}: {f['text']}")
    elif a.cmd == "synced":
        st.setdefault("synced", {})[a.event] = {"at": now(), "result": a.result}
    elif a.cmd == "tracker":
        tracker(d, st); print(f"TRACKER: {d.as_posix()}/tracker.md")
        out.emit = False
        return 0
    elif a.cmd == "reviews":  # --record: the orchestrator keeps the audit for `show` and the dashboard
        result, missing, unreviewed, notes, classes = slow["audit"]
        remember_agents(st, slow["agents"])
        st["review_audit"] = {"at": now(), "head": a.head, "result": result, "missing": missing, "unreviewed": unreviewed}
        print_audit(result, missing, unreviewed, notes, classes)
    return None


def _round_started(d, n):
    """A review round started once a reviewer wrote its file or its findings exist."""
    return (d / f"findings-r{n}.md").exists() or any((d / "review").glob(f"*-r{n}.md"))


def _events(a, st, out):
    state = f"{st['stage']}/{st['status']}"
    if a.cmd == "agent":
        return [{"ev": "agent", "action": a.action, **row, "state": state} for row in out.agents]
    given = {k: v for k, v in vars(a).items() if k not in ("dir", "cmd") and v is not None and v is not False}
    if out.closed is not None:
        given["closed"] = out.closed
    given.update(out.extra)  # `ev` there renames the event (a revive is a `set`)
    if a.cmd == "reviews":  # the dashboard reads the audit from the event too
        given.update({k: st["review_audit"][k] for k in ("result", "missing", "unreviewed")})
    return [{"ev": a.cmd, **given, "state": state}]


def _lists(a, d, st):
    """A command that only reads, and its exit code; None for any other command."""
    if a.cmd == "wait" and a.file is None and not a.clear:  # the reminder: no event
        if not st.get("waiting"):
            print(f"tempo_state: {st['task']} waits on nothing (status {st['status']})", file=sys.stderr)
            return 1
        print(waiting_line(d, st))
        return 0
    if a.cmd == "pr" and a.action == "watches":
        import tempo_fleet  # only here: it knows where each PR's CI files are
        prs = [{"url": u, "checkout": c, "files": str(f)} for u, _, c, f in tempo_fleet.pr_watches(d, st, str(d.parent.parent), over=a.url == "all")]
        print(json.dumps({"prs": prs, "config": [*tempo_procs.config_python(), str(tempo_procs.CONFIG)]}, ensure_ascii=False))
        return 0
    if a.cmd == "pr" and a.action == "list":
        for e in sorted(st["prs"], key=lambda x: not x.get("main")):
            print(f"PR: {e['url']}  MAIN: {'yes' if e.get('main') else 'no'}  REPO: {e.get('repo') or 'NIL'}  NUMBER: {e.get('number')}  BASE: {e.get('base') or 'NIL'}  CHECKOUT: {e.get('checkout') or 'NIL'}"
                  f"  KEY: {e['key']}  STATE: {e['state']}  DEPENDS-ON: {', '.join(e.get('depends_on') or []) or 'NIL'}")
        if not st["prs"]:
            print("PR: NIL")
        return 0
    if a.cmd == "followup" and a.action == "list":
        for f in st["followups"]:
            if not a.ready or followup_ready(st, f):
                print(f"FOLLOWUP: {f['id']}  STATUS: {f['status']}{'  READY' if followup_ready(st, f) else ''}{pr_after(f)}: {f['text']}")
        if not st["followups"]:
            print("FOLLOWUP: NIL")
        return 0
    return None


def _command(a, d):
    """One command on a task that is there: what it reads first, its change in one transaction, and what follows."""
    st = load(d)
    if a.cmd == "pause":
        return clear_pause(d, st) if a.clear else pause_task(d, st)
    listed = _lists(a, d, st)
    if listed is not None:
        return listed
    if a.cmd == "drop":
        refused = _drop_checks(a, d, st)
        if refused is not None:
            return refused
    slow = _prepare(a, d, st)
    if a.cmd == "drop":
        slow["drop"] = True  # the sessions were looked at
    out, logged = _Outcome(), []

    def apply(held):
        migrate(held)  # as `load` gives it, so a state of an older version gets its missing keys with this write
        out.code = _edit(a, d, held, slow, out)
        if not out.write:
            return False
        if held.get("status") in ENDED:
            held.pop("paused", None)
        if out.emit:
            logged.extend(_events(a, held, out))

    printed = io.StringIO()  # what the change prints is shown once it is committed, or with the refusal that ends it
    try:
        with contextlib.redirect_stdout(printed):
            st = _changed(d, apply, logged, number=st.number if any(k in slow for k in _WAITED) else None)
    except SystemExit:
        sys.stdout.write(printed.getvalue())
        raise
    sys.stdout.write(printed.getvalue())
    if out.code is not None:
        if out.pause_line:
            print_pause_line(d, st)
        return out.code
    if out.notify_job:
        start_notifier(d, *out.notify_job)
    if a.cmd == "drop":
        print(f"DROPPED: {d.as_posix()}  WHY: {a.why}")
    print(state_line(d, st))
    if out.note:
        print(out.note)
    if a.cmd in ("set", "drop") and st["status"] in ENDED:
        teardown(d, services_only=False)
    elif a.cmd == "wait" and a.file:
        teardown(d, services_only=True)
        print(waiting_line(d, st))
    if a.cmd in PAUSE_LINE_AFTER:
        print_pause_line(d, st)
    if a.cmd == "reviews" and st["review_audit"]["result"] == "FAIL":
        return 1
    return 0


def _run(argv, importing):
    p = argparse.ArgumentParser(prog="tempo_state.py", description="TEMPO task state")
    sp = p.add_subparsers(dest="cmd", required=True)
    cl = sp.add_parser("claim"); cl.add_argument("dir"); cl.add_argument("--id", dest="key"); cl.add_argument("--more", action="store_true")
    i = sp.add_parser("init"); i.add_argument("dir")
    for a in ("--task", "--title", "--base-branch", "--base-commit"):
        i.add_argument(a, required=True)
    i.add_argument("--flow", required=True, choices=["FEATURE", "BUG", "WORKSPACE", "QA", "INV"])
    i.add_argument("--pr-base", help="this run's PR base, from --base (orchestrator 1.0.5)")
    i.add_argument("--below", action="append", help="<commit>:<branch>:<PR url> of unmerged work the task builds on, from tempo_base.py pick (orchestrator 1.0.9)")
    i.add_argument("--draft", action="store_true", help="open the PR as a draft; it is watched as a draft (orchestrator 1.0.6)")
    i.add_argument("--fast", action="store_true", help="the fast lane (orchestrator 1.0.10)")
    i.add_argument("--keep-lane", action="store_true", help="with --fast: Jorge set lane S himself, so no limit raises it")
    i.add_argument("--from", dest="from_task", help="the investigation task this one builds on (orchestrator 1.0.8)")
    i.add_argument("--brief", help="the brief.md, or its folder, this task was started from")
    i.add_argument("--mode", default="FULL", choices=["FULL", "PLAN-ONLY"])
    i.add_argument("--task-branch"); i.add_argument("--parent")
    i.add_argument("--review-limit", type=int, default=3); i.add_argument("--qa-limit", type=int, default=3)
    i.add_argument("--review-extensions", type=int, default=1); i.add_argument("--autopilot", action="store_true")
    i.add_argument("--explain", action="store_true", help="--explain: stop once before the build (orchestrator 1.0.4, 3.6.1)")
    i.add_argument("--no-sync", action="store_true", help="write nothing to the task's ticket (orchestrator 1.0.12)")
    i.add_argument("--ci-limit", type=int, default=0, help="limits.ci_rounds: CI-WAIT fix rounds (0: the PR is not watched)")
    s_ = sp.add_parser("set"); s_.add_argument("dir")
    s_.add_argument("--lane", choices=["S", "M", "L", "TBD"]); s_.add_argument("--stage", choices=STAGES)
    s_.add_argument("--flow", choices=["FEATURE", "BUG"], help="only at TRIAGE, when the Task Card's Type differs")
    s_.add_argument("--status", choices=STATUSES); s_.add_argument("--next"); s_.add_argument("--mode", choices=["FULL", "PLAN-ONLY"])
    s_.add_argument("--title"); s_.add_argument("--task-branch"); s_.add_argument("--base-commit"); s_.add_argument("--pr")
    s_.add_argument("--base-branch"); s_.add_argument("--pr-base"); s_.add_argument("--below", action="append", help="the SET: line of tempo_base.py below, as it is")
    s_.add_argument("--review-limit", type=int); s_.add_argument("--review-extensions", type=int)
    s_.add_argument("--ci-limit", type=int, help="limits.ci_rounds, for a task started before CI-WAIT existed")
    s_.add_argument("--autopilot", choices=["on", "off"])
    s_.add_argument("--critical", choices=["on", "off"]); s_.add_argument("--pattern", choices=["on", "off"])
    s_.add_argument("--fast", choices=["on", "off"], help="off when the task moves to lane M or L (orchestrator 3.1.1)")
    s_.add_argument("--leave-open", action="store_true", help="with DONE: end the task although a follow-up is still OPEN")
    s_.add_argument("--explain", choices=["on", "off"], help="off once Jorge answered the explanation (orchestrator 3.6.1)")
    s_.add_argument("--review-hold", choices=["off"], help="drop a held review count (Jorge chose to ship at LOOP-LIMIT)")
    s_.add_argument("--gate", help="Jorge's answer to the gate that turned critical on or off after TRIAGE")
    s_.add_argument("--draft", choices=["on", "off"], help="the PR opens or stays a draft (orchestrator 1.0.6)")
    s_.add_argument("--linked", choices=["on", "off"], help="whether the PR and those below it are one GitHub stack; tempo_base.py link sets it")
    s_.add_argument("--no-sync", choices=["on"], help="write nothing more to the task's ticket (orchestrator 1.0.12)")
    s_.add_argument("--from", dest="from_task", help="the investigation task this one builds on (orchestrator 1.0.8)")
    wa = sp.add_parser("watch"); wa.add_argument("dir"); wa.add_argument("--file", required=True, action="append", help="an agent's live output file; repeat it, each with its --agent, to watch several")
    wa.add_argument("--idle", type=float, default=900); wa.add_argument("--poll", type=float, default=30)
    wa.add_argument("--grace", type=float, default=60, help="seconds it stays after the last DONE or GONE")
    wa.add_argument("--agent", action="append", help="the agent id `agent start` listed: DONE when it leaves the in-flight list")
    dc = sp.add_parser("decide"); dc.add_argument("dir"); dc.add_argument("kind", nargs="?")
    for x in ("--question", "--choice", "--why"):
        dc.add_argument(x)
    dc.add_argument("--supersede", metavar="D-n", help="mark this decision superseded by Jorge's answer (--gate)")
    dc.add_argument("--gate", help="with --supersede or --accept-audit: Jorge's answer")
    dc.add_argument("--accept-audit", choices=["3", "4", "6"], help="record an AUDIT mismatch Jorge accepted: 3 QA, 4 repro, 6 reviews")
    dc.add_argument("--hash", help="with --accept-audit: the head's tree (3), the test source hash (4, or its blob when the guard fell back to it) or the head commit (6)")
    dc.add_argument("--repo", help="with SMALL-ASK --accept-audit 6: the repo the head is in (default: the folder that holds .tempo/)")
    dc.add_argument("--order-check", action="store_true", help="with SMALL-ASK --accept-audit 6: limits.order_check is "
                    "true (decide also reads it from the config; either one turns the order check on)")
    dc.add_argument("--from", dest="source")
    dc.add_argument("--not-a-source", help="why a question that mentions something missing is not a source of truth")
    dc.add_argument("--instead-of", help="the reading not taken (assumption form: chosen, instead of, if wrong)")
    dc.add_argument("--session-pick", action="store_true", help="the session that runs the campaign or batch answered, not Jorge")
    dc.add_argument("--if-wrong", help="what changes if the choice turns out wrong")
    l = sp.add_parser("log"); l.add_argument("dir"); l.add_argument("stage", choices=STAGES); l.add_argument("artifact"); l.add_argument("result", choices=RESULTS)
    l.add_argument("--to", choices=[x for x in STAGES if x != "DONE"], help="the next stage, in the same write")
    l.add_argument("--next", help="the exact next step, in the same write (log clears it otherwise)")
    b = sp.add_parser("bump"); b.add_argument("dir"); b.add_argument("counter", choices=["review", "qa", "reissue", "ci"])
    b.add_argument("--hold", action="store_true", help="review: count a round before its fix; the round's own bump takes it")
    b.add_argument("--next", help="the next step, in the same write, when the round counts; {n} is the new count")
    w = sp.add_parser("wo"); w.add_argument("dir"); w.add_argument("wo")
    w.add_argument("--worktree"); w.add_argument("--branch"); w.add_argument("--status", choices=WO_STATUSES)
    w.add_argument("--check", choices=["owed", "no"], help="owed: a sensitive L order that a later order builds on gets review/order-NN.md (orchestrator 3.8)")
    ov = sp.add_parser("overlap"); ov.add_argument("dir"); ov.add_argument("--head", required=True)
    wt = sp.add_parser("wait"); wt.add_argument("dir"); wt.add_argument("file", nargs="?"); wt.add_argument("--clear", action="store_true")
    wt.add_argument("--kind", choices=WAIT_KINDS, help="what the wait is for (default: external at CI-WAIT on pr.md, else question)")
    wt.add_argument("--refused", metavar="WHY", help="the answer does not count, and why: ask the same question again")
    nt = sp.add_parser("notified", help="the notifier records one send (tempo_notify.py only)"); nt.add_argument("dir")
    nt.add_argument("--seq", type=int, required=True); nt.add_argument("--step", required=True)
    nt.add_argument("--channel", required=True); nt.add_argument("--result", required=True)
    ag = sp.add_parser("agent"); ag.add_argument("dir"); ag.add_argument("action", choices=["start", "done"]); ag.add_argument("id", nargs="+", help="agent ids; for start also <label>=<id>, for a prompt tempo_prompt.py wrote")
    ag.add_argument("--label"); ag.add_argument("--output"); ag.add_argument("--prompt")
    jg = sp.add_parser("judge"); jg.add_argument("dir"); jg.add_argument("code"); jg.add_argument("choice"); jg.add_argument("--why")
    ch = sp.add_parser("child"); ch.add_argument("dir"); ch.add_argument("repo"); ch.add_argument("--folder")
    ch.add_argument("--drop", action="store_true", help="mark the child dropped from the plan")
    tr = sp.add_parser("tracker"); tr.add_argument("dir")
    pz = sp.add_parser("pause"); pz.add_argument("dir"); pz.add_argument("--clear", action="store_true")
    pr_ = sp.add_parser("pr"); pr_.add_argument("dir"); pr_.add_argument("action", choices=["add", "merged", "closed", "list", "watches", "quiet", "refresh"])
    pr_.add_argument("url", nargs="?"); pr_.add_argument("--base"); pr_.add_argument("--checkout")
    pr_.add_argument("--depends-on", action="append", default=[], metavar="URL")
    pr_.add_argument("--data", help="for quiet: the JSON of the verdict")
    fu = sp.add_parser("followup"); fu.add_argument("dir"); fu.add_argument("action", choices=["add", "done", "drop", "list"])
    fu.add_argument("id", nargs="?"); fu.add_argument("--text"); fu.add_argument("--after", action="append", default=[], metavar="URL")
    fu.add_argument("--why"); fu.add_argument("--ready", action="store_true")
    sy = sp.add_parser("synced"); sy.add_argument("dir"); sy.add_argument("event", choices=["start", "pr", "merged"])
    sy.add_argument("--result", help="what the sync printed")
    dr = sp.add_parser("drop"); dr.add_argument("dir"); dr.add_argument("--why")
    dr.add_argument("--evidence", action="append", default=[]); dr.add_argument("--guard", action="append", default=[])
    dr.add_argument("--child", action="append", default=[]); dr.add_argument("--by", choices=["sweep", "jorge"], default="jorge")
    dr.add_argument("--expect", metavar="STATUS", help="refuse unless the task has this status now")
    sh = sp.add_parser("show"); sh.add_argument("dir"); sh.add_argument("--json", action="store_true")
    rv = sp.add_parser("reviews"); rv.add_argument("dir"); rv.add_argument("--head", required=True, help="the head the audit checks")
    rv.add_argument("--repo", help="the repo the commits are in (default: the folder that holds .tempo/)")
    rv.add_argument("--order-check", action="store_true", help="limits.order_check is true: orders marked `wo --check owed` owe review/order-NN.md")
    rv.add_argument("--record", action="store_true", help="keep the result with the task (review_audit) and as an event")
    rv.add_argument("--accepts", action="append", default=[], metavar="DIR",
                    help="also pass a head this task folder's decisions.md accepts for check 6 (a workspace child: the workspace task folder)")
    le = sp.add_parser("_lease"); le.add_argument("action", choices=["take", "release"]); le.add_argument("name")
    le.add_argument("--pid", type=int, required=True)
    cl = sp.add_parser("_claims"); cl.add_argument("action", choices=["get", "put"]); cl.add_argument("record")
    cl.add_argument("card", nargs="?")
    dbs = sp.add_parser("db", help="the store: status, import-files, export, load, use and new")
    dbs = dbs.add_subparsers(dest="action", required=True)
    dbs.add_parser("status"); dbs.add_parser("new")
    im = dbs.add_parser("import-files")
    im.add_argument("--dry-run", action="store_true", help="compare and list; change nothing")
    im.add_argument("--skip", action="append", default=[], metavar="<file>", help="keep this old file and import the rest")
    ex = dbs.add_parser("export"); ex.add_argument("file")
    ex.add_argument("--partial", action="store_true", help="save what can still be read of a damaged store")
    dbs.add_parser("load").add_argument("file")
    dbs.add_parser("use").add_argument("--repo", required=True)
    a = p.parse_args(argv)
    if a.cmd == "db":
        return db_command(a)
    if a.cmd == "_lease":  # these two name no task folder and start no import
        return lease_command(a.action, a.name, a.pid)
    if a.cmd == "_claims":
        return claims_command(a.action, a.record, a.card)
    d = Path(a.dir)
    if importing and a.cmd != "watch":
        start_import(d)
    if a.cmd == "claim":
        owner = tempo_procs.find_owner()
        tid, created = (claim_more if a.more and a.key else claim)(d, a.key, owner)
        if not created:
            print(f"EXISTS: {(d / tid).as_posix()}  TASK: {tid}  (resume it, or claim another task on this ticket with --more)"); return 3
        print(f"TASK: {tid}  DIR: {(d / tid).as_posix()}")
        if a.more and a.key:  # a follow-up joins the ticket's ledger, when it has one
            print(f"LEDGER: {tempo_ticket.path(d, a.key).as_posix()}" if tempo_ticket.link(d, a.key, tid)
                  else f"LEDGER: NIL (no ledger for {a.key} yet: tempo_ticket.py init, unless its parent ticket has one: orchestrator 1.6.4.5)")
        return 0
    if a.cmd == "reviews" and not a.record:  # read-only: no event, no write
        result, missing, unreviewed, notes, classes = review_audit(d, load(d), a.head, review_repo(d, a.repo), a.order_check, a.accepts)
        print_audit(result, missing, unreviewed, notes, classes)
        return 1 if result == "FAIL" else 0
    if a.cmd == "watch":  # runs for many minutes: never registers
        ids = a.agent or [None] * len(a.file)
        if len(ids) != len(a.file):
            sys.exit("tempo_state: watch needs one --agent per --file")
        return watch(d, list(zip(a.file, ids)), a.idle, a.poll, a.grace)
    reads = (a.cmd == "show" or (a.cmd in ("pr", "followup") and a.action in ("list", "watches"))
             or (a.cmd == "wait" and a.file is None and not a.clear))
    try:  # marks this session as a TEMPO session for the hooks; a command that only reads does not wait for a busy store
        register(d, tempo_procs.find_owner(), limit=0.2 if reads else None)
    except NotImported:
        raise
    except StoreError:
        if not reads:
            raise
    if a.cmd == "show":
        st = read(d)
        if st is None:
            sys.exit(f"tempo_state: {d} is not a task")
        st = migrate(st)
        if a.json:
            print(json.dumps(st, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render(st))
        return 0
    if a.cmd == "wait" and a.refused is not None:
        a.refused = " ".join("".join(c if c.isprintable() else " " for c in a.refused).split())  # it is printed raw
        if not a.refused or not a.file or a.clear:
            sys.exit("tempo_state: wait --refused needs the file of the question and why its answer does not count")
    if a.cmd == "wait" and a.file == "state.md":  # no such file is written: the task's words are in task.md
        a.file = "task.md"

    if a.cmd == "init":
        if is_task(d):
            sys.exit(f"tempo_state: {d} holds a task already; resume the task instead")
        st = new_state(a.task, a.flow, a.title if a.parent else ticket_title(a.task, a.title), a.base_branch, a.base_commit, a.task_branch, a.mode,
                       a.parent, a.review_limit, a.qa_limit, a.review_extensions, a.autopilot, a.ci_limit)
        st["next"] = f"Run {st['stage']}"
        st["flow_rules"] = FLOW_RULES
        if a.flow in REPORT_FLOWS and (a.parent or a.mode != "FULL" or a.explain or a.draft or a.pr_base or a.from_task or a.brief):
            sys.exit(f"tempo_state: flow {a.flow} reports only: no --parent, --mode PLAN-ONLY, --explain, --draft, --pr-base, --from or --brief")
        if a.flow in REPORT_FLOWS and a.no_sync:
            sys.exit(f"tempo_state: flow {a.flow} reports only: no --no-sync")
        if a.brief:
            brief = Path(a.brief).resolve()
            if brief.is_dir():
                brief = brief / "brief.md"
            if not brief.is_file():
                sys.exit(f"tempo_state: --brief {a.brief}: no such file: {brief}")
            st["brief"] = a.brief = str(brief)
        if a.draft and (a.parent or a.flow == "WORKSPACE"):
            sys.exit(WORKSPACE_DRAFT)
        if a.keep_lane and not a.fast:
            sys.exit("tempo_state: --keep-lane goes with --fast")
        if a.fast and (a.parent or a.flow not in ("FEATURE", "BUG") or a.mode != "FULL"):
            sys.exit("tempo_state: the fast lane is for one feature or bug in one repo: no --parent, --mode PLAN-ONLY or other flow")
        if a.fast: st["fast"] = True
        if a.keep_lane: st["keep_lane"] = True
        if a.explain: st["explain"] = True
        if a.no_sync: st["no_sync"] = True
        if a.pr_base: st["pr_base"] = a.pr_base
        if below_entries(a.below or ()): st["below"] = below_entries(a.below)
        if a.draft: st["draft"] = True
        if a.from_task: st["from"] = a.from_task
        if os.environ.get("TEMPO_FLEET"): st["fleet"] = os.environ["TEMPO_FLEET"]  # a tempo_fleet.py worker: how the fleet finds its task
        if create(d, st, {"ev": "init", **{k: v for k, v in vars(a).items() if k not in ("dir", "cmd") and v is not None
                                           and v is not False}, "state": f"{st['stage']}/{st['status']}"},
                  owner=tempo_procs.find_owner()) is None:
            sys.exit(f"tempo_state: {d} holds a task already; resume the task instead")
        print(state_line(d, st))
        print_pause_line(d, st)
        if importing:
            say_guards_off()
        return 0

    for _ in range(TRIES):
        try:
            code = _command(a, d)
        except ChangedMeanwhile:
            continue
        if importing and not code and (a.cmd == "set" and (a.stage or a.status) or a.cmd == "log" and a.to or a.cmd == "drop"):
            note_runs(d)
        if importing and (a.cmd == "set" and a.stage or a.cmd == "log" and a.to):
            say_guards_off()
        return code
    print(f"REFUSED: {d.as_posix()}: the task changed each time this command read what it needs, {TRIES} times; run it "
          "again", file=sys.stderr)
    return 5


if __name__ == "__main__":
    sys.exit(main())
