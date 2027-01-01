#!/usr/bin/env python3
"""TEMPO fleet: run several TEMPO tasks at once, each in its own Claude Code session, and control them.

One dispatcher chat (/tempo:fleet) triages a batch and starts one worker per task with `start`. Each worker is a
Claude Code session running `/tempo:feature --auto ...` (or bug, or plan) in the task's checkout. The session runs
the normal stage machine, so tempo_state.py stays the only writer of the task's state: this script only reads
it, except `stop`, which marks the task ABORTED through tempo_state.py.

Backends, picked at start and recorded per worker (config `fleet.backend: auto|hc|tmux|headless`; auto takes the
first that works):
  hc        a herdr terminal, labelled tempo-fleet=<KEY> and tempo-fleet-run=<run id>. When the Herdr window answers,
            it is a space named `tempo: <KEY>` in that window; else a background terminal, seen with
            `hc attach <terminal>`. Started from a herdr terminal ($HC_TERMINAL_ID), it is that terminal's helper
            (`hc run --parent`), labelled herdr.space=<new id> so that it has its space too; else the space is made
            with `herdr-app do space.new`, which takes no parent. The session stays live: its status comes
            from `hc get`, `hc wait` returns when a turn ends, its screen comes from `hc read`, and answers go in
            with `hc send`. Ending it closes its space too.
  tmux      a detached tmux session named tempo-fleet-<key>, with the same two labels as session options.
  headless  `claude -p --output-format stream-json`, its log under the registry. The process ends when the run
            stops; an answer or a resume starts a new one with `/tempo:resume <task> ...`.
Every command that types into, interrupts or ends a session first checks both labels (headless: the session id on
the process's command line). A session the fleet did not start is never touched.

Scope (#269): `status`, `answer`, `resume` and the watcher cover only the workers this session started
($CLAUDE_CODE_SESSION_ID) or whose repo is the current folder's (worktrees and subfolders are the same repo; outside
git, the workspace root, else the folder itself). Another project's worker is not listed and its task is not read;
naming its KEY exits 1 with the repo to run from. The machine-wide cap, the usage limit, --after, `stop`, `repair`
and the alerts reach every worker; `limits.max_parallel_tasks` counts only its own repo's. TEMPO_FLEET_SCOPE=all, for scripts that act for you (a campaign, distill), lifts the scope for one
command; it is never passed on to a supervisor or a worker.

Registry (user level, so the machine-wide cap, the usage limit and --after work across repos): one record per worker and
one ledger row per finished worker in the TEMPO database. The logs are files under <cache>/fleet/ with <cache> =
$TEMPO_CACHE or ~/.cache/tempo: logs/<KEY>.log the supervisor's log, logs/<KEY>.jsonl a headless worker's stream-json.

Each worker has a supervisor: a detached copy of this script (`_supervise KEY`) that queues the task, launches it,
watches it, waits out usage limits, and records the end. `start` returns once the supervisor answered.
Each worker's status line is `tempo_usage.py record`, and a headless run's rate-limit events are read at its end:
both keep the account's usage readings (in the database) for tempo_campaign.py. A worker that gives up on a
usage limit (STALLED) keeps `limit_reset_at`, when that limit resets, so a campaign can resume it then.

Usage: tempo_fleet.py <command> ...
  start KEY --repo DIR [--flow feature|bug|plan] [--lane S|M|L] [--plan-only] [--after K1,K2] [--stack-on K1,K2]
        [--backend auto|hc|tmux|headless] [--cwd DIR] -- <request>
                       queue a worker. KEY is the ticket key or a short name (letters, digits, . _ -), unique in the
                       registry while its worker is live. The request may not carry --explain (a fleet worker runs
                       on autopilot and cannot stop to explain; run that task by hand), --no-auto, or --onto (it
                       starts no task the fleet can follow). --auto and --no-explain are always added (--no-explain
                       overrides config `task.explain`, so no worker stops at GATE-EXPLAIN). It prints the worker's
                       line, where to see its session, and the NOTIFY line (whether the fleet watcher runs).
                       --after waits until each named worker's task is DONE with a PR, so green and quiet (a workspace
                       task's PRs are its children's; PLANNED for a plan), and fails this one when a dependency ended FAILED or ABORTED. --stack-on K1,K2
                       (implies --after) is for a task that needs their code: the worker gets their branches as `--needs`,
                       and tempo_base.py pick finds its base from them when it starts. A workspace task, or a K in another
                       repo, is not stacked: the worker names that PR in its PR text.
                       --repo is a git checkout or a TEMPO workspace root (.tempo/workspace.yaml, no git repo):
                       the worker runs in it (or in --cwd), and its config resolves there.
                       Exit 0 queued or running, 1 refused (the reason on stderr).
  status [KEY] [--json] [--wait] [--watch] [--max S]
                       one line per worker in scope (see Scope): status, task, stage, backend and session, minutes, turns, USD, PR, and
                       the reason or next step. With KEY: the detail, the open question (`TEMPO WAITING:` line) and
                       how to attach.
                       --wait (no KEY) is the fleet watcher: one command for all of them. When a worker's state
                       changes into WAITING (a new question too), BLOCKED, STALLED, ORPHANED, DONE, FAILED or
                       ABORTED, or it parks on a pause of yours (PAUSED; a campaign's is not told), it prints that
                       worker's line, then its `TEMPO WAITING:` line when it waits on a question, then its PR lines,
                       and exits after that poll. Run it as a background Bash command (run_in_background), as the
                       whole command, and run it again each time it returns with a worker's line. It also exits when
                       no worker in scope is live (then a NOTIFY line says when to start it), after --max S, or when a
                       newer watcher of the same session and repo started (one runs at a time in each; the newer one
                       reports). What it reported is kept in the
                       database for this session and repo, and for the workers this session started in one memory
                       of the session, which the session's watchers in other repos share: each
                       change of such a worker is printed once, by one of them. Run again, a
                       watcher prints what changed meanwhile and nothing twice. The first watcher of a session and repo
                       also prints what ended with no watcher seeing it.
                       --watch is the same watcher, but it does not exit on a change: for Claude Code's Monitor tool,
                       which turns each stdout line into a notification, in a session with no background Bash.
                       --wait KEY blocks until that worker needs you, is PAUSED by you or ended (or --max S ran out),
                       then prints its line; kept for callers that used it before the fleet watcher.
                       With KEY (--wait or not), each of the task's PRs (a workspace task's: each child's) gets a
                       line under the worker's, read now with gh:
                         PR: <url>  state OPEN|MERGED|CLOSED|?  ci green|pending|red|none|-|?[ · conflicts| · behind][ · review <word>]
                       ci is the PR's checks in one word (red once any failed, pending while any runs; `-` for a
                       MERGED or CLOSED PR); `?` means gh is missing, failed or took over 10 s. ` · conflicts` (mergeable
                       CONFLICTING or merge state DIRTY) or ` · behind` (BEHIND its base) and ` · review changes-requested|
                       approved|review-required` (the review decision) come from the same read, only when the PR has one.
                       --json with KEY adds them as "pr_status": [{"url", "state", "ci"[, "base"][, "merge"][, "review"]}]. No PR, no gh call. --json with no KEY adds
                       "task_next" to each record: the task's next line from its state (null with none), no gh call.
                       Read these instead
                       of running `gh pr view` or `gh pr checks` yourself. A record whose supervisor
                       is gone shows ORPHANED: `repair` takes it over.
  answer KEY <text>    (a KEY in scope, as for `resume`) deliver your answer to the question the worker waits on: typed into its live session as
                       `/tempo:resume <task> <text>`, or (headless, or the session ended) a new run with it.
                       On a RUNNING hc or tmux worker it is a new decision, sent as `resume` sends words (a headless
                       one refuses). After the status row it prints `SENT: <key> <n> chars to <backend>:<terminal>`
                       when the words were typed in, or `NOT SENT: <key> <reason>` when they were not (the send
                       failed: exit 1; no live session took them: a new run starts with them). Its last line (and
                       start's and resume's) is a `NOTIFY:` line: the fleet watcher's pid when one runs (nothing to
                       start), else `NOTIFY: no fleet watcher runs: start it now as a background Bash command ...:
                       <status --wait>`. TEMPO_FLEET_NOTIFY_LINE=0 leaves that line out (a campaign sets it).
  resume KEY [words]   continue a worker that stalled, failed, was stopped, or waits out a limit (the wait ends now).
                       Words go to `/tempo:resume <task> <words>` and print the SENT or NOT SENT line as `answer` does. A live hc or tmux session gets them typed in; a
                       headless worker that is running takes none (refused: wait for it or stop it), and one at
                       CI-WAIT stops its watch and starts a new run with them. A worker starting a run or about to
                       relaunch refuses words. A worker waiting on a question takes them as the answer;
                       without words it is never resumed bare (that would take a COSTLY stop's recommendations as your
                       go-ahead): the answer you already gave is sent again, else it refuses and shows the question.
                       A stop of a workspace child or of a split task's slice (in its own folder) is such a
                       question. A task that TEMPO 0.54.0 or older left waiting on its PR's merge is none: a bare
                       resume ends it.
  pause KEY [--by OWNER]
                       ask a worker to park at its next safe point, keeping its slot: it writes the request into the
                       worker's record (`pause pending` in its line) and returns at once; nothing is typed, ended or
                       started. The worker's session reads it (tempo_state.py prints a `PAUSE:` line), records its next
                       action and runs `tempo_state.py pause`; once it did, or its headless run or session ended, the
                       worker is PAUSED. A queued worker, or one about to start a run it did not get from you, is
                       PAUSED at once; one at a usage limit at the reset, one at a headless CI watch at the verdict.
                       One waiting on you stays WAITING: your answer is delivered and it parks after. OWNER is `you`
                       (default) or `campaign:<ID>`; your pause replaces a campaign's, never the reverse. Exit 1 for
                       an unknown or ended worker. `resume KEY` continues a PAUSED worker from its next action
                       (typed into its live session, else a new run); on a pause still pending it only withdraws it.
                       `resume KEY --by OWNER` takes no words and lifts only that owner's pause (and resumes a
                       STALLED worker with none): on another owner's pause, an ended worker or no pause it does
                       nothing and exits 0, as it does when the pause changed before the send. Each resume lifts only
                       the pause it read, so a later take-over stays. `answer` and words that open with `retry:` lift
                       no pause.
  stop KEY | --all     end the worker's supervisor and its session (only one the fleet started), then mark the task
                       ABORTED through tempo_state.py. A queued worker is just dropped. A session that is being
                       started gets 15 s to be recorded first. What could not be closed or told follows the status on
                       the STOP line and in the reason: a session that may still run, a Herdr space that is still
                       open (exit 0 all the same). `stop KEY` again looks for it again and ends it. Another ended
                       worker is left as it is, except that `stop KEY` closes the open session of one that is FAILED
                       with "run ended with no task folder"; it stays FAILED. One FAILED with a task folder keeps its
                       session, and the line says how to attach. --all with none live prints `STOP: no worker is live`.
  unclaim KEY          hand back the tickets `start` claimed for a worker that ended and is not DONE: `start` assigns the request's ticket
                       and its open sub-tasks and moves them to sync.start at once, queued or not, where the
                       tracker's sync: is set (never with --flow plan). Each gets back the status it had and loses
                       the assignee, unless it moved on since. `stop` names the ones still claimed; a `resume` of
                       an ended worker claims them again.
  repair               start a new supervisor for every ORPHANED worker; it picks up the live session, or reads
                       how the run ended.
  backend [--json]     print which backend auto would pick, and why.
Exit 0 ok, 1 error.

Statuses: QUEUED (waits for a slot, a dependency, the account limit or, a new worker, a saturated machine: the reason says
which), RUNNING, WAITING
(a question for you, a workspace child's or a slice's included, or a stuck PR;
in parentheses after a question: why your last answer to it was not used),
BLOCKED (a dialog or permission prompt in the
session: attach), STALLED (the session went quiet, its Claude process ended while its terminal stayed open, or a
headless run ended, without the task ending or asking; a run that ends inside a CI round stalls too; a worker with no task folder is STALLED only when it sits idle
after a resume), STARTING (launching; or words typed into a session with no task folder that is not yet seen
working), LIMIT (waits for the usage limit to reset, then resumes by
itself), PAUSED (parked on a `pause`; it waits for `resume`), CI-WAIT (the task waits on its PR's checks and
reviewers; for a headless worker the fleet watches them; it holds no slot), DONE, FAILED, ABORTED. A worker with no task folder whose session ends, whose headless run
ends, or which stays quiet for `fleet.stall_minutes` is FAILED, "run ended with no task folder".
Only STARTING, RUNNING, RELAUNCH, BLOCKED and PAUSED workers hold one of `limits.max_parallel_tasks` slots (a PAUSED
one whatever its supervisor's state). That cap
counts the workers of its repo only, linked worktrees included; the optional machine-wide cap (`max_sessions`,
tempo_procs.machine_cap) also counts every repo's workers and the TEMPO sessions you started by hand. A worker that
comes back on its own (a headless worker's CI verdict, a usage limit's reset) waits for a slot and the account's
limit as a queued worker does. One you answer runs at once, unless its question is over 10 minutes old and no slot is
free: then its answer is kept and sent when one is. One you resume runs at once, even over the cap. An hc or tmux worker's own
CI watcher wakes its session without the fleet, so its CI round runs even over the cap.

A new worker also waits while the machine is saturated (tempo_machine.py, the `campaign.*` hold keys; `machine: ...` in its
reason), unless a campaign starts it (TEMPO_FLEET_ADMITTED=1). After `hold_max_minutes` with no other worker in a running slot,
one starts anyway, never while swap reads critical. $TEMPO_CAMPAIGN_MACHINE (tests) replaces the machine readings.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path, PureWindowsPath

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_asks  # noqa: E402
import tempo_ci  # noqa: E402
import tempo_machine  # noqa: E402
import tempo_notify  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
import tempo_usage  # noqa: E402

HERE = Path(__file__).resolve().parent
STATE_PY = HERE / "tempo_state.py"
CI_PY = HERE / "tempo_ci.py"
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
FLOWS = {"feature": "/tempo:feature", "bug": "/tempo:bug", "plan": "/tempo:plan"}
BACKENDS = ("hc", "tmux", "headless")
ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}
SLOT = {"STARTING", "RUNNING", "RELAUNCH", "BLOCKED"}
PROBED = SLOT - {"RELAUNCH"}  # the stored statuses whose worker should be running in its session now
NEEDS_YOU = {"WAITING", "BLOCKED", "STALLED"}
TASK_ENDED = {"DONE", "FAILED", "ABORTED", "DROPPED"}
NO_FOLDER = "run ended with no task folder"  # the reason's start; tempo_campaign.py mirrors it
STOPPED = "stopped by you"  # the start of a stopped worker's reason; `;` and what may be left open follow
LEDGER_HEAD = "ended\tkey\ttask\trepo\tflow\tlane\tbackend\tstatus\tminutes\tturns\tusd\tlimits\tdenied\tpr\n"
DEFAULTS = {"backend": "auto", "permission_mode": "bypassPermissions", "models": {}, "effort": {}, "keep_plugins": [],
            "chain_status_line": True, "ci_detach": True, "limit_retries": 4, "limit_max_hours": 6, "limit_wait_minutes": 15, "on_limit": None,
            "max_usd": None, "stall_minutes": 45, "poll_seconds": 30, "notify": True,
            "preflight": "list"}  # read by tempo_procs.py preflight
# Claude Code's usage-limit banner ("You've hit your limit · resets 3:30pm (UTC)", "Claude usage limit reached.",
# "5-hour limit reached ∙ resets 3pm", "Your limit will reset at 5pm"). A line counts only when the banner starts it
# (after the UI's glyphs) and the line is short, and only the last lines of an idle session are read, so a task, a
# spec or a diff that talks about limits and resets does not trip it.
LIMIT_LINE_RE = re.compile(r"(?i)^(?:claude (?:ai )?usage limit reached|usage limit reached|"
                           r"you(?:'|\u2019)?ve hit your (?:usage |session |weekly |opus |sonnet )?limit|"
                           r"(?:5-hour|weekly|session|opus|sonnet)(?: usage)? limit reached|"
                           r"you(?:'|\u2019)?re out of (?:extra )?usage|(?:your )?limit will reset)\b")
LIMIT_LINE_MAX = 120
RESET_RE = re.compile(r"(?i)resets?\s+(?:at\s+)?(?:(?:[A-Z][a-z]{2,8})\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)?"
                      r"(?:\s*\(([^)]+)\))?")
WORKING_RE = re.compile(r"(?i)esc to interrupt")
PARK_GRACE = 120.0  # idle seconds before the session of a worker whose PR is stuck (CI-STUCK) is closed
ANSWER_GRACE = 75.0  # idle seconds after an answer before a question that is still open is reported again
LEDGER_MAX = 600  # how long a supervisor repeats a ledger row the store refuses
HELD_GAP_S = 600  # a held worker not looked at for this long (the machine slept, its supervisor was down) was not held
SENDING_MAX = 300.0  # seconds a `sending` mark holds: longer than wake's probe and send can take
LAUNCH_WAIT_S = 15.0  # how long `stop` lets the live supervisor record the session it is starting
TMUX_DIALOG_RE = re.compile(r"(?im)^\W*\d+\. (?:yes|no)\b|esc to cancel|enter to confirm")
DONE_GRACE = 60.0  # seconds an idle session that was resumed on a DONE task gets before it counts as DONE again
# §7 Next action of a task that only waits on its PRs' CI (orchestrator 3.12.1 step 1, 1.1, and a workspace parent's
# 6.8.1 line). A CI round keeps the stage CI-WAIT but writes `CI round <N>: ...` (3.12.1 step 2.7), so it never matches.
WATCH_NEXT_RE = re.compile(r"^CI-WAIT: (?:watch PR|the fleet watches|children watch their PRs)")


def home():
    return tempo_procs.HOME_CACHE / "fleet"


def now():
    return time.time()


def stamp(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else now()).astimezone().strftime("%Y-%m-%d %H:%M")


def hhmm(t):
    return dt.datetime.fromtimestamp(t).astimezone().strftime("%H:%M")


def poll_seconds(rec=None):
    env = os.environ.get("TEMPO_FLEET_POLL")
    if env:
        return float(env)
    return float(((rec or {}).get("fleet") or {}).get("poll_seconds") or DEFAULTS["poll_seconds"])


# ---------------------------------------------------------------- registry

def log_path(key, ext="log"):
    return home() / "logs" / f"{key}.{ext}"


def claims_path(rec):
    """The tickets claimed for this worker (#282), one file per repo: another repo's issue 7 is another ticket. In a
    folder: a *.json beside the records is a record."""
    return home() / "claims" / f"{rec['key']}.{short_hash(str(rec['repo']))}.json"


def no_sync(request):
    return "--no-sync" in request.split()


def claim_ticket(rec):
    """Claim the worker's ticket and its open sub-tasks. A plan's is claimed when its build starts. A --no-sync
    item is never claimed, and its ticket is not taken as another item's sub-task."""
    if rec["flow"] != "plan" and not rec.get("plan_only") and not no_sync(rec["request"]):
        apart = [r["request"] for r in records()
                 if r["repo"] == rec["repo"] and no_sync(r["request"])]
        for x in tempo_procs.tickets(rec["repo"], "claim", claims_path(rec), f"{rec['key']}={rec['request']}",
                                     apart=apart):
            print(x)


def load(key):
    """The record, None when there is none. StoreError when it is there and cannot be read."""
    return tempo_state.record("fleet", key)


def records(unreadable=None):
    """This machine's records. One that cannot be read is left out and (key, why) goes into `unreadable`."""
    return list(tempo_state.records("fleet", unreadable=[] if unreadable is None else unreadable).values())


def unreadable_line(key, why):
    return f"{key}  UNREADABLE  {why}; {unreadable_way(why, tempo_state.import_command())}"


def unreadable_way(why, command):
    """How to go on from a record that cannot be read. `command`: `db import-files` as a person pastes it, which the
    error names when an old file is what there is; else the row of the store is damaged, and no file holds it."""
    if command in str(why):
        return "repair the file first, or delete it"
    export = command.replace("import-files", "export --partial <file>")
    status = command.replace("import-files", "status")
    return f"the stored record is damaged: `{export}` copies what can be read, and `{status}` names the Backups"


def may_run(at):
    return f"a session started at {hhmm(at)} may still run"


def _clean(rec):
    if rec.get("status") in ENDED:  # an ended record holds no slot and waits for nothing
        mark = rec.get("launching") or {}
        if mark.get("step") == "run":
            note = may_run(mark.get("at") or now())
            rec["reason"] = f"{rec['reason']}; {note}" if rec.get("reason") else note
        for k in ("launching", "sending", "sending_words", "closing", "typed_unsure"):
            if rec.get(k) is not None:
                rec[k] = None
    for k in ("pause", "paused_from", "wakes_due", "held_answer"):  # an ended worker has none; a cleared one leaves no key behind
        if rec.get("status") in ENDED or not rec.get(k):
            rec.pop(k, None)


def _save(rec):
    """Write the whole record. The store counts its status changes in `moves` and never clears it, so the fleet watcher
    tells a worker that ended, was resumed and ended the same way again from one that did not move (#200)."""
    _clean(rec)
    new = dict(rec)

    def replace(cur):
        cur.clear()
        cur.update(new)

    saved = tempo_state.change_record("fleet", rec["key"], replace)
    if saved is None:
        saved = tempo_state.new_record("fleet", rec["key"], new)
    rec["moves"] = saved.get("moves") or 0


class Deposed(BaseException):
    """The record no longer names this process as its supervisor: it writes, launches and types nothing more, and
    ends. No `except Exception` holds it back."""


OWNER = None  # {"key", "pid", "start"} of the worker this process supervises: supervise() sets it


def _names(rec, owner):
    return (rec.get("supervisor_pid"), rec.get("supervisor_start")) == (owner["pid"], owner["start"])


def _change(key, fn):
    """One transaction on a record: fn(rec) edits it, returning False writes nothing. The record as it is after that,
    None when there is none. fn calls nothing slow. ONE SUPERVISOR PER WORKER: every write of a supervisor comes
    through here and is judged here, in the transaction: Deposed when the record names another."""
    owner = OWNER if OWNER and OWNER["key"] == key else None
    deposed = []

    def edit(rec):
        if owner and not _names(rec, owner):
            deposed.append(True)
            return False
        if fn(rec) is False:
            return False
        rec["updated"] = now()
        _clean(rec)

    out = tempo_state.change_record("fleet", key, edit)
    if deposed:
        raise Deposed(key)
    return out


def check_owner(key):
    """Deposed when this process supervises `key` and the record names another: asked before what no write precedes."""
    if OWNER and OWNER["key"] == key:
        _change(key, lambda rec: False)


def start_token(pid):
    try:
        found = tempo_procs.start_table([pid]).get(pid, {}).get("start")
    except (OSError, RuntimeError):
        return None
    return None if found is None else str(found)


def claim(key):
    """Make this process the supervisor of the worker: {"key", "pid", "start"}. None when there is no record, or it
    names a supervisor that lives or cannot be judged. Judged before the transaction, compared again in it."""
    rec = load(key)
    if rec is None:
        return None
    me = os.getpid()
    if rec.get("supervisor_pid") not in (None, me) and sup_judged(rec) is not False:
        return None
    judged = (rec.get("supervisor_pid"), rec.get("supervisor_start"))
    mine = {"key": key, "pid": me, "start": start_token(me)}
    taken = []

    def take(cur):
        if (cur.get("supervisor_pid"), cur.get("supervisor_start")) != judged:
            return False
        cur.update(supervisor_pid=me, supervisor_start=mine["start"], supervisor_ready=True)
        taken.append(True)

    _change(key, take)
    return mine if taken else None


SUPERVISING = False  # this process is a supervisor: supervise() sets it


def written(key, fn):
    """_change for the write that follows what was done (a session launched, words typed). A supervisor keeps what it
    holds and repeats the write at each poll until it goes in, doing nothing else for the worker meanwhile; a command
    gets the StoreError."""
    said = False
    while True:
        try:
            rec = _change(key, fn)
        except tempo_state.StoreError as e:
            if not SUPERVISING:
                raise
            if not said:
                log(key, f"{e}; the write is repeated at each poll until it goes in")
                said = True
            time.sleep(poll_seconds())
            continue
        if said:
            log(key, "the write went in")
        return rec


def update(key, **fields):
    """Change fields of a record; returns the new record (None when there is none)."""
    return _change(key, lambda rec: rec.update(fields))


def update_if(key, statuses, **fields):
    """update() only while the record's status is one of `statuses` (checked in the same transaction): a step that
    loaded the record earlier never writes over what came in since (an answer, a resume, a stop). The record, or None
    if left."""
    left = []

    def edit(rec):
        if rec.get("status") not in statuses or rec.get("stop"):
            left.append(True)
            return False
        rec.update(fields)

    rec = _change(key, edit)
    return None if left else rec


def log(key, msg):
    p = log_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"{stamp()} {msg}\n")


# ---------------------------------------------------------------- scope (#269)

ADMITTED = False  # main() takes TEMPO_FLEET_ADMITTED out of the environment into here
SCOPE = None  # main() takes TEMPO_FLEET_SCOPE out of the environment into here; "all": a script acts for Jorge
repo_id = tempo_procs.repo_id
same_repo = tempo_procs.same_repo


def here():
    try:
        return os.getcwd()
    except OSError:  # the folder was removed under a running watcher
        return os.environ.get("PWD") or os.sep


def session_id():
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or None


def started_here(rec):
    sid = session_id()
    return bool(sid) and rec.get("started_by") == sid


def in_scope(rec):
    """Whether this session started the worker, or its repo is this folder's. Reads the record and repo ids only:
    callers ask before they touch the worker's task."""
    if started_here(rec):
        return True
    theirs = rec.get("repo_id") or (repo_id(rec["repo"]) if rec.get("repo") else None)
    return bool(theirs) and same_repo(theirs, repo_id(here()))


def allowed(rec):
    return SCOPE == "all" or in_scope(rec)


def load_allowed(key):
    """The record of `status KEY`, `answer` and `resume`: exits for no worker, or another project's."""
    rec = load(key)
    if rec is None:
        sys.exit(f"tempo_fleet: no worker {key}")
    if not allowed(rec):
        sys.exit(f"tempo_fleet: {key} belongs to another project: run this from {rec.get('repo')}")
    return rec


# ---------------------------------------------------------------- helpers

def run(cmd, timeout=60, **kw):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def tell(rec, status, text, again=False):
    """Notify once per (status, text): the supervisor polls, and a repeat would nag. A WAITING worker whose task
    waits goes through the notifier's alert (the worker's own `wait` may have sent it already: the ledger then
    sends nothing); every other status is a fleet event, titled `TEMPO fleet <KEY>`.
    again: the worker's question is open again after an answer that was not used, so it is alerted once more."""
    mark = f"{status}|{text}"
    if rec.get("notified") == mark:
        return rec
    parent_held = False
    if (rec.get("fleet") or {}).get("notify", True) and os.environ.get("TEMPO_FLEET_NOTIFY") != "0":
        st = task_state(rec) if status == "WAITING" else None
        tempo_notify._SETTINGS.clear()  # the supervisor lives for hours: a failed or old settings read must not stay
        for folder, seq in tempo_notify.question_waits(task_dir(rec)) if again else ():
            tempo_notify.reopened(folder, seq)  # before the alert: only channels that were told before get this one
        if st and st.get("status") == "WAITING-ON-JORGE":
            tempo_notify.alert(task_dir(rec), st.get("wait_seq"), source="fleet")
        elif status == "WAITING" and tempo_notify.all_held([(f, cs.get("wait_seq")) for f, cs in child_waits(st)]):
            parent_held = True  # not marked as told: once a hold ends, the next report sends the banner
        else:
            tempo_notify.event(rec, status, text)
    if parent_held:
        return rec
    return update(rec["key"], notified=mark) or rec


def task_dir(rec):
    """The worker's task folder: the newest top-level task under <cwd>/.tempo whose state.json carries
    fleet: KEY (tempo_state.py init records $TEMPO_FLEET), written since this record was made."""
    if rec.get("task_dir") and tempo_state.is_task(rec["task_dir"]):
        return Path(rec["task_dir"])
    best = None
    for folder, st in tempo_state.tasks(rec["cwd"]):
        if st.get("fleet") != rec["key"] or st.get("parent") or st.written < rec["created"] - 1:
            continue
        if best is None or st.written > best[1].written:
            best = folder, st
    if best is None:
        return None
    best = best[0]
    try:
        update(rec["key"], task_dir=str(best), task=best.name)
    except tempo_os.Unreadable:
        pass  # only a cache of the folder found: the next look finds it again
    rec.update(task_dir=str(best), task=best.name)
    return best


def _read_state(d):
    """The state of the task folder `d` (a Path), with its write time, or None when it is no task. Takes no lock.
    StoreError when it cannot be read."""
    return tempo_state.read(d)


def unread_state(rec):
    """The state.json that cannot be read and could be this worker's own, else None: none once its task is known, and
    one older than the record is another task's."""
    if rec.get("task"):
        return None
    unread = []
    tempo_state.tasks(rec["cwd"], unreadable=unread)
    for folder, _ in unread:
        path = folder / "state.json"  # an old file the store does not know, else the task itself is named
        if not os.path.lexists(path):
            path = folder
        try:
            written = os.stat(path).st_mtime
        except (OSError, ValueError):
            written = None
        if written is None or written >= rec["created"] - 1:
            return path
    return None


def task_state(rec):
    d = task_dir(rec)
    if d is None:
        return None
    return _read_state(d)


def waiting_line(rec, st):
    """The `TEMPO WAITING:` line of the task's open stop, or of each child or slice that waits (child_waits),
    one per line; None when nothing waits."""
    if st and st.get("status") == "WAITING-ON-JORGE" and st.get("waiting"):
        return f"TEMPO WAITING: {st['task']} {st['stage']} {(Path(rec['task_dir']) / st['waiting']).as_posix()}"
    lines = [f"TEMPO WAITING: {cs.get('task')} {cs.get('stage')} {(folder / cs['waiting']).as_posix()}"
             for folder, cs in child_waits(st) if cs.get("waiting")]
    return "\n".join(lines) or None


def asked(st):
    """The question state.json waits on (stage, file and the wait's number), else None. The number (`wait_seq`,
    raised by each new `tempo_state.py wait`) tells a question asked again on the same file, after an answer,
    from the one answered. A parent that does not wait itself asks what its waiting children or slices ask: their
    stop stays in their own folder (orchestrator 6.6.8), and only a CHILD-STOPPED reaches a workspace parent."""
    if not st:
        return None
    if st.get("status") == "WAITING-ON-JORGE":
        return f"{st.get('stage')}|{st.get('waiting') or ''}|{st.get('wait_seq') or 0}"
    kids = [f"{folder}|{cs.get('stage')}|{cs.get('waiting') or ''}|{cs.get('wait_seq') or 0}"
            for folder, cs in child_waits(st)]
    return ("children|" + ";".join(kids)) if kids else None


def quiet_since(rec):
    """The newest write to the task's state or history, else the launch."""
    times = [rec.get("launched") or rec["created"], rec.get("last_working") or 0]
    d = rec.get("task_dir")
    if d:
        times.append(tempo_state.touched(d))
    return max(times)


child_states = tempo_notify.child_states  # one walk for the fleet and the notifier


def own_prs(st):
    """The PR urls state.json records for this task itself: its main PR, then its other PRs (empty ones too)."""
    return [st.get("pr")] + [p.get("url") for p in st.get("prs") or [] if isinstance(p, dict)]


def pr_of(st):
    """The task's main PR, else its first one; a workspace parent's is its first child's."""
    if not st:
        return None
    return next((u for t in [st] + [cs for _, cs in child_states(st)] for u in own_prs(t) if u), None)


def prs_all(st):
    """Every PR url of the task, deduped in order: its main PR, its other PRs, then each child's."""
    if not st:
        return []
    return list(dict.fromkeys(u for t in [st] + [cs for _, cs in child_states(st)] for u in own_prs(t) if u))


GH_TIMEOUT = 10  # seconds per gh call in `status`: a slow or offline gh gives `?`, never a hung notifier


def ci_word(checks):
    """One word for a PR's checks (`gh pr checks --json bucket`): red once any failed or was cancelled, else pending
    while any runs, else green; none when the PR has no checks."""
    buckets = [c.get("bucket") for c in checks if isinstance(c, dict)]
    if not buckets:
        return "none"
    if any(b in ("fail", "cancel") for b in buckets):
        return "red"
    return "pending" if "pending" in buckets else "green"


REVIEW_WORDS = {"CHANGES_REQUESTED": "changes-requested", "APPROVED": "approved", "REVIEW_REQUIRED": "review-required"}


def standing_request(reviews):
    """`changes-requested` when the latest APPROVED, CHANGES_REQUESTED or DISMISSED review of some author is
    CHANGES_REQUESTED (GitHub leaves reviewDecision empty on a base with no review rule), else ''."""
    latest = {}
    for r in reviews if isinstance(reviews, list) else []:
        if not isinstance(r, dict) or r.get("state") not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            continue
        who = (r.get("author") or {}).get("login") if isinstance(r.get("author"), dict) else None
        who = who or "?"
        if who not in latest or str(r.get("submittedAt") or "") >= str(latest[who].get("submittedAt") or ""):
            latest[who] = r
    return "changes-requested" if any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()) else ""


def pr_look(url, ignored=(), quiet=None):
    """{"url", "state", "ci"[, "base", "head"]} of one PR, read now with gh through tempo_ci (as the dashboard reads it). state: OPEN,
    MERGED, CLOSED, or `?` when gh is missing, fails or times out. ci: green, pending, red or none for an OPEN PR, `-`
    for a MERGED or CLOSED one (not read), `?` when it could not be read. An OPEN PR also gets `merge` (`conflicts` for
    mergeable CONFLICTING or merge state DIRTY, `behind` for BEHIND) and `review` (`changes-requested`, `approved`,
    `review-required`) from the same `pr view` answer, each only when there is a word, and `draft` when it is one. With reviewDecision empty,
    `review` is `changes-requested` when the latest decisive review of any author (the `reviews` field of the same
    call) requests changes. A check in `ignored` (pr.ignored_checks) counts as passed, and so
    does one that the watch found red on the base too, while the PR is at the head it saw (`quiet`: {head, base_red})."""
    out = {"url": url, "state": "?", "ci": "?"}
    if not tempo_os.which("gh"):
        return out
    gone = (OSError, RuntimeError, ValueError, AttributeError, subprocess.TimeoutExpired)
    try:
        view = tempo_ci.pr_view(None, url, timeout=GH_TIMEOUT, reviews=True)
        out["state"] = str(view.get("state") or "?")
    except gone:
        return out
    if view.get("baseRefName"):
        out["base"] = view["baseRefName"]
    if view.get("headRefOid"):
        out["head"] = view["headRefOid"]
    if out["state"] in ("MERGED", "CLOSED"):
        out["ci"] = "-"
    elif out["state"] == "OPEN":
        merge = ("conflicts" if view.get("mergeStateStatus") == "DIRTY" or view.get("mergeable") == "CONFLICTING"
                 else "behind" if view.get("mergeStateStatus") == "BEHIND" else "")
        review = REVIEW_WORDS.get(view.get("reviewDecision") or "", "") or standing_request(view.get("reviews"))
        out.update({k: v for k, v in (("merge", merge), ("review", review), ("draft", bool(view.get("isDraft")))) if v})
        if quiet and quiet.get("head") and quiet["head"] == view.get("headRefOid"):  # a push makes that answer an old one
            ignored = [*ignored, *(quiet.get("base_red") or [])]
        try:
            out["ci"] = ci_word(tempo_ci.skip_ignored(tempo_ci.pr_checks(None, url, timeout=GH_TIMEOUT), ignored)[0])
        except gone:
            pass
    return out


def ignored_checks(st, task_dir):
    """{PR url: names} of the checks that count as passed: pr.ignored_checks of the PR's own repo (the rules.json CI-WAIT
    wrote beside its files)."""
    tasks = ([(Path(task_dir), st)] if task_dir else []) + child_states(st)
    out = {}
    for folder, t in tasks:
        for url, _, _, files in pr_watches(Path(folder), t, "."):
            try:
                out[url] = list(tempo_ci.read_rules(files / "rules.json")["ignored_checks"])
            except (OSError, ValueError, AttributeError):
                pass
    return out


def quiet_of(st):
    """{PR url: what its last GREEN watch saw}, the children's PRs included."""
    return {e.get("url"): e["quiet"] for t in [st] + [cs for _, cs in child_states(st)] for e in t.get("prs") or []
            if isinstance(e, dict) and isinstance(e.get("quiet"), dict)}


def pr_status(st, task_dir=None):
    """pr_look of each of the task's PRs (prs_all), a few at a time; [] and no gh call when it has none."""
    urls = prs_all(st)
    if not urls:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
        ignored, quiet = ignored_checks(st, task_dir), quiet_of(st)
        return list(pool.map(lambda u: pr_look(u, ignored.get(u, ()), quiet.get(u)), urls))


def pr_lines(looks):
    """One `  PR: <url>  state <STATE>  ci <word>[ · conflicts| · behind][ · review <word>][ · draft]` line per PR, under the
    worker's line."""
    return [f"  PR: {x['url']}  state {x['state']}  ci {x['ci']}" + (f" · {x['merge']}" if x.get("merge") else "")
            + (f" · review {x['review']}" if x.get("review") else "") + (" · draft" if x.get("draft") else "") for x in looks]


def pr_wait(st):
    """A task that TEMPO 0.54.0 or older left waiting on the merge, an approval or a re-review of its green PR (pr.md at
    CI-WAIT). No task waits so any more: a bare `/tempo:resume` ends it (resume 4.2). A pr.md wait outside CI-WAIT
    is that version's draft or HIGH-risk GATE-PR (gate_wait): a question, which only his words answer."""
    return bool(st and st.get("status") == "WAITING-ON-JORGE" and st.get("stage") == "CI-WAIT"
                and Path(st.get("waiting") or "").name == "pr.md")


def gate_wait(st):
    """The GATE-PR of a --draft run or of a HIGH known risk as TEMPO 0.54.0 or older left it: pr.md outside CI-WAIT.
    Only Jorge's words answer it (resume step 5)."""
    return bool(st and st.get("status") == "WAITING-ON-JORGE" and st.get("stage") != "CI-WAIT"
                and Path(st.get("waiting") or "").name == "pr.md")


def child_waits(st):
    """(folder, state) of each workspace child or slice that waits on Jorge with a question. A child an older
    version left waiting on its merge (pr_wait) is no question: the parent's CI-WAIT watches it (6.8.1)."""
    return [(folder, cs) for folder, cs in child_states(st)
            if cs.get("status") == "WAITING-ON-JORGE" and not pr_wait(cs)]


def watch_parked(st):
    """A task's state says it sits at a CI watch and nothing else: Next is a watch line (orchestrator 3.12.1 step 1,
    a workspace parent's 6.8.1 line), not a CI round's step (3.12.1 step 5 keeps the stage CI-WAIT for the whole
    round) nor the reading of PR reviews (2.8) or a follow-up."""
    return bool(st and st.get("stage") == "CI-WAIT" and st.get("status") == "RUNNING"
                and WATCH_NEXT_RE.match(st.get("next") or ""))


def ci_parked(st):
    """The task waits only on its PRs' CI: watch_parked, and for a workspace parent every child in CI-WAIT is either
    parked at its watch too or still waits for 6.8 to mark its PR ready (none is inside a round)."""
    if not watch_parked(st) or child_waits(st):  # a child that stops for Jorge (CI-STUCK, ...) waits on him, not CI
        return False
    for _, cs in child_states(st):
        if (cs.get("stage") == "CI-WAIT" and cs.get("status") == "RUNNING" and not watch_parked(cs)
                and not str(cs.get("next") or "").startswith("Workspace 6.8")):
            return False
    return True


def minutes(rec):
    total = 0.0
    for r in rec.get("runs") or []:
        total += (r.get("end") or now()) - r["start"]
    return round(total / 60, 1)


def turns(rec):
    return sum(r.get("turns") or 0 for r in rec.get("runs") or [])


def usd(rec):
    vals = [r["usd"] for r in rec.get("runs") or [] if r.get("usd") is not None]
    return round(sum(vals), 2) if vals else None


def end_run(rec, **fields):
    runs = rec.get("runs") or []
    if runs and not runs[-1].get("end"):
        runs[-1].update(end=now(), **fields)
    elif runs:
        runs[-1].update(**fields)
    return update(rec["key"], runs=runs) or rec


def ledger(rec, status):
    st, _ = _state_or_why(rec)  # a task that cannot be read never keeps the row out
    row = [stamp(), rec["key"], rec.get("task") or "", rec["repo"], rec["flow"], rec.get("lane") or "",
           rec.get("backend") or "", status, str(minutes(rec)), str(turns(rec)),
           "" if usd(rec) is None else f"{usd(rec):.2f}", str(rec.get("limits_hit") or 0),
           str(rec.get("denied") or 0), pr_of(st) or ""]
    columns = LEDGER_HEAD.rstrip("\n").split("\t")
    kept = {name: x.replace("\t", " ") for name, x in zip(columns, row)}
    began, said = now(), False
    while True:
        try:
            tempo_state.add_record("ledger", kept)
            return
        except tempo_state.StoreError as e:  # the worker's end is recorded and told all the same
            line = "\t".join(kept.values())
            if not SUPERVISING:  # a command cannot wait: the row is printed for you
                log(rec["key"], f"ledger row not kept: {e}: {line}")
                print(f"tempo_fleet: {rec['key']}: ledger row not kept: {e}\n{line}", file=sys.stderr)
                return
            if now() - began >= LEDGER_MAX:
                log(rec["key"], f"ledger row not kept, given up: {e}: {line}")
                return
            if not said:
                log(rec["key"], f"ledger row not kept yet: {e}; it is written again at each poll")
                said = True
            time.sleep(poll_seconds(rec))


# ---------------------------------------------------------------- worker command line

def user_settings():
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        return json.loads((base / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def worker_settings(keep, chain=True):
    """--settings for a worker: every enabled plugin off but tempo and fleet.keep_plugins, the default output
    style, no confirmation dialog for the permission mode the fleet chose, and `tempo_usage.py record` as its status
    line, which keeps the account's usage readings fresh for the campaign. When `chain` is true and the user has a
    status line of their own (a `command` in their settings.json), the recorder gets it as `--chain <command>`: it
    runs it with the same input and shows its output, so the worker keeps the user's status line."""
    keep = set(keep or [])
    plugins = {}
    for pid, on in (user_settings().get("enabledPlugins") or {}).items():
        name = pid.split("@")[0]
        if on and name != "tempo" and name not in keep and pid not in keep:
            plugins[pid] = False
    # the worker's status line keeps the account's usage readings (rate_limits) for the campaign (tempo_usage.py)
    argv = [sys.executable, str(Path(__file__).resolve().with_name("tempo_usage.py")), "record"]
    mine = user_settings().get("statusLine")
    if chain and isinstance(mine, dict) and mine.get("type") == "command" and isinstance(mine.get("command"), str) \
            and mine["command"].strip():
        argv += ["--chain", mine["command"]]
    usage = shlex.join(argv)
    return {"enabledPlugins": plugins, "outputStyle": "default", "skipDangerousModePermissionPrompt": True,
            "statusLine": {"type": "command", "command": usage}}


def first_message(rec):
    if rec.get("task"):
        return f"/tempo:resume {rec['task']}"
    parts = [FLOWS[rec["flow"]], "--auto", "--no-explain"]  # config task.explain would stop it (1.0.4)
    if rec.get("lane") and rec["flow"] != "plan":
        parts += ["--lane", rec["lane"]]
    if rec.get("plan_only") and rec["flow"] != "plan":
        parts.append("--plan-only")
    needs = [b for k in stack_keys(rec) if (b := branch_below(rec, k))]
    if needs:  # orchestrator 1.0.9: a script picks the base from them
        parts += ["--needs", ",".join(needs)]
    return " ".join(parts) + " " + rec["request"] + deps_note(rec)


def stack_keys(rec):
    """The workers whose code this one needs. A record of 0.54.0 or older has the one `stack_on`, which stays the first."""
    return rec.get("stacks_on") or ([rec["stack_on"]] if rec.get("stack_on") else [])


def branch_below(rec, key):
    """The task branch of `key` that rec's task can start on, else None: a plan, a workspace task (6.1.1 keeps each
    repo's base) or a task of another repo has none."""
    dep = load(key) or {}
    st = task_state(dep) if dep.get("cwd") else None
    if not st or st.get("flow") == "WORKSPACE" or not pr_of(st) or (Path(rec["cwd"]) / ".tempo" / "workspace.yaml").is_file():
        return None
    ids = [r.get("repo_id") or (repo_id(r["repo"]) if r.get("repo") else None) for r in (rec, dep)]
    return st.get("task_branch") if all(ids) and same_repo(*ids) else None


def deps_note(rec):
    notes = []
    for k in rec.get("after") or []:
        dep = load(k) or {}
        st = task_state(dep) if dep.get("cwd") else None
        where = pr_of(st) or (f"{dep['task_dir']}/spec.md" if dep.get("task_dir") else k)
        if k in stack_keys(rec) and branch_below(rec, k):
            notes.append(f"It builds on fleet task {k} ({where}): name in the spec what this task needs from it.")
        elif k in stack_keys(rec):
            notes.append(f"It needs the change of fleet task {k} ({where}), which this checkout may not hold yet: write "
                         "\"Depends on <that PR>\" in the PR text.")
        else:
            notes.append(f"It comes after fleet task {k} ({where}).")
    return (" Fleet note: " + " ".join(notes)) if notes else ""


def worker_argv(rec, message, headless):
    f = rec["fleet"]
    lane = rec.get("lane")
    argv = ["claude"] + (["-p"] if headless else []) + [message]
    if headless:
        argv += ["--output-format", "stream-json", "--verbose"]
    model = (f.get("models") or {}).get(lane) if lane else None
    effort = (f.get("effort") or {}).get(lane) if lane else None
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    if f.get("permission_mode"):
        argv += ["--permission-mode", f["permission_mode"]]
    argv += ["--session-id", rec["session_id"], "--name", f"tempo-fleet {rec['key']}",
             "--settings", json.dumps(worker_settings(f.get("keep_plugins"), chain=f.get("chain_status_line", True))),
             # AskUserQuestion too (#226, #233): a dialog blocks `answer`, so a worker asks only through the wait
             "--disallowedTools", "ScheduleWakeup,CronCreate,AskUserQuestion"]
    if headless and f.get("max_usd"):
        argv += ["--max-budget-usd", str(f["max_usd"])]
    return argv


def worker_env(rec, headless):
    env = {"TEMPO_FLEET": rec["key"], "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1"}
    for k in ("CLAUDE_CONFIG_DIR", *tempo_procs.STORE_ENV):  # the worker's commands and status line use this store
        if os.environ.get(k):
            env[k] = os.environ[k]
    if headless:
        env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] = "0"
        if rec["fleet"].get("ci_detach", True):
            env["TEMPO_FLEET_CI"] = "detach"
    return env


# ---------------------------------------------------------------- backends

def in_login_shell(argv):
    """argv as `herdr-app do space.new` runs it: through the account's login shell, so it gets what that shell's rc
    files set, and with a shell left on the screen once it ends. As it is on Windows."""
    if tempo_os.WINDOWS:
        return argv
    import pwd  # POSIX only
    try:
        shell = pwd.getpwuid(os.getuid()).pw_shell
    except KeyError:
        shell = ""
    if Path(shell).name == "fish":
        script = "command $argv[2..]; exec $argv[1] -li"
    else:
        shell = shell if Path(shell).name in ("sh", "bash", "zsh", "dash", "ksh") else "/bin/sh"
        script = '"$@"; exec "$0" -li'
    return [shell, "-lic", script, shell, *argv]


def term_name(key, lower=False, limit=None):
    """tempo-fleet-<key> as a terminal or tmux session name. A key the name cannot hold as it is (a '.', upper case
    for hc, or too long) gets a short hash of the key, so two keys never share a name (AV-1.2 and AV-1-2, ab and AB)."""
    safe = re.sub(r"[^a-z0-9_-]" if lower else r"[^A-Za-z0-9_-]", "-", key.lower() if lower else key)
    name = "tempo-fleet-" + safe
    if safe == key and (limit is None or len(name) <= limit):
        return name
    tag = "-" + hashlib.sha1(key.encode()).hexdigest()[:8]
    room = (limit - len(tag)) if limit else len(name)
    return name[:room] + tag


def launch_argv(key, argv, env, ext="launch.json"):
    """What the backend runs to start argv with env. POSIX: an `env` prefix. Windows has no `env`, and PowerShell 5.1
    loses the quotes inside an argument (the --settings JSON, the request): both go into a file, and the backend gets
    this interpreter running `_exec` on it, plain paths only."""
    if not tempo_os.WINDOWS:
        return ["env", *[f"{k}={v}" for k, v in env.items()], *argv]
    spec = log_path(key, ext)
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(json.dumps({"argv": argv, "env": env}), encoding="utf-8")
    return [sys.executable, str(Path(__file__).resolve()), "_exec", str(spec)]


# the quoted shim-relative path that stands right before %*: what an npm shim runs
SHIM_TARGET_RE = re.compile(r'"(?:%dp0%|%~dp0)\\?([^"%\r\n]*)"[ \t]*%\*', re.IGNORECASE)


def shim_command(shim, avoid=()):
    """What a .cmd or .bat shim runs, as an argv head that needs no cmd.exe, else None."""
    try:
        m = SHIM_TARGET_RE.search(Path(shim).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not m:
        return None
    target = os.path.join(os.path.dirname(shim), *PureWindowsPath(m[1]).parts)
    if not os.path.isfile(target) or tempo_os.inside_cwd(target, avoid):
        return None
    suffix = os.path.splitext(target)[1].lower()
    if suffix == ".exe":
        return [target]
    if suffix not in (".js", ".cjs", ".mjs"):
        return None
    node = os.path.join(os.path.dirname(shim), "node.exe")
    if not os.path.isfile(node):
        node = tempo_os.on_path("node", avoid)
    return [node, target] if node and node.lower().endswith(".exe") else None


def launch_command(argv, avoid=()):
    """(the argv to run, None) for a launch argv, else (None, why not). cmd.exe reads its line again, so the request
    could break its arguments or run a command of its own: a .cmd or .bat is never started."""
    name = argv[0]
    program = name if os.path.dirname(name) else tempo_os.on_path(name, avoid)
    if not program:
        return None, f"tempo_fleet: {name} is not on PATH"
    if not program.lower().endswith((".cmd", ".bat")):
        return [program, *argv[1:]], None
    head = shim_command(program, avoid)
    if head:
        return [*head, *argv[1:]], None
    return None, (f"tempo_fleet: {program} would run through cmd.exe, which cannot take the request safely; "
                  f"put claude.exe first on PATH")


def exec_launch(path):
    """`_exec FILE`: run the worker a launch file holds, as a child on this terminal (on Windows exec would end this
    process, and the terminal with it). Returns its exit code."""
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    os.environ.update(spec["env"])
    command, refusal = launch_command(spec["argv"])
    if refusal:
        print(refusal, file=sys.stderr)
        return 127
    child = subprocess.Popen(command)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is the child's to handle
    return child.wait()


class Unreachable(RuntimeError):
    """The terminal backend did not answer (an hc server that fails or times out for a moment): the session may still
    run. Never read as the session's end."""


class StateUnread(Unreachable):
    """A state.json that could be the worker's own cannot be read: the worker is not ended."""

    def __init__(self, path):
        super().__init__(f"{path} cannot be read")
        self.path = path


class NotOurs(Exception):
    pass


class NotStarted(RuntimeError):
    """The backend refused: no session was started."""


class Unsent(tempo_state.StoreError):
    """The record could not be marked, so nothing was typed."""


class SentUnrecorded(tempo_state.StoreError):
    """The words are in the session and the record does not say so."""


class Hc:
    name = "hc"

    @staticmethod
    def available():
        if not tempo_os.which("hc"):
            return False, "hc not on PATH"
        r = run(["hc", "server", "status", "--json"], timeout=15)
        return (r.returncode == 0, "hc server answers" if r.returncode == 0 else f"hc server status failed: {r.stderr.strip()[:200]}")

    @staticmethod
    def term_name(key):
        return term_name(key, lower=True, limit=32)  # hc run --name: 1-32 of a-z 0-9 - _

    @staticmethod
    def space_name(key):
        """The worker's space in the Herdr window: marked, so it is not taken for one you opened for the ticket (#283)."""
        return f"tempo: {key}"

    @staticmethod
    def parent_of(rec):
        """The terminal the worker is a helper of: the one `start` ran in, else the one this process runs in (a record
        started outside herdr, or whose launcher ended). None when neither is live (#376)."""
        for t in dict.fromkeys((rec.get("parent_terminal"), os.environ.get("HC_TERMINAL_ID"))):
            if not t:
                continue
            r = run(["hc", "get", t, "--json"], timeout=30)
            try:
                if r.returncode == 0 and json.loads(r.stdout).get("state") == "live":
                    return t  # hc also takes a finished parent, which lists no helpers
            except (ValueError, AttributeError):
                pass
        return None

    def launch(self, rec, argv, env):
        line = launch_argv(rec["key"], argv, env)
        labels = [f"tempo-fleet={rec['key']}", f"tempo-fleet-run={rec['run_id']}"]
        parent = self.parent_of(rec)
        space = sid = why = None
        if not parent:
            got, why = self.open_space(rec, line, labels)
            if got:
                return got
        else:
            # space.new takes no parent. Herdr shows a terminal labelled with a space id it does not know as a new
            # space, and lists it under its parent too. With the window closed, the space shows when it opens. The
            # label also stops Herdr's kill of the parent from ending the worker, so it is set without herdr-app too.
            space = "sp" + uuid.uuid4().hex
        if why:
            log(rec["key"], f"no Herdr space ({why}): a background terminal instead")
            # a space that was made may have started claude with this session id: never run a second one on it
            if "--session-id" in argv:
                sid = str(uuid.uuid4())
                argv = list(argv)
                argv[argv.index("--session-id") + 1] = sid
            # its own file: a space that opens late still reads the first one, with the first session id
            line = launch_argv(rec["key"], argv, env, "launch2.json")
        if space:  # tempo-fleet-space: the space that is this run's to name, should the launch be recovered later
            labels += [f"herdr.space={space}", f"tempo-fleet-space={space}"]
            line = in_login_shell(line)
        name = self.term_name(rec["key"])
        cmd = ["hc", "run", "--bg", "--json", "--name", name, "--cwd", rec["cwd"],
               *[x for lb in labels for x in ("--label", lb)],
               *(["--parent", parent] if parent else ["--no-parent"]), "--no-notify", "--outlive-parent", "--", *line]
        r = run(cmd, timeout=60)
        if r.returncode != 0:  # 127: hc did not answer in time, and may still open the session
            why = f"hc run failed: {(r.stderr or r.stdout).strip()[:300]}"
            raise (RuntimeError if r.returncode == 127 else NotStarted)(why)
        try:
            address = json.loads(r.stdout)["address"]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(f"hc run printed no address: {r.stdout.strip()[:300]}")
        got = {"terminal": address, "name": name, "space": None}
        if space and name_space(space, self.space_name(rec["key"])):
            got.update(space=space, name=self.space_name(rec["key"]))
        elif space:
            log(rec["key"], f"the Herdr space of {address} was not named '{self.space_name(rec['key'])}'")
        if sid:
            got["session_id"] = sid
        return got

    def open_space(self, rec, argv, labels):
        """The worker as a space named `tempo: <KEY>` in the Herdr window, its terminal labelled as `hc run` would label it.
        (got, None) when it opened; (None, why) when the window did not answer or the terminal could not be labelled.
        A space it made that way is closed, since a worker without its labels is one the fleet would never touch
        again. RuntimeError when such a space may run and cannot be found: a background terminal next to it would be
        a second copy of the worker."""
        app = tempo_os.which("herdr-app")
        if not app:
            return None, None
        before = herdr_spaces()
        if before is None:
            return None, "herdr-app ls did not answer"
        # argv only, never `task`: Claude shows a `task` as its first message and never runs it
        name = self.space_name(rec["key"])
        spec = {"name": name, "folder": rec["cwd"], "argv": argv, "focus": False}
        r = run([app, "do", "space.new", json.dumps(spec)], timeout=60)
        space = terminal = None
        if r.returncode == 0:
            try:
                out = json.loads(r.stdout)
                space, terminal = (_ref(out.get(k)) for k in ("space", "terminal"))
            except (ValueError, AttributeError):
                pass
        if terminal:
            lr = run(["hc", "label", terminal, *labels], timeout=30)
            if lr.returncode == 0:
                return {"terminal": terminal, "name": name, "space": space}, None
            why = f"hc label {terminal} failed: {(lr.stderr or lr.stdout).strip()[:200]}"
        elif r.returncode != 0:
            why = f"herdr-app space.new: {(r.stderr or r.stdout).strip()[:200]}"
        else:
            why = f"herdr-app space.new printed no terminal: {r.stdout.strip()[:200]}"
        if space:
            close_space(space)
            return None, why
        # space.new may have made the space anyway (a timeout): close the spaces of that name that are new since then
        after = herdr_spaces()
        if after is None:
            raise RuntimeError(f"{why}; could not list the Herdr spaces again to close one it may have made, so no "
                               f"second copy starts: look for a space named '{name}' in the Herdr window")
        new = [i for i, (n, _) in after.items() if i not in before and n == name]
        for i in new:
            close_space(i)
        if not new and terminal:
            run(["hc", "kill", terminal], timeout=60)
        return None, why

    def look(self, rec):
        """("found", what launch() gives), ("none", None) or ("unknown", why): the session of this run, by its
        label."""
        r = run(["hc", "ls", "--json"], timeout=30)
        if r.returncode != 0:
            return "unknown", f"hc ls failed (exit {r.returncode}): {(r.stderr or r.stdout).strip()[:200]}"
        try:
            listed = json.loads(r.stdout)
            if isinstance(listed, dict):
                listed = listed["terminals"]
            found = [(t["address"], t.get("labels")) for t in listed]
        except (ValueError, KeyError, TypeError, AttributeError):
            return "unknown", "hc ls printed no list of terminals"
        known = {}
        for address, labels in found:
            if labels is None:  # a listing without labels: ask for this one
                labels = self.labels_of(address)
                if labels is None:
                    continue  # hc knows no such terminal
                if labels is False:
                    return "unknown", f"hc get {address} gave no answer"
            known[address] = labels
            if isinstance(labels, dict) and labels.get("tempo-fleet-run") == rec["run_id"]:
                spaces = herdr_spaces()
                space = space_of(address, spaces)
                if space and space == labels.get("tempo-fleet-space") and spaces[space][0] != self.space_name(rec["key"]):
                    space = space if name_space(space, self.space_name(rec["key"])) else None  # a helper's, unnamed
                got = {"terminal": address, "space": space,
                       "name": self.space_name(rec["key"]) if space else self.term_name(rec["key"])}
                if spaces is None and tempo_os.which("herdr-app"):
                    got["space_unread"] = True  # it may be in one all the same: `stop` asks again
                return "found", got
        if not tempo_os.which("herdr-app"):
            return "none", None
        # a space is made before its terminal is labelled: an unlabelled one in the worker's space may be this run's
        spaces = herdr_spaces()
        if spaces is None:
            return "unknown", "the Herdr spaces could not be listed"
        name = self.space_name(rec["key"])
        for _, terminals in (x for x in spaces.values() if x[0] == name):
            for address in terminals:
                labels = known[address] if address in known else self.labels_of(address)
                if labels is None:
                    continue
                if not (labels and labels.get("tempo-fleet-run")):
                    return "unknown", f"the space '{name}' holds terminal {address} without a run label"
        return "none", None

    @staticmethod
    def labels_of(address):
        """The labels of one terminal, None when hc knows no such terminal, False when it cannot be asked."""
        g = run(["hc", "get", address, "--json"], timeout=30)
        try:
            return json.loads(g.stdout).get("labels") or {}
        except (ValueError, AttributeError):
            return None if '"not_found"' in (g.stderr or "") + (g.stdout or "") else False

    def look_command(self, rec):
        return f"hc ls --json (label tempo-fleet-run={rec.get('run_id')})"

    def info(self, rec, strict=False):
        """`hc get` of the worker's terminal, None when it is gone. NotOurs when its labels are not this run's.
        strict: a reply that is no JSON object is Unreachable (could not ask), not "gone"."""
        r = run(["hc", "get", rec["terminal"], "--json"], timeout=30)
        if r.returncode != 0:
            if '"not_found"' in (r.stderr or "") + (r.stdout or ""):
                return None  # hc knows no such terminal: the session is gone
            raise Unreachable(f"hc get {rec['terminal']} failed (exit {r.returncode}): "
                              f"{(r.stderr or r.stdout).strip()[:200]}")
        try:
            info = json.loads(r.stdout)
        except ValueError:
            if strict:
                raise Unreachable(f"hc get {rec['terminal']} gave a reply that is not JSON")
            return None
        if strict and not isinstance(info, dict):
            raise Unreachable(f"hc get {rec['terminal']} gave a reply that is not a JSON object")
        labels = info.get("labels") or {}
        if labels.get("tempo-fleet") != rec["key"] or labels.get("tempo-fleet-run") != rec["run_id"]:
            raise NotOurs(f"terminal {rec['terminal']} does not carry tempo-fleet={rec['key']} of this run")
        return info

    @staticmethod
    def status(info):
        """The agent's status in `hc get --json`: an object there ({"app": ..., "state": "working"}), a plain
        string in `hc ls --json`. Either gives working, blocked, done or idle."""
        st = info.get("status")
        return st.get("state") if isinstance(st, dict) else st

    def probe(self, rec):
        info = self.info(rec)
        if info is None:
            return {"alive": False}
        return {"alive": info.get("state") == "live", "status": self.status(info), "turn": info.get("turn"),
                "pid": info.get("pid")}

    def read(self, rec, lines=40, strict=False):
        """The screen; "" when the read failed, None when strict."""
        self.info(rec)
        r = run(["hc", "read", rec["terminal"], "--lines", str(lines)], timeout=30)
        return r.stdout if r.returncode == 0 else None if strict else ""

    def send(self, rec, text):
        info = self.info(rec)
        if info is None or info.get("state") != "live":
            raise RuntimeError("the session ended")
        if self.status(info) == "blocked":
            raise RuntimeError(f"the session shows a dialog; attach with `hc attach {rec['terminal']}` and answer it")
        r = run(["hc", "send", rec["terminal"], text], timeout=120)
        if r.returncode == 127:
            raise SentUnrecorded(f"hc send did not answer, so the words may have been sent: {r.stderr.strip()[:200]}")
        if r.returncode != 0:
            raise RuntimeError(f"hc send failed: {(r.stderr or r.stdout).strip()[:300]}")

    def wait(self, rec, seconds):
        """Block until the session stops working (`hc wait`), at most `seconds`. False when hc could not wait."""
        start = now()
        r = run(["hc", "wait", rec["terminal"], "--timeout", str(max(1, int(seconds)))], timeout=seconds + 30)
        return r.returncode == 0 or now() - start >= 1

    def end(self, rec):
        info = self.info(rec)  # NotOurs: neither the terminal nor its space is touched
        # The space the fleet opened for this run's terminal is closed only while that terminal is all it holds:
        # closing a space ends every terminal in it, and the user may have opened a tab there.
        space = rec.get("space")
        close = bool(space) and space_holds_only(space, rec.get("terminal"))
        if info is not None:
            if info.get("state") == "live":
                run(["hc", "kill", rec["terminal"]], timeout=60)
            run(["hc", "rm", rec["terminal"]], timeout=30)
        if close:
            close_space(space)

    def attach(self, rec):
        if rec.get("space"):
            return f'Herdr space "{rec.get("name") or rec["key"]}" (or hc attach {rec.get("terminal")})'
        return f"hc attach {rec.get('terminal')}"


def _ref(v):
    """An id in herdr-app's output: a string, or an object carrying it."""
    if isinstance(v, dict):
        v = v.get("id") or v.get("terminal") or v.get("address")
    return v if isinstance(v, str) and v else None


def herdr_spaces():
    """{space id: (name, [its terminals])} from `herdr-app ls`, None when it does not answer."""
    app = tempo_os.which("herdr-app")
    if not app:
        return None
    r = run([app, "ls"], timeout=30)
    if r.returncode != 0:
        return None
    try:
        return {sp["id"]: (sp.get("name"), [t.get("terminal") for tab in sp.get("tabs") or []
                                            for t in tab.get("terminals") or []])
                for sp in json.loads(r.stdout).get("spaces") or []}
    except (ValueError, AttributeError, KeyError, TypeError):
        return None


def name_space(space, name):
    """Name the space Herdr makes for a labelled terminal, which it may list only a moment after the start. False when
    the window does not answer, never lists it or refuses the name."""
    for _ in range(10):
        spaces = herdr_spaces()
        if spaces is None:
            return False
        if space in spaces:
            app = tempo_os.which("herdr-app")
            return run([app, "do", "space.rename", json.dumps({"id": space, "name": name})], timeout=30).returncode == 0
        time.sleep(0.5)
    return False


def space_of(terminal, spaces):
    """The id of the space that holds the terminal, None when none does or `spaces` could not be listed."""
    return next((sid for sid, (_, terminals) in (spaces or {}).items() if terminal in terminals), None)


def space_holds_only(space, terminal):
    """True when the space is open and holds no terminal but this one (or none)."""
    spaces = herdr_spaces()
    if not spaces or space not in spaces:
        return False
    return set(spaces[space][1]) <= {terminal}


def close_space(space):
    app = tempo_os.which("herdr-app")
    if app:
        run([app, "do", "space.close", json.dumps({"id": space, "confirmed": True})], timeout=60)


class Tmux:
    name = "tmux"

    @staticmethod
    def available():
        if not tempo_os.which("tmux"):
            return False, "tmux not on PATH"
        r = run(["tmux", "-V"], timeout=10)
        return (True, r.stdout.strip() or "tmux") if r.returncode == 0 else (False, "tmux -V failed")

    @staticmethod
    def term_name(key):
        return term_name(key)

    def launch(self, rec, argv, env):
        name = self.term_name(rec["key"])
        if run(["tmux", "has-session", "-t", f"={name}"]).returncode == 0:
            raise NotStarted(f"a tmux session {name} already exists; end it first: {self.end_command(rec)}")
        # tmux reads an argument that ends in `;` as the end of a command: such a one is escaped
        line = [x[:-1] + "\\;" if x.endswith(";") else x for x in launch_argv(rec["key"], argv, env)]
        cmd = ["tmux", "new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", rec["cwd"], *line]
        tags = [["set-option", "-t", f"={name}", k, v]
                for k, v in (("@tempo-fleet", rec["key"]), ("@tempo-fleet-run", rec["run_id"]))]
        if not tempo_os.WINDOWS:  # in one command: no session is left without its tags
            cmd += [x for tag in tags for x in (";", *tag)]
        r = run(cmd)
        if r.returncode != 0:
            why = f"tmux new-session failed: {(r.stderr or r.stdout).strip()[:300]}"
            raise (RuntimeError if r.returncode == 127 else NotStarted)(why)
        if tempo_os.WINDOWS:  # its tmux may not take chained commands
            for tag in tags:
                run(["tmux", *tag])
        return {"terminal": name, "name": name}

    def end_command(self, rec):
        return f"tmux kill-session -t ={self.term_name(rec['key'])}"

    def look(self, rec):
        """As Hc.look: by the session's name and its run tag."""
        name = self.term_name(rec["key"])
        has = run(["tmux", "has-session", "-t", f"={name}"])
        if has.returncode == 127:
            return "unknown", f"tmux has-session {name} did not answer: {(has.stderr or '').strip()[:200]}"
        if has.returncode != 0:
            return "none", None
        tag = run(["tmux", "show-options", "-v", "-t", f"={name}", "@tempo-fleet-run"])
        if tag.returncode == 127:
            return "unknown", f"tmux show-options {name} did not answer: {(tag.stderr or '').strip()[:200]}"
        if tag.stdout.strip() == rec["run_id"]:
            return "found", {"terminal": name, "name": name}
        if not tag.stdout.strip():  # a session of that name with no tag yet may be this run's
            return "unknown", f"the tmux session {name} carries no run tag; end it first: {self.end_command(rec)}"
        return "none", None

    def look_command(self, rec):
        return f"tmux show-options -t ={self.term_name(rec['key'])}"

    def info(self, rec, strict=False):
        """None when the session is gone, NotOurs when its labels are not this run's. strict: tmux that cannot be
        asked (run()'s exit 127: a timeout, or no tmux to run) is Unreachable, not "gone"."""
        name = rec["terminal"]
        has = run(["tmux", "has-session", "-t", f"={name}"])
        if strict and has.returncode == 127:
            raise Unreachable(f"tmux has-session {name} did not answer: {(has.stderr or '').strip()[:200]}")
        if has.returncode != 0:
            return None
        got = {}
        for k in ("@tempo-fleet", "@tempo-fleet-run"):
            r = run(["tmux", "show-options", "-v", "-t", f"={name}", k])
            if strict and r.returncode == 127:
                raise Unreachable(f"tmux show-options {name} did not answer: {(r.stderr or '').strip()[:200]}")
            got[k] = r.stdout.strip()
        if got["@tempo-fleet"] != rec["key"] or got["@tempo-fleet-run"] != rec["run_id"]:
            raise NotOurs(f"tmux session {name} does not carry tempo-fleet={rec['key']} of this run")
        return {"state": "live"}

    def probe(self, rec):
        if self.info(rec) is None:
            return {"alive": False}
        tail = "\n".join(self.read(rec, 0).splitlines()[-8:])
        pid = run(["tmux", "display-message", "-p", "-t", f"={rec['terminal']}:", "#{pane_pid}"]).stdout.strip()
        return {"alive": True, "status": "working" if WORKING_RE.search(tail) else "idle", "turn": None,
                "pid": int(pid) if pid.isdigit() else None}

    def read(self, rec, lines=40, strict=False):
        r = run(["tmux", "capture-pane", "-p", "-t", f"={rec['terminal']}:", "-S", f"-{lines}"])
        return r.stdout if r.returncode == 0 else None if strict else ""

    def send(self, rec, text):
        if self.info(rec) is None:
            raise RuntimeError("the session ended")
        target = f"={rec['terminal']}:"
        r = run(["tmux", "send-keys", "-t", target, "-l", text])
        if r.returncode == 127:
            raise SentUnrecorded(f"tmux did not answer, so the words may have been sent: {r.stderr.strip()[:200]}")
        if r.returncode != 0:
            raise RuntimeError(f"tmux send-keys failed: {r.stderr.strip()[:300]}")
        run(["tmux", "send-keys", "-t", target, "Enter"])

    def end(self, rec):
        if self.info(rec) is not None:
            run(["tmux", "kill-session", "-t", f"={rec['terminal']}"])

    def attach(self, rec):
        return f"tmux attach -t {rec.get('terminal')}"


class Headless:
    name = "headless"
    proc = None  # the Popen of the run this supervisor started

    @staticmethod
    def available():
        return (True, "claude -p") if tempo_os.which("claude") else (False, "claude not on PATH")

    def launch(self, rec, argv, env):
        log = log_path(rec["key"], "jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        offset = log.stat().st_size if log.exists() else 0
        if tempo_os.WINDOWS:  # CreateProcess would look for a bare `claude` in the checkout; an npm shim needs cmd.exe
            argv, refusal = launch_command(argv, avoid=(rec["cwd"],))
            if refusal:
                raise NotStarted(refusal)
        out = open(log, "a", encoding="utf-8")
        try:
            Headless.proc = tempo_os.spawn(argv, cwd=rec["cwd"], env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                                           stdout=out, stderr=subprocess.STDOUT)
        finally:
            out.close()
        return {"terminal": str(Headless.proc.pid), "pid": Headless.proc.pid, "log_offset": offset}

    def look(self, rec):
        """As Hc.look: by the session id and the worker's name on a command line of the process listing. The id alone
        may be that of a session you resumed by hand."""
        try:
            table = tempo_procs.snapshot()
        except Exception as e:
            return "unknown", f"the process listing failed: {e}"
        if os.getpid() not in table:
            return "unknown", "the process listing did not answer"
        for pid, p in table.items():
            command = p.get("command") or ""
            if rec["session_id"] in command and f"tempo-fleet {rec['key']}" in command:
                return "found", {"terminal": str(pid), "pid": pid}
        return "none", None

    def look_command(self, rec):
        sid = rec.get("session_id")
        if tempo_os.WINDOWS:
            return ('powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object CommandLine -like '
                    f"'*{sid}*' | Select-Object ProcessId,CommandLine\"")
        return f"ps -ax -o pid=,command= | grep {sid}"

    @staticmethod
    def ours(rec, strict=False):
        """The recorded pid still runs the worker this run started (its session id is on the command line).
        strict: a `ps` that could not be asked (exit 127) or answered nothing is Unreachable, not "not ours"."""
        pid = rec.get("pid")
        if not pid or not tempo_os.alive(pid):
            return False
        if tempo_os.WINDOWS:
            return True
        r = run(["ps", "-o", "command=", "-p", str(pid)], timeout=10)
        if strict and (r.returncode == 127 or (r.returncode == 0 and not r.stdout.strip())):
            raise Unreachable(f"ps -p {pid} did not answer")
        return r.returncode == 0 and rec["session_id"] in r.stdout

    def probe(self, rec, strict=False):
        p = Headless.proc
        if p is not None and p.pid == rec.get("pid"):
            return {"alive": p.poll() is None, "status": "working" if p.poll() is None else None}
        return {"alive": self.ours(rec, strict), "status": "working"}

    def read(self, rec, lines=40):
        return ""

    def send(self, rec, text):
        raise RuntimeError("a headless worker takes no input; it is relaunched")

    def end(self, rec):
        if not self.ours(rec):
            return
        tempo_os.kill(rec["pid"], group=True)
        for _ in range(50):
            if not tempo_os.alive(rec["pid"]):
                return
            if Headless.proc is not None:
                Headless.proc.poll()
            time.sleep(0.1)
        tempo_os.kill(rec["pid"], force=True, group=True)

    def attach(self, rec):
        return f"claude --resume {rec.get('session_id')}  (log: {log_path(rec['key'], 'jsonl')})"


IMPLS = {"hc": Hc, "tmux": Tmux, "headless": Headless}


def backend_of(rec):
    return IMPLS[rec["backend"]]()


def choose_backend(forced="auto"):
    """(name, why). auto: hc when its server answers, else tmux, else headless."""
    if forced and forced != "auto":
        ok, why = IMPLS[forced].available()
        if not ok:
            raise RuntimeError(f"backend {forced} is not available: {why}")
        return forced, f"forced by config or flag ({why})"
    whys = []
    for name in BACKENDS:
        ok, why = IMPLS[name].available()
        if ok:
            return name, "; ".join(whys + [f"{name}: {why}"])
        whys.append(f"{name}: {why}")
    raise RuntimeError("no backend: " + "; ".join(whys))


# ---------------------------------------------------------------- stream-json (headless)

def read_run_log(rec, strict=False):
    """What the newest headless run's stream-json says: limit reset, cost, turns, denials, error.

    A `claude -p` run ends with one summary event; the run is read from where it began (log_offset). The account
    refused the run when a rate-limit event says so, when the API answered 429, or when the summary's text reads
    like the limit banner a live session shows (limit_line, the same test as the screen). strict: a log that exists
    and cannot be read is Unreachable, not an empty run."""
    out = {"limit": False, "resets_at": None, "usd": None, "turns": 0, "denied": 0, "error": None}
    try:
        with open(log_path(rec["key"], "jsonl"), encoding="utf-8", errors="replace") as f:
            f.seek(rec.get("log_offset") or 0)
            events = []
            for raw in f:
                try:
                    events.append(json.loads(raw))
                except ValueError:
                    pass
    except FileNotFoundError:
        return out
    except OSError as e:
        if strict:
            raise Unreachable(f"the run log cannot be read: {e}")
        return out
    events = [e for e in events if isinstance(e, dict)]
    infos = [e.get("rate_limit_info") or {} for e in events if e.get("type") == "rate_limit_event"]
    if infos:  # a headless run has no status line: its rate-limit events are the campaign's usage reading
        try:
            import tempo_usage
            tempo_usage.record_events(infos, os.path.getmtime(log_path(rec["key"], "jsonl")))
        except Exception as e:  # the reading is a help, never a reason to lose the run's end
            log(rec["key"], f"usage reading not kept: {e}")
    refused = list(infos)
    refused = [i for i in refused if i.get("status") == "rejected"]
    if refused:
        out["limit"], out["resets_at"] = True, next((i["resetsAt"] for i in reversed(refused) if i.get("resetsAt")), None)
    summary = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if summary is None:
        return out
    out["usd"] = summary.get("total_cost_usd")
    out["turns"] = int(summary.get("num_turns") or 0)
    out["denied"] = len(summary.get("permission_denials") or [])
    if summary.get("is_error"):
        said = summary.get("result") if isinstance(summary.get("result"), str) else ""
        out["error"] = (said.strip()[:300] or str(summary.get("subtype") or "error"))
        if summary.get("api_error_status") == 429 or limit_line(said) is not None:
            out["limit"] = True
    return out


def limit_line(text):
    """The index of the last line of `text` that is Claude Code's usage-limit banner, or None."""
    lines = text.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        line = re.sub(r"^[\W_]+", "", lines[i]).strip()
        if line and len(line) <= LIMIT_LINE_MAX and LIMIT_LINE_RE.match(line):
            return i
    return None


def screen_limit(text):
    """(hit, reset epoch or None) from the last lines of a session's screen. The reset time is read from the banner
    line and the lines after it only."""
    tail = [x for x in text.splitlines() if x.strip()][-8:]
    at = limit_line("\n".join(tail))
    if at is None:
        return False, None
    m = RESET_RE.search("\n".join(tail[at:]))
    if not m:
        return True, None
    day, hour, minute, ampm, tz = m.groups()
    hour, minute = int(hour), int(minute or 0)
    if ampm:
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    if hour > 23 or minute > 59:
        return True, None
    zone = None
    if tz:
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(tz.strip())
        except Exception:
            zone = None
    cur = dt.datetime.now(zone) if zone else dt.datetime.now().astimezone()
    at = cur.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day and int(day) != at.day:
        at = at + dt.timedelta(days=1)
    while at <= cur:
        at += dt.timedelta(days=1)
    return True, at.timestamp()


# ---------------------------------------------------------------- supervisor steps

def _record_launch(cur, got, session, message):
    """What one launch gave, into the record `cur`."""
    cur["runs"] = (cur.get("runs") or []) + [{"start": now(), "backend": cur["backend"], "terminal": got["terminal"],
                                              "session_id": session, "message": message[:300]}]
    cur.update(launched=now(), by_you=None, launching=None,
               **{k: v for k, v in got.items() if k in ("terminal", "pid", "name", "space", "space_unread",
                                                        "session_id", "log_offset")})


def launch(rec, message=None, resume=None):
    """Start a worker session (a new run) for the record. Returns the new record. The record says so before the backend
    is called: when that write is refused (StoreError) nothing is launched. Nothing is launched either when the record
    is no longer as `rec` was read (its status or its mark), has ended or carries a stop."""
    b = backend_of(rec)
    headless = rec["backend"] == "headless"
    key = rec["key"]
    read = (rec.get("status"), rec.get("launching"))

    def as_read(cur):
        return (cur.get("status"), cur.get("launching")) == read and cur.get("status") not in ENDED and not cur.get("stop")

    check_owner(key)
    cur = load(key)
    if cur is None or not as_read(cur):
        return cur or rec
    run_id = uuid.uuid4().hex[:12]
    session = resume or str(uuid.uuid4())
    # everything that reads or can fail is made before the mark: after it a session may run
    text = message or first_message(rec)
    new = {**rec, "run_id": run_id, "session_id": session}
    argv, env = worker_argv(new, text, headless), worker_env(new, headless)
    if resume:  # the same conversation goes on
        argv[argv.index("--session-id")] = "--resume"
    if rec.get("backend") in ("hc", "tmux") and rec.get("terminal"):
        try:
            b.end(rec)  # a finished session of the same name would block the new one
        except NotOurs:
            pass
    before = (rec.get("launching") or {}).get("back") or rec.get("status")
    mark = {"at": now(), "step": "run", "back": before, "supervisor": os.getpid()}
    log_file = log_path(key, "jsonl")
    fields = dict(run_id=run_id, session_id=session, status="STARTING", session_closed=None, launching=mark,
                  pending=message, terminal=None, pid=None, space=None, space_unread=None)
    if headless:
        fields["log_offset"] = log_file.stat().st_size if log_file.exists() else 0
    started = []

    def start(cur):
        if not as_read(cur):
            return False
        cur.update(fields)
        started.append(True)

    cur = _change(key, start)
    if not started:
        return cur or rec
    rec, message = cur, text
    try:
        got = b.launch(rec, argv, env)
    except (RuntimeError, OSError) as e:
        return launch_failed(rec, b, e, message)

    def done(cur):
        kept = cur.get("status")
        _record_launch(cur, got, got.get("session_id") or session, message)  # the backend may have needed a new one
        if kept == "STARTING":
            cur.update(status="RUNNING", reason=None, pending=None)

    rec = written(rec["key"], done) or rec
    if rec.get("status") != "RUNNING":  # an answer came in while the session started: the next tick runs it
        log(rec["key"], f"{rec.get('status')} came in during the launch: kept ({str(rec.get('pending'))[:200]})")
    log(rec["key"], f"launched run {run_id} on {rec['backend']} {got['terminal']}: {message[:200]}")
    return rec


def launch_failed(rec, b, error, message):
    """The backend answered with an error. It may have opened the session all the same (a time-out): look for it, and
    unless the error proves that nothing started, go on looking until the mark is SENDING_MAX old."""
    log(rec["key"], f"launch failed: {error}")
    kind, got = b.look(rec)
    if kind == "found":
        log(rec["key"], f"its session runs all the same: {got['terminal']}")
        return followed(rec, got, message)
    why = f"launch failed: {error}"
    if not isinstance(error, (NotStarted, OSError)):
        def wait(cur):
            if not cur.get("launching"):
                return False
            cur.update(launching={**cur["launching"], "failed": why})  # words that came in meanwhile stay in `pending`
            if cur.get("status") == "STARTING":
                cur["reason"] = f"{why}; its session is looked for"
                cur["pending"] = message

        return written(rec["key"], wait) or rec
    return stall_launch(rec, why)


def stall_launch(rec, why):
    """A launch that failed and left no session. A RELAUNCH that came in meanwhile stays: the next tick starts it."""
    def stall(cur):
        # an old run's terminal or pid is not this run's (session_step and wake start a new one)
        cur.update(terminal=None, pid=None, space=None, launching=None)
        if cur.get("status") != "RELAUNCH":
            cur.update(status="STALLED", reason=why)

    rec = written(rec["key"], stall) or rec
    if rec.get("status") == "RELAUNCH":
        return rec
    try:
        tell(rec, "STALLED", why)
    except tempo_os.Unreadable as unread:  # only the mark that you were told is lost
        log(rec["key"], str(unread))
    return rec


def not_known(rec, b, why):
    at = (rec.get("launching") or {}).get("at") or now()
    return (f"a session started at {hhmm(at)} may run, which cannot be told: {why}; look with: {b.look_command(rec)}; "
            f"`resume {rec['key']}` starts a new one")


def followed(rec, got, message):
    """Record the session a look found, as after its launch, and follow it."""
    def done(cur):
        kept = cur.get("status")
        _record_launch(cur, got, cur.get("session_id"), message or "")
        if kept in ("STARTING", "STALLED"):
            cur.update(status="RUNNING", reason=None, pending=None, last_working=now())

    return written(rec["key"], done) or rec


def update_looked(rec, **fields):
    """update() after a look for the session of an unrecorded run, only while the record has the status and the mark it
    had before that slow look: words given meanwhile (`resume KEY <words>`) stay. The record, or None if left."""
    left = []

    def edit(cur):
        if (cur.get("status"), cur.get("launching")) != (rec.get("status"), rec.get("launching")):
            left.append(True)
            return False
        cur.update(fields)

    new = _change(rec["key"], edit)
    return None if left else new or rec


def launching_step(rec):
    """A launch another supervisor, or an earlier step, left unrecorded."""
    mark = rec["launching"]
    if mark.get("step") != "run":  # the slot was taken and nothing runs: queue again
        def back(cur):
            if cur.get("status") == "STARTING":
                cur.update(status=mark.get("back") or "QUEUED")
            cur["launching"] = None

        _change(rec["key"], back)
        return 0
    b = backend_of(rec)
    kind, got = b.look(rec)
    if kind == "found":
        log(rec["key"], f"found the session of the unrecorded run: {got['terminal']}")
        followed(rec, got, rec.get("pending") or first_message(rec))
        return 0
    if now() - float(mark.get("at") or 0) < SENDING_MAX:  # the backend's own program may still be at work
        return poll_seconds(rec)
    if kind == "unknown":
        why = not_known(rec, b, got)
        if mark.get("failed"):
            why = f"{mark['failed']}; {why}"
        rec = update_looked(rec, status="STALLED", reason=why)
        if rec is None:
            return 0
        tell(rec, "STALLED", why)
        return None
    if mark.get("failed"):
        stall_launch(rec, mark["failed"])
        return None
    return launch_again(rec, mark)


def launch_again(rec, mark):
    """No session of the unrecorded run runs. It may have run and ended: the task it left says so. What came into the
    record during the look comes first: the next tick reads it."""
    st = task_state(rec)
    if st and st.get("status") in TASK_ENDED and not resumed_unseen(rec, st):
        rec = update_looked(rec, launching=None)
        return finish(rec, st) if rec else 0
    q = asked(st)
    # the answer to this very question, when the task was not written since the start: a new session takes it
    unheard = q and rec.get("answered") == q and (rec.get("pending") or "").startswith("/tempo:resume") \
        and st.written <= float(mark.get("at") or 0)
    if q and not unheard:  # never resumed bare or with old words while it waits on you
        rec = update_looked(rec, launching=None, pending=None)
        if rec is None:
            return 0
        if end_old_park(rec, st):
            return 0
        stop_for_jorge(rec, st, ended=True, again=rec.get("answered") == q)
        return None
    if unheard:  # the run may never have begun: there may be no conversation to go on with
        log(rec["key"], f"the run of {rec['task']} did not take the answer: a new session gets it")
        launch(rec, rec["pending"])
    elif st:  # its task goes on, in the same conversation
        words = rec.get("pending")
        if not (words or "").startswith("/tempo:resume"):
            words = None
        log(rec["key"], f"the run of {rec['task']} ended unrecorded: resuming its session")
        launch(rec, words, resume=rec["session_id"])
    elif rec["backend"] == "headless" and run_began(rec):
        why = (f"the run started at {hhmm(mark['at'])} was not recorded and left no task folder: read its log "
               f"{log_path(rec['key'], 'jsonl')}; `resume {rec['key']}` starts a new one")
        rec = update_looked(rec, status="STALLED", reason=why, launching=None)
        if rec is None:
            return 0
        tell(rec, "STALLED", why)
        return None
    else:
        log(rec["key"], f"no session of the run started at {hhmm(mark['at'])} runs: launching it again")
        launch(rec, rec.get("pending"))
    return poll_seconds(rec)


def run_began(rec):
    """Whether the headless run wrote anything to its log."""
    try:
        return log_path(rec["key"], "jsonl").stat().st_size > (rec.get("log_offset") or 0)
    except OSError:
        return False


def dep_state(k):
    """(ready, failed, why) for a --after dependency."""
    dep = load(k)
    if dep is None:
        return False, True, f"{k} is not in the fleet registry"
    dep = settle_dropped(dep)
    st = task_state(dep) if dep.get("cwd") else None
    # a DROPPED task counts as failed too: its supervisor may be about to finish it
    if dep["status"] in ("FAILED", "ABORTED") or (st and st.get("status") in ("FAILED", "ABORTED", "DROPPED")):
        word = dep["status"] if dep["status"] in ENDED else st["status"]
        return False, True, f"{k} ended {'ABORTED' if word == 'DROPPED' else word}"
    # pr_of reads a workspace parent's PRs from its children; a workspace parent that is DONE shipped its children
    # pr_wait: an older version's task whose PR was green
    if st and (((st.get("stage") == "DONE" or pr_wait(st)) and pr_of(st)) or st.get("stage") == "PLANNED"
               or (st.get("status") == "DONE" and (dep.get("flow") == "plan" or st.get("flow") == "WORKSPACE"))):
        return True, False, ""
    return False, False, f"after {k} ({(st or {}).get('stage') or dep['status']})"


def settle_dropped(rec):
    """A worker whose task was DROPPED while it had no live supervisor (parked WAITING or STALLED) learns it here.
    The task and the record are judged before the transaction; in it the judged fields are compared again and,
    when nothing newer is recorded (not ended, not RELAUNCH or STARTING, no stop, no live
    supervisor, task DROPPED and not a resume the task has not answered), claimed: ABORTED, reason `dropped: <why>`.
    Only the caller that wrote the claim runs the rest of `finish` (ledger row, alert); any other caller returns the
    record it read. Returns the record as saved."""
    if rec["status"] in ENDED or not rec.get("cwd"):
        return rec
    d = task_dir(rec)
    if d is None:
        return rec
    st = _read_state(d)
    if not st or st.get("status") != "DROPPED":
        return rec
    key = rec["key"]
    cur = load(key)
    if cur is None:
        return rec
    if cur["status"] in ENDED or cur["status"] in ("RELAUNCH", "STARTING") or cur.get("stop") or sup_alive(cur):
        return cur
    st = _read_state(d)
    if not st or st.get("status") != "DROPPED" or resumed_unseen(cur, st):
        return cur
    judged = {k: cur.get(k) for k in ("status", "stop", "supervisor_pid", "resumed_from", "resumed_at", "run_id")}
    claimed = []

    mark = {}

    def claim(r):
        if any(r.get(k) != v for k, v in judged.items()):
            return False
        mark.update(r.get("launching") or {})  # its session is looked for below, outside the transaction
        r.update(status="ABORTED", reason=f"dropped: {(st.get('dropped') or {}).get('why', '')}", ended=now(),
                 resumed_from=None, resumed_at=None, launching=None)
        claimed.append(True)

    cur = _change(key, claim) or cur
    if not claimed:
        return cur
    if mark.get("step") == "run":
        cur = end_unrecorded(cur, mark)
    finish(cur, st, claimed=True)
    return load(key) or cur


def end_unrecorded(rec, mark):
    """The session of an unrecorded run of a record that ended: end it as `stop` does, else say that it may run."""
    b = backend_of(rec)
    kind, got = b.look(rec)
    why = None
    if kind == "found":
        try:
            b.end({**rec, **got})
        except (NotOurs, Unreachable) as e:
            why = f"{may_run(mark['at'])}: {e}"
    else:
        why = f"{may_run(mark['at'])}: look with {b.look_command(rec)}"
    if why:
        rec = update(rec["key"], reason=f"{rec.get('reason')}; {why}") or rec
    return rec


def limit_until():
    """The latest usage-limit reset any worker waits for (the account is shared), else None."""
    ts = [r["limit_until"] for r in records() if r.get("status") == "LIMIT" and (r.get("limit_until") or 0) > now()]
    return max(ts) if ts else None


def sup_judged(rec):
    """Whether the record's supervisor runs: True, False, or None when that cannot be told (a `ps` that times out)."""
    pid = rec.get("supervisor_pid")
    if not pid or not tempo_os.alive(pid):
        return False
    if rec.get("supervisor_start"):
        found = start_token(pid)
        if found is not None and found != rec["supervisor_start"]:
            return False  # another process got that pid
    if tempo_os.WINDOWS:
        return True
    r = run(["ps", "-o", "command=", "-p", str(pid)], timeout=10)
    if r.returncode == 127 or (r.returncode == 0 and not r.stdout.strip()):
        return None
    return r.returncode == 0 and "_supervise" in r.stdout and rec["key"] in r.stdout


def sup_alive(rec):
    """One that cannot be judged counts as alive: no second one starts beside it."""
    return sup_judged(rec) is not False


def orphaned(rec):
    """A worker whose supervisor died: not ended, and the pid it left is not running."""
    return rec["status"] not in ENDED and bool(rec.get("supervisor_pid")) and not sup_alive(rec)


def worker_alive(rec):
    """False only on a positive answer that the worker ended: no session stored, its hc terminal gone, not live or
    carrying another run's labels, its tmux session gone or not this run's, its headless pid gone or running
    something else. True when it runs and whenever the probe could not ask (a timeout, a garbled reply, any other
    error): only a worker known to have ended frees its slot."""
    if (rec.get("launching") or {}).get("step") == "run":  # a session may run that the record does not name
        return True
    try:
        b = backend_of(rec)
        if isinstance(b, Headless):
            return bool(rec.get("pid")) and bool(Headless.ours(rec, strict=True))
        if not rec.get("terminal"):  # its launch stored no session: nothing runs (as _session_step reads it)
            return False
        info = b.info(rec, strict=True)
        if info is None:
            return False
        # an hc terminal still listed whose process ended (state exited, finished): the session's end, as Hc.probe reads it
        return not (isinstance(b, Hc) and info.get("state") not in (None, "live"))
    except NotOurs:
        return False
    except Exception:  # Unreachable or any other probe error: not known ended
        return True


def has_session(r):
    """The worker's session runs, or may: one that counts against the caps."""
    return bool(r.get("launching")) or (r.get("status") in SLOT and (
        sup_alive(r) or (orphaned(r) and (r["status"] not in PROBED or worker_alive(r)))))


def others_run(rec):
    """[(key, todo)] of the other fleet workers, of any repo, that hold a running slot (has_session); a PAUSED one runs
    nothing. A record that cannot be read is not known to hold none. `todo` is what you can do about one you may have to
    clear (an unconfirmed launch, a dead supervisor, an unreadable record), else None. An orphaned PROBED one with no
    `launching` mark also stops counting by itself once its session is known ended."""
    def todo(r):
        if r.get("status") == "STALLED":
            return "resume or stop it"
        return "run repair, or stop it" if orphaned(r) else None

    unread = []
    found = [(r["key"], todo(r)) for r in records(unread)
             if r["key"] != rec["key"] and r.get("status") != "PAUSED" and has_session(r)]
    return found + [(k, "its record cannot be read, see status") for k, _ in unread if k != rec["key"]]


def held_by_machine(rec, m, slot=None):
    """(why the machine `m` holds this new worker, else None; the record's `swap` samples and `held` clock to keep).
    Call it under the lease fleet-slots. The rules are a campaign's (tempo_machine.machine_hold), with the settings
    `start` stored in the record. A hold that lasted hold_max_minutes while no other worker held a running slot lets
    one start: the next one sees it running. While swap reads critical none is started so; unlike
    a campaign (tempo_campaign.note_pressure) no episode is kept. While `slot` says why no slot is free, the hold's clock
    does not run."""
    s, t = rec["machine"], now()
    was = rec.get("held") or {}
    fresh = bool(was) and t - was.get("seen", 0) <= max(HELD_GAP_S, 3 * poll_seconds(rec))
    samples = [x for x in rec.get("swap") or [] if x[0] >= t - 900]
    why = tempo_machine.machine_hold(m, s, samples, t)
    if m.get("swap_mb") is not None:
        samples.append([t, m["swap_mb"]])
    held, most, note = None, int(s.get("hold_max_minutes") or 0) * 60, ""
    if why and not slot:
        critical = tempo_machine.swap_over(m, s, "critical_swap_pct")
        if critical and most:
            note = f"; not started anyway at critical swap ({tempo_machine.swap_pct(m)}% of memory)"
        others = others_run(rec)
        if not others:
            since = was["since"] if fresh else t
            held = {"since": since, "seen": t}
            if most and t - since >= most and not critical:
                log(rec["key"], f"machine: {why}: held too long: started anyway")
                why = held = None
        elif most and all(todo for _, todo in others):  # each may need you to clear it: say how
            blocked = {}
            for k, todo in others:
                blocked.setdefault(todo, []).append(k)
            note += "; not started anyway while " + "; ".join(
                f"{', '.join(keys)} may still run: {todo}" for todo, keys in blocked.items())
    return why and f"machine: {why}{note}", {"swap": samples, "held": held}


def slot_wait(rec):
    """Why the worker may not take a slot now (the account's usage limit, its repo's cap or the machine-wide one),
    else None. Call it under
    the lease fleet-slots and take the slot (status STARTING) while it is held. An orphaned worker (its supervisor died)
    keeps its slot while it may still run: a PROBED one until its worker is known ended, a RELAUNCH one, or one with a
    `launching` mark, always."""
    lim = limit_until()
    if lim:
        return f"account usage limit until {hhmm(lim)}"
    unread = []
    taken = [r for r in records(unread) if r["key"] != rec["key"]
             and (r.get("status") == "PAUSED"  # parked by `pause`: its slot is kept for its `resume`
                  or has_session(r))]
    rid = rec.get("repo_id") or (repo_id(rec["repo"]) if rec.get("repo") else None)
    unread = [k for k, _ in unread if k != rec["key"]]  # it is not known to be gone, and its repo not at all
    mine = [r["key"] for r in taken if tempo_procs.of_repo(r, rid)] + unread
    cap = rec.get("cap") or 3
    if len(mine) >= cap:
        return f"slot: {len(mine)} of {cap} tasks running ({', '.join(mine)}), repo limit"
    most = tempo_procs.machine_cap()
    if most:
        keys = [r["key"] for r in taken] + unread
        names = keys + tempo_procs.hand_sessions(keys)
        if len(names) >= most:
            return f"slot: {len(names)} of {most} sessions running ({', '.join(names)}), machine-wide limit"
    return None


def queue_step(rec):
    """A worker that waits for its dependencies, the account's usage limit or a slot: a new one, or one whose new run
    came on its own (a CI verdict, a dead session after a reset), which keeps its words in `pending`."""
    if not rec.get("runs"):  # a worker that ran already passed its dependencies; their later end is not its own
        for k in rec.get("after") or []:
            ready, failed, why = dep_state(k)
            if failed:
                rec = update(rec["key"], status="FAILED", reason=f"dependency: {why}", ended=now()) or rec
                tell(rec, "FAILED", f"not started: dependency {why}")
                ledger(rec, "FAILED")  # last: a supervisor may have to repeat it
                return None
            if not ready:
                return _queued(rec, why)
    # a new worker also waits while the machine is saturated (#392). Read before the lease: the probes take a while.
    # A campaign's worker and a record of an older version have no `machine` settings.
    new = not rec.get("runs") and rec.get("machine")
    m = tempo_machine.machine(emulators=False) if new else None
    with tempo_state.lease("fleet-slots"):
        why, seen = slot_wait(rec), {}
        if new:
            held, seen = held_by_machine(rec, m, why)  # sampled while a slot is awaited too: swap growth needs 5 minutes
            why = why or held
        if why:
            return _queued(rec, why, **seen)
        mark = {"at": now(), "step": "slot", "back": rec.get("status"), "supervisor": os.getpid()}
        read, taken = (rec.get("status"), rec.get("launching")), []

        def take(cur):
            if (cur.get("status"), cur.get("launching")) != read or cur.get("stop"):
                return False
            cur.update(status="STARTING", reason=None, launching=mark)
            cur.pop("held", None)
            cur.pop("swap", None)
            taken.append(True)

        rec = _change(rec["key"], take) or rec
    if not taken:  # something else came first: the next tick reads it
        return 0
    launch(rec, rec.get("pending"))
    return poll_seconds(rec)


def _queued(rec, why, **fields):
    """Record why the worker waits, with `fields`. A machine hold's numbers change at every poll: the reason follows
    them, the log only says when another signal holds."""
    def kind(text):
        return text.split(":")[1] if str(text).startswith("machine: ") else text

    old, status = rec.get("reason"), rec.get("status")
    if old != why or status != "QUEUED" or any(rec.get(k) != v for k, v in fields.items()):
        # update_if: a stop that came in since the record was read is never written over
        if update_if(rec["key"], {status}, status="QUEUED", reason=why, **fields) and (
                status != "QUEUED" or kind(old) != kind(why)):
            log(rec["key"], f"queued: {why}")
    return poll_seconds(rec)


def resumed_unseen(rec, st):
    """`resume` woke a task that had ended, and no command has ended it again since: the ended status in state.json is
    the old one, not this session's end. The new session may write other things (`--autopilot`, `--base-commit`)
    before it sets RUNNING. `st`: as `_read_state` gave it, with its write time."""
    since = rec.get("resumed_at")
    if not rec.get("resumed_from") or not since or st.get("status") != rec["resumed_from"]:
        return False
    return st.written <= since or tempo_state.last_end(task_dir(rec)) <= since


def words_unseen(rec):
    """Words given with the last wake (an answer, `resume KEY <words>`) that no session has acted on: neither the
    task's state.json nor its events.jsonl was written since. A usage limit that refused that run must not drop them."""
    since, d = rec.get("answer_at"), rec.get("task_dir")
    if not rec.get("answer") or not since or not d:
        return False
    return not tempo_state.touched(d) > since


def finish(rec, st, claimed=False):
    """The task ended: record it on the worker. claimed: `settle_dropped` already wrote the status (ABORTED, reason,
    ended) under the record's lock, so only the run's end, the ledger row and the alert remain."""
    status = st["status"] if st["status"] in TASK_ENDED else "DONE"
    why = st.get("next")
    if status == "DROPPED":  # a task status, not a fleet one: the worker ends ABORTED
        status, why = "ABORTED", f"dropped: {(st.get('dropped') or {}).get('why', '')}"
    if not claimed:
        rec = update(rec["key"], resumed_from=None, resumed_at=None) or rec
    rec = end_run(rec)
    if status == "DONE" and rec["backend"] in ("hc", "tmux"):
        try:
            backend_of(rec).end(rec)  # the conversation stays: claude --resume <session id>
            if not backend_of(rec).probe(rec).get("alive"):
                rec = update(rec["key"], session_closed=True) or rec
        except (NotOurs, Unreachable) as e:
            log(rec["key"], f"left the session alone: {e}")
    if not claimed:
        rec = update(rec["key"], status=status, reason=why if status != "DONE" else None, ended=now()) or rec
    pr = pr_of(st)
    tell(rec, status, f"{rec.get('task')} {status}" + (f": {pr}" if pr else (f": {st.get('next')}" if st.get("next") else "")))
    if pr:
        tempo_asks.spawn_sync()  # the PR waits on a merge now
    log(rec["key"], f"task {status}")
    ledger(rec, status)  # last: a supervisor may have to repeat it
    return None


def handle_limit(rec, resets_at):
    f = rec["fleet"]
    n = (rec.get("limit_retries_used") or 0) + 1
    hits = (rec.get("limits_hit") or 0) + 1
    margin = float(os.environ.get("TEMPO_FLEET_LIMIT_MARGIN", "60"))  # a minute past the reset: its clock and ours differ
    until = (float(resets_at) + margin) if resets_at else now() + float(f.get("limit_wait_minutes", 15)) * 60
    # limit_reset_at: when the limit a worker gave up on resets (none when unknown); a campaign resumes it then
    if n > int(f.get("limit_retries", 4)):
        rec = update(rec["key"], status="STALLED", reason=f"usage limit: gave up after {n - 1} resumes",
                     limits_hit=hits, limit_reset_at=(float(resets_at) + margin) if resets_at else None) or rec
        tell(rec, "STALLED", rec["reason"])
        return None
    if until - now() > float(f.get("limit_max_hours", 6)) * 3600:
        rec = update(rec["key"], status="STALLED", limits_hit=hits, limit_reset_at=until,
                     reason=f"usage limit resets at {stamp(until)}, past the {f.get('limit_max_hours', 6)} h cap") or rec
        tell(rec, "STALLED", rec["reason"])
        return None
    if f.get("on_limit"):
        r = run(tempo_os.shell(f["on_limit"]), timeout=120, env={**os.environ, "TEMPO_FLEET_KEY": rec["key"], "TEMPO_FLEET_RESETS_AT": str(int(until))})
        log(rec["key"], f"on_limit exited {r.returncode}")
        if r.returncode == 0:
            until = now()
    update(rec["key"], status="LIMIT", limit_until=until, limit_retries_used=n, limits_hit=hits,
           reason=f"usage limit; resumes at {hhmm(until)}")
    log(rec["key"], f"usage limit, resume {n} at {stamp(until)}")
    return max(0.0, min(until - now(), poll_seconds(rec)))


NOTE_KEY = "retry:"  # the words the campaign's retry sends open with it; resume step 2.3 reads them as a note


# The first words `/tempo:resume` reads as something else than an answer (its steps 2.0.1, 2.3 and 4.2.0)
NOT_ANSWERS = re.compile(r"(?:drop|revive)\b|(?:retry|ci-verdict|answer):", re.I)


def as_answer(text):
    """The words of `answer` as `/tempo:resume` gets them: `answer: ` goes before a first word it would read as a retry
    note, a CI verdict or a drop, so what you answer is always an answer (#247; resume step 2.4)."""
    return f"answer: {text}" if NOT_ANSWERS.match(text) else text


def who_paused(by):
    return "you" if by == "you" else f"campaign {str(by).split(':', 1)[-1]}"


def remove_pause(rec, at):
    """Take the pause off a record only while its id (`at`) is this one; the caller is in the record's transaction.
    Whether it did. The one place a pause is removed (besides _clean at an ended status)."""
    if at is None or (rec.get("pause") or {}).get("at") != at:
        return False
    rec["pause"] = None
    return True


def on_clear(key, mark):
    """The record's side of `tempo_state.py pause <dir> --clear`, which every `/tempo:resume` of a task runs once;
    mark: the pause id the task parked for, None when it did not park.
    A fleet message due (`wakes_due` above 0): take one off and keep the pause, whatever the status. A `resume`
    lifted its own when it was sent, and an `answer` keeps it. Returns True when a pause stays for that reason.
    None due, so a person resumed the session: without a mark nothing is lifted. PAUSED: the pause goes. WAITING: it
    stays, the words are an answer. Any other status: it goes only when it is the mark's and no wake answered it
    (`woke_pause`), that is, the task parked and was resumed before the supervisor looked."""
    kept = []

    def clear(rec):
        due = int(rec.get("wakes_due") or 0)
        if due > 0:
            rec["wakes_due"] = due - 1
            if rec.get("pause"):
                kept.append(True)
            return None
        if mark is None or not rec.get("pause") or rec.get("status") == "WAITING":
            return False
        at = rec["pause"].get("at")
        if rec.get("status") != "PAUSED" and (at != mark or rec.get("woke_pause") == mark):
            return False
        if not remove_pause(rec, at):
            return False
        rec["wake"] = True

    _change(key, clear)
    return bool(kept)


def park(key, statuses, **fields):
    """A worker with a pause becomes PAUSED, only while its record still asks for it, carries no stop and has one of
    `statuses` (checked in the same transaction). Only the supervisor calls it. Whether it parked."""
    parked = []

    def pause(rec):
        if rec.get("stop") or not rec.get("pause") or rec.get("status") not in statuses:
            return False
        rec.update(fields, status="PAUSED", reason=f"paused by {who_paused(rec['pause'].get('by'))}")
        rec.pop("held", None)  # paused time is no time held by the machine
        parked.append(rec["reason"])

    _change(key, pause)
    if parked:
        log(key, parked[0])
    return bool(parked)


def unwoken(rec, st):
    """The task parked itself (state.json `paused`) and no wake has answered that pause yet: `woke_pause` is the id of
    the pause the last wake saw."""
    p = (st or {}).get("paused")
    return bool(p) and rec.get("woke_pause") != p.get("pause")


def park_or_wake(rec, st):
    """A task that parked itself and no wake answered yet: PAUSED while the pause holds, woken once it was withdrawn.
    Read again when it did not park: a `resume` that came in since this step loaded the record has woken it."""
    if park(rec["key"], {rec["status"]}):
        return
    if unwoken(load(rec["key"]) or rec, st):
        wake_after_limit(rec, what="the pause was withdrawn", by_you=True)


def wake(rec, words=None, only_from=None, by_you=False, lift=None, drop_mark=False):
    """Continue the worker: type `/tempo:resume <task> [words]` into its live session, else start a new run.
    only_from: a set of statuses; the relaunch is recorded only while the record still has one of them (checked under
    its lock), so a wake that comes late never replaces one already recorded (e.g. Jorge's words).
    by_you: Jorge asked for it (answer, resume), and hold_answer did not keep it: the new run starts at once; any other relaunch
    waits for a slot as a queued worker does (queue_step).
    A `sending` mark goes into the record before anything is typed (Unsent when it cannot); a write after the typing
    that a command cannot make is SentUnrecorded.
    lift: the id (`at`) of the pause a `resume` read. The same record write takes that pause off the record; one
    asked since (a take-over while this one is sent) has another id and stays. None: a pause stays."""
    rec = load(rec["key"]) or rec
    if rec.get("sending") and now() - float(rec["sending"]) < SENDING_MAX:
        raise Unsent(f"words sent at {hhmm(rec['sending'])} are not recorded yet: nothing was sent")
    # The session's resume clears the wait only after its base sync: until then state.json still shows the
    # question this answer is for. Remember which one, so it is neither reported nor answered twice.
    # A bare resume answers an older version's PR wait (pr.md) too: it ends that task.
    st = task_state(rec)
    # a session pick answers the one question the worker has open; read before the words are in, as its resume clears it
    picked = tempo_notify.question_waits(rec.get("task_dir")) \
        if (words or "").startswith(tempo_notify.SESSION_PICK.rstrip()) else []

    def silence():
        if len(picked) == 1:
            tempo_notify.answered(*picked[0], cancel=False)

    def hush():  # after the record is saved: the cancel is a network call, and the worker's resume reads the record
        if len(picked) == 1:
            tempo_notify.cancel_emergency(*picked[0])
    # #245: words that open with `retry:` are a note (the campaign's retry), never the answer to an open question
    note = bool(words) and words.lstrip().lower().startswith(NOTE_KEY)
    answer_words = None if note else words
    if note:  # a retry or a revived campaign: a question still open was not settled by an earlier pick
        for folder, _ in tempo_notify.question_waits(rec.get("task_dir")):
            tempo_notify.unsilence(folder)
    answered = asked(st) if (answer_words or pr_wait(st)) else None
    # the `next` text state.json holds as the answer goes in: the status row says `answer sent` while it still shows it
    # Only an answer to an open question sets it; a later decision for a worker with no question open leaves the hold
    # an earlier answer set alone (the wait is cleared but `next` is still the old text), and sets none of its own.
    answer_next = ((st or {}).get("next") or "") if (answer_words and asked(st)) else None
    if answer_words and not asked(st) and rec.get("answered") and rec.get("answer_next") is not None:
        answered, answer_next = rec["answered"], rec["answer_next"]
    pausing = {"woke_pause": ((st or {}).get("paused") or {}).get("pause")}

    def recorded(fields, statuses=None, relaunch=False):
        def put(cur):
            if statuses is not None and cur.get("status") not in statuses:
                return False
            cur.update(fields)
            cur.update(sending=None, sending_words=None, typed_unsure=None, reopened=None, not_taken=None, held_answer=None)
            if not relaunch:
                cur["session_closed"] = None  # it took the words, so it is open
            if rec.get("task"):  # a `/tempo:resume` is on its way: its `--clear` takes it off (on_clear). A new run
                # has no queue of the old one
                cur["wakes_due"] = 1 if relaunch else int(cur.get("wakes_due") or 0) + 1
            if lift is not None:
                cur["paused_from"] = None
                remove_pause(cur, lift)

        return (_change if relaunch else written)(rec["key"], put) or rec

    if rec.get("task"):
        message = f"/tempo:resume {rec['task']}" + (f" {words}" if words else "")
        relaunch = message
    else:
        # No task folder yet: a live session still holds the request, so a nudge does; a new session has nothing
        # but its first message, so it gets the request again (with the words after it).
        message = words or "continue"
        relaunch = first_message(rec) + (f" {words}" if words else "")
    closing, young = [], []

    def mark_sending(cur):  # close_parked keeps the session open until the words are in and recorded
        if now() - float(cur.get("closing") or 0) < SENDING_MAX:  # it is being ended: no words go into it
            closing.append(True)
            return False
        if now() - float(cur.get("sending") or 0) < SENDING_MAX:  # another sender marked it since it was read
            young.append(float(cur["sending"]))
            return False
        cur.update(sending=now(), sending_words=words)

    typing = rec["backend"] in ("hc", "tmux") and rec.get("terminal")
    if typing:
        try:
            _change(rec["key"], mark_sending)
        except tempo_state.StoreError as e:
            raise Unsent(f"nothing was sent: {e}") from e
        if young:
            raise Unsent(f"words sent at {hhmm(young[0])} are not recorded yet: nothing was sent")
    if typing and not closing:
        b = backend_of(rec)
        sent = False
        try:
            p = b.probe(rec)
            if not p.get("alive") and failed_no_folder(rec):
                # a new run next to a session that may still run: only an answer that it ended allows it
                info = b.info(rec, strict=True)
                if info is not None and info.get("state") == "live":
                    raise RuntimeError("the session answered as ended and then as live; nothing was sent or launched")
            # a shell where claude did not start would take the words as a command: a new run instead. A screen that
            # cannot be read proves nothing, so what the supervisor saw there still holds
            def at_a_shell():
                gone, mark = claude_look(b, rec, p, st)[0], rec.get("claude_gone") or {}
                if (gone is None and mark and mark.get("run_id") == rec.get("run_id")
                        and (mark.get("sure") or any((rec.get(k) or "").startswith(CLAUDE_ENDED)
                                                     for k in ("reason", "not_taken")))):
                    log(rec["key"], f"{rec['terminal']} was seen without its Claude process: a new run instead")
                    return True
                if gone:
                    time.sleep(min(RELOOK_S, poll_seconds(rec)))
                    if claude_look(b, rec, p, st)[0] is not False:
                        log(rec["key"], f"{rec['terminal']} holds no Claude process: a new run instead")
                        return True
                screen = b.read(rec, 40)
                if screen.strip():
                    return never_started(rec, p, st, screen)
                return st is None and not p.get("turn") and (rec.get("reason") or "").startswith("claude did not start")

            if p.get("alive") and not at_a_shell():
                b.send(rec, message)
                sent = True
                log(rec["key"], f"sent: {message[:200]}")
                # with no task folder only a look that sees the session work says RUNNING
                unseen = dict(status="STARTING", ended=None) if no_folder(rec, st) else dict(status="RUNNING")
                silence()
                try:
                    out = recorded(dict(**unseen, reason=None, limit_until=None, last_working=now(), notified=None,
                                        answered=answered, answer=answer_words,
                                        answer_at=now() if answer_words else None, answer_next=answer_next,
                                        by_you=None, limit_wake=None, sent_at=now(), **pausing))
                except tempo_state.StoreError as e:
                    raise SentUnrecorded(f"the words were sent and not recorded: {e}") from e
                hush()
                return out
        except NotOurs as e:
            log(rec["key"], f"not ours, relaunching instead: {e}")
        except SentUnrecorded:
            raise  # the mark stays: it is judged as an old one is
        except Exception:
            if not sent:  # nothing was sent: the caller says so
                try:
                    update(rec["key"], sending=None)
                except tempo_state.StoreError:
                    pass  # the mark stays and grows old
            raise
    fields = dict(status="RELAUNCH", pending=relaunch, limit_until=None, notified=None, wake=True,
                  answered=answered, answer=answer_words, answer_at=now() if answer_words else None, answer_next=answer_next,
                  by_you=bool(by_you) or None,
                  limit_wake=None, sent_at=None, **pausing)
    if drop_mark:
        fields["launching"] = None
    if rec.get("status") == "PAUSED":
        fields["reason"] = None  # a relaunch keeps its reason until the run starts: not `paused by ...`
    out = recorded(fields, only_from, relaunch=True)
    if out.get("pending") == relaunch:  # else another writer's record stands: nothing was recorded for relaunch
        silence()
        hush()
    return out


def admitted():
    """A campaign makes this call: it admits its nodes itself (its queue, its holds and their override)."""
    return ADMITTED or os.environ.get("TEMPO_FLEET_ADMITTED") == "1"


def hold_answer(rec, words):
    """Keep an answer whose question is over tempo_asks.FREES_AFTER_S old, by which time others may have its place, while no
    slot is free: the supervisor sends it once one is (held_step). Whether it was kept. A campaign has its own queue and
    says TEMPO_FLEET_ADMITTED=1. The record says why in `reason`."""
    waits = [tempo_state.read(folder) or {} for folder, _ in tempo_notify.question_waits(rec.get("task_dir"))]
    if (admitted() or rec.get("status") != "WAITING" or not waits
            or not all(tempo_asks.gave_place(st) for st in waits)):
        return False
    q, kept = asked(task_state(rec)), []
    with tempo_state.lease("fleet-slots"):
        why = slot_wait(rec)

        def keep(cur):
            if cur.get("status") != "WAITING" or cur.get("stop"):
                return False
            cur.update(held_answer={"words": words, "asked": q, "at": now()}, reason=held_reason(now(), why), wake=True)
            kept.append(True)

        if why:
            _change(rec["key"], keep)
    if kept:
        for folder, seq in tempo_notify.question_waits(rec.get("task_dir")):
            tempo_notify.answered(folder, seq)  # no reminder of a question you answered
        log(rec["key"], f"answer kept: {why}")
    return bool(kept)


def held_reason(at, why):
    return f"answer given {hhmm(at)} waits for a place: {why}"


def print_held(key, rec):
    try:
        ensure_supervisor(key, rec)
    except RuntimeError as e:
        sys.exit(f"tempo_fleet: the answer is kept, but nothing sends it: {e}; run `repair`")
    except tempo_os.Unreadable as e:
        warn_unread(e, key)
    rec = reread(key, rec)
    print(line_of(rec))
    print(f"HELD: {key} the answer is sent when a place is free, nothing else to do")
    print_notify(key)
    return 0


def held_step(rec):
    """The supervisor's step for a worker whose answer waits for a slot (hold_answer)."""
    held = rec["held_answer"]
    if rec["status"] != "WAITING" or asked(task_state(rec)) != held["asked"]:  # it was answered in its session, or went on
        update(rec["key"], held_answer=None, reason=None)
        return 0
    with tempo_state.lease("fleet-slots"):
        why = slot_wait(rec)
        if why:
            if rec.get("reason") != held_reason(held["at"], why):
                update(rec["key"], reason=held_reason(held["at"], why))
            return poll_seconds(rec)
        try:
            wake(rec, held["words"], by_you=True, only_from={"WAITING"})  # its status takes the slot
        except (RuntimeError, NotOurs, Unsent, Unreachable, SentUnrecorded) as e:
            log(rec["key"], f"kept answer not sent: {e}")
            return poll_seconds(rec)
    log(rec["key"], "kept answer sent")
    return 0


def wait_pr(st):
    """The PR a merge wait names. A workspace parent's: each child's OPEN PR that waits on the merge (a child parked at
    pr.md, else a child not done with an open PR), not the first child's PR, which may have merged. Else pr_of."""
    if st and st.get("flow") == "WORKSPACE":
        kids = [cs for _, cs in child_states(st)]
        for pool in ([c for c in kids if pr_wait(c)], [c for c in kids if c.get("status") != "DONE"]):
            urls = list(dict.fromkeys(e[0] for c in pool for e in pr_watches(Path("."), c, ".")))
            if urls:
                return ", ".join(urls)
    return pr_of(st)


def wait_text(rec, st):
    """What the worker waits on, for its reason and the notification: the `TEMPO WAITING:` line of a question (each
    waiting child's or slice's, for a parent), or what an older version left: a GATE-PR, or a PR that waits on a merge."""
    if pr_wait(st):
        return (f"PR {wait_pr(st) or '(see pr.md)'} waits on a merge, as TEMPO 0.54.0 or older left it: "
                f"`resume {rec['key']}` ends the task")
    if gate_wait(st):
        return (f"{waiting_line(rec, st)}: GATE-PR: PR {pr_of(st) or '(see pr.md)'} is a draft that waits on your "
                f"word (a --draft run or a HIGH known risk): `answer {rec['key']} <words>` once you marked it ready "
                f"(say so, and whether to watch it); a change to it is /tempo:feature --onto {st.get('task')} <change>, run by hand (not a fleet item)")
    return "; ".join((waiting_line(rec, st) or "").splitlines()) or st.get("next") or "a question"


def refusal(st):
    """What the worker said when it refused the last answer (`tempo_state.py wait --refused`), its own or a waiting
    child's or slice's; None when it refused none."""
    waits = [st] if st.get("status") == "WAITING-ON-JORGE" else [cs for _, cs in child_waits(st)]
    return "; ".join(f"answer not taken: {w['refused']}" for w in waits if w.get("refused")) or None


def stop_for_jorge(rec, st, ended=False, again=False, note=""):
    """state.json waits on Jorge: report it and wait for his answer. Never resume such a task without words.
    Checked in the write's transaction against the record as it is now: an answer that came in since this step loaded
    it (wake recorded `answered` for this question, or a RELAUNCH) is on its way and is never reported over.
    again: the answered question is still open and its run ended or went quiet: report it again all the same. The
    record keeps that in `reopened` until the next answer, and in `not_taken` why (note, else when the answer went in; or
    the worker's own refusal), so that every later look says the same."""
    line = asks = wait_text(rec, st)
    q = asked(st)
    left = []
    fresh = False  # this look is the one that reopened the question

    def wait(cur):
        nonlocal line, fresh
        if ((not again and q and not unanswered(cur, st)) or cur.get("status") == "RELAUNCH" or cur.get("stop")
                or (again and cur.get("sent_at") != rec.get("sent_at"))):
            left.append(True)
            return False
        if not q or cur.get("reopened") != q:
            back = bool(q) and again and cur.get("answered") == q
            why = note or (refusal(st) if q and not back else None)  # a refusal is of the answer before the last
            if back and not why and cur.get("answer_at") and not pr_wait(st):
                why = f"answer sent {hhmm(cur['answer_at'])}; the question is still open"
            cur.update(reopened=q if back else None, not_taken=why or None)
            fresh = back and not pr_wait(st)
        if cur.get("not_taken"):
            line = f"{asks} ({cur['not_taken']})"
        # an older version's PR wait asks nothing: its line already says that `resume` ends it
        reason = line + (" (session ended; the answer starts a new one)" if ended and not pr_wait(st) else "")
        cur.update(status="WAITING", reason=reason, limit_until=None, typed_unsure=None)

    cur = _change(rec["key"], wait)
    if cur is None:
        return rec
    if left:
        return cur
    if again:
        for folder, _ in tempo_notify.question_waits(task_dir(cur)):
            tempo_notify.unsilence(folder)
    tell(cur, "WAITING", line, **({"again": True} if fresh else {}))
    return cur


def close_parked(rec, question):
    """End the idle hc or tmux session of a worker whose PR is stuck (stuck_wait), and close its space: it is one item on
    the waiting list, nothing runs in it, and `answer KEY` starts a new session on the same task. The record and the session are
    judged as they are now: one that was answered, resumed or stopped meanwhile, that `wake` is sending words to, or
    that works or shows a dialog, stays open. The mark `closing` goes in first, so that no words are typed into a session
    that is being ended. Whether it ended the session; the next poll tries again when it did not."""
    def parked(r):
        return not (r.get("status") != "WAITING" or r.get("stop")
                    or (r.get("answered") == question and r.get("reopened") != question)
                    or r.get("run_id") != rec.get("run_id") or now() - float(r.get("sending") or 0) < SENDING_MAX
                    or now() - float(r.get("closing") or 0) < SENDING_MAX)

    cur = load(rec["key"])
    if cur is None or not parked(cur):
        return False
    if cur.get("space") and herdr_spaces() is None:
        return False  # end() could not tell whether to close the space, and would leave it behind
    b = backend_of(cur)
    try:
        if b.probe(cur).get("status") not in ("idle", "done"):
            return False
        if cur["backend"] == "tmux" and TMUX_DIALOG_RE.search("\n".join(b.read(cur, 0).splitlines()[-12:])):
            return False  # tmux reads a dialog as idle
    except NotOurs as e:
        log(rec["key"], f"left the session alone: {e}")
        return False
    marked = []

    def mark(r):
        if not parked(r):
            return False
        # marked first: a close whose check gets no answer still counts as ours. A live session is never read as
        # closed for the mark alone
        r.update(closing=now(), session_closed=True)
        marked.append(True)

    cur = _change(rec["key"], mark)
    if not marked:
        return False
    ended = False
    try:
        b.end(cur)
        ended = not b.probe(cur).get("alive")
        if not ended:
            log(rec["key"], "could not close the parked session; trying again at the next poll")
    except NotOurs as e:
        log(rec["key"], f"left the session alone: {e}")
    cur = written(rec["key"], lambda r: r.update(closing=None, **({} if ended else {"session_closed": None}))) or cur
    if not ended:
        return False
    end_run(cur)
    log(rec["key"], "closed the session: its PR is stuck and waits on your answer")
    return True


def unanswered(rec, st):
    """The question state.json waits on, unless Jorge's answer to it is already on its way. An answer that was not
    taken (`reopened`) is not: `answered` and `answer` stay, so that a bare `resume KEY` can send it again."""
    q = asked(st)
    return q if q and (rec.get("answered") != q or rec.get("reopened") == q) else None


def stuck_wait(st):
    """The task's PR is stuck (CI-STUCK, orchestrator 3.12.1): it waits on Jorge with an escalation at CI-WAIT."""
    return bool(st and st.get("status") == "WAITING-ON-JORGE" and st.get("stage") == "CI-WAIT" and not pr_wait(st))


def end_old_park(rec, st):
    """Resume, once and bare, a worker whose task an older version left waiting on its PR's merge (pr_wait): its new run
    ends the task when the PR is green and quiet. Whether it did."""
    if not pr_wait(st) or rec.get("unparked") or not unanswered(rec, st):
        return False
    wake(rec)
    update(rec["key"], unparked=True)
    return True


def wake_after_limit(rec, what="the usage limit reset", by_you=None):
    """The usage limit reset, or (what, by_you) a pause was withdrawn after the task parked. A task that waits on Jorge is never resumed bare: a bare resume would take a
    COSTLY stop's recommendations as his answer. Resend his answer when the limit cut its run short, else
    report the question again and wait for him. A session that shows a dialog cannot take the resume: BLOCKED,
    and the resume is typed in once the dialog is gone (`limit_wake`)."""
    rec = load(rec["key"]) or rec
    st = task_state(rec)
    q = asked(st)
    by_you = rec.get("by_you") if by_you is None else by_you
    try:
        if q and rec.get("answered") == q and rec.get("answer"):
            return wake(rec, rec["answer"], by_you=by_you)
        if not q and words_unseen(rec):  # e.g. a stopped task resumed with words, refused before its resume wrote
            return wake(rec, rec["answer"], by_you=by_you)
        if end_old_park(rec, st):
            return load(rec["key"]) or rec
        if q:
            return stop_for_jorge(rec, st, again=True)
        return wake(rec, by_you=by_you)
    except RuntimeError as e:
        why = (f"{what}, but its resume could not be typed in: {e}; the fleet types it in once the "
               f"session takes input")
        rec = update(rec["key"], status="BLOCKED", reason=why, limit_until=None, limit_wake=True) or rec
        log(rec["key"], why)
        tell(rec, "BLOCKED", why)
        return rec


def pr_watches(d, st, checkout, over=False):
    """The OPEN PRs (`over`: also those that merged or closed) of one task folder as orchestrator 3.12.1 step 0 watches them, the main PR first: (url, number,
    checkout, files dir). The main PR keeps <dir>/ci/, every other PR uses <dir>/ci/<KEY>/. A state.json written
    before `prs` reads as its one `pr`; a list written before the main flag takes `pr` as the main one."""
    prs = [dict(e) for e in st.get("prs") or [] if isinstance(e, dict) and e.get("url")]
    if not prs and isinstance(st.get("pr"), str) and st["pr"]:
        prs = [{"url": st["pr"], "main": True}]
    if not any(e.get("main") for e in prs):
        for e in prs:
            e["main"] = e["url"] == st.get("pr")
    out = []
    for e in sorted(prs, key=lambda x: not x.get("main")):
        m = re.search(r"/pull/(\d+)", e["url"])
        if not over and (e.get("state") or "OPEN") != "OPEN" or not m:
            continue
        files = d / "ci" if e.get("main") else d / "ci" / str(e.get("key") or f"pr-{m.group(1)}")
        out.append((e["url"], m.group(1), e.get("checkout") or checkout, files))
    return out


def ci_watches(rec, st):
    """What the fleet watches for a headless worker at CI-WAIT, (url, number, task folder) each: the task's own OPEN PRs.
    A workspace parent has no PR of its own (orchestrator 6.8.1): the OPEN PRs of each child at its watch."""
    d = Path(rec["task_dir"])
    own = [(url, number, d) for url, number, _, _ in pr_watches(d, st, rec["cwd"])]
    if own or st.get("flow") != "WORKSPACE":
        return own
    return [(url, number, folder) for folder, cs in child_states(st)
            if cs.get("stage") == "CI-WAIT" and (watch_parked(cs) or pr_wait(cs))
            for url, number, _, _ in pr_watches(folder, cs, ".")]


GREEN_FRESH_S = 300  # a GREEN older than this is looked at again before the task may end on it


def ci_step(rec, st):
    """Headless CI-WAIT: the worker ended its turn at the watch (TEMPO_FLEET_CI=detach); watch every OPEN PR here, all
    at once (`tempo_ci.py watch --task`, orchestrator 3.12.1 step 0), and resume the worker with the first verdict,
    STUCK included. The other watches stop then; the next CI-WAIT starts them all again, each with its own clock. A GREEN is
    held until the task's other PRs are green too: the task cannot end before, and a run for each would do nothing. One
    that got old meanwhile (GREEN_FRESH_S) is watched once more: a review or a push may have come since."""
    watches = ci_watches(rec, st)
    if not watches:
        rec = update_if(rec["key"], {"CI-WAIT"}, status="STALLED", reason="CI-WAIT with no open PR in the task state")
        if rec:
            tell(rec, "STALLED", rec["reason"])
        return None
    running = []

    def start(url, number, folder):
        cmd = [sys.executable, str(CI_PY), "watch", "--task", str(folder), "--pr", url]
        if os.environ.get("TEMPO_FLEET_CI_MAX"):
            cmd += ["--max", os.environ["TEMPO_FLEET_CI_MAX"], "--poll", "1"]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            proc = None
            log(rec["key"], f"CI watch of PR {number} did not start: {e}")
        running.append((url, number, proc))

    for w in watches:
        start(*w)
    folder_of, greens, seen = {url: str(folder) for url, _, folder in watches}, {}, {}
    try:  # no watch is left running, an unreadable record included
        if not update_if(rec["key"], {"CI-WAIT"}, reason="fleet watches PR " + ", ".join(n for _, n, _ in running)):
            for _, _, proc in running:  # taken over meanwhile (a resume, a stop): the next tick carries it out
                if proc is not None:
                    proc.kill()
                    proc.wait()
            return 0
        found = None
        left = [w for w in running if w[2] is not None]
        if len(left) < len(running):
            url, number, _ = next(w for w in running if w[2] is None)
            found = (url, number, [f"ERROR: tempo_ci watch of PR {number} did not start"])
        interrupted = False
        while left and not found:
            cur = load(rec["key"])
            if cur is None or cur.get("stop") or cur.get("status") != "CI-WAIT":
                # `resume KEY <words>` (or stop) took the worker over while it waited: its words win, and the next
                # CI-WAIT watches again and sees the same verdict
                interrupted = True
                log(rec["key"], f"CI watch interrupted: worker is {cur.get('status') if cur else 'gone'}")
                break
            for w in list(left):
                url, number, proc = w
                if proc.poll() is None:
                    continue
                left.remove(w)
                lines = [x for x in (proc.stdout.read() if proc.stdout else "").splitlines() if x.strip()]
                verdict = lines[-1] if lines else f"ERROR: tempo_ci watch exited {proc.returncode}"
                log(rec["key"], f"CI watch of PR {number}: {verdict}")
                if verdict.startswith("GREEN:"):
                    greens[url], seen[url] = verdict, now()
                    if any(folder_of[u] == folder_of[url] for u, _, _ in left):
                        continue
                    old = [x for x in watches if folder_of[x[0]] == folder_of[url] and now() - seen.get(x[0], 0) > GREEN_FRESH_S]
                    for x in old:
                        greens.pop(x[0], None)
                        start(*x)
                        if running[-1][2] is None:
                            found = (x[0], x[1], [f"ERROR: tempo_ci watch of PR {x[1]} did not start"])
                            break
                        left.append(running[-1])
                    if found:
                        break
                    if old:
                        log(rec["key"], f"CI watch: one more look at PR {', '.join(x[1] for x in old)}")
                        continue
                if not verdict.startswith("TIMEOUT:"):
                    found = (url, number, lines or [verdict])
                    break
            if left and not found:
                time.sleep(0.5)
    finally:
        for _, _, proc in running:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
    if interrupted or not found:
        return 0  # interrupted: the next tick carries out the resume; else every watch window ended: watch again
    url, _, lines = found
    # with several PRs, or a workspace parent's child PR (resume 4.2.1 handles it in that child), the words name the PR
    named = len(watches) > 1 or st.get("flow") == "WORKSPACE"
    words = "ci-verdict: " + (f"PR {url}: " if named else "") + " | ".join(lines[-3:])
    if url in greens:  # each PR of the task that is green
        words += "".join(f" | PR {u}: {v}" for u, v in greens.items() if u != url and folder_of[u] == folder_of[url])
    if park(rec["key"], {"CI-WAIT"}):  # paused: the resumed task watches again and sees the same verdict
        return 0
    # Only while the worker still waits on CI: a `resume KEY <words>` that came in meanwhile is not overwritten.
    wake(rec, words, only_from={"CI-WAIT"})
    return 0


def no_folder(rec, st):
    """The worker never made a task folder: none was found now, and none before (`task`)."""
    return st is None and not rec.get("task")


def failed_no_folder(rec):
    return rec.get("status") == "FAILED" and str(rec.get("reason") or "").startswith(NO_FOLDER)


def answered_screen(b, rec):
    """The screen of a worker with no task folder, whose end rests on answers: "" is an empty screen, None a session
    that is gone, and a failed read of a session that still exists is Unreachable."""
    screen = b.read(rec, 40, strict=True)
    if screen is None and b.info(rec, strict=True) is not None:
        raise Unreachable(f"the screen of {rec['terminal']} could not be read")
    return screen


def end_no_folder(rec, began, tail):
    """End a worker with no task folder as FAILED, only while its record still has the status the step began with
    (`began`): a resume, an answer or a stop that came in since wins. True when the write landed."""
    unread = unread_state(rec)
    if unread:
        raise StateUnread(unread)
    cur = update_if(rec["key"], (began,), status="FAILED", reason=NO_FOLDER + tail, ended=now())
    if cur is None:
        return False
    cur = end_run(cur)
    tell(cur, "FAILED", cur["reason"])
    ledger(cur, "FAILED")
    return True


def tick(rec):
    """One supervisor step. Returns seconds to sleep, or None when the supervisor should exit."""
    status = rec["status"]
    if status in ENDED:
        return None
    if rec.get("sending"):
        if now() - float(rec["sending"]) < SENDING_MAX:
            return poll_seconds(rec)  # words may be on their way: nothing is typed beside them
        return judge_typed(rec)
    if rec.get("launching"):
        return launching_step(rec)
    if rec.get("held_answer"):
        return held_step(rec)
    if status == "PAUSED":
        return paused_step(rec)
    if rec.get("pause") and (status == "QUEUED" or (status == "RELAUNCH" and not rec.get("by_you"))):
        park(rec["key"], {status}, paused_from=status)  # no run of it works now: `pending` stays for its resume
        return poll_seconds(rec)
    if status == "QUEUED":
        return queue_step(rec)
    if status == "RELAUNCH":
        if not rec.get("by_you"):
            return queue_step(rec)  # a new run that came on its own (a CI verdict) waits for a slot like a new worker
        launch(rec, rec.get("pending"))
        return poll_seconds(rec)
    if status == "LIMIT":
        if (rec.get("limit_until") or 0) > now():
            return max(0.0, min(rec["limit_until"] - now(), poll_seconds(rec)))
        if rec.get("pause"):  # it is parked already: the reset wakes nothing until `resume`
            park(rec["key"], {"LIMIT"}, limit_until=None)
            return poll_seconds(rec)
        if not rec.get("by_you"):  # the reset brings the worker back on its own: it takes a slot as a new worker does
            with tempo_state.lease("fleet-slots"):
                why = slot_wait(rec)
                if why:
                    why = f"usage limit reset; waits: {why}"
                    if rec.get("reason") != why:
                        update(rec["key"], reason=why)
                    return poll_seconds(rec)
                mark = {"at": now(), "step": "slot", "back": "LIMIT", "supervisor": os.getpid()}
                cur = None if rec.get("launching") else update_if(rec["key"], {"LIMIT"}, status="STARTING",
                                                                  launching=mark)
        else:
            cur = update_if(rec["key"], {"LIMIT"})
        if cur is None:  # a stop, or your words, came in since this step loaded the record: the next tick has it
            return poll_seconds(rec)
        rec = wake_after_limit(cur)
        if (rec.get("launching") or {}).get("step") == "slot":  # the slot's mark has done its work
            rec = update(rec["key"], launching=None) or rec
        if rec["status"] == "WAITING" and rec["backend"] == "headless":
            return None  # an answer starts the next run
        return poll_seconds(rec)
    if rec["backend"] == "headless":
        return headless_step(rec)
    return session_step(rec)


def paused_step(rec):
    st = task_state(rec)
    if st and st.get("status") in TASK_ENDED and not resumed_unseen(rec, st):
        return finish(rec, st)
    if rec.get("pause"):  # parked: a session or run that is gone is no stall
        return poll_seconds(rec)
    if rec["backend"] != "headless":  # resumed by hand in its session
        return session_step(rec)
    why = "the task was resumed outside the fleet"
    rec = update(rec["key"], status="STALLED", reason=why) or rec
    tell(rec, "STALLED", why)
    return None


def headless_step(rec):
    return judged_step(_headless_step, rec)


def _headless_step(rec):
    began = rec["status"]
    b = backend_of(rec)
    st = task_state(rec)
    if rec["status"] in ("CI-WAIT", "WAITING") and end_old_park(rec, st):
        return 0
    if rec["status"] == "CI-WAIT" and ci_parked(st):
        return ci_step(rec, st)
    runs = rec.get("runs") or []
    if rec["status"] in ("WAITING", "STALLED") and (not runs or runs[-1].get("end")):
        return None  # this run was read already; an answer or a resume starts the next
    if st:  # a state.json that cannot be read says nothing about the answered question
        rec = forget_answered(rec, asked(st))
    if b.probe(rec, strict=no_folder(rec, st)).get("alive"):
        if rec["status"] != "RUNNING":
            update(rec["key"], status="RUNNING", reason=None)
        if no_folder(rec, st):  # seen at work: one `ps` that does not answer later is not a stall
            update(rec["key"], last_working=now())
        return poll_seconds(rec)
    st = task_state(rec)  # again: the run may have written it just before it ended
    if runs and not runs[-1].get("end"):
        info = read_run_log(rec, strict=no_folder(rec, st))
        if no_folder(rec, st) and not info["limit"]:
            unread = unread_state(rec)
            if unread:
                raise StateUnread(unread)  # the run stays open while its end is held
        rec = end_run(rec, turns=info["turns"], usd=info["usd"])
        rec = update(rec["key"], denied=(rec.get("denied") or 0) + info["denied"]) or rec
    else:  # this run's log was read when it ended (e.g. it stopped at CI-WAIT): count nothing twice
        info = {"limit": False, "resets_at": None, "error": None}
    # A stopped or failed task you resumed keeps its old status until the new run's resume writes it: a run that
    # ended before then (a usage limit, an early error) did not end the task. A DONE task's bare resume writes
    # nothing (resume 5.3): its run's end is the end.
    unseen = bool(st) and st.get("status") in TASK_ENDED and resumed_unseen(rec, st)
    if st and st.get("status") in TASK_ENDED and not (unseen and (info["limit"] or st["status"] != "DONE")):
        return finish(rec, st)
    if end_old_park(rec, st):
        return 0
    # A stop for Jorge outranks a usage limit: the task waits on him, not on the reset.
    if unanswered(rec, st):
        stop_for_jorge(rec, st)
        return None
    if info["limit"]:
        return handle_limit(rec, info["resets_at"])
    if asked(st):
        stop_for_jorge(rec, st, again=True)
        return None
    # Only a run that ended at its watch (3.12.1 step 1.1) is detached; one that ended inside a CI round (the stage
    # stays CI-WAIT through it) stalled, and a watch would only resume it with the old head's verdict as a new round.
    if ci_parked(st) and rec["fleet"].get("ci_detach", True):
        update(rec["key"], status="CI-WAIT", reason=st.get("next"))
        return 0
    error = f" ({info['error']})" if info["error"] else ""
    # no process is left: a pause parks it whether or not the task parked itself
    if rec.get("pause") or unwoken(rec, st):
        park_or_wake(rec, st)
        return poll_seconds(rec)
    if no_folder(rec, st):
        return None if end_no_folder(rec, began, error) else poll_seconds(rec)
    where = f"at {st['stage']}: {st.get('next')}" if st else "before the task folder existed"
    why = f"the run ended {where}{error}"
    rec = update(rec["key"], status="STALLED", reason=why) or rec
    tell(rec, "STALLED", why)
    return None


# Windows PowerShell's prompt as the screen's last line, behind any `(base) ` or `(.venv) ` prefix
PS_PROMPT_RE = re.compile(r"^(?:\([^()\n]*\) )*PS [^\n]*>\s*$")
START_GRACE_S = 60  # a launch this young may still show the prompt it was typed at
RELOOK_S = 3.0  # between the two looks `wake` takes at a terminal that seems to hold no Claude process
CLAUDE_ENDED = "its Claude process ended"  # the reason's start


def at_ps_prompt(rec, screen):
    last = next((x for x in reversed(screen.splitlines()) if x.strip()), "")
    return bool(PS_PROMPT_RE.match(last) and now() - float(rec.get("launched") or rec["created"]) > START_GRACE_S)


def never_started(rec, p, st, screen):
    """A live terminal at a shell prompt with no task folder and no turns: claude did not start in it."""
    return st is None and not p.get("turn") and at_ps_prompt(rec, screen)


def claude_look(b, rec, p, st):
    """One look for the Claude process of a live terminal: (gone, seen). gone: True when the process the supervisor saw
    in this run (`claude_seen`) ended and none runs at or below the terminal's own process; False when nothing says so;
    None when it cannot be told (a process listing that failed or is partial). seen: the process found now. A run in
    which none was ever seen is judged by a PowerShell prompt as the screen's last line, once its task exists."""
    if p.get("pid"):
        try:
            table = tempo_procs.snapshot()
        except Exception:
            return None, None
        if os.getpid() not in table or p["pid"] not in table:
            return None, None
        # the terminal's own process may be Claude (`env` becomes it); its Claude may run others below it
        below = [(len(up), pid) for pid in table if tempo_procs.is_claude(pid, table)
                 for up in [tempo_procs.ancestors(pid, table)] if p["pid"] in up]
        if below:
            pid = min(below)[1]
            return False, {"run_id": rec.get("run_id"), "pid": pid, "start": table[pid]["start"]}
        seen = rec.get("claude_seen") or {}
        if seen and seen.get("run_id") == rec.get("run_id"):
            return not tempo_procs.alive(seen["pid"], seen["start"], table), None
    if st is None:
        return False, None  # never_started judges it
    screen = b.read(rec, 40)
    return (at_ps_prompt(rec, screen) if screen.strip() else None), None


def claude_lost(b, rec, p, st):
    """claude_look, kept in the record: (record, lost). lost: True when the process was gone at two looks in a row
    (`claude_gone` is the first one) and the task was not written in between, as a session resumed by hand elsewhere
    writes it; False when it is gone and that is not proved yet; None when nothing says that it is gone."""
    gone, seen = claude_look(b, rec, p, st)
    mark = rec.get("claude_gone") or {}
    if mark.get("run_id") != rec.get("run_id"):
        mark = {}
    fields, lost = {}, None
    if seen and seen != rec.get("claude_seen"):
        fields["claude_seen"] = seen
    if gone:
        lost = bool(mark) and not (rec.get("task_dir") and tempo_state.touched(rec["task_dir"]) > mark["at"])
        if not lost:
            fields["claude_gone"] = {"run_id": rec.get("run_id"), "at": now()}
        elif not mark.get("sure"):  # `wake` needs it: under an open question the death is not reported
            fields["claude_gone"] = {**mark, "sure": True}
    elif gone is False and rec.get("claude_gone"):
        fields["claude_gone"] = None
    elif gone is None and mark and rec["status"] in ("STALLED", "WAITING"):
        lost = False  # what was reported stands until a look can tell
    return (update(rec["key"], **fields) or rec) if fields else rec, lost


def claude_ended(b, rec, st, began, unseen):
    """The worker's Claude process ended and its terminal stayed open: told once, never restarted. The supervisor keeps
    looking: a Claude started again in that terminal is followed."""
    if unseen and st["status"] == "DONE":
        return finish(rec, st)  # a DONE task's bare resume writes nothing (resume 5.3)
    if asked(st):  # answered (an open question without an answer never gets here): the answer went with the process
        if rec["status"] != "WAITING":
            took = "used your answer" if rec.get("answer") else "took the resume"
            stop_for_jorge(end_run(rec), st, again=True, note=f"{CLAUDE_ENDED} before it {took}; "
                                                              f"`resume {rec['key']}` sends it again in a new session")
        return poll_seconds(rec)
    if rec.get("pause") or unwoken(rec, st):
        park_or_wake(rec, st)
        return poll_seconds(rec)
    if rec["status"] == "STALLED" and (rec.get("typed_unsure") or (rec.get("reason") or "").startswith(CLAUDE_ENDED)):
        return poll_seconds(rec)
    where = f"at {st['stage']}" if st else "before the task folder existed"
    why = (f"{CLAUDE_ENDED} about {hhmm(rec['claude_gone']['at'])} {where} while the terminal stayed open: "
           f"{b.attach(rec)}; `resume {rec['key']}` starts a new session")
    rec = end_run(rec)
    cur = update_if(rec["key"], (began,), status="STALLED", reason=why, limit_wake=None)
    if cur is not None:
        tell(cur, "STALLED", why)
    return poll_seconds(rec)


def judged_step(step, rec):
    """One look at a worker by `step`. A look that failed, or a task of its own that cannot be read, never ends it."""
    try:
        return step(rec)
    except Unreachable as e:
        return no_answer(rec, e)
    except tempo_state.StoreError:
        if not rec.get("task_dir"):
            raise
        return no_answer(rec, StateUnread(rec["task_dir"]))  # the end is held, and a stall is still told


def session_step(rec):
    return judged_step(_session_step, rec)


def no_answer(rec, e):
    """The session or run may still go on: never read a failed look as its end; look again later."""
    held = isinstance(e, StateUnread)
    log(rec["key"], f"end held: {e}" if held else f"backend did not answer: {e}")
    # A backend that stays down must not hide a stall: past the stall time a working worker is STALLED and
    # Jorge is told, and the supervisor keeps looking, so a backend that answers again picks the worker up.
    # Only a worker that should be working (a slot holder) can stall: one stopped for Jorge (WAITING), parked at
    # CI-WAIT or waiting on a usage limit is quiet by design and stays put, its reason and answer flow intact.
    rec = load(rec["key"]) or rec
    stall = float(rec["fleet"].get("stall_minutes", 45)) * 60
    # a held end stalls a WAITING or STALLED worker too: it was about to end, and only this reason says why not
    statuses = SLOT | {"WAITING", "STALLED"} if held else SLOT
    try:
        quiet = now() - quiet_since(rec)
    except tempo_state.StoreError as e:  # how long it is quiet cannot be told: look again at the next poll
        log(rec["key"], str(e))
        return poll_seconds(rec)
    if rec["status"] in statuses and quiet > stall:
        if held:
            old = Path(e.path).suffix == ".json"  # a file of the old kind, else the task folder
            what, fix = (e.path, "fix or remove that file") if old else (f"the state of the task in {e.path}",
                                                                        "see what `show` says of it")
            why = (f"quiet for {int(stall // 60)} min and {what} cannot be read, so the worker is not ended; "
                   f"{fix}: {backend_of(rec).attach(rec)}")
        else:
            why = (f"quiet for {int(stall // 60)} min and the {rec['backend']} backend does not answer; "
                   f"the session may still run: {backend_of(rec).attach(rec)}")
        if rec["status"] == "STALLED" and rec.get("reason") == why:
            return poll_seconds(rec)
        cur = update_if(rec["key"], (rec["status"],), status="STALLED", reason=why)
        if cur is not None:
            tell(cur, "STALLED", why)
    return poll_seconds(rec)


def forget_answered(rec, question):
    """The record, without `answered` once state.json no longer asks that question (`question`: asked now)."""
    if not rec.get("answered") or rec["answered"] == question:
        return rec
    def forget(cur):  # the answered question is gone: a new one counts again (unless an answer just came)
        if not cur.get("answered") or cur["answered"] == question:
            return False
        cur.update(answered=None, reopened=None, not_taken=None)

    return _change(rec["key"], forget) or rec


def judge_typed(rec):
    """A `sending` mark that another writer left and that grew old: the session is judged as it is and nothing is typed.
    The write that takes the mark off takes what would type again with it: a reset's resume that waits (`limit_wake`)
    and the LIMIT status."""
    at, words = float(rec["sending"]), rec.get("sending_words")
    b = backend_of(rec)
    try:
        p = b.probe(rec) if rec.get("terminal") else {"alive": False}
    except NotOurs:
        p = {"alive": False}
    except Unreachable as e:
        log(rec["key"], f"backend did not answer: {e}")
        return poll_seconds(rec)
    st = task_state(rec)
    off = dict(sending=None, sending_words=None, limit_wake=None, limit_until=None)
    if (rec.get("launching") or {}).get("step") == "slot":
        off["launching"] = None
    said = f"; your words were not sent again: {words}" if words else ""
    if p.get("alive") and p.get("status") == "working":
        update(rec["key"], status="RUNNING", reason=None, last_working=now(), **off)
    elif asked(st):
        rec = update(rec["key"], status="STALLED", **off) or rec
        rec = stop_for_jorge(rec, st, again=True)
        if words:
            update(rec["key"], reason=f"{rec.get('reason')}{said}")
    else:
        why = f"words may have been typed into the session at {hhmm(at)}, which was not recorded: {b.attach(rec)}{said}"
        rec = update(rec["key"], status="STALLED", reason=why, typed_unsure=at, **off) or rec
        tell(rec, "STALLED", why)
    return poll_seconds(rec)


def _session_step(rec):
    began = rec["status"]
    b = backend_of(rec)
    if not rec.get("terminal"):  # its launch failed: no session to watch; `resume KEY` starts one
        if rec["status"] != "STALLED":
            rec = update(rec["key"], status="STALLED", reason="no session: its launch did not start one") or rec
            tell(rec, "STALLED", rec["reason"])
        return None
    try:
        p = b.probe(rec)
    except NotOurs as e:
        rec = update(rec["key"], status="STALLED", reason=str(e)) or rec
        tell(rec, "STALLED", str(e))
        return None
    st = task_state(rec)
    question = asked(st)
    rec = forget_answered(rec, question)
    runs = rec.get("runs") or []
    if p.get("turn") is not None and runs:
        # someone used the parked session between two looks. Only then: a wake may have written a newer time since
        used = rec["status"] == "WAITING" and p["turn"] != runs[-1].get("turns", p["turn"])
        runs[-1]["turns"] = p["turn"]
        rec = update(rec["key"], runs=runs, **({"last_working": now()} if used else {})) or rec
    unseen = bool(st) and st.get("status") in TASK_ENDED and resumed_unseen(rec, st)
    if st and st.get("status") in TASK_ENDED and not unseen:
        return finish(rec, st)
    if end_old_park(rec, st):
        return 0
    if not p.get("alive") and rec["status"] in ("WAITING", "PAUSED") and (rec.get("session_closed") or stuck_wait(st)):
        # close_parked ended it, or it ended while its stuck PR waits (a kill that landed after the check, a terminal you
        # closed), so its end is no stall. Keep looking: the task may go on or end outside the fleet
        # (a `/tempo:resume` by hand), and `finish` must still run then.
        if not rec.get("session_closed"):
            rec = update(rec["key"], session_closed=True) or rec
        if runs and not runs[-1].get("end"):
            rec = end_run(rec)
        if unanswered(rec, st):
            stop_for_jorge(rec, st, ended=True)
        elif not question and unwoken(rec, st):
            park_or_wake(rec, st)
        elif rec["status"] == "PAUSED" and not rec.get("pause"):  # resumed by hand: it holds no slot
            update_if(rec["key"], {"PAUSED"}, status="WAITING", reason="the task goes on outside the fleet")
        return poll_seconds(rec)
    if not p.get("alive"):
        if no_folder(rec, st):  # this end is final: a backend that could not be asked raises Unreachable instead
            info = b.info(rec, strict=True)
            if info is not None and info.get("state") == "live":
                return poll_seconds(rec)
        screen = ""
        try:
            screen = (answered_screen(b, rec) if no_folder(rec, st) else b.read(rec, 40)) or ""
        except NotOurs:
            pass
        hit, reset = screen_limit(screen)
        if unseen and not hit and st["status"] == "DONE":
            return finish(rec, st)  # a DONE task's bare resume writes nothing (resume 5.3)
        rec = end_run(rec)
        # A stop for Jorge outranks a usage limit: the task waits on him, not on the reset.
        if unanswered(rec, st):
            stop_for_jorge(rec, st, ended=True)
            return None
        if hit:
            return handle_limit(update(rec["key"], terminal=rec.get("terminal")) or rec, reset)
        if question:
            stop_for_jorge(rec, st, ended=True, again=True)
            return None
        if rec.get("pause") or unwoken(rec, st):
            park_or_wake(rec, st)
            return poll_seconds(rec)
        if no_folder(rec, st):
            return None if end_no_folder(rec, began, f": the session ended: {b.attach(rec)}") else poll_seconds(rec)
        where = f"at {st['stage']}" if st else "before the task folder existed"
        rec = update(rec["key"], status="STALLED", reason=f"the session ended {where}") or rec
        tell(rec, "STALLED", rec["reason"])
        return None
    # before the status word: a backend may go on saying `working` for a terminal whose Claude was killed
    rec, lost = claude_lost(b, rec, p, st)
    if lost is not None and not unanswered(rec, st):
        return claude_ended(b, rec, st, began, unseen) if lost else poll_seconds(rec)
    if unanswered(rec, st):
        if rec["status"] == "WAITING" and p.get("status") == "working":
            rec = update(rec["key"], last_working=now()) or rec
        rec = stop_for_jorge(rec, st)  # under the lock: an answer that came in during this step is not reported over
        # with several OPEN PRs one may be stuck while the session still watches another
        if stuck_wait(st) and len(pr_watches(Path("."), st, ".")) <= 1 and now() - quiet_since(rec) >= PARK_GRACE:
            close_parked(rec, question)
        return poll_seconds(rec)
    if p.get("status") == "blocked":
        if rec.get("limit_wake") and rec["status"] == "BLOCKED":
            return poll_seconds(rec)  # its reason already says the reset's resume waits behind the dialog
        why = f"a dialog or permission prompt waits in the session: {b.attach(rec)}"
        rec = update(rec["key"], status="BLOCKED", reason=why) or rec
        tell(rec, "BLOCKED", why)
        return poll_seconds(rec)
    if p.get("status") == "working":
        if rec["status"] != "RUNNING" or rec.get("reason") or rec.get("limit_wake"):
            update(rec["key"], status="RUNNING", reason=None, last_working=now(), notified=None, limit_wake=None,
                   typed_unsure=None)
        else:
            update(rec["key"], last_working=now())
        if hasattr(b, "wait") and b.wait(rec, poll_seconds(rec)):
            return 0  # the turn ended (or the wait checked in): look again at once
        return poll_seconds(rec)
    if rec.get("limit_wake"):  # the dialog that held the reset's resume is gone: type it in now
        wake_after_limit(rec)
        return poll_seconds(rec)
    if unwoken(rec, st):
        park_or_wake(rec, st)
        return poll_seconds(rec)
    # A limit banner first, at the CI watch too (screen_limit reads only the banner's own short line at the screen's
    # end, so task text about limits does not count). Then CI-WAIT: the worker sits idle while its own watcher runs,
    # and that is no stall. Only at the watch: inside a CI round (the stage stays CI-WAIT, 3.12.1 step 5) an idle
    # session stalled.
    if no_folder(rec, st):
        screen = answered_screen(b, rec)
        # gone since the probe, or (tmux, whose probe reads the screen itself) working on a screen the probe missed
        if screen is None or (rec["backend"] == "tmux" and WORKING_RE.search("\n".join(screen.splitlines()[-8:]))):
            return poll_seconds(rec)
    else:
        screen = b.read(rec, 40)
    hit, reset = screen_limit(screen)
    if hit:  # at the watch too: its verdict wakes the session, and the account may refuse that first turn
        return handle_limit(rec, reset)
    if rec.get("typed_unsure") and rec["status"] == "STALLED":  # until it works, asks or gets new words
        return poll_seconds(rec)
    # an answered question (an open one never gets here) that an idle session leaves open: the answer was not taken
    if question and p.get("status") in ("idle", "done") and now() - quiet_since(rec) >= ANSWER_GRACE:
        stop_for_jorge(rec, st, again=True)
        return poll_seconds(rec)
    stall = float(rec["fleet"].get("stall_minutes", 45)) * 60
    if unseen and st["status"] == "DONE" and now() - quiet_since(rec) > min(stall, DONE_GRACE):
        # A DONE task's bare resume writes nothing (resume 5.3): the session said so and sits idle, so the task is
        # DONE again, as when that session ends. The grace lets the typed resume start its turn first.
        return finish(rec, st)
    if ci_parked(st):
        if rec["status"] != "CI-WAIT":
            update(rec["key"], status="CI-WAIT", reason=st.get("next"))
        return poll_seconds(rec)
    if st is None and "TEMPO WAITING:" in screen:
        line = [x for x in screen.splitlines() if "TEMPO WAITING:" in x][-1].strip()
        rec = update(rec["key"], status="WAITING", reason=line) or rec
        tell(rec, "WAITING", line)
        return poll_seconds(rec)
    if never_started(rec, p, st, screen):
        why = f"claude did not start: the terminal is at a shell prompt: {b.attach(rec)}"
        rec = update(rec["key"], status="STALLED", reason=why) or rec
        tell(rec, "STALLED", why)
        return poll_seconds(rec)
    if now() - quiet_since(rec) > stall:
        if no_folder(rec, st):
            tail = f": quiet for {int(stall // 60)} min: {b.attach(rec)}"
            return None if end_no_folder(rec, began, tail) else poll_seconds(rec)
        where = f"at {st['stage']}" if st else "before the task folder existed"
        why = f"quiet for {int(stall // 60)} min {where}: {b.attach(rec)}"
        rec = update(rec["key"], status="STALLED", reason=why) or rec
        tell(rec, "STALLED", why)
        return poll_seconds(rec)
    if no_folder(rec, st) and rec.get("sent_at"):
        # words were typed in (a resume, an answer, a limit's reset) and the session is not working: it is not
        # RUNNING. Seen at work since, it stopped again; never seen, its turn gets a grace to start.
        sent = rec["sent_at"]
        if (rec.get("last_working") or 0) > sent or now() - sent >= DONE_GRACE:
            why = f"idle after a resume, before the task folder existed: {b.attach(rec)}"
            if rec["status"] != "STALLED" or rec.get("reason") != why:
                cur = update_if(rec["key"], (began,), status="STALLED", reason=why)
                if cur is not None:
                    tell(cur, "STALLED", why)
        elif rec["status"] != "STARTING":
            update_if(rec["key"], (began,), status="STARTING", reason=None)
        return poll_seconds(rec)
    if rec["status"] != "RUNNING":
        if no_folder(rec, st):
            update_if(rec["key"], (began,), status="RUNNING", reason=None)
        else:
            update(rec["key"], status="RUNNING", reason=None)
    return poll_seconds(rec)


def sleep_until(key, seconds):
    end = now() + seconds
    while now() < end:
        rec = load(key)
        if rec is None or rec.get("stop") or rec.get("wake"):
            if rec and rec.get("wake"):
                update(key, wake=None)
            return
        time.sleep(min(1.0, max(0.0, end - now())))


def supervise(key):
    global SUPERVISING, OWNER

    def term(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, term)
    SUPERVISING = True
    try:
        while True:
            try:
                owner = claim(key)
                if owner is None:
                    rec = load(key)
                    if rec is None:
                        return 1
                    log(key, f"supervisor {os.getpid()}: another one (pid {rec.get('supervisor_pid')}) runs; this one ends")
                    return 0
                break
            except (tempo_os.Unreadable, tempo_state.StoreError) as e:
                log(key, f"{e}; trying again")
                time.sleep(poll_seconds())
        OWNER = owner
        log(key, f"supervisor {os.getpid()} up")
        return _supervise(key, owner)
    except Deposed:
        log(key, f"supervisor {os.getpid()}: the record names another; this one ends")
        return 0
    finally:
        SUPERVISING, OWNER = False, None


def _supervise(key, owner):
    rec = None
    while True:
        try:
            rec = load(key)
            if rec is None or rec.get("stop"):
                return 0
            if not _names(rec, owner):
                raise Deposed(key)
            began = now()
            try:
                wait = tick(rec)
            except Exception as e:  # a bug must not leave the worker unwatched without a word
                log(key, f"supervisor error: {type(e).__name__}: {e}")
                wait = poll_seconds(rec)
            if wait is None:
                # A supervisor that ends on purpose clears its pid: a pid left behind is a crash, shown as ORPHANED.
                again, done = [], []

                def leave(cur):
                    # an answer came in while this step ran (a RELAUNCH, or words typed in): carry it out
                    if cur.get("status") == "RELAUNCH" or (cur.get("sent_at") or 0) >= began:
                        again.append(True)
                        return False
                    cur["supervisor_pid"] = None
                    done.append(True)

                _change(key, leave)
                if again:
                    continue
                if done:
                    log(key, "supervisor done")
                return 0
            if wait:
                sleep_until(key, wait)
        except tempo_os.Unreadable as e:  # never taken as gone: look again at the next poll
            log(key, f"{e}; trying again")
            time.sleep(poll_seconds(rec))


def spawn_supervisor(key):
    try:
        update(key, supervisor_ready=False, stop=None)  # the claim is the new supervisor's own to take
    except tempo_os.Unreadable as e:  # a worker needs its supervisor, which retries its own first write
        log(key, f"{e}; spawning the supervisor all the same")
    log_path(key).parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path(key), "a", encoding="utf-8")
    try:
        proc = tempo_os.spawn([sys.executable, str(Path(__file__).resolve()), "_supervise", key],
                              stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    finally:
        out.close()
    deadline = now() + float(os.environ.get("TEMPO_FLEET_HANDSHAKE", "15"))
    unread = None
    while now() < deadline:
        try:
            rec, unread = load(key) or {}, None
        except tempo_os.Unreadable as e:
            rec, unread = {}, e
        if rec.get("supervisor_ready") and rec.get("supervisor_pid") == proc.pid:
            return proc.pid
        if proc.poll() is not None:
            # it came up and ended on purpose before this look (nothing was left to watch), or it yielded to the one
            # that runs: neither is a failure
            if proc.poll() == 0 and (rec.get("supervisor_ready") or (rec.get("supervisor_pid") and sup_alive(rec))):
                return proc.pid
            break
        time.sleep(0.05)
    if unread is not None and proc.poll() is None:
        raise unread  # spawned, not confirmed
    raise RuntimeError(f"the supervisor did not answer (see {log_path(key)})")


# ---------------------------------------------------------------- commands

def resolve_config(repo):
    """The fleet settings, the parallel cap, pr.required_checks and the `campaign.*` keys of a machine hold from the
    repo's merged config (defaults when it has none)."""
    out = tempo_procs.cfg(repo, "resolve", "--format", "json")
    cfg = json.loads(out).get("config") or {}
    fleet = {**DEFAULTS, **(cfg.get("fleet") or {})}
    cap = (cfg.get("limits") or {}).get("max_parallel_tasks") or 3
    campaign = cfg.get("campaign") or {}
    machine = {k: campaign.get(k, v) for k, v in tempo_machine.DEFAULTS.items()}
    return fleet, int(cap), list((cfg.get("pr") or {}).get("required_checks") or []), machine


LANDED = "ticket already merged:"  # a campaign reads it in the refusal


def cmd_start(a):
    key = a.key
    if not KEY_RE.match(key):
        sys.exit(f"tempo_fleet: KEY {key!r}: letters, digits, . _ - only, at most 40")
    request = " ".join(a.request).strip()
    if not request:
        sys.exit("tempo_fleet: no request")
    words = request.split()
    if "--explain" in words:
        sys.exit("tempo_fleet: --explain stops for you before building; a fleet worker runs on autopilot. "
                 "Run that task by hand with /tempo:feature --explain.")
    if "--no-auto" in words:
        sys.exit("tempo_fleet: a fleet worker always runs --auto")
    if any(w == "--onto" or w.startswith("--onto=") for w in words):
        # orchestrator 1.0.7 claims and inits no task: no state.json would ever carry this worker's key, so the
        # fleet could not follow it, and the adjusted task is another session's (or worker's) to drive
        sys.exit("tempo_fleet: --onto adjusts an existing task's PR and starts no task the fleet can follow. "
                 "Run it by hand with /tempo:feature --onto <task-id> <change>, or give the words to the fleet "
                 "worker that drives that task (answer or resume KEY <words>).")
    request = " ".join(w for w in words if w not in ("--auto", "--autopilot", "--no-explain"))
    old = load(key)
    if old and old.get("status") not in ENDED:
        if not allowed(old):
            sys.exit(f"tempo_fleet: {key} is already in the fleet: another project uses that key; pick another one")
        sys.exit(f"tempo_fleet: {key} is already in the fleet ({old['status']}); `status {key}`, or `stop {key}` first")
    repo = Path(a.repo).expanduser().resolve()
    r = run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"])
    # a TEMPO workspace root is no git repo (orchestrator 1.1.2): its workers run workspace tasks there, and its config
    # resolves through .tempo/workspace.yaml
    if r.returncode != 0 and not (repo / ".tempo" / "workspace.yaml").is_file():
        sys.exit(f"tempo_fleet: {repo} is neither a git repo nor a TEMPO workspace root (.tempo/workspace.yaml)")
    cwd = Path(a.cwd).expanduser().resolve() if a.cwd else repo
    if not tempo_os.which("claude"):
        sys.exit("tempo_fleet: claude is not on PATH")
    st = tempo_state.read(cwd / ".tempo" / key)  # one that cannot be read is not known to be ended: nothing starts
    if st is not None and st.get("status") not in TASK_ENDED:
        sys.exit(f"tempo_fleet: task {key} in {cwd} is {st.get('status')} at {st.get('stage')}: "
                 f"resume it with /tempo:resume {key} instead")
    after = [k for k in (a.after or "").replace(" ", ",").split(",") if k]
    stacks_on = list(dict.fromkeys(k for v in a.stack_on or [] for k in v.replace(" ", ",").split(",") if k))
    after += [k for k in stacks_on if k not in after]
    for k in after:
        if k == key:
            sys.exit("tempo_fleet: a task cannot wait on itself")
        if load(k) is None:
            sys.exit(f"tempo_fleet: --after {k}: no such fleet worker")
    try:
        fleet, cap, required, machine = resolve_config(repo)
    except Exception as e:
        sys.exit(f"tempo_fleet: the repo's TEMPO config does not resolve: {e}")
    try:
        backend, why = choose_backend(a.backend or fleet.get("backend") or "auto")
    except RuntimeError as e:
        sys.exit(f"tempo_fleet: {e}")
    if not tempo_os.which("gh"):
        print("WARN: gh is not on PATH; the worker cannot open its PR", file=sys.stderr)
    planned = a.flow == "plan" or a.plan_only  # it builds nothing: a plan for a merged ticket's next part may start
    done, said = ({}, []) if planned else tempo_procs.landed(repo, f"{key}={request}")
    for line in said:
        print(line)
    if done:
        sys.exit(f"tempo_fleet: {LANDED} {done[key]}. Nothing was started. When there is work left, say in the request "
                 f"what it is, as `{tempo_procs.LANDED_OK}: <what is left>`")
    rec = {"key": key, "repo": str(repo), "cwd": str(cwd), "request": request, "flow": a.flow, "lane": a.lane,
           "plan_only": a.plan_only, "after": after, "stack_on": (stacks_on or [None])[0],
           "stacks_on": stacks_on, "backend": backend,
           "backend_why": why, "fleet": fleet, "cap": cap, "required_checks": required,  # a campaign reads the names
           "machine": None if admitted() else machine,  # the machine hold of a new worker; none for a campaign's
           "started_by": session_id(), "parent_terminal": os.environ.get("HC_TERMINAL_ID"), "repo_id": repo_id(repo), "status": "QUEUED",
           "reason": "starting", "created": now(), "runs": [], "session_id": None, "run_id": None}
    if old:  # a KEY used again is a new record; `moves` goes on, and the ended one stays
        rec["moves"] = int(old.get("moves") or 0) + (old.get("status") != rec["status"])
    tempo_usage.forget_worker_usd(key)  # a new worker starts at no cost: the old one's cost is not its own
    tempo_state.new_record("fleet", key, rec)
    log(key, f"start: {backend} ({why}); {request[:200]}")
    if old and old.get("status") == "DONE":  # what the earlier worker finished is not this one's to hand back
        try:
            tempo_procs.forget_claims(claims_path(old), [key])
        except tempo_state.StoreError as e:
            print(f"WARN: the claim records cannot be read, so what {key} claimed before stays listed: {e}")
    claim_ticket(rec)
    try:
        spawn_supervisor(key)
    except RuntimeError as e:
        update(key, status="FAILED", reason=str(e), ended=now())
        sys.exit(f"tempo_fleet: {e}")
    except tempo_os.Unreadable as e:
        warn_unread(e, key)
    deadline = now() + 5  # the first step: a slot and a launch, or the reason it queues
    while now() < deadline:
        try:
            cur = load(key) or {}
        except tempo_os.Unreadable:
            break  # reread says so
        if cur.get("status") != "STARTING" and cur.get("reason") != "starting":
            break
        time.sleep(0.1)
    rec = reread(key, rec)
    print(line_of(rec))
    if rec.get("terminal") or rec.get("pid"):
        print(f"  see it: {backend_of(rec).attach(rec)}")
    print_notify(key)
    return 0


def watch_cmd(*args):
    return shlex.join([sys.executable, str(Path(__file__).resolve()), "status", *args])


def live_pid(w):
    """The pid in watcher memory `w` when that watcher runs: its pid is alive and it wrote its heartbeat within the last
    minute (it writes one each poll, at most 15 s apart). Else None."""
    if not w.get("pid") or not tempo_os.alive(w["pid"]):
        return None
    if now() - float(w.get("beat") or 0) > max(60.0, 4 * min(15.0, poll_seconds())):
        return None
    return w["pid"]


def watcher_pid(rec=None):
    """The pid of a fleet watcher (`status --watch`, or `status --wait` without KEY) that runs now and reports the worker
    `rec`, else None: the one of this session and repo, else, for a worker this session started, this session's in any
    repo (#269)."""
    pid = live_pid(watch_file())
    if pid or not (rec and started_here(rec)):
        return pid
    for key, memory in tempo_state.records("watcher", f"fleet:{short_hash(session_id())}.", unreadable=[]).items():
        pid = live_pid(memory)
        if pid and key != session_path():
            return pid
    return None


def notify_line(key):
    """rearm_line, unless TEMPO_FLEET_NOTIFY_LINE=0 (a campaign sets it: its own watcher reports its nodes): then
    nothing. Not TEMPO_FLEET_NOTIFY, which silences the banners."""
    return None if os.environ.get("TEMPO_FLEET_NOTIFY_LINE") == "0" else rearm_line(key)


def print_notify(key):
    line = notify_line(key)
    if line:
        print(line)


def print_sent(rec, words):
    line = sent_line(rec, words)
    if line:
        print(line)


def sent_line(rec, words):
    """What happened to the words of an answer or a resume (wake wrote `sent_at` when it typed them into the live
    session): `SENT: <key> <n> chars to <backend>:<terminal>`, or a NOT SENT line when a new run starts with them.
    Nothing when there were no words."""
    if not words:
        return None
    if rec.get("sent_at"):
        text = f"/tempo:resume {rec['task']}" + f" {words}" if rec.get("task") else words
        return f"SENT: {rec['key']} {len(text)} chars to {rec.get('backend')}:{rec.get('terminal') or '-'}"
    return f"NOT SENT: {rec['key']} no live session took the words; a new run starts with them"


def warn_unread(e, key):
    print(f"tempo_fleet: WARN: {e}; the command went through: check `status {key}`, and run `repair` if nothing "
          f"follows it", file=sys.stderr)


def reread(key, rec):
    """The record after start, answer or resume has acted; `rec`, as known before, when it cannot be read."""
    try:
        return load(key) or rec
    except tempo_os.Unreadable as e:
        warn_unread(e, key)
        return rec


ARM = "as a background Bash command (run_in_background; run it again each time it returns with a worker's line)"


def rearm_line(key):
    """The NOTIFY line start, answer and resume print last: a watcher (watcher_pid) reports each of the worker's
    changes and survives answers and resumes, so the line only says whether it runs, and the whole command
    when it does not (#200). Before, a notifier per worker fired once and had to be armed again after every answer
    (#183). A worker that watcher would not report (#269) gets the repo to run one from."""
    try:
        rec = load(key)
    except tempo_os.Unreadable as e:  # the command has acted: only this line is less exact
        warn_unread(e, key)
        return (f"NOTIFY: {key}'s record cannot be read now: if no fleet watcher runs, start it {ARM}: "
                f"{watch_cmd('--wait')}")
    if rec and not in_scope(rec):
        return (f"NOTIFY: {key} belongs to {rec.get('repo')}: run the fleet watcher from there {ARM}: "
                f"{watch_cmd('--wait')}")
    with tempo_state.lease("fleet-watch:all"):  # the watcher decides to end under it, after a last look
        pid = watcher_pid(rec)
    if pid:
        return f"NOTIFY: the fleet watcher (pid {pid}) reports {key}'s next change; nothing to start"
    return f"NOTIFY: no fleet watcher runs: start it now {ARM}: {watch_cmd('--wait')}"


# ---------------------------------------------------------------- the fleet watcher (#200)

def short_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def watch_path():
    """The key of the watcher memory of this session and repo (#269): only a watcher of the same key takes over. It
    remembers the workers in scope by repo; the ones this session started are in session_path()."""
    return f"fleet:{short_hash(session_id())}.{short_hash(repo_id(here()))}"


def session_path():
    """What this session's watchers, in whatever repo, reported of the workers it started; None without a session id."""
    return f"fleet:{short_hash(session_id())}.session" if session_id() else None


def read_memory(key):
    """The watcher memory under `key`, {} when there is none. One that cannot be read raises: an empty memory makes a
    watcher end as taken over."""
    return tempo_state.record("watcher", key) or {}


def write_memory(key, data):
    def replace(held):
        held.clear()
        held.update(data)

    tempo_state.change_record("watcher", key, replace)


def watch_file():
    """Read and written under the lease fleet-watch:all, as the session memory is."""
    return read_memory(watch_path())


def _save_watch(w):
    write_memory(watch_path(), w)


def session_file():
    return read_memory(session_path()) if session_path() else {}


def _save_session(s):
    write_memory(session_path(), s)


def new_watch():
    """The memory of the first watcher of this session and repo (#269). It goes on from what the other watchers saw
    (watcher.state, the one memory of an older fleet, included): an ended worker one of them saw is not reported again,
    one that none saw is, and one that ended before the first of them is not. A worker this session started is never
    taken as seen (the session file alone decides, and it is reported however early it ended)."""
    others = list(tempo_state.records("watcher", "fleet", unreadable=[]).values())
    seen = {}
    for rec in records():
        if rec.get("status") not in ENDED or started_here(rec) or not allowed(rec):
            continue
        sig = watch_sig(rec, None, rec["status"])
        if any((w.get("seen") or {}).get(rec["key"]) == sig for w in others):
            seen[rec["key"]] = sig
    return {"since": min((float(w["since"]) for w in others if w.get("since")), default=now()), "seen": seen}


def shown_status(rec):
    return "ORPHANED" if orphaned(rec) else rec["status"]


def tells(rec, status):
    """What the watcher reports, and status --wait KEY returns at: these statuses, and PAUSED by a pause of yours (a
    campaign knows of its own)."""
    return (status in ENDED or status in NEEDS_YOU or status == "ORPHANED"
            or (status == "PAUSED" and (rec.get("pause") or {}).get("by") == "you"))


UNREAD = "|unread"  # ends the signature of a worker whose task could not be read, which was said once


def watch_sig(rec, st, status):
    """What the watcher remembers of a worker: its run (a key used again is a new worker), how many times its status
    changed (a worker resumed that ends the same way again moved twice, even when no poll saw it run), its status,
    and the question it waits on (the same file asked again after an answer is a new one)."""
    return (f"{rec.get('created')}|{rec.get('moves') or 0}|{status}|"
            f"{(asked(st) or '') if status == 'WAITING' else ''}")


def needs_who(rec, st, status):
    """JORGE or SESSION, whose move a worker's stop is, None when nobody's: the kind of its questions says it, a dialog
    needs a person, and a stalled or lost worker is looked at by the session first."""
    if status == "WAITING" and not rec.get("held_answer"):
        own = st and st.get("status") == "WAITING-ON-JORGE"
        found = [(rec.get("task_dir"), st)] if own else child_waits(st) if st else []
        files = [Path(folder) / cs["waiting"] for folder, cs in found if folder and cs.get("waiting")]
        refused = any(cs.get("refused") for _, cs in found) or str(rec.get("not_taken") or "").startswith("answer not taken")
        return "SESSION" if files and all(tempo_asks.audience(f, refused) == "session" for f in files) else "JORGE"
    return {"BLOCKED": "JORGE", "STALLED": "SESSION", "ORPHANED": "SESSION"}.get(status)


def open_line(told):
    """`OPEN:` the workers in scope that still wait or are stuck and that the lines `told` do not name; "" when none."""
    out = []
    for rec in records([]):
        try:
            status = shown_status(rec)
            if status not in NEEDS_YOU | {"ORPHANED"} or rec.get("held_answer") or not allowed(rec) or any(x.split(" ", 1)[0] == rec["key"] for x in told):
                continue
            st = task_state(rec) if rec.get("cwd") else None
            asks = (waiting_line(rec, st) or "").replace("TEMPO WAITING: ", "").replace("\n", ", ") if status == "WAITING" else ""
            out.append(f"{rec['key']} {status} {asks or rec.get('reason') or ''}".rstrip() + f" ({'session' if needs_who(rec, st, status) == 'SESSION' else 'Jorge'})")
        except tempo_state.StoreError:  # watch_step names it
            continue
    return f"OPEN: {len(out)} still open: " + "; ".join(out) if out else ""


def worker_lines(rec, st, status=None):
    """The worker's line, its `TEMPO WAITING:` line when it waits on a question, and one line per PR."""
    status = status or rec["status"]
    out = [line_of(rec, st)]
    if status == "WAITING" and waiting_line(rec, st):
        out.append(waiting_line(rec, st))
    who = needs_who(rec, st, status)
    if who:
        out.append(f"NEEDS {who}: {rec['key']}")
    out += pr_lines(pr_status(st, rec.get("task_dir")))
    return out


def watch_step(seen, since, mine=None):
    """One look at every worker in scope: the lines to print for each one whose state changed into one the watcher reports
    (WAITING with its question, BLOCKED, STALLED, ORPHANED, PAUSED by you, DONE with its PRs, FAILED, ABORTED), and
    whether any worker is still live. `seen` (key -> watch_sig) is updated in place. A worker the watcher never saw is reported
    when it needs you, when this session started it, or when it was started after the watcher's memory began
    (`since`); another one that ended or was parked before is not.

    A worker this session started is remembered in the session file, which this session's other watchers share, not in
    `seen`: its changes go into `mine` (key -> (sig, lines)) for record_mine to print and record. Without `mine` its
    lines are returned with the others and nothing is recorded."""
    lines, live = [], False
    bad = []
    recs = [_settled(r) for r in records(bad) if allowed(r)]
    with tempo_state.lease("fleet-watch:all"):
        shared = session_file().get("seen") or {}
    others = set()
    tempo_notify._SETTINGS.clear()  # the watcher lives for hours: each poll judges a hold by the settings of now
    for rec in recs:
        here = started_here(rec)
        if not here:
            others.add(rec["key"])
        live = live or shown_status(rec) not in ENDED
        try:
            lines += _watch_one(rec, here, seen, shared, since, mine)
        except tempo_state.StoreError as e:  # one task that cannot be read never hides the other workers
            key = rec["key"]
            last = (shared if here else seen).get(key) or ""
            if last.endswith(UNREAD):
                continue  # named already
            got = [f"{key}  UNREADABLE  {e}"]
            if not here:
                seen[key] = last + UNREAD
                lines += got
            elif mine is None:
                lines += got
            else:
                mine[key] = (last + UNREAD, got)
    for key, why in bad:  # said once; it is not known to have ended
        others.add(key)
        live = True
        last = seen.get(key) or ""
        if not last.endswith(UNREAD):
            seen[key] = last + UNREAD
            lines.append(unreadable_line(key, why))
    for key in set(seen) - others:
        del seen[key]
    return lines, live


def _settled(rec):
    try:
        return settle_dropped(rec)
    except tempo_state.StoreError:  # `_watch_one` names it
        return rec


def _watch_one(rec, here, seen, shared, since, mine):
    """The lines one look at one worker adds, as watch_step says."""
    key = rec["key"]
    status = shown_status(rec)
    if status in ENDED and (shared if here else seen).get(key) == watch_sig(rec, None, status):
        return []  # told already: ended records stay for good, so their tasks are not read at every look
    st = task_state(rec) if rec.get("cwd") else None
    sig = watch_sig(rec, st, status)
    if status not in ENDED and st:
        for folder, _ in tempo_notify.question_waits(rec.get("task_dir")):
            tempo_notify.ensure_hold(folder)
    if here:
        if (shared.get(key) or "").removesuffix(UNREAD) == sig:
            return []
        got = worker_lines(rec, st, status) if tells(rec, status) else []
        if mine is None:
            return got
        mine[key] = (sig, got)
        return []
    prev = (seen.get(key) or "").removesuffix(UNREAD) or None
    got = []
    if prev != sig and tells(rec, status) and not (prev is None and (status in ENDED or status == "PAUSED")
                                                   and float(rec.get("created") or 0) < since):
        got = worker_lines(rec, st, status)
    seen[key] = sig  # only once its lines are made: a look that cannot read the task keeps the last one
    return got


def record_mine(mine):
    """Call under the lease fleet-watch:all. Of the changes watch_step found for workers this session started: the lines of those
    no other watcher of the session reported meanwhile and that still hold, whether one moved since that look (the next
    poll looks again, so the watcher may not end yet), and the session memory with them recorded, else None without a
    session id. It writes nothing: the caller saves the memory once the lines are printed, so a print that fails loses
    no change."""
    if not session_path():
        return [], False, None
    memory = session_file()
    seen = memory.setdefault("seen", {})
    lines, moved = [], False
    for key, (sig, got) in mine.items():
        if seen.get(key) == sig:
            continue
        rec = load(key)
        try:
            holds = rec is not None and (sig.endswith(UNREAD) or watch_sig(
                rec, task_state(rec) if rec.get("cwd") else None, shown_status(rec)) == sig)
        except tempo_state.StoreError:  # the next look names it
            holds = False
        if not holds:
            moved = True
            continue
        seen[key] = sig
        lines += got
    for key in list(seen):
        rec = load(key)
        if rec is None or not started_here(rec):
            del seen[key]
    return lines, moved, memory


def watch(once=False, max_s=None):
    """The fleet watcher of this session and repo. Every poll it prints the lines of each worker whose state changed (watch_step), flushed at
    once: under Claude Code's Monitor tool each stdout line is a notification. It never exits on a change (once:
    after the first poll that printed something, `status --wait` without KEY). It exits when no worker in scope is live,
    when max_s ran out, or when a newer watcher of its scope took over. What it reported is kept in watch_path() and session_path(), so a
    watcher started again (after its Monitor expired, or a compaction) reports what changed meanwhile, and nothing
    twice."""
    me = os.getpid()
    deadline = now() + max_s if max_s else None
    while True:  # a first watcher's memory needs every record: an unreadable one skips the poll
        try:
            with tempo_state.lease("fleet-watch:all"):
                w = watch_file()
                if "since" not in w:
                    w.update(new_watch())
                w.update(pid=me, beat=now(), session=session_id(), repo_id=repo_id(here()))
                w.pop("handed", None)  # this watcher runs: an earlier one's mark says nothing now
                _save_watch(w)
            break
        except tempo_os.Unreadable as e:
            print(f"tempo_fleet: {e}", file=sys.stderr, flush=True)
            if deadline and now() > deadline:
                print(f"FLEET: the watcher ends after {max_s:g} s; start it again to keep watching", flush=True)
                return 0
            time.sleep(min(15.0, poll_seconds()))
    printed, first = False, True
    while True:
        w = watch_file()
        if w.get("pid") != me:
            print(f"FLEET: a newer watcher (pid {w.get('pid')}) took over; this one ends", flush=True)
            return 0
        seen = w.get("seen") or {}
        # outside the lock: the PR lines call gh (up to 10 s each), and start, answer and resume wait on this lock
        mine = {}
        try:
            lines, live = watch_step(seen, float(w.get("since") or 0), mine)
        except tempo_os.Unreadable as e:  # skip this poll; what was reported is kept
            print(f"tempo_fleet: {e}", file=sys.stderr, flush=True)
            lines, live = [], True
        with tempo_state.lease("fleet-watch:all"):
            w = watch_file()
            if w.get("pid") != me:  # the newer watcher reports these changes from the memory it read
                print(f"FLEET: a newer watcher (pid {w.get('pid')}) took over; this one ends", flush=True)
                return 0
            try:
                own, moved, memory = record_mine(mine)
            except tempo_os.Unreadable as e:  # the session's own workers are looked at again at the next poll
                print(f"tempo_fleet: {e}", file=sys.stderr, flush=True)
                own, moved, memory = [], True, None
            lines, live = lines + own, live or moved
            if lines or first:
                still, first = open_line(lines), False  # what was told before and still stands: it wakes nobody by itself
                if lines or still:
                    print("\n".join([*lines, *([still] if still else [])]), flush=True)
                printed = printed or bool(lines)
            if memory is not None:
                _save_session(memory)  # only now: these lines reached the reader
            w.update(seen=seen, beat=now())
            # A worker started or resumed since this poll read the records is live: its start or resume printed
            # that this watcher runs, so it must not end now (it is looked at again under the lock NOTIFY reads).
            try:
                bad = []
                live = live or any(r.get("status") not in ENDED and allowed(r) for r in records(bad)) or bool(bad)
            except tempo_os.Unreadable:
                live = True
            end = None
            if not live:
                end = "FLEET: no worker is live; the watcher ends (a start or resume says to start it again)"
            elif once and printed and not moved:  # a change that moved under the look is looked at first
                end = ""
            elif deadline and now() > deadline and not moved:
                end = f"FLEET: the watcher ends after {max_s:g} s; start it again to keep watching"
            if end is not None:
                w.update(pid=None, beat=None)  # from now on start, answer and resume say no watcher runs
                if end == "":  # `--wait` printed a change: its session still reads it for one time limit
                    w["handed"] = now()
            _save_watch(w)
        if end is not None:
            if end:
                print(end, flush=True)
            return 0
        time.sleep(min(15.0, poll_seconds()))


def answer_hold(rec, st):
    """`answer sent HH:MM` (typed) or `answer queued HH:MM` (relaunch) while the worker has not picked up Jorge's answer,
    else None. State.json keeps the question's `next` text until the worker writes a new one (its resume clears the wait
    but not `next`), and a relaunch keeps the old `reason` until the run starts. A new question, a reason set since
    (stop_for_jorge), the worker's next `next` and an ended record end the hold. The status row and `status KEY` share it."""
    if not (rec.get("answer_at") and rec.get("answered") and rec.get("answer_next") is not None
            and rec.get("status") not in ("DONE", "FAILED", "ABORTED")):
        return None
    relaunch = rec.get("status") == "RELAUNCH"
    new_question = bool(asked(st)) and asked(st) != rec.get("answered")
    if new_question or (rec.get("reason") and not relaunch) or ((st or {}).get("next") or "") != rec["answer_next"]:
        return None
    return f"answer {'queued' if relaunch else 'sent'} {time.strftime('%H:%M', time.localtime(rec['answer_at']))}"


def last_cell(rec, st):
    """The row's last cell: why the worker waits, else what is next; `answer_hold` while the answer waits to be picked up."""
    text = answer_hold(rec, st) or rec.get("reason") or (st or {}).get("next") or ""
    mark = rec.get("launching") or {}
    if mark.get("step") == "run":
        said = (f"a session is being started since {hhmm(mark['at'])}" if sup_alive(rec)
                else f"a session may run, started {hhmm(mark['at'])}; repair")
        text = f"{said} · {rec['reason']}" if rec.get("reason") else said
    if rec.get("pause") and rec.get("status") != "PAUSED":
        return f"pause pending · {text}" if text else "pause pending"
    return text


def line_of(rec, st=None):
    st = st if st is not None else (task_state(rec) if rec.get("cwd") else None)
    status = "ORPHANED" if orphaned(rec) else rec["status"]
    cells = [rec["key"], status, rec.get("task") or "-", (st or {}).get("stage") or "-",
             f"{rec.get('backend')}:{rec.get('terminal') or '-'}", f"{minutes(rec)}m", f"{turns(rec)}t",
             "-" if usd(rec) is None else f"${usd(rec):.2f}", pr_of(st) or "-",
             last_cell(rec, st)]
    return "  ".join(str(c) for c in cells)


def _state_or_why(rec):
    """(the state of the worker's task, None), or ({}, why it cannot be read): one task never ends a list."""
    try:
        return (task_state(rec) if rec.get("cwd") else None), None
    except tempo_state.StoreError as e:
        return {}, str(e)


def show_worker(rec, st, unread, looks):
    """The view of one worker: its line, PRs, session, task and log; `unread`: why its task's state cannot be read."""
    print(line_of(rec, st))
    for x in pr_lines(looks):
        print(x)
    print(f"  repo: {rec['repo']}  cwd: {rec['cwd']}  flow: {rec['flow']}  lane: {rec.get('lane') or '-'}")
    runs = rec.get("runs") or []
    closed = rec.get("session_closed") and rec["backend"] != "headless"  # no terminal is left to attach to
    sid = (runs[-1].get("session_id") if runs else None) or rec.get("session_id")
    attach = f"claude --resume {sid}  (its session is closed)" if closed else backend_of(rec).attach(rec)
    print(f"  backend: {rec['backend']} ({rec.get('backend_why')})  attach: {attach}")
    print(f"  request: {rec['request'][:300]}")
    if rec.get("after"):
        print(f"  after: {', '.join(rec['after'])}")
    if unread:
        print(f"  task: {rec.get('task_dir') or rec['cwd']}  UNREADABLE  {unread}")
    if st:
        held = answer_hold(rec, st)
        print(f"  task: {rec.get('task_dir')}  {st.get('stage')}/{st.get('status')}  next: "
              f"{held + ', the worker has not picked it up yet' if held else st.get('next')}")
    if waiting_line(rec, st) and not answer_hold(rec, st):
        print(waiting_line(rec, st))
    print(f"  log: {log_path(rec['key'])}")


def cmd_status(a):
    if a.watch or (a.wait and not a.key):
        if a.key:
            sys.exit("tempo_fleet: --watch watches every worker of this session and repo; it takes no KEY "
                     "(status --wait KEY waits on one)")
        if a.json:
            sys.exit("tempo_fleet: --watch and --wait print lines, not --json")
        return watch(once=not a.watch, max_s=a.max)
    if a.wait:
        deadline = now() + a.max if a.max else None
        while True:
            rec = _settled(load_allowed(a.key))
            if tells(rec, shown_status(rec)):
                st, unread = _state_or_why(rec)
                rec = load(a.key) or rec  # its supervisor may have ended its own way while the state was read
                if unread:
                    show_worker(rec, st, unread, [])
                    return 0
                print(line_of(rec, st))
                if rec["status"] == "WAITING" and waiting_line(rec, st):
                    print(waiting_line(rec, st))
                for x in pr_lines(pr_status(st, rec.get("task_dir"))):
                    print(x)
                return 0
            if deadline and now() > deadline:
                st, unread = _state_or_why(rec)
                if unread:
                    show_worker(rec, st, unread, [])
                    return 0
                print(line_of(rec, st))
                for x in pr_lines(pr_status(st, rec.get("task_dir"))):
                    print(x)
                return 0
            time.sleep(min(15.0, poll_seconds(rec)))
    if a.key:
        try:
            rec = _settled(load_allowed(a.key))
        except tempo_state.StoreError as e:
            if a.json:  # no record to print: a script asks again
                raise
            print(unreadable_line(a.key, e))
            return 0
        st, unread = _state_or_why(rec)
        looks = pr_status(st, rec.get("task_dir"))
        if a.json:
            extra = {"worker_alive": worker_alive(rec)} if orphaned(rec) else {}
            if unread:
                extra["task_unreadable"] = unread
            print(json.dumps({**rec, **extra, "task_state": st, "line": line_of(rec, st), "pr_status": looks,
                              "waiting_line": None if answer_hold(rec, st) else waiting_line(rec, st)},
                             indent=1))
            return 0
        show_worker(rec, st, unread, looks)
        return 0
    bad = []
    recs = [_settled(r) for r in records(bad) if allowed(r)]
    if a.json:
        out = []
        for r in recs:  # the task's state is read once per record: no gh call, a campaign reads `next` from it
            st, unread = _state_or_why(r)
            out.append({**r, **({"worker_alive": worker_alive(r)} if orphaned(r) else {}),
                        **({"task_unreadable": unread} if unread else {}),  # a campaign leaves its node as it is
                        "line": line_of(r, st), "task_next": (st or {}).get("next")})
        for key, why in bad:  # listed by key and why alone, so that its slot counts as taken
            out.append({"key": key, "status": "UNREADABLE", "unreadable": str(why)})
        print(json.dumps(out, indent=1))
        for key, why in bad:
            print(unreadable_line(key, why), file=sys.stderr)
        return 0
    if not recs and not bad:
        print("FLEET: no workers")
    for r in recs:
        print(line_of(r, _state_or_why(r)[0]))
    for key, why in bad:
        print(unreadable_line(key, why))
    return 0


def ensure_supervisor(key, rec):
    """Spawn a supervisor unless one runs; `rec`, as the command holds it, when the record cannot be read."""
    try:
        rec = load(key) or rec
    except tempo_os.Unreadable:
        pass
    if not sup_alive(rec):
        spawn_supervisor(key)


def cmd_answer(a):
    rec = load_allowed(a.key)
    text = " ".join(a.text).strip()
    if not text:
        sys.exit("tempo_fleet: no answer")
    text = as_answer(text)
    if rec["status"] == "RUNNING":
        # a running worker takes a new decision as `resume` gives it (a headless one takes none)
        return cmd_resume(argparse.Namespace(key=a.key, words=[text], keep_pause=True))
    if rec["status"] != "WAITING":
        sys.exit(f"tempo_fleet: {a.key} is {rec['status']}, not waiting on a question; use `resume`")
    refuse_pick(rec, text)
    if hold_answer(rec, text):
        return print_held(a.key, rec)
    try:
        rec = wake(rec, text, by_you=True)
    except SentUnrecorded as e:
        return sent_unrecorded(a.key, e, rec)
    except (RuntimeError, NotOurs, Unsent) as e:
        sys.exit(f"NOT SENT: {a.key} {e}")
    try:  # the words are in by now: a supervisor that fails to start is no NOT SENT
        ensure_supervisor(a.key, rec)
    except RuntimeError as e:
        sys.exit(f"tempo_fleet: {e}")
    except tempo_os.Unreadable as e:
        warn_unread(e, a.key)
    rec = reread(a.key, rec)
    print(line_of(rec))
    print_sent(rec, text)
    print_notify(a.key)
    return 0


def refuse_pick(rec, words):
    """A session's own pick never answers a question of the critical list, nor takes an option that is not recommended."""
    mark = tempo_notify.SESSION_PICK.rstrip()
    why = (words or "").startswith(mark) and tempo_asks.pick_refused(rec.get("task_dir"), words[len(mark):].strip())
    if why:
        sys.exit(f"NOT SENT: {rec['key']} {why}")


def sent_unrecorded(key, why, rec):
    try:  # someone has to judge the mark and follow the session
        ensure_supervisor(key, rec)
    except (RuntimeError, tempo_state.StoreError, tempo_os.Unreadable) as e:
        print(f"tempo_fleet: {key}: no supervisor started ({e}); run `repair`", file=sys.stderr)
    print(f"tempo_fleet: {key}: {why}", file=sys.stderr)
    return 5


def cmd_pause(a):
    load_allowed(a.key)
    seen, asked_now = [], []

    def ask(rec):
        seen.append(rec["status"])
        if rec["status"] in ENDED:
            return False
        pause = rec.get("pause")
        if pause and not (a.by == "you" and pause.get("by") != "you"):
            return False
        # `at` is the pause's id: a take-over is another pause, never the one a resume already read
        rec["pause"] = {"at": max(now(), pause["at"] + 0.001) if pause else now(), "by": a.by}
        rec["wake"] = True
        asked_now.append(True)

    if _change(a.key, ask) is None:
        sys.exit(f"tempo_fleet: no worker {a.key}")
    if seen[0] in ENDED:
        sys.exit(f"tempo_fleet: {a.key} is {seen[0]}; nothing to pause")
    if asked_now:
        log(a.key, f"pause asked by {who_paused(a.by)}")
    print(line_of(load(a.key)))
    return 0


# the statuses whose pause a bare `resume` only withdraws: the worker has not parked
NOT_PARKED = {"QUEUED", "STARTING", "RUNNING", "RELAUNCH", "BLOCKED", "WAITING", "CI-WAIT", "LIMIT"}


def others_pause(rec, by):
    """Why `resume --by` has nothing of its own to lift on this record, else None."""
    if rec["status"] in ENDED:
        return f"is {rec['status']}"
    pause = rec.get("pause")
    if pause and pause.get("by") != by:
        return f"is paused by {who_paused(pause.get('by'))}"
    if not pause and rec["status"] != "STALLED":
        return "has no pause"
    return None


def read_resume(key, by=None):
    """What a `resume` acts on, all from one read: (record, the id of its pause or None, and for `--by` why that
    owner has nothing to lift here, else None)."""
    rec = load(key)
    if rec is None:
        return None, None, None
    return rec, (rec.get("pause") or {}).get("at"), others_pause(rec, by) if by else None


def change_paused(key, statuses, pause_id, **fields):
    """Take the pause with this id off the record (and set fields) while it has one of `statuses`.
    (whether it did, the record as it is now)."""
    did = []

    def lift(rec):
        if rec.get("status") not in statuses or rec.get("stop") or not remove_pause(rec, pause_id):
            return False
        rec.update(fields, paused_from=None, wake=True)
        did.append(True)

    rec = _change(key, lift)
    return bool(did), rec


def not_sent(key, why=None):
    print(f"RESUME: {key} {why or 'its pause changed since this resume read it'}; nothing sent")
    return 0


def cmd_resume(a):
    by = vars(a).get("by")  # only this owner's pause: a campaign never lifts yours
    rec, pause_id, why = read_resume(a.key, by)  # every branch lifts only the pause with this id
    if rec is None:
        sys.exit(f"tempo_fleet: no worker {a.key}")
    if not allowed(rec):  # another project's worker: the same refusal as load_allowed
        sys.exit(f"tempo_fleet: {a.key} belongs to another project: run this from {rec.get('repo')}")
    words = " ".join(a.words).strip() or None
    keep_pause = getattr(a, "keep_pause", False)  # `answer` on a running worker: a decision, not a resume
    if by and words:
        sys.exit("tempo_fleet: resume --by takes no words")
    if why:  # before anything is written or sent
        return not_sent(a.key, why)
    if not words and pause_id is not None and rec["status"] in NOT_PARKED:
        done, cur = change_paused(a.key, NOT_PARKED, pause_id)
        rec = cur or rec  # it may have parked before the lock: then it goes on as PAUSED
        if done:
            try:
                ensure_supervisor(a.key, rec)
            except RuntimeError as e:
                sys.exit(f"tempo_fleet: {e}")
            print(line_of(load(a.key)))
            print(f"RESUME: {a.key} pause withdrawn before it parked; nothing sent")
            print_notify(a.key)
            return 0
        if (rec.get("pause") or {}).get("at") != pause_id:
            return not_sent(a.key)
    if rec["status"] == "PAUSED" and rec.get("paused_from"):
        back = rec["paused_from"]
        if words:
            sys.exit(f"tempo_fleet: {a.key} was paused while {back} and takes no words until it runs; "
                     f"resume it without words first")
        changed = []

        def go_on(cur):
            if cur.get("status") != "PAUSED" or cur.get("stop"):
                return False
            if cur.get("pause") and not remove_pause(cur, pause_id):
                changed.append(True)
                return False
            cur.update(status=back, reason=None, paused_from=None, wake=True)

        _change(a.key, go_on)
        if changed:
            return not_sent(a.key)
        try:
            ensure_supervisor(a.key, rec)
        except RuntimeError as e:
            sys.exit(f"tempo_fleet: {e}")
        print(line_of(load(a.key)))
        print_notify(a.key)
        return 0
    if rec["status"] == "PAUSED" and not words and words_unseen(rec) and not asked(task_state(rec)):
        words = rec["answer"]  # a usage limit cut the run that had them short
    mark = rec.get("launching") or {}
    # a person's resume is the way on from a session that could not be looked for
    unlooked = rec["status"] == "STALLED" and mark.get("step") == "run" and not by
    if rec["status"] == "QUEUED":
        sys.exit(f"tempo_fleet: {a.key} is queued: {rec.get('reason')}")
    if rec["status"] == "LIMIT" and not words:
        # the supervisor wakes it (wake_after_limit) at once, even over the cap: you asked for it
        rec = update(a.key, limit_until=now(), wake=True, by_you=True) or rec
    elif (rec["status"] in ("RUNNING", "STARTING", "RELAUNCH", "CI-WAIT") and not words
          and not (rec["status"] == "CI-WAIT" and pr_wait(task_state(rec)))):  # an older version's merge wait
        sys.exit(f"tempo_fleet: {a.key} is {rec['status']}; nothing to resume")
    elif rec["status"] in ("RELAUNCH", "STARTING"):
        # its new run is about to start (or starting) with its first message or words already given (an answer, a
        # verdict): new words would replace them, or be dropped when the launch ends
        sys.exit(f"tempo_fleet: {a.key} is starting a new run with: {rec.get('pending') or 'its first message'}; "
                 f"give your words once it runs")
    elif rec["status"] == "RUNNING" and rec.get("backend") == "headless":
        # a headless run takes no input: a new run now would work in the same checkout next to this one
        sys.exit(f"tempo_fleet: {a.key} is {rec['status']} headless and takes no input while it runs; "
                 f"wait until it stops (status {a.key} --wait), or stop it, then resume {a.key} <words>")
    else:
        st = task_state(rec)
        q = asked(st)
        if q and not words and not pr_wait(st):
            # Never resume a task that waits on Jorge bare (itself, or a child or slice of it): resume step 5 would
            # take a COSTLY stop's recommendations as his go-ahead. Resend the answer he already gave, else ask him
            # again. An older version's merge wait (pr.md at CI-WAIT) is no question: a bare resume ends the task.
            if rec.get("answered") == q and rec.get("answer"):
                words = rec["answer"]
            else:
                sys.exit(f"tempo_fleet: {a.key} waits on you: {wait_text(rec, st)}"
                         f"; give your answer: answer {a.key} -- <words> (or resume {a.key} <words>)")
        refuse_pick(rec, words)
        if q and words and not pr_wait(st) and not words.lstrip().lower().startswith(NOTE_KEY) and hold_answer(rec, words):
            return print_held(a.key, rec)
        # A task that ended (ABORTED, FAILED, DONE) keeps that status until the new session's resume writes the
        # state: remember it, so the supervisor does not take the old status for the new session's end.
        ended = st.get("status") if st and st.get("status") in TASK_ENDED else None
        if by:  # directly before the send; without --by the message goes, and a newer pause stays
            _, again, why = read_resume(a.key, by)
            if why or again != pause_id:
                return not_sent(a.key, why)
        # an answer and a note (the campaign's retry) lift nothing
        note = bool(words) and words.lstrip().lower().startswith(NOTE_KEY)
        lift = None if keep_pause or note else pause_id
        if rec["status"] in ENDED and rec["status"] != "DONE":  # it may have been handed back since it ended
            claim_ticket(rec)
        try:
            rec = update(a.key, limit_retries_used=0, ended=None, resumed_from=ended,
                         resumed_at=now() if ended else None) or rec
            old = rec
            rec = wake(rec, words, by_you=True, lift=lift, drop_mark=unlooked)
            if unlooked:
                print(f"RESUME: {a.key} {may_run(mark['at'])}: look with {backend_of(old).look_command(old)}; "
                      f"a new one starts")
        except SentUnrecorded as e:
            return sent_unrecorded(a.key, e, rec)
        except (RuntimeError, NotOurs, tempo_state.StoreError) as e:
            sys.exit(f"NOT SENT: {a.key} {e}" if words else f"tempo_fleet: {e}")
    try:
        ensure_supervisor(a.key, rec)
    except RuntimeError as e:
        sys.exit(f"tempo_fleet: {e}")
    except tempo_os.Unreadable as e:
        warn_unread(e, a.key)
    rec = reread(a.key, rec)
    print(line_of(rec))
    print_sent(rec, words)
    print_notify(a.key)
    return 0


def unread_space(rec, spaces):
    """The id of the space of a run whose look could not list the spaces: the one that holds its terminal, or the one
    with its name that holds none, as after its terminal ended."""
    name = Hc.space_name(rec["key"])
    return space_of(rec["terminal"], spaces) or next(
        (sid for sid, (called, terminals) in (spaces or {}).items() if called == name and not terminals), None)


def asked_again(rec):
    """The space fields to record when the look could not list the spaces and they can be listed now."""
    if rec.get("space") or not rec.get("space_unread"):
        return {}
    space = unread_space(rec, herdr_spaces())
    return dict(space=space, name=Hc.space_name(rec["key"]), space_unread=None) if space else {}


def close_session(rec):
    """End the session of a stopped worker, then look whether it is gone: what the STOP line adds, "" when nothing is
    left open. `end` itself reads a backend that does not answer as nothing to end."""
    b = backend_of(rec)
    headless = isinstance(b, Headless)

    def runs():
        if headless:
            return b.ours(rec, strict=True)
        try:
            info = b.info(rec, strict=True)
        except NotOurs:  # another run's by now: this one's is gone
            return False
        return info is not None and info.get("state") in (None, "live")

    try:
        b.end(rec)
        for _ in range(50):  # a kill may answer before the program is gone
            if not runs():
                return space_left(rec)
            time.sleep(0.1)
        why = "it is still open"
    except NotOurs as e:
        return f"; left the session alone: {e}"
    except Unreachable as e:
        why = e
    how = f"kill process {rec.get('pid')}" if headless else f"{b.attach(rec)}, then exit"
    return f"; could not end the session, it may still run: {why}; end it yourself ({how})"


def space_left(rec):
    """What the STOP line adds when the Herdr space the fleet opened for the worker is still there."""
    if not rec.get("space"):
        if not rec.get("space_unread"):
            return ""
        spaces, name = herdr_spaces(), Hc.space_name(rec["key"])
        if spaces is None:
            return f'; the Herdr spaces could not be listed: its space "{name}" may still be open'
        if unread_space(rec, spaces):
            return f'; its Herdr space "{name}" is still open'
        if any(called == name for called, _ in spaces.values()):
            return f'; its Herdr space "{name}" stays open: it holds another terminal'
        return ""
    name = rec.get("name") or rec["space"]
    for _ in range(10):  # the window may still be closing it
        spaces = herdr_spaces()
        if spaces is None:
            return f'; the Herdr spaces could not be listed: its space "{name}" may still be open'
        if rec["space"] not in spaces:
            return ""
        if set(spaces[rec["space"]][1]) - {rec.get("terminal")}:
            return f'; its Herdr space "{name}" stays open: it holds another terminal'
        time.sleep(0.1)
    return f'; its Herdr space "{name}" is still open'


def close_failed_session(rec):
    """`stop` of a worker that failed with no task folder: close its session if it is still open, or the space the fleet
    made for it if only that is left. Nothing of the record changes. Returns what the STOP line adds."""
    b = backend_of(rec)
    try:
        info = b.info(rec, strict=True)
        if info is None:  # its terminal is gone: the space may still be open, and a new launch would open a second one
            if not (rec.get("space") and space_holds_only(rec["space"], rec["terminal"])):
                return space_left(rec)  # "" when it is gone too
            return close_session(rec) or "; closed its space"
        if info.get("state", "live") != "live":
            return ""
    except NotOurs as e:
        return f"; left the session alone: {e}"
    except Unreachable as e:
        return f"; could not end the session, it may still run: {e}; end it yourself ({b.attach(rec)}, then exit)"
    return close_session(rec) or "; closed its session"


def open_failed_session(rec):
    """`stop` of a worker that failed with a task folder leaves its session open for you: the STOP line says so."""
    b = backend_of(rec)
    try:
        info = b.info(rec, strict=True)
    except NotOurs:
        return ""
    except Unreachable as e:
        return f"; its session may still be open: {e}; look with {b.attach(rec)}"
    return f"; its session is left open: {b.attach(rec)}" if info and info.get("state", "live") == "live" else ""


def not_found(rec, kind, got, at=None):
    """What the STOP line adds when the session of an unrecorded run (started `at`) was not found."""
    why = f"{got}; " if kind == "unknown" else ""
    said = may_run(at) if at else "a session may still run"
    return f"; {said}: {why}look with {backend_of(rec).look_command(rec)}; `stop {rec['key']}` looks again"


def look_again(rec):
    """`stop` again of a worker whose stop could not close everything: look for the session of that run once more and
    end it. The reason then says what is still open. Returns what the STOP line adds."""
    known = rec.get("terminal") or rec.get("pid")
    kind, got, seen = "found", {}, {}
    if not known or rec["backend"] == "headless":  # a pid may be another process's by now
        kind, got = backend_of(rec).look(rec)
    if kind == "found":
        seen = {} if known else got
        seen = {**seen, **asked_again({**rec, **seen})}
        note = close_session({**rec, **seen})
        said = note or "; its session is closed"
    elif kind == "none" and (known or now() - (rec.get("ended") or 0) >= SENDING_MAX):
        # an unrecorded run's: until then the backend's own program may still open it
        note, said = "", "; no session of its run was found"
    else:
        note = said = not_found(rec, kind, got)
    task = re.search(r"; (?:its task could not be read|tempo_state set failed).*", rec["reason"], re.S)
    update_if(rec["key"], {"ABORTED"}, reason=STOPPED + note + (task.group() if task else ""), **seen)
    return said


def await_launch(rec):
    """The worker's live supervisor is starting a session right now: give it LAUNCH_WAIT_S to record it, so that the
    session can be ended. A mark that another supervisor or a failed launch left has nobody to wait for."""
    pid, until = rec.get("supervisor_pid"), now() + LAUNCH_WAIT_S
    judged = False
    while now() < until:
        mark = rec.get("launching") or {}
        if mark.get("step") != "run" or mark.get("failed") or not pid or mark.get("supervisor") != pid:
            break
        judged = judged or sup_judged(rec) is True
        if not judged or not tempo_os.alive(pid):
            break
        time.sleep(0.1)
        try:
            rec = load(rec["key"]) or rec
        except tempo_os.Unreadable:
            break
    return rec


def stop_one(key):
    rec = load(key)
    if rec is None:
        print(f"tempo_fleet: no worker {key}", file=sys.stderr)
        return 1
    if rec["status"] in ENDED:
        note = ""
        if (failed_no_folder(rec)
                and rec.get("backend") in ("hc", "tmux") and rec.get("terminal")):
            note = close_failed_session(rec)
        elif rec["status"] == "FAILED" and rec.get("backend") in ("hc", "tmux") and rec.get("terminal"):
            note = open_failed_session(rec)
        elif rec["status"] == "ABORTED" and str(rec.get("reason") or "").startswith(STOPPED + ";") and rec.get("run_id"):
            note = look_again(rec)
        print(f"STOP: {key} already {rec['status']}{note}")
        return 0
    rec = await_launch(update(key, stop=True) or rec)
    if sup_judged(rec):  # never a pid that cannot be told to be it
        tempo_os.kill(rec["supervisor_pid"], group=True)
        for _ in range(50):
            if not tempo_os.alive(rec["supervisor_pid"]):
                break
            time.sleep(0.1)
        else:
            tempo_os.kill(rec["supervisor_pid"], force=True, group=True)
    note = ""
    try:
        rec = load(key) or rec
    except tempo_os.Unreadable as e:  # the stop is under way: end what memory holds
        warn_unread(e, key)
        note = "; fleet record could not be read: check that its session ended"
    mark = rec.get("launching") or {}
    seen = {}  # what the look found: recorded, so that a second stop closes what this one could not
    if mark.get("step") == "run":
        kind, got = backend_of(rec).look(rec)
        if kind == "found":
            seen = {**got, **asked_again({**rec, **got})}
            rec = {**rec, **seen}
        else:
            note += not_found(rec, kind, got, mark["at"])
    else:  # the supervisor may have recorded a run whose space it could not read
        seen = asked_again(rec)
        rec = {**rec, **seen}
    if rec.get("terminal") or rec.get("pid"):
        note += close_session(rec)
    st, unread = _state_or_why(rec)
    if unread:  # the stop is recorded all the same
        note += f"; its task could not be read, so it is not marked ABORTED: {unread}"
    elif st and st.get("status") not in TASK_ENDED:
        r = run([sys.executable, str(STATE_PY), "--no-import", "set", rec["task_dir"], "--status", "ABORTED",
                 "--next", "Stopped by tempo_fleet stop; /tempo:resume to continue"], timeout=120)
        if r.returncode != 0:
            note += f"; tempo_state set failed: {(r.stderr or r.stdout).strip()[:200]}"
    rec = end_run(rec)
    rec = update(key, status="ABORTED", reason=STOPPED + note, ended=now(), stop=None, launching=None,
                 sending=None, supervisor_pid=None, supervisor_start=None, **seen) or rec
    ledger(rec, "ABORTED")
    log(key, "stopped" + note)
    print(f"STOP: {key} ABORTED{note}")
    try:
        held = tempo_procs.claimed(claims_path(rec))
    except tempo_state.StoreError as e:
        print(f"WARN: the claim records cannot be read, so no ticket is named to hand back: {e}")
        held = []
    if held:
        print(f"CLAIMED: {', '.join(held)} still in progress on the tracker; hand back with: unclaim {key}")
    return 0


def cmd_unclaim(a):
    rec = load_allowed(a.key)
    if rec["status"] not in ENDED:
        sys.exit(f"tempo_fleet: {a.key} is {rec['status']}; stop it first")
    if rec["status"] == "DONE":
        sys.exit(f"tempo_fleet: {a.key} is DONE; its tickets stay as they are")
    print("\n".join(tempo_procs.tickets(rec["repo"], "unclaim", claims_path(rec))))
    return 0


def cmd_stop(a):
    if a.all:
        rc, bad = 0, []
        live = [r for r in records(bad) if r["status"] not in ENDED]
        if not live and not bad:
            print("STOP: no worker is live")
        for r in live:
            try:
                rc |= stop_one(r["key"])
            except tempo_os.Unreadable as e:  # its record cannot be read or written: the others are still stopped
                print(f"tempo_fleet: {e}", file=sys.stderr)
                rc = 1
        for key, why in bad:
            print(unreadable_line(key, why), file=sys.stderr)
            rc = 1
        return rc
    if not a.key:
        sys.exit("tempo_fleet: stop KEY or --all")
    return stop_one(a.key)


def cmd_repair(a):
    n, bad = 0, []
    for r in records(bad):
        mark = r.get("launching") or {}
        # no pid at all: a supervisor that died before writing it (a young record may be in the middle of `start`)
        unsupervised = (r["status"] in ("QUEUED", "STARTING", "RELAUNCH") and not r.get("supervisor_pid")
                        and now() - float(r.get("updated") or r["created"]) > START_GRACE_S)
        unlooked = r["status"] == "STALLED" and mark.get("step") == "run" and not sup_alive(r)
        unjudged = r.get("sending") and r["status"] not in ENDED and not sup_alive(r)  # typed words, nobody to judge
        if not (orphaned(r) or unsupervised or unlooked or unjudged):
            continue
        found = ""
        if mark.get("step") == "run":
            kind, got = backend_of(r).look(r)
            found = (f": found its session {got['terminal']}" if kind == "found" else
                     ": no session of its run was found" if kind == "none" else
                     f": {not_known(r, backend_of(r), got)}")
        try:
            spawn_supervisor(r["key"])
        except RuntimeError as e:
            print(f"REPAIR: {r['key']} failed: {e}", file=sys.stderr)
            continue
        except tempo_os.Unreadable as e:  # spawned, not confirmed
            warn_unread(e, r["key"])
        print(f"REPAIRED: {r['key']} ({r['status']}){found}")
        n += 1
    for key, why in bad:
        print(unreadable_line(key, why))
    if not n and not bad:
        print("REPAIR: nothing orphaned")
    return 0


def cmd_backend(a):
    try:
        name, why = choose_backend("auto")
    except RuntimeError as e:
        print(f"BACKEND: none ({e})")
        return 1
    print(json.dumps({"backend": name, "why": why}) if a.json else f"BACKEND: {name} ({why})")
    return 0


def main(argv=None):
    tempo_os.prepare_env()
    p = argparse.ArgumentParser(prog="tempo_fleet.py", description="TEMPO fleet: several TEMPO tasks at once.")
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("start")
    s.add_argument("key")
    s.add_argument("--repo", required=True)
    s.add_argument("--cwd")
    s.add_argument("--flow", choices=sorted(FLOWS), default="feature")
    s.add_argument("--lane", choices=["S", "M", "L"])
    s.add_argument("--plan-only", action="store_true")
    s.add_argument("--after")
    s.add_argument("--stack-on", action="append")
    s.add_argument("--backend", choices=["auto", *BACKENDS])
    s.add_argument("request", nargs="*")
    st = sp.add_parser("status")
    st.add_argument("key", nargs="?")
    st.add_argument("--json", action="store_true")
    st.add_argument("--wait", action="store_true")
    st.add_argument("--watch", action="store_true")
    st.add_argument("--max", type=float)
    an = sp.add_parser("answer")
    an.add_argument("key")
    an.add_argument("text", nargs="*")
    rs = sp.add_parser("resume")
    rs.add_argument("key")
    rs.add_argument("words", nargs="*")
    rs.add_argument("--by")
    pa = sp.add_parser("pause")
    pa.add_argument("key")
    pa.add_argument("--by", default="you")
    sto = sp.add_parser("stop")
    sto.add_argument("key", nargs="?")
    sto.add_argument("--all", action="store_true")
    un = sp.add_parser("unclaim")
    un.add_argument("key")
    sp.add_parser("repair")
    bk = sp.add_parser("backend")
    bk.add_argument("--json", action="store_true")
    su = sp.add_parser("_supervise")
    su.add_argument("key")
    ex = sp.add_parser("_exec")
    ex.add_argument("file")
    if sys.platform == "win32":  # the console code page cannot carry every character; a caller reads UTF-8
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    tail = []
    if "--" in argv:  # everything after -- is the request or the words, flags included
        tail = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    a = p.parse_args(argv)
    for name in ("request", "text", "words"):
        if hasattr(a, name):
            setattr(a, name, (getattr(a, name) or []) + tail)
    global SCOPE, ADMITTED
    SCOPE = os.environ.pop("TEMPO_FLEET_SCOPE", None)  # before anything is spawned: no supervisor or worker has it
    # likewise: a fleet you start from a worker's session is held as any other
    ADMITTED = os.environ.pop("TEMPO_FLEET_ADMITTED", None) == "1"
    # set by a script that never starts the import, or whose own command did already
    imported = os.environ.pop("TEMPO_NO_IMPORT", None)
    if not a.cmd.startswith("_") and not imported:
        try:
            tempo_state.start_import(getattr(a, "repo", None))
        except tempo_state.StoreError as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 5
    if a.cmd == "_supervise":
        return supervise(a.key)
    if a.cmd == "_exec":
        return exec_launch(a.file)
    try:
        return {"start": cmd_start, "status": cmd_status, "answer": cmd_answer, "resume": cmd_resume,
                "pause": cmd_pause, "stop": cmd_stop, "repair": cmd_repair, "unclaim": cmd_unclaim, "backend": cmd_backend}[a.cmd](a)
    except tempo_os.Unreadable as e:
        print(f"tempo_fleet: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
