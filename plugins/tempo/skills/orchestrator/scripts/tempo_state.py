#!/usr/bin/env python3
"""TEMPO task state: the only writer of .tempo/<task-id>/state.json and state.md.

state.json is the source of truth. state.md is rendered from it after every
change, in the layout of the state template, for Jorge and /tempo:resume.
Every command that changes state also appends one line to events.jsonl, the history tempo_dash.py shows.
A command holds a lock on <task-dir>/.state.lock from its read to its write, so parallel commands never lose a change.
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
            [--pr-base B] [--draft] [--from ID]
                                                 (--pr-base: this run's PR base (`--base`, orchestrator 1.0.5), shown
                                                  in state.md §1; unset, SHIP uses the config's pr.base. --draft: the
                                                  PR opens as a draft and the task never enters CI-WAIT (1.0.6); refused on
                                                  a WORKSPACE flow or with --parent.
                                                  --from: the investigation task this one builds on (1.0.8).
                                                  Flow QA (/tempo:qa) starts at stage QA and flow INV
                                                  (/tempo:investigate) at INVESTIGATE; each moves only to DONE:
                                                  they report and never build, orchestrator 12 and 13.
                                                  Under a tempo_fleet.py worker, $TEMPO_FLEET is kept as `fleet`:
                                                  the fleet finds the worker's task folder by it)
  set       <dir> [--lane L] [--stage S] [--status S] [--next TEXT] [--mode M] [--title T]
            [--task-branch B] [--base-commit H] [--pr URL] [--review-limit N] [--review-extensions N] [--ci-limit N]
            [--autopilot on|off] [--critical on|off [--gate ANSWER]] [--pattern on|off] [--review-hold off]
            [--draft on|off] [--from ID]
            [--explain on|off]                   (on while --explain waits for Jorge's answer: a FULL task cannot
                                                  enter BUILD or a later stage until it is off, orchestrator 3.6.1)
                                                 (DONE clears the agents still listed in flight, and the next
                                                  action unless --next comes with it. --pr logs SHIP when the last
                                                  log entry is not SHIP. Stage DONE and status DONE, FAILED or
                                                  ABORTED tear the task down: every process it started stops, see
                                                  tempo_procs.py. --stage other than DONE on a DONE, FAILED or
                                                  ABORTED task needs --status (RUNNING reopens it). --critical on
                                                  or off past TRIAGE needs --gate with Jorge's answer, which the state
                                                  keeps)
            (a task with no parent enters BUILD, SLICES or REPOS from an earlier stage, in FULL mode, only once
             the ticket sync `start` ran: `tempo_config.py sync start --task <dir>` records it, see `synced`.
             Refused while the config says the request's ticket syncs on start and none is recorded. Orchestrator
             1.9.1)
            (--base-commit is refused on flow INV, whose answers hold at the commit it was read at, orchestrator
             13.3; --draft on is refused on a WORKSPACE flow or a task with a parent, orchestrator 1.0.6)
  drop      <dir> --why T [--evidence E]... [--guard G]... [--child DIR]... [--by sweep|jorge] [--expect STATUS]
                                                 (ends the task as DROPPED, keeping its stage: the drop record `dropped`
                                                  in state.json, the wait and next action cleared, OPEN follow-ups
                                                  DROPPED, a full teardown. Refused with `REFUSED: <reason>` and nothing
                                                  written when there is no --why, the task is DONE or DROPPED, --expect
                                                  differs from its status, or a live Claude session other than the
                                                  caller's lists the folder, unless a --guard starts with `session
                                                  running`. `set --status RUNNING` revives it; `set --status DROPPED`
                                                  is refused)
  pr        <dir> add URL [--base B] [--checkout DIR] [--depends-on URL]... | merged URL | closed URL | list
                                                 (the task's pull requests, in one repo or several: `state.json` `prs`,
                                                  each with repo, number, base branch, the local checkout the CI script
                                                  runs in, depends_on (PRs that must merge first) and state OPEN, MERGED
                                                  or CLOSED. `set --pr URL` still records the main PR, the first entry,
                                                  and `pr` stays its URL. `add` is an upsert by URL; `merged` and
                                                  `closed` record what CI-WAIT saw and print each follow-up that became
                                                  ready. `list` prints one `PR:` line each. Orchestrator 3.12.3)
  pr        <dir> refresh                        (one `gh pr view` per PR not recorded MERGED or CLOSED, plus `gh pr
                                                  checks` for each OPEN one (tempo_ci.py snapshot): records MERGED
                                                  or CLOSED when GitHub says so. Prints
                                                  `REFRESH: <url> <old> -> <new>`, `REFRESH: <url> <state> (unchanged)` or
                                                  `UNVERIFIED: <url>: <gh error>` (the state stays), then each follow-up
                                                  that became ready. Writes nothing when nothing changed. /tempo:cleanup)
  followup  <dir> add --text T [--after URL]... | done F-n | drop F-n --why TEXT | list [--ready]
                                                 (work that waits on a PR merging, such as moving a dependency pin:
                                                  `followups` in state.json, shown in state.md §1. `set --stage DONE`
                                                  and `--status DONE` are refused while one is OPEN, unless
                                                  --leave-open comes with it: the task ends with it named)
  synced    <dir> start|pr|merged [--result TEXT]
                                                 (record that the ticket sync for the event ran, with what it
                                                  printed. tempo_config.py sync --task runs it; shown in state.md §1)
  watch     <dir> --file F [--agent ID] [--idle S] [--poll S]
                                                 (wait on a background agent: prints STALL when F, events.jsonl and
                                                  every tempo_run run of the task were quiet --idle seconds (default
                                                  900), GONE when F is deleted, DONE when `agent done` took ID off the
                                                  in-flight list; then exits 0. Never stops anything)
  decide    <dir> KIND --question Q --choice C --why W [--from FILE] [--not-a-source WHY]
            [--instead-of OTHER --if-wrong COST]
                                                 (record a decision autopilot accepted; writes decisions.md.
                                                  Refuses the stop kinds of orchestrator 4.5.1, LOOP-LIMIT when
                                                  the last log is a QA FAIL at the limit, a second FIX-CHAIN,
                                                  a NEEDS-JORGE question, a blank --choice or --why, a COSTLY
                                                  decision (kind COSTLY, the word in the question or choice, or
                                                  a D-n the --from file marks COSTLY, for a GATE-SPEC or
                                                  GATE-PLAN any COSTLY D-n in spec.md or plan.md, an esc file of kind
                                                  COSTLY), and a question that reads like a missing source unless
                                                  --not-a-source. --instead-of and --if-wrong come together: the
                                                  reading not taken and what changes if the choice is wrong)
  decide    <dir> --supersede D-n --gate ANSWER  (an AUDIT found D-n should have stopped, and Jorge answered that
                                                  stop, or accepted the decision as it is (AUDIT (b)): mark D-n
                                                  superseded by his answer. The line stays, marked)
  decide    <dir> --accept-audit 3|4|6 --hash H --gate ANSWER
                                                 (Jorge accepted an AUDIT mismatch that is not a decision (AUDIT (b)):
                                                  check 3, QA, with H the head's tree; check 4, the repro guard, with
                                                  H the head's test source hash (its blob when the guard fell back to it); check 6, the reviews, with H the head
                                                  commit. A later audit passes that check at that hash only, so a
                                                  new head is checked again)
  decide    <dir> SMALL-ASK --from "3.12 check 6" --accept-audit 6 --hash H --question Q --choice C --why W
            [--repo R] [--order-check]
                                                 (autopilot accepts check 6 at head H, orchestrator 4.5.2: it re-runs
                                                  the review audit and refuses unless it FAILs only on UNREVIEWED
                                                  files that are each ADDS-ONLY or BOOKKEEPING, with no lens
                                                  MISSING (the order check on when --order-check or the config's
                                                  limits.order_check says so); refused on a workspace task, parent
                                                  or child. Then writes the D-n and an A-n that names it)
  reviews   <dir> --head H [--repo R] [--order-check] [--record] [--accepts DIR ...]
                                                 (the review audit, verifier AUDIT check 6: whether every review
                                                  lens the task owes ran, and whether the newest reviewed head
                                                  covers H. Owed lenses come from the lane, pattern, Critical and
                                                  slice flags as they are now (review-rules §2, 2.2): only a FULL
                                                  round with every owed lens clears a debt; NARROW, ci and qa
                                                  rounds owe their own lenses and clear nothing. A lens ran when
                                                  review/<lens>-<round>.md exists and an `agent start` wrote it
                                                  under an agent id this machine's subagent metadata knows, or
                                                  knew: `agent start|done` and `reviews --record` keep each id the
                                                  metadata names in state.json `agents_seen`, so a review outlives
                                                  Claude Code's cleanup of old sessions.
                                                  --order-check: M and L tasks that are not pattern tasks also owe
                                                  review/order-NN.md per order. Prints MISSING: and UNREVIEWED:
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
                                                  unless --record, which keeps the result in state.json
                                                  `review_audit` (the dashboard's chip) and events.jsonl)
  log       <dir> STAGE ARTIFACT PASS|FAIL|BLOCKED [--to STAGE] [--next TEXT]
                                                  (--to and --next move the stage and set the next step in the same
                                                   write, so a crash never leaves the log without its next step;
                                                   --to DONE is refused: `set` ends a task.
                                                   logging findings-rN.md raises the review count to N (a FAIL
                                                   whose every HIGH or MEDIUM not left open is INTRODUCED BY a fix
                                                   still counts, and is kept in `review_fix_only`, which state.md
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
                                                   refused there gives the count back, so `review-limit <old + 1>`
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
                                                   ci counts CI-WAIT fix rounds; past --ci-limit it exits 1 and keeps the count: raise CI-STUCK)
  overlap   <dir> --head H                       (the integrate of H is still running and its review starts beside it,
                                                  orchestrator 3.9.1. Until INTEGRATE is logged PASS with a report whose
                                                  TREE lines all name H (never an integration-docs-* one), `log` of REVIEW,
                                                  QA, SHIP or CI-WAIT, `set --stage` to one of them, BUILD or DONE,
                                                  `log --to BUILD`, `set --pr` and `bump review --hold` are refused.
                                                  A drop, FAILED or ABORTED keeps it for a revive. `log ... INTEGRATE <report> FAIL`
                                                  voids what ran on H: the review and QA files written since move to
                                                  void/<H>/ and the review count is given back. Another head voids
                                                  the open one first; the same head again changes nothing)
  wo        <dir> WO-NN [--worktree P] [--branch B] [--status S]
                                                 (an order issued again after DONE starts a new timed run)
  wait      <dir> ESC-FILE | --clear            (a wait stops the task's services: tempo_procs.py teardown --services-only,
                                                 and prints, last, the line the question to Jorge starts with:
                                                 TEMPO WAITING: <task> <stage> <task dir>/<ESC-FILE>).
                                                 A new wait sets waiting_since and wait_kind (--kind question|external|pause;
                                                 else external for pr.md at CI-WAIT, else question) and starts tempo_notify.py
                                                 alert, detached; --clear removes them and notified_via, and starts close
  notified  <dir> --seq N --step S --channel C --result R
                                                 (tempo_notify.py's record of one send: notified_via and events.jsonl; prints
                                                 `stale` and records nothing when the task no longer waits on seq N)
  wait      <dir>                              (print that line again for the open wait, changing nothing: a reminder
                                                 repeats it. Exit 1 when the task waits on nothing)
  agent     <dir> start ID --label L --output PATH [--prompt FILE]
                                                 (refuses a label or output with an unfilled placeholder)
  agent     <dir> done ID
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
  tracker   <dir>                              (refresh children from their state.json, write tracker.md)
  show      <dir> [--json]
  adopt     <dir>                              (build state.json from a hand-written state.md)
Exit 0 ok, 1 error, 3 claim: the folder exists.
"""
import argparse
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_ticket  # noqa: E402


def teardown(d, services_only):
    """Stop what the task started (orchestrator section 10). Never fails the state change."""
    try:
        lines, bad = tempo_procs.teardown(d, services_only=services_only, quiet=True)
        for line in lines:
            print(line)
        if bad:
            print(f"TEARDOWN: {bad} process(es) could not be stopped; run /tempo:sweep", file=sys.stderr)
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
# Stops autopilot never accepts (orchestrator 4.5.1). decide refuses them, a LOOP-LIMIT while the last log is a QA
# FAIL at the limit, a second FIX-CHAIN, a NEEDS-JORGE question, a blank choice or reason, and a question
# that reads like a source the ticket names could not be opened: a stand-in for it is not a decision.
# The small asks autopilot answers without an esc file (orchestrator 4.5.2): kind SMALL-ASK, --from the section.
SMALL_ASKS = ("1.2.1", "1.2.2", "1.4", "3.8 step 2")
# The one AUDIT mismatch autopilot accepts (#198): check 6 at a head whose unreviewed files are all ADDS-ONLY or
# BOOKKEEPING. Kind SMALL-ASK --from this, always with --accept-audit 6 --hash <head>: decide re-runs the review audit.
AUTO_ACCEPT_FROM = "3.12 check 6"
STOP_KINDS = {"GATE-EXPLAIN", "NO-REPRO", "BEHAVIOUR-CHANGE", "OUT-OF-ORDER-DECISION", "HARD-TO-UNDO", "MISSING-SOURCE", "GATE-PR", "CI-STUCK", "CHILD-STOPPED", "REPRO-TEST", "AUDIT", "ASK", "COSTLY"}
# A decision marked COSTLY (orchestrator 4.5.1, architect SPEC 3.3): a D-n line of the --from file that carries the marker,
# or an esc file whose §2 Kind is COSTLY. Autopilot never takes it: the wrong reading costs data, access or a contract.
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


def migrate(s):
    """A state.json written before several PRs per task: `pr` becomes the first entry of `prs`; `pr` stays the main PR's URL."""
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


def followup_ready(s, f):
    return f["status"] == "OPEN" and all((find_pr(s, u) or {}).get("state") == "MERGED" for u in f.get("after", []))


# The Next actions a task may park on at stage CI-WAIT (and never one with `post QA`, written before its push). Each
# must be continued by `commands/resume.md` 4.2 without loss: add a line here only with its way back there.
CI_WAIT_PARKS_RE = re.compile(r"^(?:CI round \d+:|CI-WAIT: update PR|CI-WAIT: read the PR reviews|CI-WAIT: follow-up F-)"
                              r"|AUDIT answered ->")
PAUSE_LINE_AFTER = ("init", "log", "set", "agent", "wo", "bump", "child")  # the commands a worker steps with


def top_folder(d, st):
    """The folder of the top task above this one, following `parent` (itself with none). A relative `parent` is read
    as given, else from the child's repo root; a parent whose state cannot be read is the top. None on a loop."""
    cur = Path(d).resolve()
    seen = {cur}
    while st.get("parent"):
        par = Path(st["parent"])
        cands = [par] if par.is_absolute() else [par, cur.parent.parent / par]
        cur = next((c for c in cands if (c / "state.json").is_file()), par).resolve()
        if cur in seen:
            return None
        seen.add(cur)
        try:
            st = json.loads((cur / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
    return cur


def own_record(d, st):
    """(key, record) of this task's fleet record, else None. The key is state.json `fleet` (`init` writes it); the
    record counts only when it is this task's (a child's: its top task's), so an old task or a test run never reads
    another worker's record. Any error reads as none."""
    try:
        key = st.get("fleet")
        if not key:
            return None
        rec = json.loads((tempo_procs.HOME_CACHE / "fleet" / f"{key}.json").read_text(encoding="utf-8"))
        own = top_folder(d, st)
        if own is None:
            return None
        if rec.get("task_dir"):
            mine = Path(rec["task_dir"]).resolve() == own
        else:
            mine = own.parent == (Path(rec["cwd"]) / ".tempo").resolve()
        return (key, rec) if mine else None
    except Exception:
        return None


def pause_request(d, st):
    """(key, pause, record) when this task's fleet record asks it to pause, else None."""
    got = own_record(d, st)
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


def live_children(st, path="", seen=None):
    """(name by path as `a/S-1`, folder, state or None) of each child at every level that is not dropped, nor under
    a dropped one; a folder is listed once."""
    seen = set() if seen is None else seen
    out = []
    for name, c in (st.get("children") or {}).items():
        if c.get("dropped") or not c.get("folder"):
            continue
        folder = Path(c["folder"]).resolve()
        if folder in seen:
            continue
        seen.add(folder)
        try:
            cs = json.loads((Path(c["folder"]) / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cs = None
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


def pause_task(d, st, lock):
    why = pause_refusal(d, st)
    if why:
        print(f"tempo_state: pause refused: {why}", file=sys.stderr)
        return 1
    import tempo_fleet
    req, parked = pause_request(d, st), None
    if req:  # read again under the record's lock: a `resume` that withdraws it takes the same lock
        with tempo_fleet.Locked(req[0]):
            parked = pause_request(d, st)
            if parked:
                # forget the last wake: after an answer the task parks for the same id again, and the supervisor
                # would take this park as already woken
                rec = tempo_fleet.load(req[0])
                rec["woke_pause"] = None
                tempo_fleet._save(rec)
                st["paused"] = {"pause": parked[1].get("at"), "at": now(), "by": parked[1].get("by")}
                save(d, st)
    if not parked:
        print(f"NOT PAUSED: the pause was withdrawn; go on. Next action: {st['next']}")
        return 0
    tempo_procs.event(d, ev="pause", state=f"{st['stage']}/{st['status']}")
    if lock:
        lock.close()  # a teardown can take 90 s: never under the lock
    for folder in [d] + [Path(f) for _, f, _ in live_children(st)]:  # a services stop skips RUNNING children
        teardown(folder, services_only=True)
    print(f"PAUSED: {d.as_posix()}  asked by {asked_by(st['paused']['by'])}. Write one line and end your turn")
    return 0


def clear_pause(d, st):
    mark = st.pop("paused", None)
    # every resume runs this, parked or not, so the fleet's message is taken off; a child's never touches the record
    own, kept = None if st.get("parent") else own_record(d, st), False
    if own:
        import tempo_fleet
        kept = tempo_fleet.on_clear(own[0], mark.get("pause") if mark else None)
    if mark:
        save(d, st)
        tempo_procs.event(d, ev="pause", clear=True, state=f"{st['stage']}/{st['status']}")
        print(f"STATE: {d.as_posix()}/state.md  pause mark cleared")
    else:
        print(f"STATE: {d.as_posix()}/state.md  nothing to clear")
    if kept:
        print(f"STATE: the pause stays, since a fleet message brought this turn; `tempo_fleet.py resume {own[0]}` "
              f"lifts it")
    print_pause_line(d, st)
    return 0


def load(d):
    p = Path(d) / "state.json"
    if not p.is_file():
        sys.exit(f"tempo_state: {p} not found. Run `init`, or `adopt` for a task started before v0.3.0.")
    return migrate(json.loads(p.read_text(encoding="utf-8")))


def save(d, s):
    d = Path(d)
    if s.get("status") in ENDED:
        s.pop("paused", None)
    for name, text in (("state.json", json.dumps(s, indent=2, ensure_ascii=False) + "\n"), ("state.md", render(s))):
        tmp = d / f".{name}.{os.getpid()}.tmp"
        tmp.write_text(text, encoding="utf-8")
        tempo_os.replace(tmp, d / name)  # the dashboard reads both while a task runs: never a half-written file


def shown_pr(s):
    """The PR state.md names first: the main one, else the first listed (PRs added before any `set --pr`)."""
    return s.get("pr") or next((e["url"] for e in s.get("prs", [])), None)


def pr_line(e):
    return (f"Pull request (also): {e['url']} | repo {e.get('repo') or 'NIL'} | base {e.get('base') or 'NIL'} | {e.get('state', 'OPEN')}"
            + (f" | depends on {', '.join(e['depends_on'])}" if e.get("depends_on") else ""))


def pr_after(f):
    return f" after {', '.join(f['after'])} merge{'s' if len(f['after']) == 1 else ''}" if f.get("after") else ""


def render(s):
    L = [f"# Task State: {s['task']}",
         f"Flow: {s['flow']} · Lane: {s.get('lane') or 'TBD'} · Mode: {s.get('mode', 'FULL')}"
         f"{' · Autopilot: ON' if s.get('autopilot') else ''}{' · Critical' if s.get('critical') else ''}"
         f"{' · Pattern' if s.get('pattern') else ''}{' · Explain: PENDING' if s.get('explain') else ''} · Owner: orchestrator",
         "Rendered by tempo_state.py from state.json. Do not edit.", ""]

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
      + (["Draft PR: yes (no CI-WAIT; GATE-PR waits on Jorge)"] if s.get("draft") else [])
      + ([f"From: {s['from']}"] if s.get("from") else [])
      + ([f"Pull request: {shown_pr(s)}"] if shown_pr(s) else [])
      + [pr_line(e) for e in s.get("prs", []) if e["url"] != shown_pr(s)]
      + [f"Follow-up {f['id']} [{f['status']}]{pr_after(f)}: {f['text']}" + (f" (dropped: {f['why']})" if f.get("why") else "") for f in s.get("followups", [])]
      + ([("Ticket sync: " + ", ".join(f"{k} at {v['at']}" for k, v in s["synced"].items()))] if s.get("synced") else []))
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
            ([f"CI rounds: {c.get('ci', 0)} of {c['ci_limit']}"] if c.get("ci_limit") else []) +
            ([audit_line(s["review_audit"])] if s.get("review_audit") else []))
    section(5, "Work orders", [wo_line(k, v) for k, v in sorted(s["work_orders"].items())])
    section(6, "Waiting on Jorge", [s["waiting"]] if s.get("waiting") else [])
    section(7, "Next action", [s["next"]] if s.get("next") else [])
    section(8, "Agents in flight", [f"{k} | {v['label']} | {v['output']} | {v.get('prompt') or 'NIL'} | started {v['started']}"
                                    for k, v in s["agents"].items()])
    section(9, "Child tasks", [f"{k} | {v['folder']} | {'DROPPED' if v.get('dropped') else v.get('stage') or 'TBD'} | {v.get('status') or 'TBD'} | {v.get('pr') or 'NIL'}"
                               + child_time(v) for k, v in s["children"].items()])
    return "\n".join(L).rstrip() + "\n"


def start_sync_missing(d, st, target, mode):
    """The refusal when a task with no parent moves from a stage before the build into BUILD, SLICES or REPOS
    while its ticket's start sync is due and not recorded (orchestrator 1.9.1); else None. A task coming back
    from DONE or a later stage is not checked: it built before, and a start sync now would move its ticket back."""
    if (target not in START_STAGES or st.get("parent") or mode != "FULL" or st["stage"] in BUILT_STAGES
            or st["stage"] == "DONE" or "start" in (st.get("synced") or {})):
        return None
    d = Path(d).resolve()
    root = d.parent.parent  # the task folder is <repo or workspace>/.tempo/<task-id>
    if d.parent.name != ".tempo":
        return None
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


def draft_refuses(st, draft_arg):
    """The refusal when a draft run would enter CI-WAIT (orchestrator 1.0.6: it ends at GATE-PR); else None."""
    on = st.get("draft") if draft_arg is None else draft_arg == "on"
    if not on:
        return None
    return ("tempo_state: this run's PR is a draft (--draft): it skips CI-WAIT and waits at GATE-PR (orchestrator 1.0.6, "
            "3.10.6.1.1). Turn it off with `set --draft off` once Jorge marks the PR ready")


def child_time(v):
    if not v.get("started"):
        return ""
    end = v.get("ended") or now()
    m = minutes(v["started"], end)
    return f" | {v['started'][11:]} → {end[11:]} ({m} min{'' if v.get('status') == 'DONE' else ' so far'})" if m is not None else ""


def render_decisions(s):
    L = [f"# Autopilot decisions: {s['task']}",
         "Rendered by tempo_state.py from state.json. Do not edit. Each line is a stop TEMPO answered with its own",
         "recommendation instead of asking Jorge. Review them at the pull request.", "",
         "## 1 Decisions"]
    L.extend(f"- D-{n} | {e['at']} | {e['kind']} | {e['question']} | Chose: {e['choice']}"
             + (f" | Instead of: {e['instead_of']} | If wrong: {e['if_wrong']}" if e.get("instead_of") else "")
             + f" | Why: {e['why']}"
             + (f" | From: {e['from']}" if e.get("from") else "")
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
    rows = ["# Tracker " + s["task"], "", f"Generated {now()} by tempo_state.py from each child's state.json. Do not edit.", "",
            "| Repo or slice | Stage | Status | Pull request | Next action |", "|---|---|---|---|---|"]
    for repo, ch in s["children"].items():
        f = Path(ch["folder"] or "") / "state.json"
        if not ch["folder"]:
            cs = None  # dropped before it was registered
        elif f.is_file():
            cs = json.loads(f.read_text(encoding="utf-8"))
        elif (Path(ch["folder"]) / "state.md").is_file():
            cs = adopt(ch["folder"])  # task from before 0.3.0: read its state.md, write nothing
        else:
            cs = None
        if cs:
            ends = [e[-4] for e in cs.get("log", []) if len(e) == 5]
            ch.update(stage=cs["stage"], status=cs["status"], pr=cs.get("pr"), next=cs.get("next"),
                      started=cs.get("started"), ended=(ends[-1] if ends and cs["status"] == "DONE" else None))
        rows.append(f"| {repo} | {'DROPPED' if ch.get('dropped') else ch.get('stage') or 'NOT STARTED'} | {ch.get('status') or '-'} | {ch.get('pr') or '-'} | {ch.get('next') or '-'} |")
    (Path(d) / "tracker.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


def adopt(d):
    text = (Path(d) / "state.md").read_text(encoding="utf-8")
    def grab(pat, default=None):
        m = re.search(pat, text, re.M)
        return m.group(1).strip() if m else default
    s = new_state(task=grab(r"^TASK STATE\s+(\S+)", Path(d).name), flow=grab(r"^FLOW:\s*(\S+)", "FEATURE"),
                  title=grab(r"^1\.1\s+(.*?)\.?$", "Task"), base_branch=grab(r"Base branch:\s*(\S+) at", "NIL"),
                  base_commit=grab(r"Base branch:\s*\S+ at\s*([0-9a-f]+)", "NIL"))
    s["started"] = grab(r"Started:\s*(.*?)\.?$", now())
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
    """The newest mtime among the agent's output file, the task's events.jsonl and its runs; now while a run is live."""
    times = [os.path.getmtime(path)]
    ev = Path(d) / "events.jsonl"
    if ev.is_file():
        times.append(ev.stat().st_mtime)
        for line in ev.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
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


def watch(d, items, idle, poll):
    """Watch one or more (live output file, agent id or None) until one stalls or every one has ended."""
    start, seen, left = time.time(), set(), list(items)
    while True:
        try:
            flight = json.loads((Path(d) / "state.json").read_text(encoding="utf-8")).get("agents", {})
        except (OSError, ValueError):
            flight = None  # unreadable for a moment: nobody is done
        waits = []
        for item in list(left):
            path, agent = item
            if agent and flight is not None:  # done once the state took the id it saw in flight off the list
                if agent in flight:
                    seen.add(agent)
                elif agent in seen:
                    print(f"DONE: {path}", flush=True)
                    left.remove(item)
                    continue
            try:
                last = max(activity(d, path), start)
            except FileNotFoundError:  # only the output file's getmtime raises it
                print(f"GONE: {path}", flush=True)
                left.remove(item)
                continue
            quiet = time.time() - last
            if quiet >= idle:
                print(f"STALL: {path} unchanged for {int(quiet)}s and no test run active")
                rest = [p for p, _ in left if p != path]
                if rest:
                    print(f"UNWATCHED: {' '.join(rest)}  (start a new watcher for them)")
                return 0
            waits.append(idle - quiet)
        if not left:
            return 0
        time.sleep(min(poll, max(0.1, min(waits))))


def fix_only_note(c):
    """` (<n> failed only on fix-introduced findings)` when review rounds did, else '' (#201). The rounds still count."""
    n = len(c.get("review_fix_only") or [])  # a task from before 0.46.7 lacks the key
    return f" ({n} failed only on fix-introduced findings)" if n else ""


def failed_on_fixes_only(path):
    """True when every finding a FAIL findings file fails on (a §2 HIGH or MEDIUM not left open in §5) is marked
    INTRODUCED BY the last round's fix (verifier 6.1): the round failed on the fix, not on the design (#201)."""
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
        return (1, f"LIMIT: ci rounds {c['ci']} of {lim}; raise CI-STUCK") if lim and c["ci"] > lim else (0, None)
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


# The review audit (`reviews`, verifier AUDIT check 6). Lens files are review/<lens>-<round>.md, lowercase.
FULL_LENSES = {"QUICK": ["correctness"], "STANDARD": ["correctness", "spec"], "DEEP": ["correctness", "security", "spec"],
               "SLICE": ["correctness"]}
LANE_DEPTH = {"S": "QUICK", "M": "STANDARD", "L": "DEEP"}
LENSES = ("correctness", "security", "spec")
ROUND_FILE = re.compile(r"^findings-(?:r(\d+)|ci-(\d+)-review|qa-(\d+))\.md$")
DIFF_LINE = re.compile(r"^\s*-\s*Diff:\s*`?([0-9a-fA-F]{4,64})`?\s*\.\.\.?\s*`?([0-9a-fA-F]{4,64})`?", re.M)
NO_CODE = re.compile(r"(\.(md|markdown|txt|rst|png|jpe?g|gif|svg|webp)$|(^|/)LICENSE[^/]*$)", re.IGNORECASE)
# Not production code: test files (tempo_config.py TEST_GLOBS), what a test folder holds (helpers, fixtures,
# snapshots) and CI configuration. A CI round whose fix diff touches only these runs no review (orchestrator 3.12.1 step 5).
NOT_PRODUCTION = re.compile(
    r"((^|/)[^/]*(_test\.[^/]+|\.test\.[^/]+|\.spec\.[^/]+|Test\.(java|kt))$|(^|/)test_[^/]*\.py$"
    r"|(^|/)(test|tests|__tests__|spec|integration_test|testdata|fixtures|__fixtures__|__snapshots__)/"
    r"|^\.github/workflows/|^\.circleci/|^\.buildkite/|^\.gitlab-ci\.ya?ml$|^\.travis\.ya?ml$"
    r"|^azure-pipelines\.ya?ml$|^bitbucket-pipelines\.ya?ml$|(^|/)Jenkinsfile$)")
# Where Claude Code keeps subagent metadata: the session's own config dir, which CLAUDE_CONFIG_DIR may move (#284).
SUBAGENTS = os.environ.get("TEMPO_SUBAGENTS") or str(
    Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects")


def section(text, n):
    """The body of the `## <n> ...` section of a document, or ''."""
    m = re.search(rf"^##\s+{n}\s+.*?$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def depth_of(d, st):
    if re.search(r"-s\d+$", Path(d).name) and st.get("parent"):
        return "SLICE"  # a slice of a split task (orchestrator 9.3): the parent's review runs the other lenses
    if st.get("pattern"):
        return "QUICK"
    return LANE_DEPTH.get(st.get("lane") or "", "STANDARD")


def owed_full(d, st):
    depth = depth_of(d, st)
    owed = list(FULL_LENSES[depth])
    if st.get("critical") and depth != "SLICE" and "security" not in owed:  # review-rules 2.2
        owed.insert(1, "security")
    return depth, owed


def known_agent(aid, cache={}):
    """True when the subagent metadata Claude Code keeps on this machine names this agent id; None when this machine
    keeps none at all (nothing to check against). Claude Code deletes old sessions' transcripts and metadata (about
    30 days by default), so an id this check saw once is kept in state.json `agents_seen` (remember_agents) and
    counts as known after the cleanup."""
    if "all" not in cache:
        import glob
        cache["all"] = {Path(f).name[6:-10] for f in glob.glob(os.path.join(SUBAGENTS, "*", "*", "subagents", "agent-*.meta.json"))}
    if not cache["all"]:
        return None
    return str(aid) in cache["all"]


def remember_agents(st, ids):
    """Keep in state.json `agents_seen` each id the subagent metadata names now (agent start and done, and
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
    try:
        lines = (Path(d) / "events.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for x in lines:
        try:
            e = json.loads(x)
        except ValueError:
            continue
        if e.get("ev") == "agent" and e.get("action") == "start" and e.get("id"):
            out.append(str(e["id"]))
    return out


def git(repo, *args):
    import subprocess
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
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


# How a file changed since the newest reviewed head (verifier AUDIT check 6, #198). Only the first two let autopilot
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
            if c.resolve() in seen or not (c / "state.json").is_file():
                continue
            other = json.loads((c / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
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
    try:
        lines = (d / "events.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for x in lines:
        try:
            e = json.loads(x)
        except ValueError:
            continue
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
    if not full:
        missing.append(f"r1 {' '.join(owed)} (no FULL review round)")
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
        want = list(owed) if kind == "FULL" else ["correctness"]
        if kind == "NARROW" and tag.startswith("r"):  # review-rules 2.1.1: plus each lens with a confirmed finding last round
            prev = d / f"findings-r{int(tag[1:]) - 1}.md"
            if prev.is_file():
                for lens in re.findall(r"^###\s+F-\d+:.*?Lens:\s*([A-Za-z-]+)", section(prev.read_text(encoding="utf-8", errors="replace"), 2), re.M):
                    if lens.lower() in LENSES and lens.lower() not in want:
                        want.append(lens.lower())
        listed = re.search(r"^\s*-\s*Lenses:\s*(.*)$", section(text, 1), re.M)
        for lens in re.findall(r"[A-Za-z]+", listed.group(1)) if listed else []:
            if lens.lower() in LENSES and lens.lower() not in want:
                want.append(lens.lower())  # a lens the findings name was reviewed: its file has to exist
        for lens in want:
            why = ran(f"{lens}-{tag}")
            if why:
                missing.append(f"{tag} {lens} ({why})")
    if order_check and depth in ("STANDARD", "DEEP") and not st.get("pattern"):
        for wo in sorted(st.get("work_orders") or {}):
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

        def commit(ref):
            return (git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") or "").strip()

        now_base = commit(st.get("base_commit")) if st.get("base_commit") not in (None, "", "NIL") else ""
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
                mb = (git(repo, "merge-base", full_head, ref) or "").strip() if commit(ref) else ""
                if mb and mb != full_head and (not now_base or (mb != now_base and ancestor(now_base, mb))):
                    now_base = mb
            # The round's own base is where its head left the base line, whatever its Diff line names.
            if now_base:
                rbase = (git(repo, "merge-base", rhead, now_base) or "").strip() or rbase
        now_base = now_base or rbase
        paths = [p for p in (git(repo, "diff", "--name-only", rhead, full_head) or "").splitlines() if p]
        moved = [p for p in paths if not (rbase and changes(repo, rbase, rhead, p) == changes(repo, now_base, full_head, p)
                                          and carried(repo, rbase, rhead, now_base, full_head, p) is not False)]
        code = [p for p in moved if not NO_CODE.search(p)]
        if code:
            try:
                bars = tempo_procs.cfg(repo, "bars", "--paths", *code)
                if bars.startswith("BARS: NONE"):
                    code = []
            except Exception:
                notes.append("doc-only test by file type only (tempo_config.py bars did not run)")
        ci = sorted(int(m.group(1)) for f in d.glob("findings-ci-*.md") if (m := re.match(r"^findings-ci-(\d+)\.md$", f.name)))
        if code and ci:  # a CI round reviews only a fix diff that touches production code (orchestrator 3.12.1 step 5)
            skipped = [p for p in code if NOT_PRODUCTION.search(p)]
            code = [p for p in code if not NOT_PRODUCTION.search(p)]
            if skipped:
                notes.append(f"not production code, changed in CI rounds ({', '.join(f'ci{n}' for n in ci)}) that owe no review: {' '.join(skipped)}")
        if code:
            unreviewed = code
            notes.append(f"newest reviewed head: {rhead[:12]} ({tag})")
            classes = {p: resolution_class(repo, p, rbase, rhead, now_base, full_head) for p in code}
    result = "FAIL" if missing or unreviewed else "OK"
    if result == "FAIL":
        for src, sst in accept_sources(d, st, accepts_from):
            acc = [n for n, e in enumerate(sst.get("audit_accepts") or [], 1)
                   if e.get("check") == "6" and full_head.startswith(str(e.get("hash")).lower())]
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


def orphaned(folder):
    """A folder a claim left without a state.json, whose claiming Claude session no longer runs (#131).
    Owner 0 (no session found) or an unreadable .claim never counts: that start may still be going."""
    if (folder / "state.json").exists() or (folder / "state.md").exists():
        return False
    try:
        owner = int(json.loads((folder / ".claim").read_text(encoding="utf-8")).get("owner") or 0)
    except (OSError, ValueError, AttributeError):
        return False
    return owner > 0 and not tempo_procs.alive(owner)


def claim(root, key=None, owner=0):
    """Reserve <root>/<id>/ with an atomic mkdir. Returns (id, created).

    Two sessions that scan .tempo/ at the same moment both see T-004 as free; only one
    mkdir of T-004 succeeds, and the other moves on to T-005. Folders with any T-NNN
    prefix (a T-003-s1 slice, a T-002-wo-01 worktree) count as taken, so no old id comes back.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    note = json.dumps({"claimed": now(), "pid": os.getpid(), "owner": owner}) + "\n"
    if key:
        # One lock over check, takeover, mkdir and the .claim write: two starts that both see an orphan would
        # otherwise each move the other's fresh folder aside and both print TASK (#131).
        with open(root / ".claim.lock", "a+", encoding="utf-8") as held:
            tempo_os.lock(held)
            try:
                (root / key).mkdir()
            except FileExistsError:
                # An earlier start stopped before `init` and its session is gone: move its folder aside, claim again.
                aside = root / f".{key}.orphan-{os.getpid()}"
                try:
                    if not orphaned(root / key):
                        return key, False
                    (root / key).rename(aside)
                    (root / key).mkdir()
                except OSError:
                    return key, False
                shutil.rmtree(aside, ignore_errors=True)
            (root / key / ".claim").write_text(note, encoding="utf-8")
        return key, True
    used = [int(m.group(1)) for e in root.iterdir() if (m := LOCAL_ID.match(e.name))]
    n = max(used, default=0)
    while True:
        n += 1
        tid = f"T-{n:03d}"
        try:
            (root / tid).mkdir()
        except FileExistsError:
            continue
        (root / tid / ".claim").write_text(note, encoding="utf-8")
        return tid, True


def claim_more(root, key, owner=0):
    """Another task on a ticket that already has one (#162): KEY-2, KEY-3 ... The first free suffix, claimed atomically.
    Returns (id, created). Only a folder KEY that holds a state counts as a task to follow; one a live session is
    still starting (no state) stays an EXISTS."""
    first, created = claim(root, key, owner)
    if created or not (Path(root) / key / "state.json").exists():
        return first, created
    n = 2
    while True:
        tid, created = claim(root, f"{key}-{n}", owner)
        if created:
            return tid, True
        if not (Path(root) / tid / "state.json").exists():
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


def drop_refusal(why, lock=None):
    print(f"REFUSED: {why}", file=sys.stderr)
    if lock:
        lock.close()  # a refusal writes nothing and frees the lock at once
    return 1


def live_session(folders):
    """True when a live Claude session other than the caller's own lists one of the task folders `folders`
    (tempo_procs.register): the check `drop` repeats under the state lock, on the task and its child folders."""
    if not folders or not tempo_procs.SESSIONS.exists():
        return False
    table = tempo_procs.snapshot()
    me, here = tempo_procs.find_owner(table), {Path(x).resolve() for x in folders}
    for f in tempo_procs.SESSIONS.glob("*.json"):
        if not f.stem.isdigit() or int(f.stem) == me or not tempo_procs.is_claude(int(f.stem), table):
            continue
        try:
            if any(Path(x).resolve() in here for x in json.loads(f.read_text(encoding="utf-8"))):
                return True
        except (OSError, ValueError, TypeError):
            continue
    return False


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_state.py", description="TEMPO task state")
    sp = p.add_subparsers(dest="cmd", required=True)
    cl = sp.add_parser("claim"); cl.add_argument("dir"); cl.add_argument("--id", dest="key"); cl.add_argument("--more", action="store_true")
    i = sp.add_parser("init"); i.add_argument("dir")
    for a in ("--task", "--title", "--base-branch", "--base-commit"):
        i.add_argument(a, required=True)
    i.add_argument("--flow", required=True, choices=["FEATURE", "BUG", "WORKSPACE", "QA", "INV"])
    i.add_argument("--pr-base", help="this run's PR base, from --base (orchestrator 1.0.5)")
    i.add_argument("--draft", action="store_true", help="open the PR as a draft and skip CI-WAIT (orchestrator 1.0.6)")
    i.add_argument("--from", dest="from_task", help="the investigation task this one builds on (orchestrator 1.0.8)")
    i.add_argument("--mode", default="FULL", choices=["FULL", "PLAN-ONLY"])
    i.add_argument("--task-branch"); i.add_argument("--parent")
    i.add_argument("--review-limit", type=int, default=3); i.add_argument("--qa-limit", type=int, default=3)
    i.add_argument("--review-extensions", type=int, default=1); i.add_argument("--autopilot", action="store_true")
    i.add_argument("--explain", action="store_true", help="--explain: stop once before the build (orchestrator 1.0.4, 3.6.1)")
    i.add_argument("--ci-limit", type=int, default=0, help="limits.ci_rounds: CI-WAIT fix rounds (0: the task never waits on CI)")
    s_ = sp.add_parser("set"); s_.add_argument("dir")
    s_.add_argument("--lane", choices=["S", "M", "L", "TBD"]); s_.add_argument("--stage", choices=STAGES)
    s_.add_argument("--status", choices=STATUSES); s_.add_argument("--next"); s_.add_argument("--mode", choices=["FULL", "PLAN-ONLY"])
    s_.add_argument("--title"); s_.add_argument("--task-branch"); s_.add_argument("--base-commit"); s_.add_argument("--pr")
    s_.add_argument("--review-limit", type=int); s_.add_argument("--review-extensions", type=int)
    s_.add_argument("--ci-limit", type=int, help="limits.ci_rounds, for a task started before CI-WAIT existed")
    s_.add_argument("--autopilot", choices=["on", "off"])
    s_.add_argument("--critical", choices=["on", "off"]); s_.add_argument("--pattern", choices=["on", "off"])
    s_.add_argument("--leave-open", action="store_true", help="with DONE: end the task although a follow-up is still OPEN")
    s_.add_argument("--explain", choices=["on", "off"], help="off once Jorge answered the explanation (orchestrator 3.6.1)")
    s_.add_argument("--review-hold", choices=["off"], help="drop a held review count (Jorge chose to ship at LOOP-LIMIT)")
    s_.add_argument("--gate", help="Jorge's answer to the gate that turned critical on or off after TRIAGE")
    s_.add_argument("--draft", choices=["on", "off"], help="the PR opens or stays a draft; no CI-WAIT while on (orchestrator 1.0.6)")
    s_.add_argument("--from", dest="from_task", help="the investigation task this one builds on (orchestrator 1.0.8)")
    wa = sp.add_parser("watch"); wa.add_argument("dir"); wa.add_argument("--file", required=True, action="append", help="an agent's live output file; repeat it, each with its --agent, to watch several")
    wa.add_argument("--idle", type=float, default=900); wa.add_argument("--poll", type=float, default=30)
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
    dc.add_argument("--if-wrong", help="what changes if the choice turns out wrong")
    l = sp.add_parser("log"); l.add_argument("dir"); l.add_argument("stage", choices=STAGES); l.add_argument("artifact"); l.add_argument("result", choices=RESULTS)
    l.add_argument("--to", choices=[x for x in STAGES if x != "DONE"], help="the next stage, in the same write")
    l.add_argument("--next", help="the exact next step, in the same write (log clears it otherwise)")
    b = sp.add_parser("bump"); b.add_argument("dir"); b.add_argument("counter", choices=["review", "qa", "reissue", "ci"])
    b.add_argument("--hold", action="store_true", help="review: count a round before its fix; the round's own bump takes it")
    b.add_argument("--next", help="the next step, in the same write, when the round counts; {n} is the new count")
    w = sp.add_parser("wo"); w.add_argument("dir"); w.add_argument("wo")
    w.add_argument("--worktree"); w.add_argument("--branch"); w.add_argument("--status", choices=WO_STATUSES)
    ov = sp.add_parser("overlap"); ov.add_argument("dir"); ov.add_argument("--head", required=True)
    wt = sp.add_parser("wait"); wt.add_argument("dir"); wt.add_argument("file", nargs="?"); wt.add_argument("--clear", action="store_true")
    wt.add_argument("--kind", choices=WAIT_KINDS, help="what the wait is for (default: external at CI-WAIT on pr.md, else question)")
    nt = sp.add_parser("notified", help="the notifier records one send (tempo_notify.py only)"); nt.add_argument("dir")
    nt.add_argument("--seq", type=int, required=True); nt.add_argument("--step", required=True)
    nt.add_argument("--channel", required=True); nt.add_argument("--result", required=True)
    ag = sp.add_parser("agent"); ag.add_argument("dir"); ag.add_argument("action", choices=["start", "done"]); ag.add_argument("id", nargs="+", help="agent ids; for start also <label>=<id>, for a prompt tempo_prompt.py wrote")
    ag.add_argument("--label"); ag.add_argument("--output"); ag.add_argument("--prompt")
    ch = sp.add_parser("child"); ch.add_argument("dir"); ch.add_argument("repo"); ch.add_argument("--folder")
    ch.add_argument("--drop", action="store_true", help="mark the child dropped from the plan")
    tr = sp.add_parser("tracker"); tr.add_argument("dir")
    pz = sp.add_parser("pause"); pz.add_argument("dir"); pz.add_argument("--clear", action="store_true")
    pr_ = sp.add_parser("pr"); pr_.add_argument("dir"); pr_.add_argument("action", choices=["add", "merged", "closed", "list", "refresh"])
    pr_.add_argument("url", nargs="?"); pr_.add_argument("--base"); pr_.add_argument("--checkout")
    pr_.add_argument("--depends-on", action="append", default=[], metavar="URL")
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
    ad = sp.add_parser("adopt"); ad.add_argument("dir")
    rv = sp.add_parser("reviews"); rv.add_argument("dir"); rv.add_argument("--head", required=True, help="the head the audit checks")
    rv.add_argument("--repo", help="the repo the commits are in (default: the folder that holds .tempo/)")
    rv.add_argument("--order-check", action="store_true", help="limits.order_check is true: M and L orders owe review/order-NN.md")
    rv.add_argument("--record", action="store_true", help="keep the result in state.json (review_audit) and events.jsonl")
    rv.add_argument("--accepts", action="append", default=[], metavar="DIR",
                    help="also pass a head this task folder's decisions.md accepts for check 6 (a workspace child: the workspace task folder)")
    a = p.parse_args(argv)
    d = Path(a.dir)
    if a.cmd == "claim":
        owner = tempo_procs.find_owner()
        tid, created = (claim_more if a.more and a.key else claim)(d, a.key, owner)
        if not created:
            print(f"EXISTS: {(d / tid).as_posix()}  TASK: {tid}  (resume it, or claim another task on this ticket with --more)"); return 3
        tempo_procs.register(d / tid, owner)
        print(f"TASK: {tid}  DIR: {(d / tid).as_posix()}")
        if a.more and a.key:  # a follow-up joins the ticket's ledger, when it has one
            print(f"LEDGER: {tempo_ticket.path(d, a.key).as_posix()}" if tempo_ticket.link(d, a.key, tid)
                  else f"LEDGER: NIL (no ledger for {a.key} yet: tempo_ticket.py init, unless its parent ticket has one: orchestrator 1.6.4.5)")
        return 0
    if a.cmd == "reviews" and not a.record:  # the verifier's read-only AUDIT check 6: no lock, no event, no write
        result, missing, unreviewed, notes, classes = review_audit(d, load(d), a.head, review_repo(d, a.repo), a.order_check, a.accepts)
        print_audit(result, missing, unreviewed, notes, classes)
        return 1 if result == "FAIL" else 0
    if a.cmd == "watch":  # runs for many minutes: never registers, never holds the state lock
        ids = a.agent or [None] * len(a.file)
        if len(ids) != len(a.file):
            sys.exit("tempo_state: watch needs one --agent per --file")
        return watch(d, list(zip(a.file, ids)), a.idle, a.poll)
    tempo_procs.register(d, tempo_procs.find_owner())  # marks this session as a TEMPO session for the hooks
    looked = {}  # pr refresh: what GitHub says, read before the lock so gh never holds it
    if a.cmd == "pr" and a.action == "refresh":
        import tempo_ci  # only here: no other command needs gh
        todo = [e for e in load(d)["prs"] if e.get("state", "OPEN") not in ("MERGED", "CLOSED")]
        if todo:
            looked = tempo_ci.snapshot([(e["checkout"] if e.get("checkout") and Path(e["checkout"]).is_dir() else None, e["url"])
                                        for e in todo])["prs"]
    closed = None  # agent ids this command took off the in-flight list
    notify_job = None  # ("alert"|"close", wait_seq): the notifier this command starts once the state is saved
    note = None  # the limit line `log` prints after the STATE line
    event_extra = {}  # fields the event carries beyond the arguments (the old reason of a revive)
    try:  # one command at a time reads, changes and writes a task's state: parallel updates lost each other's change
        lock = open(d / ".state.lock", "w", encoding="utf-8")
        tempo_os.lock(lock)
    except OSError:
        lock = None  # no folder yet (init makes it, load reports it) or a read-only one
    # Released below before the teardown. Every early return ends the command right after its save and drops it too.

    def left_triage(d):  # events.jsonl keeps every stage the task was in, which state.json does not
        try:
            lines = (d / "events.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return False
        return any(not str(json.loads(x).get("state", "TRIAGE/")).startswith("TRIAGE/") for x in lines if x.strip())

    def round_started(n):  # a review round started once a reviewer wrote its file or its findings exist
        return (d / f"findings-r{n}.md").exists() or any((d / "review").glob(f"*-r{n}.md"))

    agent_rows = []  # one event per agent: every reader takes an `agent` event as one id with its label and output

    def emit(st):
        if a.cmd == "agent":
            for row in agent_rows:
                tempo_procs.event(d, ev="agent", action=a.action, **row, state=f"{st['stage']}/{st['status']}")
            return
        given = {k: v for k, v in vars(a).items() if k not in ("dir", "cmd") and v is not None and v is not False}
        if closed is not None:
            given["closed"] = closed
        given.update(event_extra)  # `ev` there renames the event (a revive is a `set`)
        if a.cmd == "reviews":  # the dashboard reads the audit from the event too
            given.update({k: st["review_audit"][k] for k in ("result", "missing", "unreviewed")})
        tempo_procs.event(d, **{"ev": a.cmd, **given}, state=f"{st['stage']}/{st['status']}")

    if a.cmd == "init":
        if (d / "state.json").exists():
            sys.exit(f"tempo_state: {d}/state.json exists; resume the task instead")
        d.mkdir(parents=True, exist_ok=True)
        st = new_state(a.task, a.flow, a.title, a.base_branch, a.base_commit, a.task_branch, a.mode,
                       a.parent, a.review_limit, a.qa_limit, a.review_extensions, a.autopilot, a.ci_limit)
        st["next"] = f"Run {st['stage']}"
        if a.flow in REPORT_FLOWS and (a.parent or a.mode != "FULL" or a.explain or a.draft or a.pr_base or a.from_task):
            sys.exit(f"tempo_state: flow {a.flow} reports only: no --parent, --mode PLAN-ONLY, --explain, --draft, --pr-base or --from")
        if a.draft and (a.parent or a.flow == "WORKSPACE"):
            sys.exit(WORKSPACE_DRAFT)
        if a.explain: st["explain"] = True
        if a.pr_base: st["pr_base"] = a.pr_base
        if a.draft: st["draft"] = True
        if a.from_task: st["from"] = a.from_task
        if os.environ.get("TEMPO_FLEET"): st["fleet"] = os.environ["TEMPO_FLEET"]  # a tempo_fleet.py worker: how the fleet finds its task
        save(d, st); emit(st); print(f"STATE: {d.as_posix()}/state.md  STAGE: {st['stage']}")
        print_pause_line(d, st)
        return 0

    if a.cmd == "adopt":
        st = adopt(d); save(d, st); print(f"STATE: {d.as_posix()}/state.json adopted from state.md  STAGE: {st['stage']}"); return 0

    st = load(d)
    if a.cmd == "pause":
        return clear_pause(d, st) if a.clear else pause_task(d, st, lock)
    if a.cmd == "wait" and (a.file or a.clear) and st["status"] == "DROPPED":  # only the revive changes a dropped task
        if lock:
            lock.close()
        sys.exit("tempo_state: the task is DROPPED; only Jorge's revive changes it: `set --status RUNNING`")
    if a.cmd == "wait" and a.file is None and not a.clear:  # the reminder: read-only, no event
        if not st.get("waiting"):
            print(f"tempo_state: {st['task']} waits on nothing (status {st['status']})", file=sys.stderr); return 1
        print(waiting_line(d, st)); return 0
    if a.cmd == "notified":  # the notifier's record of one send (tempo_notify.py); a wait that moved on drops it
        if (st.get("status") != "WAITING-ON-JORGE" or not st.get("waiting")
                or int(st.get("wait_seq") or 0) != a.seq):
            print("stale"); return 0
        st.setdefault("notified_via", []).append({"at": now(), "seq": a.seq, "step": a.step,
                                                  "channel": a.channel, "result": a.result})
        save(d, st); emit(st); print("ok"); return 0
    if a.cmd == "drop":
        if not (a.why or "").strip():
            return drop_refusal("no --why", lock)
        if st["status"] == "DONE":
            return drop_refusal("task is DONE", lock)
        if st["status"] == "DROPPED":
            return drop_refusal("already DROPPED", lock)
        if a.expect and st["status"] != a.expect:
            return drop_refusal(f"status changed to {st['status']}", lock)
        kids = {k: c["folder"] for k, c in (st.get("children") or {}).items() if c.get("folder")}
        waived = set()  # each `session running` guard is Jorge's yes past the one folder it names
        for g in a.guard:
            m = re.match(r"^child (\S+): ", g)
            if (g[m.end():] if m else g).startswith("session running"):
                if not m:
                    waived.add(Path(d).resolve())
                elif m.group(1) in kids:
                    waived.add(Path(kids[m.group(1)]).resolve())
        if live_session([x for x in [d, *kids.values()] if Path(x).resolve() not in waived]):
            return drop_refusal("guard: session running", lock)
        if st.get("waiting") and int(st.get("wait_seq") or 0):
            notify_job = ("close", int(st["wait_seq"]))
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
        event_extra.update(why=a.why)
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
            event_extra.update(ev="revive", why=old.get("why"))
        past = st["stage"] != "TRIAGE" or any(e[-3] != "TRIAGE" for e in st["log"]) or left_triage(d)  # `--stage TRIAGE` again does not reopen it
        if a.critical and (a.critical == "on") != bool(st.get("critical")) and past:  # either way: never dropped silently
            if not a.gate:
                sys.exit("critical after triage needs Jorge's gate: pass --gate '<his answer>'")
            st.setdefault("gates", []).append({"at": now(), "stage": st["stage"], "gate": f"critical {a.critical}", "answer": a.gate})
        if st["status"] in ENDED and a.stage and a.stage != "DONE" and a.status is None:  # a set on an ended task tears it down
            sys.exit(f"tempo_state: the task is {st['status']}; reopen it with --status RUNNING --stage {a.stage}")
        miss = a.stage and start_sync_missing(d, st, a.stage, a.mode or st.get("mode", "FULL"))
        if miss:
            sys.exit(miss)
        refused = flow_refuses(st, a.stage) or (a.stage == "CI-WAIT" and draft_refuses(st, a.draft))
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
            sys.exit("tempo_state: the task waits on Jorge at GATE-PR (pr.md: a --draft run or a HIGH known risk, "
                     "orchestrator 1.0.6, 3.10.6.1.1): it stays WAITING-ON-JORGE until his words end it. On them "
                     "(resume step 5) run `wait --clear` first, then --stage DONE or --draft off and CI-WAIT")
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
        for k in ("lane", "stage", "status", "next", "mode", "title", "pr"):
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
        if a.base_commit: st["base_commit"] = a.base_commit
        if a.review_limit is not None: st["counters"]["review_limit"] = a.review_limit
        if a.review_extensions is not None: st["counters"]["review_extensions"] = a.review_extensions
        if a.ci_limit is not None: st["counters"].update(ci=st["counters"].get("ci", 0), ci_limit=a.ci_limit)
        if a.autopilot: st["autopilot"] = a.autopilot == "on"
        if a.critical: st["critical"] = a.critical == "on"
        if a.pattern: st["pattern"] = a.pattern == "on"
        if a.explain: st["explain"] = a.explain == "on"
        if a.draft: st["draft"] = a.draft == "on"
        if a.from_task: st["from"] = a.from_task
        if a.stage in BUILT_STAGES and st.get("explain") and (a.mode or st.get("mode", "FULL")) == "FULL":
            sys.exit(f"tempo_state: --explain is pending: raise the stop that carries the explanation (GATE-EXPLAIN, GATE-SPEC or GATE-PLAN, orchestrator 4.4.1) and wait for "
                     f"Jorge's own reply before stage {a.stage}")
        held_back = (a.stage if a.stage in OVERLAP_HELD | {"BUILD"} else "DONE" if a.status == "DONE"
                     else "SHIP" if a.pr else None)  # `--pr` records SHIP in the stage log
        if st.get("overlap") and held_back:
            sys.exit(f"tempo_state: the integrate of {st['overlap']['head']} has not passed: log it before stage "
                     f"{held_back} (orchestrator 3.9.1)")
        if a.review_hold or a.stage == "DONE" or a.status in ENDED:  # a finished task holds no round
            st["counters"].pop("review_held", None)
            st["counters"].pop("review_open", None)
        if a.status == "DONE" or a.stage == "DONE":
            st["stage"], st["status"] = "DONE", "DONE"
            st["waiting"] = None  # an ended task waits on nothing (a green PR's merge wait, 3.12.1 step 2.3)
            if a.next is None:
                st["next"] = None  # a finished task has no next action; one given with this command stays
        if st["status"] in ENDED:
            if st["agents"]:
                print(f"CLEARED: {len(st['agents'])} agent(s) still listed in flight: {', '.join(v['label'] for v in st['agents'].values())}")
            closed = list(st["agents"])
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
        closed = [k for k, v in st["agents"].items() if done_with(v.get("output"))]
        for aid in closed:
            st["agents"].pop(aid)  # its output is logged, so it is no longer in flight
        remember_agents(st, closed)
        if st["status"] in ENDED and a.to:
            sys.exit(f"tempo_state: the task is {st['status']}; reopen it with `set --status RUNNING --stage {a.to}`")
        st["next"] = a.next  # the caller sets the next step; a stale one never survives a log
        if a.to in BUILT_STAGES and st.get("explain") and st.get("mode", "FULL") == "FULL":
            sys.exit(f"tempo_state: --explain is pending: raise the stop that carries the explanation (GATE-EXPLAIN, GATE-SPEC or GATE-PLAN, orchestrator 4.4.1) and wait for "
                     f"Jorge's own reply before stage {a.to}")
        miss = a.to and start_sync_missing(d, st, a.to, st.get("mode", "FULL"))
        if miss:
            sys.exit(miss)
        refused = flow_refuses(st, a.to) or (a.to == "CI-WAIT" and draft_refuses(st, None))
        if refused:
            sys.exit(refused)
        if a.to:
            st["stage"] = a.to
        if a.stage == "INTEGRATE" and a.result == "FAIL":
            note = void_overlap(d, st)  # after every refusal above: it moves files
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
                note = f"LIMIT: qa rounds {c['qa']} of {c['qa_limit']}; raise LOOP-LIMIT"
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
            save(d, st); emit(st); print(f"HELD: review round {c['review']} was counted already; review it")
            print_pause_line(d, st)
            return 0
        if a.counter == "review" and not a.hold and c.get("review_open") == c["review"] and not round_started(c["review"]):
            # the session died after the bump and before the reviewers started: resume runs 3.10.1 again
            save(d, st); emit(st); print(f"REUSED: review round {c['review']} was counted and never started; review it")
            print_pause_line(d, st)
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
                c[a.counter] -= 1  # no round ran: `ci-limit` or `review-limit <old + 1>` then gives exactly one more
            save(d, st); emit(st); print(line)
            print_pause_line(d, st)
            return code
        if a.next:
            st["next"] = a.next.replace("{n}", str(c[a.counter]))
    elif a.cmd == "overlap":
        head = a.head.strip()
        if not re.fullmatch(r"[0-9a-f]{7,40}", head):
            sys.exit(f"tempo_state: overlap --head takes a commit hash, not '{head}'")
        if (st.get("overlap") or {}).get("head") != head:
            note = void_overlap(d, st)
            st["overlap"] = {"head": head, "files": overlap_files(d), "took": None}
    elif a.cmd == "wo":
        cur = st["work_orders"].setdefault(a.wo, {})
        for k in ("worktree", "branch", "status"):
            if getattr(a, k): cur[k] = getattr(a, k)
        if a.status in ("ISSUED", "BUILDING") and cur.get("finished"):
            cur.setdefault("runs", []).append([cur["started"], cur["finished"]])  # a fix run after DONE
            cur["started"] = now()
        if a.status in ("ISSUED", "BUILDING") and not cur.get("started"):
            cur["started"] = now()
        if a.status in ("DONE", "BLOCKED"):
            cur["finished"] = now()
            nn = re.search(r"\d+$", a.wo)  # its report is in: the builder is no longer in flight
            closed = [k for k, v in st["agents"].items() if nn and Path(v.get("output") or "").name == f"report-{nn.group()}.md"]
            for aid in closed:
                st["agents"].pop(aid)
            remember_agents(st, closed)
            closed = closed or None
        elif a.status:
            cur.pop("finished", None)
    elif a.cmd == "wait":
        if a.clear:
            if st.get("waiting") and int(st.get("wait_seq") or 0):
                notify_job = ("close", int(st["wait_seq"]))
            for k in ("waiting_since", "wait_kind", "notified_via"):
                st.pop(k, None)
            st["waiting"], st["status"] = None, "RUNNING"
        elif a.file:
            if st.get("status") != "WAITING-ON-JORGE" or st.get("waiting") != a.file:
                # a new question (or the same file asked again after an answer): the fleet tells them apart by it
                st["wait_seq"] = int(st.get("wait_seq") or 0) + 1
                at = os.environ.get("TEMPO_NOTIFY_NOW", "")  # the notifier's test clock stamps the wait too
                st["waiting_since"] = at if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", at) else now()
                st["wait_kind"] = a.kind or ("external" if a.file == "pr.md" and st.get("stage") == "CI-WAIT" else "question")
                st.pop("notified_via", None)  # the history of an earlier question is not this one's
                notify_job = ("alert", st["wait_seq"])
            st["waiting"], st["status"] = a.file, "WAITING-ON-JORGE"
        else:
            sys.exit("tempo_state: wait needs a file or --clear")  # an empty FILE: a bare `wait` returned earlier
    elif a.cmd == "decide" and a.accept_audit and a.kind:  # autopilot's check-6 accept (orchestrator 4.5.2, #198)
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
        if kind in STOP_KINDS:
            sys.exit(f"tempo_state: autopilot does not accept {kind} (orchestrator 4.5.1). Write the esc file, "
                     f"run `wait`, and ask Jorge.")
        last, c = (st["log"] or [[None] * 3])[-1], st["counters"]
        qa_limit = last[-3] in ("QA", "JOINT-QA") and last[-1] == "FAIL" and c.get("qa_limit") and c["qa"] >= c["qa_limit"]
        refuse = ("a LOOP-LIMIT from QA" if kind == "LOOP-LIMIT" and qa_limit else
                  "the second FIX-CHAIN" if kind == "FIX-CHAIN" and any(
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
        costly = ("a COSTLY decision" if COSTLY_WORD.search(f"{a.question} {a.choice}") else None) or costly_source(d, a.question, a.source, kind)
        if costly:
            sys.exit(f"tempo_state: autopilot does not accept {costly} (orchestrator 4.5.1 COSTLY): the wrong reading costs "
                     "data, access or a contract. Write the esc file of kind COSTLY, run `wait`, and ask Jorge.")
        if not a.not_a_source and MISSING_SOURCE.search(f"{a.question} {a.choice}"):
            sys.exit("tempo_state: this reads like a missing source (orchestrator 4.5.1.1). A stand-in for something "
                     "the ticket names is not a decision: raise MISSING-SOURCE and ask Jorge. If the missing thing is "
                     "not a source of truth (a git-ignored local file, a tool), pass --not-a-source \"<why>\".")
        e = {"at": now(), "kind": a.kind, "question": a.question, "choice": a.choice, "why": a.why, "from": a.source}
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
                         "(`reviews`, verifier AUDIT check 6) reads it there. The Agent tool's live output file goes "
                         "to `watch --file` (orchestrator 2.7.0)")
            st["agents"][aid] = {"label": label, "output": output, "prompt": prompt, "started": now()}
            agent_rows.append({"id": aid, "label": label, "output": output, **({"prompt": prompt} if prompt else {})})
            n = st["counters"].get("review_open")
            if n and re.search(rf"(^|/)(review/[^/]+-r{n}|findings-r{n})\.md$", output):
                st["counters"].pop("review_open")  # the round's first reviewer (or its verifier) started
        if a.action == "done":
            for aid in a.id:
                st["agents"].pop(aid, None)
                agent_rows.append({"id": aid})
        remember_agents(st, [w.rpartition("=")[2] for w in a.id])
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
        if a.action == "list":
            for e in sorted(st["prs"], key=lambda x: not x.get("main")):
                print(f"PR: {e['url']}  MAIN: {'yes' if e.get('main') else 'no'}  REPO: {e.get('repo') or 'NIL'}  NUMBER: {e.get('number')}  BASE: {e.get('base') or 'NIL'}  CHECKOUT: {e.get('checkout') or 'NIL'}"
                      f"  KEY: {e['key']}  STATE: {e['state']}  DEPENDS-ON: {', '.join(e.get('depends_on') or []) or 'NIL'}")
            if not st["prs"]:
                print("PR: NIL")
            return 0
        if a.action == "refresh":
            changed = []
            for e in [e for e in st["prs"] if e.get("state", "OPEN") not in ("MERGED", "CLOSED")]:
                got = looked.get(e["url"]) or {"error": "not read (added while this command ran)"}
                old_state = e.get("state", "OPEN")
                if got.get("error"):
                    print(f"UNVERIFIED: {e['url']}: {got['error']}")
                elif got.get("state") in ("MERGED", "CLOSED") and got["state"] != old_state:
                    e["state"] = got["state"]
                    changed.append(e["url"])
                    print(f"REFRESH: {e['url']} {old_state} -> {e['state']}")
                else:
                    print(f"REFRESH: {e['url']} {old_state} (unchanged)")
            if not st["prs"]:
                print("PR: NIL")
            if not changed:
                return 0
            for f in st["followups"]:
                if followup_ready(st, f):
                    print(f"READY: {f['id']}{pr_after(f)}: {f['text']}")
            save(d, st); emit(st)
            print(f"STATE: {d.as_posix()}/state.md  STAGE: {st['stage']}  STATUS: {st['status']}")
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
            e["state"] = "MERGED" if a.action == "merged" else "CLOSED"
        print(f"PR: {e['url']}  STATE: {e['state']}  PRS: {len(st['prs'])}")
        for f in st["followups"]:
            if followup_ready(st, f):
                print(f"READY: {f['id']}{pr_after(f)}: {f['text']}")
    elif a.cmd == "followup":
        if a.action == "list":
            for f in st["followups"]:
                if not a.ready or followup_ready(st, f):
                    print(f"FOLLOWUP: {f['id']}  STATUS: {f['status']}{'  READY' if followup_ready(st, f) else ''}{pr_after(f)}: {f['text']}")
            if not st["followups"]:
                print("FOLLOWUP: NIL")
            return 0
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
        tracker(d, st); save(d, st); print(f"TRACKER: {d.as_posix()}/tracker.md"); return 0
    elif a.cmd == "reviews":  # --record: the orchestrator keeps the audit for state.md and the dashboard
        result, missing, unreviewed, notes, classes = review_audit(d, st, a.head, review_repo(d, a.repo), a.order_check, a.accepts)
        remember_agents(st, started_agents(d))
        st["review_audit"] = {"at": now(), "head": a.head, "result": result, "missing": missing, "unreviewed": unreviewed}
        print_audit(result, missing, unreviewed, notes, classes)
        note = None
    elif a.cmd == "show":
        if a.json:
            print(json.dumps(st, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render(st))
        return 0
    save(d, st)
    emit(st)
    if lock:
        lock.close()  # a teardown can take 90 s: never under the lock
    if notify_job:
        start_notifier(d, *notify_job)
    if a.cmd == "drop":
        print(f"DROPPED: {d.as_posix()}  WHY: {a.why}")
    print(f"STATE: {d.as_posix()}/state.md  STAGE: {st['stage']}  STATUS: {st['status']}")
    if note:
        print(note)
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


if __name__ == "__main__":
    sys.exit(main())
