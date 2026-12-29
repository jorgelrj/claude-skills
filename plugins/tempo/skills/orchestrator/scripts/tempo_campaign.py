#!/usr/bin/env python3
"""TEMPO campaign: run a planned batch of TEMPO tasks to the end on the fleet, in dependency order.

/tempo:campaign plans a whole batch (a Jira board, JQL, epic or sprint, a GitHub project, or pasted items) into
plan.json, asks Jorge once (GATE-CAMPAIGN), then hands it to `start`. A campaign supervisor (a detached copy of this
script, `_supervise ID`) starts each node with `tempo_fleet.py start` once its dependencies are met, a weight slot
and a fleet slot are free and the machine is not overloaded. Fleet stays the only thing that runs workers: this
script never launches a session and never merges. Its one GitHub question is whether the repo offers stacks: `check`,
`start` and `replan` ask it when PRs would be linked.

Plan: <repo>/.tempo/campaigns/<ID>/plan.json (written by the /tempo:campaign session). `check` writes plan.md beside
it, `replan` keeps each old plan as plan.<n>.json, and the end writes summary.md there.
A plan node may carry `tracker_state` {status, category (todo|in-progress|done|?), open_subtasks (int >= 0|null)},
copied from the ticket read. `check` prints `WARN: <id> (<key>) is already <status> with all its sub-tasks Done; it
may have nothing left to build` when it says done (category done, or status QA / In QA) with open_subtasks 0; null,
absent or above 0 gives no WARN, and a malformed one is an ERROR. `check` reads no tracker.
`WARN: this repo cannot use GitHub stacks (<why>)`: its PRs stay ordinary chained ones. `WARN: this repo's own automation
may not handle GitHub stacks` names the lines of .github that merge by the old API or go by a PR's base.
Registry: the campaign records of the database (a copy of the plan, the settings read at start, each node's state,
one row per node), with the memory of the watcher of every campaign and that of each campaign's watcher.
<cache>/campaigns/<ID>/, with <cache> = $TEMPO_CACHE or ~/.cache/tempo, holds the supervisor's log supervisor.log.

Usage: tempo_campaign.py <command> ...
  check PLAN.json      validate the plan, compute waves, the critical path and estimates, and write plan.md beside
                       it. Prints WARN:/ERROR: lines, an `EDGE:` line per dependency with the hours it costs, a
                       `COST:` line per kind, then `CHECK: OK <n> nodes, <e> edges, <w> waves, critical path
                       <A > B> (~<h> h), estimate <low>-<high> h` and `PLAN: <plan.md>`, or `CHECK: FAILED <k> errors` (exit 1).
  start PLAN.json [--repo DIR]
                       check again, then start the campaign: refused on errors, on open questions, on a ticket that
                       is merged already (unless the node's words say `LANDED-OK: <what is left>`), on an ID already
                       live in the registry, or on a node key live in the fleet or in another live campaign. Reads
                       `campaign.*` and `limits.max_parallel_tasks` from the repo's config now (a later config edit
                       reaches the campaign at `resume ID`). --repo overrides the plan's repo. Prints
                       `CAMPAIGN: <ID> RUNNING <n> nodes, <w> waves, supervisor <pid>` and the WATCH: command
                       (`status <ID> --wait`). First it claims the tickets: where a tracker's `sync:` is set,
                       each node's ticket and its sub-tasks still to do are assigned to you and moved to
                       `sync.start` now, not when the node's turn comes (CLAIMED:/LEFT:/WARN: lines; a `plan` node's
                       and one assigned to someone else are left). `resume ID` of a STOPPED campaign and a `replan`
                       that adds nodes do the same, and `retry` for its node.
  claim ID             claim them again, when a claim was cut short (its WARN: line says so).
  status [ID] [--json] [--hours N] [--watch | --wait] [--max S]
                       one line per campaign (live ones, and those that ended in the last --hours: default 24, 0
                       all); with ID, its line then one line per node in wave order:
                         CAMPAIGN: <ID>  <STATE>  <done>/<total> done  <r> running  <n> need you  w<held>/<max>
                                   $<usd|->  <h>h  ETA <low>-<high>|-  <reason or hold>
                           <node>  <STATUS>  w<weight>  wave <n>  <key>  $<usd|->  <pr url|->  ci <word|->  <reason>
                       $ is the node's cost: the fleet record's runs when a headless run reported usd, else the sum of
                       the worker's sessions that its status line kept (tempo_usage.py record, hc and tmux too);
                       `$-` with neither. ci is `merged` or `closed` when the node's first PR is, the CI word
                       (green, pending, red, none, ?) while it is open, and `-` with no PR read. The row's PR and
                       ci cell come from the node's first OPEN PR, else its first. A PR is read when
                       the node parks at CI-WAIT, WAITING or DONE, and also every pr_poll_seconds while the node
                       is RUNNING at stage CI-WAIT; a DONE node's open PR is read on every
                       pr_poll_seconds until it is merged or closed, and while a node that waits on it has not
                       started (for example `ci merged`); a running node shows its last read, `-` before the
                       first. Reads last while the supervisor runs; `status ID` without --json reads the open PRs
                       of an ended campaign again.
                       then one line per need, in the order of the body's needs_you:
                           NEED: <kind>  <text>[  question <file>][  PR <url>][  HEAD <sha>]
                       and one `NOT STARTED:` line per cause that holds ready work (as the watcher's).
                       (HEAD: of a merge, the commit found green; merge no other)
                       --json gives the body the dashboard and the panel read. It reads only the registry (no gh,
                       no fleet call), so it is cheap to poll.
                       --wait is the campaign watcher: run it as a background Bash command (run_in_background), as the
                       whole command, and again each time it returns; it exits after the first poll that printed
                       something. With ID it watches that
                       campaign only (the /tempo:campaign session's way: each session watches its own campaign);
                       without, every campaign. A poll prints `NODE: <ID>/<node> <STATUS> <key> <reason>` (and its
                       `  PR:` lines) when a node turns BLOCKED, STALLED, ORPHANED, DONE, FAILED,
                       ABORTED or BLOCKED-BY; one `NEEDS JORGE: <ID> <n> new: <node> <question file>; ...` digest
                       (after the file, in parentheses, why the last answer was not used: `answer not taken: <why>`)
                       for the questions new in that poll that need a person, and `NEEDS SESSION: ...` for those the
                       session answers itself (tempo_asks.audience), `NEEDS JORGE: <ID> merge: <node> <pr url>` for the green PR (no conflict,
                       BEHIND base or changes request) of a DONE node, also after the end: one per GitHub stack, for its
                       top PR, once no PR above it can still become ready; `NEEDS JORGE: <ID> closed-pr: <node> <pr url>` for a
                       PR closed without a merge (` (its worker still runs)` after it while the node is live); `NEEDS JORGE: <ID>
                       blocked-pr: <node> <pr url> <conflicts|behind|review changes-requested|its base is still <branch>|<branch>
                       lacks the last change of <node>'s PR below it: ...>` for an open PR of a
                       DONE node that cannot merge, instead of the merge need (`NEEDS SESSION:` for conflicts, which the session has
                       rebuilt unless the PR is in a chain, and for a node the campaign no longer resumes, `stalled:`); and `CAMPAIGN: <ID>
                       <STATE> <done>/<total> <reason>` when the campaign's state changes into LIMIT (the
                       reason names the window, its percent and the reset), PAUSED, CAPPED, ORPHANED or its end;
                       `summary: <path>` at the end.
                       `NOT STARTED: <ID> <nodes> ready <n> min: <why>` once per cause, when work that could run waited
                       over 10 minutes for something that is not the campaign's own work.
                       It prints nothing for what needs nobody: a shorter hold on new starts, a node that waits for the campaign's own nodes or
                       started, reached CI-WAIT, was SKIPPED or was paused with `fleet pause`, and a campaign RUNNING
                       again. `status <ID>` shows them.
                       It exits when no campaign is live (`CAMPAIGN: <ID> is not live; the watcher ends` with ID),
                       after --max S, or when a newer watcher of the same scope took over (do not start it again
                       then: the newer one prints). What it reported is kept in watcher.state (watcher.<ID>.state
                       with ID): started again, it prints no change twice. Its first poll, and each one that prints,
                       ends with `OPEN: <ID> <n> still open: <node> <kind> <file or url> (Jorge|session); ...`: what was told
                       before and still waits. That line alone does not end --wait.
                       --watch is the same watcher, but it goes on after a change (for Claude Code's Monitor tool,
                       in a session with no background Bash).
  pause ID             start nothing new (no automatic retry, no resume after a usage limit either); running nodes
                       go on to their own stops (none is paused; a node paused at a LIMIT stays so until `resume ID`). Works in LIMIT too: PAUSED wins until `resume ID`.
  resume ID [--max-usd N] [--max-hours N]
                       a PAUSED or CAPPED campaign runs again, with the caps raised when given (a CAPPED campaign
                       still over its cap is refused). An ORPHANED one gets a new supervisor. A STOPPED one
                       continues in the same record: done and skipped nodes stay, as do those that had ended before
                       the stop; each node `stop` ended is queued for a `fleet resume` of its own worker (a fresh
                       start when that record is gone or its PR was closed), as is one whose stop failed once its
                       worker ended ABORTED or FAILED (followed while it runs), nodes not started start when ready,
                       and kept workers are followed again. Refused, nothing changed, while over a cap, while one of
                       its keys belongs to another live campaign, or while fleet cannot read such a node's worker. It
                       waits for a `stop` still at work. A LIMIT campaign
                       resumes by itself at the reset: a bare resume is refused, caps are taken. It reads
                       `limits.max_parallel_tasks` from the repo's config again (refused, nothing changed, when the
                       config does not resolve): a changed cap is taken, also by a RUNNING or LIMIT campaign, is
                       printed as `fleet cap <old> -> <new>`, and stops no worker.
  resume ID NODE [-- words]
                       (resume and answer) Sent at once with `tempo_fleet.py resume <key> -- <words>` when the node
                       keeps its slot and weight (at work, or waiting for your answer for at most 10 minutes, as its fleet record read just
                       now says), or when a slot is free and its weight fits, whatever the campaign's state. Else it
                       is queued on the node, printed as `queued: ...`, and sent once, when admission lets it (the
                       campaign RUNNING, no hold, room). A second command replaces a queued one; `skip`, `retry` and
                       `stop` drop it, so does a worker that moved by itself (the node's reason says so), and a
                       refusal by fleet is the node's reason, as is a second command that replaced a queued one and
                       did not get through. Refused while a replan is applied, and while another resume of the node
                       is on its way: yours, a retry's, or the one at a usage limit's reset (`being resumed now`).
                       A bare resume of a DONE node is refused: the supervisor sees
                       its merge by itself. Words go to a RUNNING node too (a new decision); a worker parked at
                       WAITING on a green PR you merged or approved needs none. A sent one prints fleet's output: the
                       status row, then `SENT: ...` (the words were typed into the session) or `NOT SENT: ...` (they
                       were not: a new run starts with them, or the send failed). No `NOTIFY:` line: it runs fleet
                       with TEMPO_FLEET_NOTIFY_LINE=0.
                       --by session (answer and resume NODE): the words are the campaign session's own pick, not
                       yours: they reach the worker marked so, and summary.md lists them. Refused for a question of
                       the critical list (tempo_asks.critical), and for an option that is not the recommended one.
  answer ID NODE -- <text>
                       `tempo_fleet.py answer <key> -- <text>` for the node's open question, or a new decision for a
                       RUNNING node (as resume NODE -- <text>). Refused as a resume is. Queued like a resume when the node is WAITING, or
                       its RUNNING record holds no slot, and there is no room. Prints fleet's output: the SENT or NOT SENT line, no
                       `NOTIFY:` line.
                       answer, resume NODE, stop, skip --stop and replan --stop reach only the node's own fleet
                       worker: a record under its key that the campaign did not start (the key used again after its
                       worker ended) is refused, or for a stop counts as no worker left.
  stop ID [--keep-workers]
                       end the supervisor (state STOPPED) and stop each live node's worker with `tempo_fleet.py
                       stop`, unless --keep-workers (which resumes, with `tempo_fleet.py resume`, each
                       kept worker this campaign had paused, and warns when it cannot). Nodes not started stay as they are; `resume ID`
                       continues the campaign (`pause ID` only holds new starts). A node whose stop fails
                       or times out, or whose resume is on its way, is left as it was with a WARN (exit 1):
                       `stop ID` again tries it once more. A
                       node with no worker of its own in the fleet is ABORTED (READY when its start never reached
                       the fleet). skip --stop and replan --stop refuse a node whose `fleet start` may still run
                       (STARTING, no fleet record yet, the supervisor alive, under 120 s): try again in a minute.
                       The supervisor gets SIGTERM alone and ends after the fleet call it runs (killed with its
                       children after 15 s).
  retry ID NODE [--now]
                       run a FAILED or ABORTED node (or an ended one whose PR was closed) again, through fleet
                       resume, else a fresh start; its automatic retry count starts over. A node whose PR was closed
                       always starts fresh, told of the closed PR. For a BLOCKED-BY node, the failed node it
                       waits on. Its BLOCKED-BY dependents go back to PENDING. The retry waits for admission like a
                       start: the node is READY until the weight cap, the fleet slots, a hold, PAUSED, CAPPED and
                       LIMIT let it run. A queued retry that the fleet never took runs again. Refused while the
                       campaign is STOPPED or a resume of the node is on its way. --rebuild takes a DONE node whose open PR conflicts with its base: a fresh start
                       that redoes the change on the current base and replaces that PR. Refused while another node
                       builds on that PR: its work would stay on the branch that is replaced. --now resumes it at once, past all of those (also a node your own plain
                       retry queued, one gone back to PENDING on an unmet edge included); a fresh start (a closed PR, a fleet record that is gone) still waits for
                       admission.
  skip ID NODE [--stop]
                       mark the node SKIPPED: every edge from it counts as met. A live node, or one whose sent resume
                       or answer may have reached its worker, is refused unless --stop (fleet stop first). Refused while
                       a resume of it is on its way, when the worker was resumed since its stop, and when the
                       supervisor started or retried it meanwhile. Prints one WARN per dependent, so you can skip or
                       replan them too.
  replan ID NEW.json [--dry-run] [--stop]
                       check NEW (same id and repo), then show the diff by node id (`+ node`, `- node`, `~ node X:
                       fields`, `+ edge A > B (kind)`, `- edge`, `~ edge A > B old>new`). A started node keeps its
                       flow, lane, request, decided and incoming edges; removing one that is live, or whose sent resume
                       or answer may have reached its worker, needs --stop.
                       Both are judged again under the lock before any worker is stopped, and no node starts or
                       runs again until the replan is applied (`resume` and `answer` are refused). A --stop whose fleet stop fails applies nothing.
                       --dry-run changes nothing; else the old plan is kept as plan.<n>.json and NEW replaces it.
  unclaim ID [NODE]    hand back the tickets `start` claimed for a node that was skipped or replanned out, or, once the
                       campaign is over, for each node that is not DONE and not at work: the status they had and no
                       assignee. A card that moved on since is LEFT:. `skip`, `stop` and `replan` name the tickets
                       still claimed and change none.
  repair [ID]          start a new supervisor for each ORPHANED campaign (its supervisor died). The workers kept
                       running under their own fleet supervisors; the new one rebuilds each node from the fleet. A
                       supervisor that does not answer at start keeps its pid in the record: dead, the campaign
                       shows ORPHANED, so repair takes it again.
Exit 0 ok, 1 refused or invalid (the reason on stderr), 2 usage, 3 no such campaign or node.

Edges: `code` (the node needs the other's code) is met when the dependency is DONE (its task ends once its PR is green
and quiet) or each of its PRs is MERGED. The node starts with fleet --stack-on for every such dependency, and the script
that starts its task picks the base (tempo_base.py pick). `merged` (it needs that PR merged) is met when each PR is MERGED
(a plan node, or a DONE node with no PR, counts as merged; a DONE node's PRs must have been read since it turned DONE).
Plans of 0.54.0 or older: `stack` is `code`, `after-merge` is `merged`, and `after-pr` waits as `code` does but starts on
the base. A closed PR meets no edge, nor does a FAILED or ABORTED dependency (a retry clears its old PRs): the nodes
behind it that have not started are BLOCKED-BY it. The tasks link their PRs into GitHub stacks when these open
(`campaign.delivery: stack`, the default; `per-node` links none). An edge from a SKIPPED
node is met. A plan node is DONE once its fleet record shows stage PLANNED: a plan-only worker waits at GATE-PLAN for a
build that is Jorge's to give, so the campaign stops following it there.
Own workers: a node follows the fleet record it adopted, or while its start runs one created since it started; a node
whose `fleet start` was refused never had a worker, and no later record under its key is taken as its own.
Admission: READY nodes start by priority, the critical path first, while the weights held stay within
`campaign.max_weight` (an oversized node runs alone; a node that waits for your answer keeps its weight and slot for 10
minutes, then both are free and your answer waits for a place, before every new start; one
waiting at an older version's GATE-PR or merge wait, or at CI-WAIT, holds neither), a fleet slot is free (the repo's
`limits.max_parallel_tasks` counts this repo's workers only, linked worktrees included; the optional machine-wide cap,
`max_sessions`, also counts other repos' workers and hand-started TEMPO sessions) (a node whose fleet supervisor died,
shown ORPHANED, keeps the weight and slot its record's stored status held; a node at work frees them only when its
worker is known to have ended, one at a usage limit, queued or relaunching keeps them until repair or its end), and
the machine is not short of memory, swapping or overloaded (Windows: memory only). With only usage readings older than
campaign.usage_stale_minutes (15), the usage is
unknown: one node at a time until a fresh reading comes, for at most hold_max_minutes (then it goes on without
one), and never with campaign.usage_max_pct null. Heavy nodes also wait while
`max_emulators` emulators are in use (those running, or the campaign's heavy nodes at work at BUILD, INTEGRATE, QA
or JOINT-QA, or before their stage is known, when more, plus those started in the same tick); when that alone keeps
every ready node waiting it is the hold `emulators: ...`. A node that waits for your answer uses no emulator, and
counts as not running for the two rules that follow. Held with nothing of the campaign running for
`hold_max_minutes`, one node starts anyway, except during the account's usage limit. An automatic
retry of a FAILED node goes through admission the same way: a PAUSED or CAPPED campaign, or a hold, holds it (its
claim checks the campaign is RUNNING again, after the fleet read). A node starts only while its incoming edges are
met, read again as it is taken (a retry's fresh start onto a dependency that failed waits, and is BLOCKED-BY it).
Swap: new starts wait while used swap is at or above `max_swap_pct` percent of installed memory. At
`critical_swap_pct` each running heavy node and each node at QA is also asked to park (`tempo_fleet.py pause KEY --by
campaign:ID`, which stops its services), once per episode; no start is forced by hold_max_minutes meanwhile, and no
stalled worker resumed. The episode ends once swap is under max_swap_pct (three quarters of critical_swap_pct when
that is 0 or not below it), or has stayed under critical for hold_max_minutes; then they are resumed, one a tick.
Usage limits: the campaign is LIMIT (it starts and retries nothing; fleet parks and resumes the workers that hit the
account's limit; at a usage window's LIMIT it also pauses its running nodes, see below) while a fleet worker waits out the account's usage limit, while a fresh reading of a window
(five_hour, seven_day) is at or above campaign.usage_max_pct (95 each; an old reading counts until its window resets,
since use only grows within a window), or while a worker that fleet gave up on (STALLED `usage limit`: limit_retries
used, or a reset past fleet.limit_max_hours) waits for its reset. It turns RUNNING by itself once none holds, read from
the wall clock each tick (a laptop that slept included). At the reset it resumes each worker fleet gave up on with
`tempo_fleet.py resume KEY`, each once a fleet slot is free (no wait is counted before), up to
campaign.limit_max_waits (3) times a node; then the node is a `stalled` need. A
refused resume counts no wait and is tried again 5 min later; refused 3 times, the node is a `stalled` need naming
fleet's answer.
Pauses: while the LIMIT comes from a usage window (source usage, also when an account limit that resets later is the one
shown) and campaign.limit_pause_running is true (the default), each STARTING, QUEUED, RUNNING, BLOCKED or CI-WAIT node is
asked to park with `tempo_fleet.py pause KEY --by campaign:ID`, once per LIMIT (a node you resumed is left running); a
WAITING node once it runs again. A parked node is PAUSED and keeps its weight and slot. Once no limit holds and the
campaign is RUNNING or CAPPED, every node it paused is resumed (`resume KEY --by campaign:ID`) before anything new
starts, and a CAPPED one starts nothing new; your own pauses stay. A plan node whose plan is written has the
campaign's pause withdrawn at once, in any state. A refused resume is tried again 5 min later, and after 3 refusals
the node is a `stalled` need. false: running nodes finish.
Readings: the usage records of the database, which the workers' status line (tempo_usage.py record) and headless
rate-limit events write, and <config dir>/statusline-rate-limits.json; per window the newest window wins and, within
one, the highest use; a window whose reset passed counts as 0%.
Campaign states: RUNNING, PAUSED, LIMIT, CAPPED (max_usd or max_hours), DONE, PARTIAL, STOPPED; ORPHANED is shown when
the supervisor died (a crash, a reboot): repair or resume ID takes it over without starting a node twice (a node
STARTING with no fleet record after 120 s starts again; one with a record created since is adopted). Node states:
PENDING, READY, STARTING, then fleet's (QUEUED, RUNNING, WAITING, BLOCKED, STALLED, LIMIT, CI-WAIT, PAUSED, ORPHANED, DONE,
FAILED, ABORTED), BLOCKED-BY (a dependency failed, or its PR was closed) and SKIPPED. A FAILED node gets `campaign.retries` automatic retries,
except one that is "run ended with no task folder": it waits for your retry or skip, and a resume fleet refuses
for it starts no new session.
Env (tests): TEMPO_CAMPAIGN_FLEET (the fleet script), TEMPO_CAMPAIGN_MACHINE (a JSON file of machine signals),
TEMPO_CAMPAIGN_POLL (supervisor poll seconds), TEMPO_CAMPAIGN_HANDSHAKE (seconds start waits for the supervisor).
"""
import argparse
import copy
import datetime as dt
import functools
import hashlib
import itertools
import json
import os
import re
import shlex
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_asks  # noqa: E402
import tempo_notify  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
import tempo_usage  # noqa: E402

HERE = Path(__file__).resolve().parent
RETRY_NOTE = "retry: "  # #245: /tempo:resume (step 2.3) reads words that open with it as a note, never as an answer
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")  # tempo_fleet.KEY_RE
FLOWS = ("feature", "bug", "plan")
LANES = ("S", "M", "L")
EDGE_KINDS = ("code", "merged")
OLD_KINDS = {"stack": "code", "after-merge": "merged", "after-pr": "order"}  # plans of 0.54.0 or older
EDGE_SOURCES = ("explicit", "description")
SOURCE_KINDS = ("jira-jql", "jira-epic", "jira-sprint", "jira-board", "github-issues", "github-project", "pasted")
BACKENDS = ("auto", "hc", "tmux", "headless")
DEFAULTS = {"max_weight": 6, "lane_weight": {"S": 1, "M": 2, "L": 3}, "heavy_weight": 1,
            "lane_hours": {"S": 0.75, "M": 2, "L": 4}, "retries": 1, "max_usd": None, "max_hours": None,
            "poll_seconds": 60, "pr_poll_seconds": 120, "min_free_pct": 10, "swap_growth_mb": 512, "max_load": 2.0,
            "max_swap_pct": 60, "critical_swap_pct": 100,
            "max_emulators": 1, "hold_max_minutes": 30, "usage_max_pct": {"five_hour": 95, "seven_day": 95},
            "usage_stale_minutes": 15, "limit_max_waits": 3, "limit_pause_running": True,
            "delivery": "stack"}
DELIVERIES = ("stack", "per-node")
# #246: words that open with this were picked by the campaign session; the orchestrator (4.3) never credits them to
# Jorge
SESSION_PICK = tempo_notify.SESSION_PICK
WINDOWS = tempo_usage.WINDOWS  # the account's usage windows: five_hour, seven_day
NO_FOLDER = "run ended with no task folder"  # tempo_fleet.py's: a worker that failed with no task folder
STALLED_RESET_S = 900  # a worker fleet gave up on with no known reset is resumed this long after it stalled
LIMIT_RETRY_S = 300  # after fleet refused to resume a worker past its usage limit, try again this much later
LIMIT_REFUSALS = 3  # fleet refused to resume one stall this often: it is a `stalled` need
CLOCK_JUMP_S = 600  # the wall clock ran this much ahead of the monotonic one since the last tick: the machine slept
FINAL_STATES = {"DONE", "PARTIAL", "STOPPED"}
STOPPED_NOTE = "the campaign was stopped"  # retry_reason and reason of a node `resume` queues after a `stop`
# the reasons `stop` gives a node it ended; a campaign stopped before the `stop_ended` mark has only these
STOP_ENDS = ("stopped with the campaign", "no worker of its own was left in the fleet", "ended as it was stopped")
NOT_STARTED = {"PENDING", "READY", "SKIPPED", "BLOCKED-BY"}
FLEET_ENDED = {"DONE", "FAILED", "ABORTED"}
# the stored fleet statuses that take a fleet slot: tempo_fleet.SLOT, and PAUSED, whose slot fleet keeps too
FLEET_SLOT = {"STARTING", "RUNNING", "RELAUNCH", "BLOCKED", "PAUSED"}
UNREAD_RECORD = "UNREADABLE"  # `status --json`'s entry for a record fleet cannot read: only its key and why
PROBED = FLEET_SLOT - {"RELAUNCH", "PAUSED"}  # tempo_fleet.PROBED: the stored statuses whose worker should be running now
NODE_STATES = {"PENDING", "READY", "STARTING", "QUEUED", "RUNNING", "WAITING", "BLOCKED", "STALLED", "LIMIT",
               "CI-WAIT", "PAUSED", "ORPHANED", "DONE", "FAILED", "ABORTED", "BLOCKED-BY", "SKIPPED"}
# nodes whose weight is held. LIMIT too: fleet brings that worker back by itself (after its own slot_wait), so
# its weight stays taken; a STALLED one the campaign resumes counts as well (holds())
HOLDING = {"STARTING", "QUEUED", "RUNNING", "BLOCKED", "LIMIT", "PAUSED"}
# the stages where a worker may boot an emulator or simulator (names from tempo_state.STAGES)
DEVICE_STAGES = {"BUILD", "INTEGRATE", "QA", "JOINT-QA"}
RUNNING_COUNT = {"STARTING", "QUEUED", "RUNNING", "BLOCKED", "LIMIT", "CI-WAIT", "PAUSED"}
PAUSABLE = {"STARTING", "QUEUED", "RUNNING", "BLOCKED", "CI-WAIT"}  # what a usage window's LIMIT asks to pause
REPORTED = {"RUNNING", "BLOCKED", "STALLED", "ORPHANED", "CI-WAIT", "DONE", "FAILED", "ABORTED", "BLOCKED-BY",
            "SKIPPED"}
NEED_ORDER = ("question", "gate-pr", "blocked", "stalled", "orphaned", "failed", "closed-pr", "merge", "blocked-pr", "cap",
              "campaign-orphaned", "blocked-by")
EMULATOR_RE = re.compile(r"qemu-system|emulator\s+-avd|/emulator(\s|$)|Simulator\.app|xcrun\s+simctl\s+boot")
START_LOST_S = 120  # a node STARTING with no fleet record after this long goes back to READY
REPLAN_HOLD_S = 600  # a replan's hold on new starts lapses after this long (a replan that died)
STOP_GRACE_S = 15  # how long `stop` waits for the supervisor to finish its fleet call before it kills it
_TERM = {"asked": False, "in_fleet": 0}  # the supervisor's SIGTERM, deferred while a fleet call runs


class Refused(Exception):
    """A command refused: exit 1 with the reason."""


class Missing(Exception):
    """No such campaign or node: exit 3."""


def now():
    return time.time()


def sleep(s):
    time.sleep(s)


def monotonic():
    """A clock that stops while the machine sleeps (macOS, Linux): the wall clock running ahead of it is a sleep."""
    return time.monotonic()


def stamp(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else now()).astimezone().strftime("%Y-%m-%d %H:%M")


def hhmm(t):
    return dt.datetime.fromtimestamp(t).astimezone().strftime("%H:%M")


def home():
    return tempo_procs.HOME_CACHE / "campaigns"


def fleet_py():
    return os.environ.get("TEMPO_CAMPAIGN_FLEET") or str(HERE / "tempo_fleet.py")


def fleet(*args, timeout=110, env=None):
    """Run one tempo_fleet.py command; env adds to the environment it runs in. A campaign acts for you on its nodes'
    workers in any repo, from any folder, so the fleet's scope is lifted (TEMPO_FLEET_SCOPE, #269), and it claims its
    nodes' tickets itself (TEMPO_CLAIM=0). Never raises: a crash or a timeout comes back as exit 127. In the
    supervisor, a SIGTERM that came during the call ends it once the call returned: a `fleet start` is never cut
    off half way (its worker would run with no node that knows it)."""
    if args[0] != "status":  # a supervisor that was replaced starts, stops and types nothing
        check_owner()
    cmd = [sys.executable, fleet_py(), *map(str, args)]
    _TERM["in_fleet"] += 1
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout,
                              env={**os.environ, "TEMPO_CLAIM": "0", "TEMPO_FLEET_ADMITTED": "1", **(env or {}), "TEMPO_FLEET_SCOPE": "all",
                                   "TEMPO_NO_IMPORT": "1"})
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))
    finally:
        _TERM["in_fleet"] -= 1
        if _TERM["asked"] and not _TERM["in_fleet"]:
            raise SystemExit(0)


def _term(*_):
    """The supervisor's SIGTERM: end now, or after the fleet call that runs."""
    _TERM["asked"] = True
    if not _TERM["in_fleet"]:
        raise SystemExit(0)


def last_line(r):
    lines = [x for x in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines() if x.strip()]
    err = [x for x in (r.stderr or "").splitlines() if x.strip()]
    return (err or lines or [f"exit {r.returncode}"])[-1].strip()


def fleet_records():
    """Every fleet record (`status --json`), else None when fleet could not be read."""
    r = fleet("status", "--json")
    if r.returncode != 0:
        return None
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return None
    return out if isinstance(out, list) else None


def fleet_one(key):
    """`status KEY --json` of one worker (its PRs read now), else None."""
    r = fleet("status", key, "--json")
    if r.returncode != 0:
        return None
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def fleet_read(key):
    """(known, record) of a key: the record when `status KEY` answers. Without one it is known to be gone only when
    fleet says it has no such worker; a timeout, a crash or an unreadable record settles nothing."""
    j = fleet_one(key)
    if j is not None:
        return True, j
    r = fleet("status", key, "--json")
    return r.returncode == 1 and f"no worker {key}" in (r.stderr or ""), None


def fleet_shown(r):
    """Fleet's shown status: the second field of its line (fleet prints ORPHANED there), else the stored one."""
    parts = (r.get("line") or "").split()
    return parts[1] if len(parts) > 1 else r.get("status") or "?"


def fleet_stage(r):
    """The task's stage: from its task_state (`status KEY --json`), else the fourth field of fleet's line."""
    st = (r.get("task_state") or {}).get("stage")
    if st:
        return st
    parts = (r.get("line") or "").split()
    return parts[3] if len(parts) > 3 and parts[3] != "-" else None


def fleet_usd(r):
    vals = [x["usd"] for x in r.get("runs") or [] if isinstance(x, dict) and x.get("usd") is not None]
    if vals:
        return round(sum(vals), 2)
    return tempo_usage.worker_usd(r.get("key"))  # no headless run reported: the worker's status-line cost


def read_cost(cid, nid, n, r):
    """The node's cost, from its fleet record `r`. One that cannot be read is unknown, never none: the node keeps the
    last one read and says so once in the log."""
    try:
        usd = fleet_usd(r)
    except tempo_state.StoreError as e:
        if not n.get("usd_unknown"):
            log(cid, f"{nid}: the cost of {r.get('key')} cannot be read: {e}")
        n["usd_unknown"] = str(e)
    else:
        if n.pop("usd_unknown", None) is None or usd is not None:
            n["usd"] = usd


# ---------------------------------------------------------------- registry

def rec_dir(cid):
    return home() / cid


def log_path(cid):
    return rec_dir(cid) / "supervisor.log"


def _ordered(rec):
    """`rec` with its nodes by id, the order every command has listed and walked them in."""
    if isinstance(rec.get("nodes"), dict):
        rec["nodes"] = dict(sorted(rec["nodes"].items()))
    return rec


def load(cid):
    """The record, None when there is none. StoreError when it is there and cannot be read."""
    rec = tempo_state.record("campaign", cid)
    return None if rec is None else _ordered(rec)


def records(unreadable=None):
    """This machine's records, by id. One that cannot be read is left out and (id, why) goes into `unreadable`."""
    found = tempo_state.records("campaign", unreadable=[] if unreadable is None else unreadable)
    return [_ordered(r) for r in found.values()]


def stored_status(cid):
    """The state in the column of the stored row, None when there is no row or it cannot be asked."""
    try:
        return tempo_state.row_status("campaign", cid)
    except tempo_os.Unreadable:
        return None


def unreadable_line(cid, why):
    status = stored_status(cid)
    if tempo_state.import_command() in str(why):
        way = "repair the file first, or delete it"
    elif status in FINAL_STATES:
        way = f"the stored record is damaged; it is {status} and holds no key"
    else:
        way = (f"the stored record is damaged: `{shlex.join([sys.executable, str(Path(__file__).resolve()), 'stop', cid])}`"
               f" ends it without reading it, and leaves its workers in the fleet untouched")
    return f"CAMPAIGN: {cid} UNREADABLE  {why}; {way}"


def _save(rec):
    """Write the whole record. The store counts the status changes of each node, and the campaign's, in `moves` and
    never clears them (as fleet's), so the watcher tells a node that moved from one that did not."""
    new = dict(rec)

    def replace(cur):
        cur.clear()
        cur.update(new)

    if tempo_state.change_record("campaign", rec["id"], replace) is None:
        tempo_state.new_record("campaign", rec["id"], new)


class Deposed(BaseException):
    """The record no longer names this process as its supervisor: it writes and calls nothing more, and ends. No
    `except Exception` holds it back."""


OWNER = None  # {"cid", "pid", "start"} of the campaign this process supervises: supervise() sets it


def _names(rec, owner):
    return (rec.get("supervisor_pid"), rec.get("supervisor_start")) == (owner["pid"], owner["start"])


def check_owner():
    """Deposed when this process supervises and the record names another: asked before what no write precedes."""
    if OWNER:
        update(OWNER["cid"], lambda rec: False)


def claim_supervisor(cid):
    """Make this process the supervisor of the campaign: {"cid", "pid", "start"}. None when there is no record, or it
    names a supervisor that lives or cannot be judged. Judged before the transaction, compared again in it."""
    import tempo_fleet  # one rule with the fleet's workers
    rec = load(cid)
    if rec is None:
        return None
    me = os.getpid()
    if rec.get("supervisor_pid") not in (None, me) and sup_judged(rec) is not False:
        return None
    judged = (rec.get("supervisor_pid"), rec.get("supervisor_start"))
    mine = {"cid": cid, "pid": me, "start": tempo_fleet.start_token(me)}
    taken = []

    def take(cur):
        if (cur.get("supervisor_pid"), cur.get("supervisor_start")) != judged:
            return False
        cur.update(supervisor_pid=me, supervisor_start=mine["start"], supervisor_ready=True)
        taken.append(True)

    update(cid, take)
    return mine if taken else None


def update(cid, fn):
    """Change the record in one transaction: fn(rec) edits it in place (returning False writes nothing). Returns the
    record, or None when it is gone. Every write goes through here, so a step that read the record earlier never
    overwrites a skip, a stop, a pause or a retry that came in meanwhile: it reads it again in the write. fn calls
    nothing slow and writes nothing else. Every write of a supervisor is judged here, in the transaction: Deposed
    when the record names another."""
    owner = OWNER if OWNER and OWNER["cid"] == cid else None
    deposed = []

    def edit(rec):
        if owner and not _names(rec, owner):
            deposed.append(True)
            return False
        if fn(_ordered(rec)) is False:
            return False
        rec["updated"] = now()

    rec = tempo_state.change_record("campaign", cid, edit)
    if deposed:
        raise Deposed(cid)
    return None if rec is None else _ordered(rec)


def close_summarized(cid, close):
    """update for a write that ends a campaign: close(rec) edits it (returning False writes nothing). The summary is a
    file, so it is written before the write, from the record as close() leaves it, and its path is recorded only while
    the record is still the one it was made from; else both are done again."""
    while True:
        rec = load(cid)
        if rec is None:
            return None
        draft = copy.deepcopy(rec)
        if close(draft) is False:
            return rec
        path = str(write_summary(draft))
        done = []

        def write(r):
            if r != rec:
                return False
            close(r)
            r["summary"] = path
            done.append(1)
        write.__name__ = close.__name__  # the write is close()'s
        after = update(cid, write)
        if done or after is None:
            return after


def log(cid, msg):
    p = log_path(cid)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"{stamp()} {msg}\n")


def must_load(cid):
    rec = load(cid)
    if rec is None:
        raise Missing(f"no campaign {cid}")
    return rec


def must_node(rec, nid):
    if nid not in rec["nodes"]:
        raise Missing(f"campaign {rec['id']} has no node {nid}")
    return rec["nodes"][nid]


# ---------------------------------------------------------------- settings, estimates

def resolve_config(repo):
    """(campaign settings, fleet cap) from the repo's merged config. Raises when it does not resolve, with what the
    config tool said."""
    try:
        out = tempo_procs.cfg(repo, "resolve", "--format", "json")
    except subprocess.CalledProcessError as e:
        said = (e.stderr or e.stdout or "").strip()
        if not said:
            raise
        if "Traceback (most recent call last)" in said:
            said = said.splitlines()[-1]
        raise RuntimeError(" ".join(said.split()))  # on one line, as the callers' messages are
    cfg = json.loads(out).get("config") or {}
    return merge_settings(cfg.get("campaign") or {}), int((cfg.get("limits") or {}).get("max_parallel_tasks") or 3)


def merge_settings(given):
    s = json.loads(json.dumps(DEFAULTS))
    for k, v in (given or {}).items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k].update(v)
        else:
            s[k] = v
    return s


def ledger_hours(repo=None):
    """{lane: (low, median, high)} hours of the fleet ledger's DONE rows, for each lane with at least 3: half of them took
    between low and high. This repo's rows when it has 5 of a lane, else every repo's."""
    by, own = {}, {}
    try:
        rows = tempo_state.records("ledger", unreadable=[]).values()  # a row left behind is left out of the estimate
    except tempo_state.StoreError:  # cannot tell: no time is estimated from the ledger
        return {}
    for row in rows:
        try:
            if row.get("status") == "DONE" and row.get("lane") in LANES:
                by.setdefault(row["lane"], []).append(float(row["minutes"]) / 60)
                if repo and row.get("repo") == str(repo):
                    own.setdefault(row["lane"], []).append(float(row["minutes"]) / 60)
        except (TypeError, ValueError):
            continue
    out = {}
    for lane, v in by.items():
        v = own[lane] if len(own.get(lane) or []) >= 5 else v
        if len(v) >= 3:
            low, mid, high = statistics.quantiles(v, n=4)
            out[lane] = (max(low, min(v)), mid, min(high, max(v)))
    return out


GUESS = (0.6, 1.6)  # the range around an estimate that no finished task backs


def guessed(hours):
    return [round(hours * GUESS[0], 2), round(hours * GUESS[1], 2)]


def estimate(node, settings, past):
    """(hours, [low, high], whether past tasks back it) of a node."""
    if isinstance(node.get("estimate_hours"), (int, float)) and not isinstance(node.get("estimate_hours"), bool):
        return float(node["estimate_hours"]), guessed(float(node["estimate_hours"])), False
    lane = node.get("lane")
    if lane in past:
        low, mid, high = past[lane]
        return round(mid, 2), [round(low, 2), round(high, 2)], True
    hours = float((settings.get("lane_hours") or {}).get(lane) or DEFAULTS["lane_hours"].get(lane, 2))
    return hours, guessed(hours), False


def hours_words(low, high):
    """`2-4.5 h`, or `2 h` when both ends read the same."""
    low, high = (f"{round(x, 1):g}" for x in (low, high))
    return f"{low} h" if low == high else f"{low}-{high} h"


def spread(plan, spans, weights, settings, cap=None):
    """(low, high) hours of the whole plan, from each node's [low, high]: its longest path, or the time its work needs at
    the weight and the slots there are, whichever is longer."""
    mx = int(settings.get("max_weight") or DEFAULTS["max_weight"])

    def end(k):
        cost = {i: spans[i][k] for i in node_ids(plan)}
        room = sum(h * min(int(weights.get(i) or 1), mx) for i, h in cost.items()) / mx
        return max(longest(plan, lambda i: cost[i])[0], room, sum(cost.values()) / cap if cap else 0)
    return [round(end(0), 2), round(end(1), 2)]


def weight(node, settings):
    if isinstance(node.get("weight"), int) and not isinstance(node.get("weight"), bool):
        return node["weight"]
    lane = node.get("lane")
    w = int((settings.get("lane_weight") or {}).get(lane) or DEFAULTS["lane_weight"].get(lane, 2))
    return w + (int(settings.get("heavy_weight") or 0) if node.get("heavy") else 0)


# ---------------------------------------------------------------- the plan's graph

def kind_of(e):
    """`code`: the node needs the other's code. `merged`: it needs that PR merged. `order`: an old plan's `after-pr`, which
    only waits: the node starts on the base."""
    return OLD_KINDS.get(e.get("kind"), e.get("kind"))


def incoming(plan, nid):
    return [e for e in plan.get("edges") or [] if e.get("to") == nid]


def outgoing(plan, nid):
    return [e for e in plan.get("edges") or [] if e.get("from") == nid]


def node_ids(plan):
    return [n["id"] for n in plan.get("nodes") or []]


def topo(plan):
    """Node ids in dependency order, plan order among equals; None on a cycle."""
    ids = node_ids(plan)
    indeg = {i: 0 for i in ids}
    for e in plan.get("edges") or []:
        indeg[e["to"]] += 1
    out, done = [], set()
    while len(out) < len(ids):
        nxt = next((i for i in ids if i not in done and indeg[i] == 0), None)
        if nxt is None:
            return None
        out.append(nxt)
        done.add(nxt)
        for e in outgoing(plan, nxt):
            indeg[e["to"]] -= 1
    return out


def find_cycle(plan):
    """One cycle as a list of ids (first repeated at the end), else None."""
    graph = {i: [e["to"] for e in outgoing(plan, i)] for i in node_ids(plan)}
    color, stack = {}, []

    def dfs(u):
        color[u] = 1
        stack.append(u)
        for v in graph.get(u, []):
            if color.get(v) == 1:
                return stack[stack.index(v):] + [v]
            if not color.get(v):
                got = dfs(v)
                if got:
                    return got
        stack.pop()
        color[u] = 2
        return None

    for i in node_ids(plan):
        if not color.get(i):
            got = dfs(i)
            if got:
                return got
    return None


def waves(plan):
    """{id: wave}: 0 with no incoming edge, else 1 + the highest wave among its dependencies."""
    w = {}
    for i in topo(plan) or []:
        w[i] = 1 + max((w[e["from"]] for e in incoming(plan, i)), default=-1)
    return w


def longest(plan, cost):
    """(length, path) of the longest path through the DAG by cost(id)."""
    best, prev = {}, {}
    for i in topo(plan) or []:
        deps = [e["from"] for e in incoming(plan, i)]
        top = max(deps, key=lambda d: best[d], default=None)
        best[i] = cost(i) + (best[top] if top else 0)
        prev[i] = top
    if not best:
        return 0.0, []
    end = max(best, key=lambda i: best[i])
    path = [end]
    while prev.get(path[-1]):
        path.append(prev[path[-1]])
    return best[end], path[::-1]


def downstream(plan, cost):
    """{id: the longest estimate from it to the end, itself included}."""
    down = {}
    for i in reversed(topo(plan) or []):
        down[i] = cost(i) + max((down[e["to"]] for e in outgoing(plan, i)), default=0)
    return down


def earliest(plan, cost):
    """{id: the hours before it can start}, when only its dependencies hold it."""
    at = {}
    for i in topo(plan) or []:
        at[i] = max((at[e["from"]] + cost(e["from"]) for e in incoming(plan, i)), default=0.0)
    return at


def edge_hours(plan, cost, edges):
    """What these edges cost: (hours the plan takes longer, {node they lead to: hours it starts later})."""
    less = {**plan, "edges": [e for e in plan.get("edges") or [] if e not in edges]}
    now_at, then = earliest(plan, cost), earliest(less, cost)
    return (round(longest(plan, cost)[0] - longest(less, cost)[0], 1),
            {e["to"]: round(now_at[e["to"]] - then[e["to"]], 1) for e in edges})


def pr_lines_of(plan, linked=True, apart=()):
    """The lines of PRs, in dependency order: {nodes: bottom to top, after: the nodes to merge before the first one}. Each
    line is one GitHub stack. A node on several separate PRs starts its own, as does the second one on the same PR: a
    stack has no branches. Nothing links on top of those either. linked false: every node is its own line. apart: nodes
    whose PR is in no stack with the one below."""
    needs = {i: [e["from"] for e in incoming(plan, i) if kind_of(e) == "code"] for i in node_ids(plan)}
    under, lines, where, loose = {}, [], {}, set()
    for i in topo(plan) or []:
        under[i] = set(needs[i]).union(*(under[d] for d in needs[i]))
        tops = [d for d in needs[i] if not any(d in under[o] for o in needs[i])]
        below = where[tops[0]] if len(tops) == 1 else None
        if linked and i not in apart and below and tops[0] not in loose and below["nodes"][-1] == tops[0]:
            below["nodes"].append(i)
            where[i] = below
            continue
        where[i] = {"nodes": [i], "after": tops}
        lines.append(where[i])
        if tops:
            loose.add(i)
    return lines


def github_lines(rec):
    """pr_lines_of as it is on GitHub: an ended node whose task did not link its PR (a repo without stacks, a worker of an
    older version) stands apart. A linked one holds all those below it."""
    plan, nodes = rec["plan"], rec["nodes"]
    apart = {i for i in node_ids(plan) if nodes[i]["status"] == "DONE" and not nodes[i].get("linked")}
    for i in reversed(topo(plan) or []):
        if nodes[i].get("linked"):
            apart -= {i, *(e["from"] for e in incoming(plan, i) if kind_of(e) == "code")}
            nodes = {**nodes, **{e["from"]: {**nodes[e["from"]], "linked": True} for e in incoming(plan, i) if kind_of(e) == "code"}}
    return pr_lines_of(plan, delivery_of(plan, rec["settings"]) == "stack" and (  # one linked: the repo offers them after all
        stacked(rec) or any(n.get("linked") for n in rec["nodes"].values())), apart)


# ---------------------------------------------------------------- check

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(plan):
    """The ERROR texts of a plan (section 3 of the contract): types, enums, ids, edges, cycles, the repo."""
    errs = []
    if not isinstance(plan, dict):
        return ["the plan is not a JSON object"]
    if plan.get("version") != 1:
        errs.append("version must be 1")
    if not isinstance(plan.get("id"), str) or not ID_RE.match(plan["id"]):
        errs.append(f"id {plan.get('id')!r}: lowercase letters, digits and -, at most 40")
    if not isinstance(plan.get("title"), str):
        errs.append("title must be a string")
    src = plan.get("source")
    if src is not None and (not isinstance(src, dict) or src.get("kind") not in SOURCE_KINDS):
        errs.append(f"source.kind must be one of {', '.join(SOURCE_KINDS)}")
    if plan.get("delivery") is not None and plan.get("delivery") not in DELIVERIES:
        errs.append(f"delivery must be null or one of {', '.join(DELIVERIES)}")
    if plan.get("backend") is not None and plan.get("backend") not in BACKENDS:
        errs.append(f"backend must be null or one of {', '.join(BACKENDS)}")
    repo = plan.get("repo")
    if not isinstance(repo, str) or not os.path.isabs(repo):
        errs.append("repo must be an absolute path")
    elif not repo_ok(Path(repo)):
        errs.append(f"repo {repo} is neither a git checkout nor a TEMPO workspace root (.tempo/workspace.yaml)")
    nodes = plan.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        errs.append("nodes must be a non-empty list")
        nodes = []
    ids, keys = set(), set()
    for i, n in enumerate(nodes):
        if not isinstance(n, dict):
            errs.append(f"node {i} is not an object")
            continue
        nid = n.get("id")
        name = nid if isinstance(nid, str) else f"node {i}"
        for f in ("id", "key"):
            if not isinstance(n.get(f), str) or not KEY_RE.match(n[f]):
                errs.append(f"{name}: {f} {n.get(f)!r}: letters, digits, . _ - only, at most 40")
        if isinstance(nid, str):
            if nid in ids:
                errs.append(f"duplicate node id {nid}")
            ids.add(nid)
        if isinstance(n.get("key"), str):
            if n["key"] in keys:
                errs.append(f"duplicate node key {n['key']}")
            keys.add(n["key"])
        if n.get("ticket") is not None and not isinstance(n.get("ticket"), str):
            errs.append(f"{name}: ticket must be a string or null")
        if not isinstance(n.get("title"), str):
            errs.append(f"{name}: title must be a string")
        if n.get("flow") not in FLOWS:
            errs.append(f"{name}: flow must be one of {', '.join(FLOWS)}")
        if n.get("lane") not in LANES:
            errs.append(f"{name}: lane must be S, M or L")
        if not isinstance(n.get("heavy", False), bool):
            errs.append(f"{name}: heavy must be true or false")
        if not isinstance(n.get("heavy_why", ""), str):
            errs.append(f"{name}: heavy_why must be a string")
        if n.get("weight") is not None and not (_is_int(n["weight"]) and n["weight"] >= 1):
            errs.append(f"{name}: weight must be an integer >= 1 or null")
        if n.get("estimate_hours") is not None and not (_is_num(n["estimate_hours"]) and n["estimate_hours"] > 0):
            errs.append(f"{name}: estimate_hours must be a number > 0 or null")
        if not _is_int(n.get("priority", 0)):
            errs.append(f"{name}: priority must be an integer")
        req = n.get("request")
        if not isinstance(req, str) or not req.strip():
            errs.append(f"{name}: request must be a non-empty string")
        else:
            words = req.split()
            bad = [w for w in words if w in ("--explain", "--no-auto", "--onto") or w.startswith("--onto=")]
            if bad:
                errs.append(f"{name}: request carries {bad[0]}, which fleet refuses")
        errs.extend(tracker_state_errors(name, n.get("tracker_state")))
        dec = n.get("decided", [])
        if not isinstance(dec, list) or not all(isinstance(x, str) for x in dec):
            errs.append(f"{name}: decided must be a list of strings")
        qs = n.get("questions", [])
        if not isinstance(qs, list) or not all(isinstance(q, dict) and isinstance(q.get("q"), str)
                                               and isinstance(q.get("recommendation", ""), str) for q in qs):
            errs.append(f"{name}: questions must be a list of {{q, recommendation}}")
    edges = plan.get("edges", [])
    if not isinstance(edges, list):
        errs.append("edges must be a list")
        edges = []
    flows = {n["id"]: n.get("flow") for n in nodes if isinstance(n, dict) and isinstance(n.get("id"), str)}
    pairs = set()
    for e in edges:
        if not isinstance(e, dict):
            errs.append("an edge is not an object")
            continue
        a, b = e.get("from"), e.get("to")
        name = f"edge {a} > {b}"
        if not isinstance(a, str) or not isinstance(b, str):
            errs.append(f"{name}: from and to must be node ids (strings)")
            continue
        bad_end = False
        for end in (a, b):
            if end not in ids:
                errs.append(f"{name}: unknown node {end}")
                bad_end = True
        if a == b:
            errs.append(f"{name}: a node cannot wait on itself")
        if (a, b) in pairs:
            errs.append(f"{name}: duplicate edge")
        pairs.add((a, b))
        if e.get("kind") not in EDGE_KINDS and e.get("kind") not in OLD_KINDS:
            errs.append(f"{name}: kind must be one of {', '.join(EDGE_KINDS)}")
        if e.get("source") not in EDGE_SOURCES:
            errs.append(f"{name}: source must be explicit or description")
        if not isinstance(e.get("reason"), str) or not e["reason"].strip():
            errs.append(f"{name}: reason must be a non-empty string")
        if kind_of(e) == "code" and not bad_end and flows.get(a) == "plan":
            errs.append(f"{name}: a {e['kind']} edge cannot start at a plan node (it has no code): make it merged, which is "
                        f"met once the plan is written")
    if not errs:
        cyc = find_cycle(plan)
        if cyc:
            errs.append("cycle: " + " > ".join(cyc))
    return errs


TRACKER_CATEGORIES = ("todo", "in-progress", "done", "?")
DONE_STATUSES = ("qa", "in qa")


def tracker_state_errors(name, ts):
    """The ERROR texts of a node's optional tracker_state {status, category, open_subtasks}."""
    if ts is None:
        return []
    if not isinstance(ts, dict):
        return [f"{name}: tracker_state must be an object"]
    errs = []
    if "status" in ts and not isinstance(ts["status"], str):
        errs.append(f"{name}: tracker_state.status must be a string")
    if "category" in ts and ts["category"] not in TRACKER_CATEGORIES:
        errs.append(f"{name}: tracker_state.category must be one of {', '.join(TRACKER_CATEGORIES)}")
    o = ts.get("open_subtasks")
    if o is not None and not (_is_int(o) and o >= 0):
        errs.append(f"{name}: tracker_state.open_subtasks must be an integer >= 0 or null")
    return errs


def already_done(ts):
    """True when the tracker already shows the item done or in QA with no sub-task left open."""
    if not isinstance(ts, dict) or ts.get("open_subtasks") != 0 or isinstance(ts.get("open_subtasks"), bool):
        return False
    status = ts.get("status")
    return ts.get("category") == "done" or (isinstance(status, str) and status.strip().lower() in DONE_STATUSES)


def repo_ok(repo):
    if (repo / ".tempo" / "workspace.yaml").is_file():
        return True
    if not repo.is_dir():
        return False
    try:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def settings_for(repo):
    """(settings, cap, warning) for check: the repo's, else the defaults with a warning."""
    try:
        s, cap = resolve_config(repo)
        return s, cap, None
    except Exception as e:  # check still works without a config that resolves
        return merge_settings({}), 3, f"the repo's TEMPO config does not resolve ({str(e).strip()[:1000]}); " \
                                       f"estimates and weights use the campaign defaults"


def delivery_of(plan, settings):
    """`stack` or `per-node`: the plan's own choice (GATE-CAMPAIGN), else the settings read at start. A record from
    before this setting has neither: per-node, as it started."""
    return plan.get("delivery") or settings.get("delivery") or "per-node"


def stacked(rec):
    return delivery_of(rec["plan"], rec["settings"]) == "stack" and not rec["settings"].get("stacks_off")


def stack_check(plan, settings):
    """(why the repo cannot link PRs into GitHub stacks, "" when it can, None when nobody asked or answered; the WARN texts),
    asked of GitHub at the start and at a replan, and only for a plan whose PRs would be linked."""
    repo = Path(plan["repo"])
    if delivery_of(plan, settings) != "stack" or not any(len(x["nodes"]) > 1 for x in pr_lines_of(plan)) \
            or (repo / ".tempo" / "workspace.yaml").is_file() or not git(repo, "remote").stdout.strip():
        return None, []
    import tempo_stack
    try:
        cfg = json.loads(tempo_procs.cfg(repo, "resolve", "--format", "json")).get("config") or {}
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        cfg = {}
    tool = (cfg.get("pr") or {}).get("tool") or "gh"
    word, why = ("OFF", f"pr.tool is {tool}") if tool != "gh" else tempo_stack.offered(str(repo))
    chained = "its PRs stay ordinary chained PRs, which you merge one by one, bottom to top"
    if word == "OFF":
        return why, [f"this repo cannot use GitHub stacks ({why}): {chained}"]
    out = [f"whether this repo can use GitHub stacks is unknown ({why}): where it cannot, {chained}"] if word != "OK" else []
    hits = tempo_stack.unsuited(str(repo), (cfg.get("pr") or {}).get("base") or (cfg.get("git") or {}).get("base_branch"))
    if hits:
        out.append(f"this repo's own automation may not handle GitHub stacks: {'; '.join(hits[:5])}"
                   + (f"; and {len(hits) - 5} more" if hits[5:] else "")
                   + ". If it merges the PRs, or runs checks you need, put `delivery: per-node` in the plan")
    return "" if word == "OK" else None, out


def left_parked(n):
    """TEMPO 0.54.0 or older left the node's task waiting on its PR's merge or re-review: `resume_left` ends it."""
    return n["status"] in ("WAITING", "CI-WAIT") and n.get("wait_kind") in ("merge", "review")


def resume_left(r):
    """Queue one bare resume for each node left_parked says: its new run ends the task when the PR is green and quiet."""
    for n in r["nodes"].values():
        if left_parked(n) and not n.get("unparked") and not n.get("queued_resume"):
            n["unparked"] = True
            n["queued_resume"] = {"verb": "resume", "words": "", "moves": int(n.get("fleet_moves") or 0), "sent_at": None,
                                  "why": "its PR waited on a merge under an older TEMPO", "open": False}


def analyze(plan, settings, cap=None):
    """Estimates, weights, waves and the critical path of a valid plan. cap: the slots of its repo."""
    past = ledger_hours(plan.get("repo"))
    by = {n["id"]: n for n in plan["nodes"]}
    got = {i: estimate(n, settings, past) for i, n in by.items()}
    est, spans = {i: x[0] for i, x in got.items()}, {i: x[1] for i, x in got.items()}
    length, path = longest(plan, lambda i: est[i])
    weights = {i: weight(n, settings) for i, n in by.items()}
    return {"est": est, "est_range": spans, "guess": [i for i, x in got.items() if not x[2]], "past": past,
            "range": spread(plan, spans, weights, settings, cap), "weight": weights, "waves": waves(plan),
            "critical_path": path, "critical_hours": round(length, 1)}


ORDER_ONLY = re.compile(r"^\W*order\b|\border only\b|\b(?:shared|same) files?\b|\bchangelog\b", re.I)


def edge_lines(plan, a):
    """One line per dependency with what it costs, then what each kind costs together."""
    cost, edges, out = lambda i: a["est"][i], plan.get("edges") or [], []
    for e in edges:
        more, later = edge_hours(plan, cost, [e])
        yours = f", plus the time until you merge {e['from']}'s PR" if kind_of(e) == "merged" else ""
        out.append(f"EDGE: {e['from']} > {e['to']} ({e['kind']}): {e['to']} starts {later[e['to']]:g} h later, the plan takes "
                   f"{more:g} h longer{yours}{' (inferred)' if e.get('source') == 'description' else ''}: {e['reason']}")
    for kind, words in (("code", "needs the code"), ("merged", "needs the merge"), ("order", "order alone")):
        some = [e for e in edges if kind_of(e) == kind]
        if some:
            out.append(f"COST: {len(some)} {kind} ({words}): {edge_hours(plan, cost, some)[0]:g} h of ~{a['critical_hours']:g} h"
                       + (", plus the time until you merge" if kind == "merged" else ""))
    return out


def warnings(plan, settings, a, own_keys=(), live_keys=None):
    out = []
    for e in plan.get("edges") or []:
        name = f"edge {e['from']} > {e['to']} ({e['kind']})"
        if kind_of(e) == "order":
            out.append(f"{name} only orders: {e['to']} waits, and starts without {e['from']}'s code. Drop it, or make it `code` "
                       f"or `merged`")
        elif ORDER_ONLY.search(e["reason"]):
            out.append(f"{name} looks like order or a shared file, which is no dependency: drop it unless {e['to']} needs "
                       f"{e['from']}'s {'code' if kind_of(e) == 'code' else 'PR merged'}")
    if any(kind_of(e) == "code" for e in plan.get("edges") or []) and (Path(plan["repo"]) / ".tempo" / "workspace.yaml").is_file():
        out.append("workspace tasks are not stacked: a node with a code edge starts on the base, without that code. Make the "
                   "edge `merged` when it cannot be built without it")
    live = live_fleet_keys() if live_keys is None else live_keys
    for n in plan["nodes"]:
        if n["key"] in live and n["key"] not in own_keys:
            out.append(f"{n['key']} is live in the fleet registry; start will refuse it until it ends")
        if a["weight"][n["id"]] > int(settings.get("max_weight") or DEFAULTS["max_weight"]):
            out.append(f"{n['id']} weighs {a['weight'][n['id']]}, over max_weight {settings.get('max_weight')}: "
                       f"it will run alone")
        low, _, high = a["past"].get(n["lane"], (0, 0, float("inf")))
        if n.get("estimate_hours") and not low <= n["estimate_hours"] <= high:
            out.append(f"{n['id']} is estimated at {n['estimate_hours']:g} h, while half of the finished {n['lane']} tasks took "
                       f"{hours_words(low, high)}: leave estimate_hours out unless you know why")
        if not (n.get("questions") or n.get("decided")):
            for code, said in tempo_asks.risks_of(f"{n['title']}\n{n['request']}"):
                out.append(f"{n['id']} says \"{said}\" ({tempo_asks.CRITICAL[code]}): ask about it now, or write into decided "
                           f"what settles it")
        if n.get("questions"):
            k = len(n["questions"])
            out.append(f"{n['id']} has {k} open question{'s' if k != 1 else ''}")
        if already_done(n.get("tracker_state")):
            out.append(f"{n['id']} ({n['key']}) is already {n['tracker_state'].get('status') or 'done'} with all "
                       f"its sub-tasks Done; it may have nothing left to build")
    return out


LANDED = "ticket already merged:"  # as tempo_fleet.py start says it


def landed_words(why):
    return (f"{LANDED} {why}. Drop the node, or when work is left, put `{tempo_procs.LANDED_OK}: <what is left>` into its "
            f"decided")


def landed_nodes(plan, skip=()):
    """({node: why}, lines): the nodes that build and whose ticket is merged already, but for those whose key is in `skip`."""
    return tempo_procs.landed(plan["repo"], *[
        f"{n['id']}={' '.join([n.get('ticket') or '', n['request'], *(n.get('decided') or [])])}"
        for n in plan["nodes"] if n["flow"] != "plan" and n["key"] not in skip])


def live_fleet_keys():
    recs = fleet_records() or []
    return {r.get("key") for r in recs if r.get("status") not in FLEET_ENDED}


def delivery_words(plan, linked, off=None):
    lines = pr_lines_of(plan, linked)
    stacks = [" > ".join(x["nodes"]) for x in lines if len(x["nodes"]) > 1]
    after = [f"{x['nodes'][0]} after {', '.join(x['after'])}" for x in lines if x["after"]]
    return (f"{len(stacks)} GitHub stack{'s' if len(stacks) != 1 else ''} ({'; '.join(stacks)}): you merge each one's top PR. "
            if stacks else "You merge each. ") + (
        f"This repo cannot use GitHub stacks ({off}): they stay ordinary chained PRs. " if off else "") + (f"Merge {'; '.join(after)}." if after else "")


def render_plan(plan, a, settings):
    """plan.md: the plan Jorge approves at GATE-CAMPAIGN."""
    by = {n["id"]: n for n in plan["nodes"]}
    src = plan.get("source") or {}
    nw = max(a["waves"].values(), default=-1) + 1
    lines = [f"# Campaign {plan['id']}: {plan.get('title') or ''}".rstrip(), "",
             f"Repo: {plan['repo']}  ",
             f"Source: {src.get('kind') or '-'} {src.get('ref') or ''}".rstrip() + "  ",
             f"{len(by)} nodes, {len(plan.get('edges') or [])} edges, {nw} waves; max weight "
             f"{settings.get('max_weight')}.  ",
             f"Critical path: {' > '.join(a['critical_path'])} (~{a['critical_hours']:g} h).  ",
             f"Estimate: {hours_words(*a['range'])} for the whole campaign, without the time you take to answer or merge."
             + (f" No finished tasks back the estimate of {', '.join(a['guess'])}." if a["guess"] else ""), "",
             "Delivery: one PR per node. " + delivery_words(
                 plan, delivery_of(plan, settings) == "stack" and not settings.get("stacks_off"), settings.get("stacks_off")), ""]
    for w in range(nw):
        lines += [f"## Wave {w}", ""]
        for i in [i for i in node_ids(plan) if a["waves"][i] == w]:
            n = by[i]
            heavy = f", heavy: {n.get('heavy_why') or 'yes'}" if n.get("heavy") else ""
            pin = f", priority {n['priority']}" if n.get("priority") else ""
            crit = ", critical path" if i in a["critical_path"] else ""
            lines.append(f"- **{i}** {n.get('title') or ''} ({n['flow']}, {n['lane']}, w{a['weight'][i]}, "
                         f"{hours_words(*a['est_range'][i])}{' guess' if i in a['guess'] else ''}{heavy}{pin}{crit})")
            if n["key"] != i:
                lines.append(f"  - key: {n['key']}")
            lines.append(f"  - request: {n['request']}")
            for d in n.get("decided") or []:
                lines.append(f"  - decided: {d}")
            for e in incoming(plan, i):
                tag = " (inferred)" if e.get("source") == "description" else ""
                more, later = edge_hours(plan, lambda x: a["est"][x], [e])
                lines.append(f"  - after {e['from']} ({e['kind']}){tag}: {e['reason']} [starts {later[i]:g} h later, the plan "
                             f"takes {more:g} h longer]")
        lines.append("")
    qs = [(n["id"], q) for n in plan["nodes"] for q in n.get("questions") or []]
    if qs:
        lines += ["## Open questions", ""]
        for nid, q in qs:
            rec = f" Recommendation: {q['recommendation']}" if q.get("recommendation") else ""
            lines.append(f"- {nid}: {q['q']}{rec}")
        lines.append("")
    return "\n".join(lines)


def load_plan(path):
    p = Path(path).expanduser().resolve()
    try:
        return p, json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise Refused(f"cannot read {p}: {e.strerror or e}")
    except ValueError as e:
        return p, ValueError(str(e))


def run_check(path, own_keys=(), live_keys=None, write=True, out=print):
    """check: print the WARN, EDGE, COST or ERROR lines and the CHECK line; returns (plan, analysis, settings, cap) or None on errors."""
    p, plan = load_plan(path)
    if isinstance(plan, ValueError):
        out(f"ERROR: {p} is not JSON: {plan}")
        out("CHECK: FAILED 1 errors")
        return None
    errs = validate(plan)
    if errs:
        for e in errs:
            out(f"ERROR: {e}")
        out(f"CHECK: FAILED {len(errs)} errors")
        return None
    settings, cap, warn = settings_for(plan["repo"])
    a = analyze(plan, settings, cap)
    settings["stacks_off"], said = stack_check(plan, settings)
    done, notes = landed_nodes(plan, own_keys)
    a["landed"] = done
    said += [f"{nid}: {landed_words(why)}" for nid, why in done.items()] + [x.split(": ", 1)[1] for x in notes]
    for w in ([warn] if warn else []) + warnings(plan, settings, a, own_keys, live_keys) + said:
        out(f"WARN: {w}")
    for x in edge_lines(plan, a):
        out(x)
    nw = max(a["waves"].values(), default=-1) + 1
    out(f"CHECK: OK {len(plan['nodes'])} nodes, {len(plan.get('edges') or [])} edges, {nw} waves, critical path "
        f"{' > '.join(a['critical_path'])} (~{a['critical_hours']:g} h), estimate {hours_words(*a['range'])}")
    if write:
        md = p.with_name("plan.md")
        md.write_text(render_plan(plan, a, settings), encoding="utf-8")
        out(f"PLAN: {md}")
    return plan, a, settings, cap


def cmd_check(a):
    return 0 if run_check(a.plan) else 1


# ---------------------------------------------------------------- edges

def pr_num(url):
    m = re.search(r"/pull/(\d+)", url or "")
    return f"#{m.group(1)}" if m else (url or "?")


def lower_branches(rec):
    """The branches of the campaign's tasks and those they build on: a PR merged into one has not reached the base."""
    return {b for n in rec["nodes"].values() for b in (n.get("branch"), *(n.get("below") or [])) if b}


def stuck_in(rec, n, seen=()):
    """The branch of unmerged work that a merged PR of the node went into, else None. That branch may have merged since."""
    for p in n.get("prs") or []:
        b = p.get("base")
        if p.get("state") != "MERGED" or b in seen or b not in lower_branches(rec):
            continue
        low = next((x for x in rec["nodes"].values() if x.get("branch") == b), {})
        prs = low.get("prs") or []
        if not prs or any(x.get("state") != "MERGED" for x in prs):
            return b
        if deeper := stuck_in(rec, low, (*seen, b)):
            return deeper
    return None


def edge_met(rec, e):
    """(met, why) of an edge, from the dependency's last known state and PRs (section 3 of the contract). A DONE
    dependency with no PR counts only once its PRs were read since it turned DONE (sync clears `prs_at` on every
    status change)."""
    pn = plan_node(rec, e["from"])
    dep = rec["nodes"].get(e["from"]) or {}
    st = dep.get("status") or "PENDING"
    label = f"{e['kind']} {e['from']}"
    if st == "SKIPPED":
        return True, ""
    if pn.get("flow") == "plan":
        return (True, "") if st == "DONE" else (False, f"{label}: plan not done ({st})")
    if st in ("FAILED", "ABORTED"):
        # its last PRs are stale: never start on a failed node (fleet would fail a --stack-on onto it at once)
        return False, f"{label}: {st}" + (", a retry is due" if retry_due(rec, dep) else "")
    prs = dep.get("prs") or []
    closed = [p for p in prs if p.get("state") == "CLOSED"]
    if closed:
        return False, f"{label}: PR {closed[0]['url']} closed"
    if kind_of(e) == "merged":
        if st == "DONE" and not prs:
            return (True, "") if dep.get("prs_at") else (False, f"{label}: reading its PRs")
        if not prs:
            return False, f"{label}: no PR yet ({st})"
        todo = [p for p in prs if p.get("state") != "MERGED"]
        if not todo:
            low = stuck_in(rec, dep)
            if any(x.get("branch") == low and x["status"] not in ("SKIPPED", "FAILED", "ABORTED") for x in rec["nodes"].values() if low):
                return False, f"{label}: its PR was merged into {low}, which has not merged"
            return True, ""  # nobody follows that branch: the script that picks the base looks (stacks_on)
        red = pr_not_green(dep, todo, label)
        return False, red or f"{label}: waits for your merge of {todo[0]['url']}"
    if st == "DONE" and (kind_of(e) != "code" or prs):
        return True, ""
    if st == "DONE":
        # fleet's --stack-on takes a DONE dependency only with a PR: read its PRs first (none: no --stack-on)
        return (True, "") if dep.get("prs_at") else (False, f"{label}: reading its PRs")
    if not prs:
        return False, f"{label}: no PR yet ({st})"
    if all(p.get("state") == "MERGED" for p in prs):
        return True, ""
    return False, f"{label}: not done yet ({st}); it ends once its PR is green and quiet"


def pr_not_green(dep, prs, label):
    """Why one of these PRs is neither MERGED nor OPEN with green CI (no checks are green only when the repo
    requires none), else None."""
    required = dep.get("required_checks") or []
    for p in prs:
        if p.get("state") == "MERGED":
            continue
        if p.get("state") == "OPEN" and (p.get("ci") == "green" or (p.get("ci") == "none" and not required)):
            continue
        if p.get("state") == "OPEN":
            why = "no checks yet (the repo requires some)" if p.get("ci") == "none" else f"ci {p.get('ci')}"
            return f"{label}: PR {pr_num(p['url'])} {why}"
        return f"{label}: PR {pr_num(p.get('url'))} state {p.get('state')}"
    return None


def plan_node(rec, nid):
    return next((n for n in rec["plan"]["nodes"] if n["id"] == nid), {})


def max_retries(rec):
    return int(rec["settings"].get("retries") or 0)


def is_final(rec, n):
    if n.get("queued_resume"):  # your queued resume or answer is still to run
        return False
    if n["status"] == "BLOCKED-BY":  # a closed PR may open again, or you decide: the campaign goes on until then
        blocker = rec["nodes"].get(n.get("blocked_by")) or {"status": "?"}
        return failed_final(rec, blocker) or not closed_pr(blocker)
    return n["status"] in ("DONE", "SKIPPED") or failed_final(rec, n)


def closed_pr(n):
    """The PR of an ended node that was closed without a merge, else None."""
    return next((p["url"] for p in n.get("prs") or [] if p.get("state") == "CLOSED"), None) if n["status"] in FLEET_ENDED else None


def failed_without_folder(n):
    """n: a node or a fleet record. The work may be done and its PR open, so the campaign never retries this failure by itself: you decide."""
    return n["status"] == "FAILED" and str(n.get("reason") or "").startswith(NO_FOLDER)


def failed_landed(n):
    """Fleet refused to start it: its ticket was merged meanwhile. A person says whether work is left (`retry`)."""
    return n["status"] == "FAILED" and LANDED in str(n.get("reason") or "")


def failed_final(rec, n):
    if n.get("queued_resume"):
        return False
    return n["status"] == "ABORTED" or (n["status"] == "FAILED" and (failed_without_folder(n) or failed_landed(n)
                                                                    or n.get("retries", 0) >= max_retries(rec)))


def live_node(n):
    return n["status"] not in NOT_STARTED and n["status"] not in FLEET_ENDED


def may_run(n):
    """There may be a worker to stop: the node is live, or your sent resume or answer may have reached it."""
    return live_node(n) or bool((n.get("queued_resume") or {}).get("sent_at"))


# ---------------------------------------------------------------- machine

def machine():
    """{"free_pct", "swap_mb", "ram_mb", "load_per_cpu", "emulators"}; a signal that cannot be read is null (no hold from it).
    $TEMPO_CAMPAIGN_MACHINE names a JSON file that replaces the probes."""
    f = os.environ.get("TEMPO_CAMPAIGN_MACHINE")
    if f:
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            return {"free_pct": d.get("free_pct"), "swap_mb": d.get("swap_mb"), "ram_mb": d.get("ram_mb"),
                    "load_per_cpu": d.get("load_per_cpu"), "emulators": int(d.get("emulators") or 0)}
        except (OSError, ValueError):
            pass
    out = {"free_pct": None, "swap_mb": None, "ram_mb": None, "load_per_cpu": None, "emulators": 0}

    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    try:
        if sys.platform == "darwin":
            # free + inactive + speculative pages over the installed memory, as tempo_run.free_mb reads it (not
            # memory_pressure's "free percentage", the kernel's distance from killing processes)
            vm, total = sh(["vm_stat"]), sh(["sysctl", "-n", "hw.memsize"]).strip()
            ps = re.search(r"page size of (\d+) bytes", vm)
            pages = [re.search(rf"Pages {k}:\s*(\d+)", vm) for k in ("free", "inactive", "speculative")]
            if total.isdigit() and int(total) > 0:
                out["ram_mb"] = int(total) // (1024 * 1024)
            if ps and total.isdigit() and int(total) > 0 and all(pages):
                out["free_pct"] = int(100 * sum(int(x.group(1)) for x in pages) * int(ps.group(1)) / int(total))
            m = re.search(r"used\s*=\s*([\d.]+)([MG])", sh(["sysctl", "vm.swapusage"]))
            if m:
                out["swap_mb"] = int(float(m.group(1)) * (1024 if m.group(2) == "G" else 1))
        elif sys.platform == "win32":  # no swap and no load average there: their holds stay off
            total, free = tempo_os.memory() or (0, 0)
            if total:
                out["ram_mb"], out["free_pct"] = total, int(100 * free / total)
        elif Path("/proc/meminfo").exists():
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, v = line.partition(":")
                info[k] = int(v.split()[0]) if v.split() else 0
            if info.get("MemTotal"):
                out["ram_mb"] = info["MemTotal"] // 1024
                out["free_pct"] = int(100 * info.get("MemAvailable", 0) / info["MemTotal"])
            if "SwapTotal" in info:
                out["swap_mb"] = (info["SwapTotal"] - info.get("SwapFree", 0)) // 1024
        if hasattr(os, "getloadavg") and os.cpu_count():
            out["load_per_cpu"] = round(os.getloadavg()[0] / os.cpu_count(), 2)
    except (OSError, ValueError):
        pass
    try:
        out["emulators"] = sum(1 for p in tempo_procs.snapshot().values() if EMULATOR_RE.search(p.get("command") or ""))
    except Exception:  # no process table: no emulator hold
        pass
    return out


def swap_pct(m):
    """Used swap as a percent of installed memory (macOS grows its swap files, so their total says nothing), else
    None."""
    if m.get("swap_mb") is None or not m.get("ram_mb"):
        return None
    return int(100 * m["swap_mb"] / m["ram_mb"])


def swap_over(m, settings, key):
    """The reason used swap is at or over settings[key] percent, else None."""
    top, got = int(settings.get(key) or 0), swap_pct(m)
    if not top or got is None or got < top:
        return None
    return f"swap: {m['swap_mb']} MB used, {got}% of memory (max {top})"


def release_pct(settings):
    """The swap percent a critical episode ends under: max_swap_pct, or three quarters of critical_swap_pct when
    that is off or not below it (one level would flap)."""
    top, critical = int(settings.get("max_swap_pct") or 0), int(settings.get("critical_swap_pct") or 0)
    return top if 0 < top < critical else critical * 3 // 4


def note_pressure(cid, r, m, t):
    """Critical swap: set at critical_swap_pct, held until swap is under release_pct, or has stayed under critical
    for hold_max_minutes (swap can stay allocated long after its cause is gone). An unreadable swap changes
    nothing."""
    s, was = r["settings"], r.get("pressure")
    if not int(s.get("critical_swap_pct") or 0):
        r["pressure"] = None
        return
    got = swap_pct(m)
    if got is None:
        return
    why = swap_over(m, s, "critical_swap_pct")
    if why:
        r["pressure"] = {"since": was["since"] if was else t, "why": why}
        return
    if not was:
        return
    eased = was.get("eased") or t
    wait = int(s.get("hold_max_minutes") or 0) * 60
    if got < release_pct(s) or (wait and t - eased >= wait):
        r["pressure"] = None
        log(cid, f"swap: {got}% of memory: no longer critical")
    else:
        was.update(eased=eased, why=f"swap: {m['swap_mb']} MB used, {got}% of memory (critical until under "
                                    f"{release_pct(s)})")


def machine_hold(m, settings, samples, t):
    """The reason the machine holds new starts, else None. samples: [[t, swap_mb], ...] kept by the supervisor."""
    lo = int(settings.get("min_free_pct") or 0)
    if lo and m.get("free_pct") is not None and m["free_pct"] < lo:
        return f"memory: {m['free_pct']}% free (min {lo})"
    full = swap_over(m, settings, "max_swap_pct")
    if full:
        return full
    grow = int(settings.get("swap_growth_mb") or 0)
    if grow and m.get("swap_mb") is not None:
        old = [s for s in samples if s[0] <= t - 300]
        if old and m["swap_mb"] - old[-1][1] >= grow:
            return f"swap: grew {m['swap_mb'] - old[-1][1]} MB in {int((t - old[-1][0]) // 60)} min (max {grow})"
    top = float(settings.get("max_load") or 0)
    if top and m.get("load_per_cpu") is not None and m["load_per_cpu"] > top:
        return f"load: {m['load_per_cpu']:g} per CPU (max {top:g})"
    return None


# ---------------------------------------------------------------- the supervisor's tick

def poll_seconds(rec):
    env = os.environ.get("TEMPO_CAMPAIGN_POLL")
    if env:
        return float(env)
    return float(rec["settings"].get("poll_seconds") or DEFAULTS["poll_seconds"])


def ours(n, r):
    """A fleet record is this node's: the one it adopted, or, while its start runs (STARTING, nothing adopted yet),
    one created since that start (a key reused by someone else before the campaign started it is not ours). A node
    that left STARTING with nothing adopted (its `fleet start` was refused) has no worker: a record made later under
    its key is someone else's, never adopted."""
    created = float(r.get("created") or 0)
    if n.get("fleet_created"):
        # adopted: only that record. A later one under the key is a new worker (the key was used again once its
        # record ended); a fresh start of the node clears fleet_created first
        return abs(created - float(n["fleet_created"])) < 0.001
    # bounded on both sides: a record made long after the start (the supervisor died between its claim and its
    # `fleet start`, and the key was started by hand later) is not this start's
    return (n.get("status") == "STARTING" and bool(n.get("started_at"))
            and float(n["started_at"]) - 5 <= created <= float(n["started_at"]) + START_LOST_S)


def own_fleet(n, key):
    """(kind, record) of the node's own fleet worker: ("ours", its `status KEY --json`), ("none", None) when fleet
    has no record of its own under the key (none, or another worker's), ("unknown", None) when fleet could not be
    read. Every command that sends a node's key to fleet checks this first."""
    known, j = fleet_read(key)
    if j is not None:
        return ("ours", j) if ours(n, j) else ("none", None)
    recs = fleet_records()
    if recs is None:
        return "unknown", None
    r = next((x for x in recs if x.get("key") == key), None)
    if r is None:
        return ("none" if known else "unknown"), None
    return ("unknown" if r.get("status") == UNREAD_RECORD or ours(n, r) else "none"), None


def stop_own(n, key, why, rec=None):
    """Stop the node's own fleet worker, never another one under its key. Returns (end, text): end is the node's
    (status, reason) once no worker of its own runs, else None; text is the line to print, or why the stop failed
    (fleet stop failed or timed out, or fleet could not be read, or its start may still be running).
    rec: the campaign, when its supervisor may still run (skip, replan). A node STARTING that fleet has no record
    of then may be in the middle of its `fleet start` (fleet saves the record only after its checks): it is never
    taken as cut off while the supervisor lives, until START_LOST_S passed. `stop` passes none: it ended the
    supervisor, which finishes its fleet call first. A node whose resume may still land (on_its_way) is neither
    stopped nor taken as ended, whatever its record shows."""
    kind, j = own_fleet(n, key)
    if kind == "unknown":
        return None, "fleet could not be read"
    if kind == "ours" and on_its_way(n, int(j.get("moves") or 0)):
        return None, f"{key} is being resumed by the fleet now; try again in a minute"
    if kind == "none":
        if n["status"] == "STARTING" and not n.get("fleet_created"):
            if (rec is not None and sup_alive(rec)
                    and now() - float(n.get("started_at") or 0) < START_LOST_S):
                return None, f"{key} is being started by the fleet now; try again in a minute"
            return ("READY", "its start was cut off; it starts again"), f"STOP: {key} never reached the fleet"
        return ("ABORTED", "no worker of its own was left in the fleet"), \
            f"STOP: {key} has no worker of this campaign in the fleet"
    if fleet_shown(j) in FLEET_ENDED:
        if unlanded(n, j):
            return ("ABORTED", why), f"STOP: {key} its resume never reached the fleet"
        return (fleet_shown(j), "ended before the stop"), f"STOP: {key} already {fleet_shown(j)}"
    r = fleet("stop", key)
    text = (r.stdout or r.stderr).strip() or f"STOP: {key} exit {r.returncode}"
    if r.returncode == 0:
        return ("ABORTED", why), text
    j = fleet_one(key)
    if j is not None and ours(n, j) and fleet_shown(j) in FLEET_ENDED:
        return (fleet_shown(j), "ended as it was stopped"), text
    print(text)
    return None, f"fleet stop failed ({last_line(r)})"


def replanning(rec):
    """A replan is being applied: no node starts or runs again until it is (its judgment would go stale)."""
    r = rec.get("replanning") or {}
    return bool(r.get("pid")) and tempo_os.alive(r["pid"]) and now() - float(r.get("at") or 0) < REPLAN_HOLD_S


def sync(rec, by_key, t, unknown=()):
    """Step 2: each started node's status from its fleet record, and the only place that applies one. unknown: keys
    with no read of their own (fleet could not be read, or the list missed them and none was asked by name), whose
    nodes stay as they are. So does a node whose record here is older than the one already applied: `by_key` may
    have been read before another caller's."""
    for nid, n in rec["nodes"].items():
        key = plan_node(rec, nid).get("key")
        r = by_key.get(key)
        if n.get("usd_unknown") and (r or {}).get("status") != UNREAD_RECORD:
            # read again whatever became of the node: the mark holds new starts and must not outlive the fault
            if r is not None and not ours(n, r):
                n.pop("usd_unknown")  # the key has another worker now: the cost read last stands
            else:
                read_cost(rec["id"], nid, n, r or {"key": key})
        if key in unknown or (r or {}).get("task_unreadable") or (r or {}).get("status") == UNREAD_RECORD or (r is not None and n.get("fleet_created")
                              and (float(r.get("created") or 0), int(r.get("moves") or 0))
                              < (float(n["fleet_created"]), int(n.get("fleet_moves") or 0))):
            continue
        if r is not None and not ours(n, r):
            r = None
        if n["status"] in NOT_STARTED:
            if not (n.get("retry_queued") == "resume" and n["status"] != "SKIPPED" and r is not None
                    and r.get("status") not in FLEET_ENDED):
                continue
            # your queued retry's worker was resumed by hand: follow it
            n.update(status="STARTING", blocked_by=None, retry_queued=None, retry_reason=None, ended_at=None)
        plan_flow = plan_node(rec, nid).get("flow") == "plan"
        settle_queued(rec["id"], nid, n, r)
        n["pause"] = (r or {}).get("pause")  # a plan node that is DONE keeps only its pause read on
        if not n["pause"]:
            n["swap_paused"] = None  # you resumed it, or it was lifted: a later pause is its own
        if plan_flow and n["status"] == "DONE":
            if r is not None:
                n["fleet_moves"] = int(r.get("moves") or 0)  # settle_queued compares the next read against it
            continue  # its plan is written: a later move of its worker is a build you asked for, not the campaign's
        if r is None:
            if n["status"] == "STARTING" and not n.get("fleet_created"):
                if t - float(n.get("started_at") or t) > START_LOST_S:
                    n.update(status="READY", reason="the start was lost; it starts again", started_at=None)
            elif n["status"] not in FLEET_ENDED:
                n.update(status="FAILED", reason="fleet record gone", ended_at=t)
            continue
        n["fleet_created"] = r.get("created")
        n["required_checks"] = list(r.get("required_checks") or [])
        was_moves = n.get("fleet_moves")
        n["fleet_moves"] = int(r.get("moves") or 0)
        read_cost(rec["id"], nid, n, r)
        n["task"] = r.get("task") or n.get("task")
        n["task_dir"] = r.get("task_dir") or n.get("task_dir")
        n["worker_alive"] = r.get("worker_alive")  # fleet gives it to an ORPHANED record; None when absent
        n["fleet_status"] = r.get("status")  # the stored status: the node's own shows ORPHANED and hides it
        shown = fleet_shown(r)
        if (n["status"] == "STARTING" and n.get("retry_moves") is not None and n["fleet_moves"] == n["retry_moves"]
                and shown in FLEET_ENDED):  # a retry by fleet resume: the record still shows the old end
            if t - float(n.get("retry_at") or 0) < START_LOST_S:
                continue
            if not failed_without_folder(r):  # that failure is never sent again by itself: its record applies
                n.update(status="READY", retry_queued="resume", retry_reason=r.get("reason") or n.get("reason"),
                         reason="the retry never reached the fleet; it runs again", retry_moves=None, ended_at=None)
                continue
        n["retry_moves"] = None
        st = {"RELAUNCH": "RUNNING"}.get(shown, shown)
        if st not in NODE_STATES or st in NOT_STARTED:
            st = "RUNNING"
        # a plan node is done once its plan is written: a plan-only task stops at GATE-PLAN (stage PLANNED,
        # WAITING-ON-JORGE) for a `build` that is not the campaign's to give (fleet's --after reads it the same way)
        planned = plan_flow and fleet_stage(r) == "PLANNED" and st not in ("FAILED", "ABORTED")
        if planned:
            st = "DONE"
        if st != n["status"]:
            n["ended_at"] = (r.get("ended") or t) if st in FLEET_ENDED else None
            n["prs_at"] = None  # PRs read in the old status say nothing of this one: read again before an edge counts
            n["stalled_at"] = t if st == "STALLED" else None
        n["limit_reset"] = r.get("limit_reset_at") if st == "STALLED" else None
        if st == "STALLED" and not n.get("stalled_at"):
            n["stalled_at"] = t
        n["stage"] = fleet_stage(r) or (n.get("stage") if st != "RUNNING" else None)
        # `apply_poll` alone sets a node's wait; no wait outlives a move
        keep = st in ("WAITING", "CI-WAIT")
        # a waiting worker whose fleet supervisor died, or came back, asks the same thing: its wait kind is kept (an
        # ORPHANED node is never read again)
        same_wait = ({st, n["status"]} <= {"WAITING", "ORPHANED"} and r.get("status") == "WAITING"
                     and n["fleet_moves"] == was_moves)
        if n["fleet_moves"] != was_moves or (not same_wait and (st != n["status"] or not keep)):
            n.update(question=None, wait_kind=None)
        moved = n["fleet_moves"] != was_moves
        n["status"] = st
        n["asked_at"] = None if not waits_answer(n) else t if moved or not n.get("asked_at") else n["asked_at"]
        n["reason"] = r.get("reason") or ""
        n["fleet_reason"] = r.get("reason") or ""
        n["not_taken"] = r.get("not_taken")
        if n["pause"] and st != "PAUSED":
            n["reason"] = "pause pending" + (f" · {n['reason']}" if n["reason"] else "")
        if planned:
            n["stage"] = "PLANNED"
            n["reason"] = ("plan written; its worker waits at GATE-PLAN (build it later with /tempo:resume "
                           f"{n.get('task') or key} build)")


# ---------------------------------------------------------------- your resumes and answers (queued_resume)

def claim_runs(q, moves):
    """A claim's fleet call may still run: the claim is young, and its call has not returned (`open`) or the worker
    has not moved past it."""
    return bool(q and q.get("sent_at") and now() - float(q["sent_at"]) < START_LOST_S
                and (q.get("open") or int(moves or 0) <= int(q["moves"])))


def in_flight(n):
    """Your resume or answer is on its way. A claim older than START_LOST_S never reached fleet: it is due again,
    with the same verb and words."""
    return claim_runs(n.get("queued_resume"), n.get("fleet_moves"))


def on_its_way(n, moves):
    """A fleet resume of this worker, whose record shows `moves`, may still land: yours, a retry's, or the one at a
    usage limit's reset."""
    return claim_runs(n.get("queued_resume"), moves) or any(
        n.get(f"{k}_moves") is not None and claim_runs({"moves": n[f"{k}_moves"], "sent_at": n.get(at)}, moves)
        for k, at in (("retry", "retry_at"), ("limit_resume", "limit_resume_at")))


def queued_due(n):
    """Your resume or answer waits for admission to send it."""
    return bool(n.get("queued_resume")) and not in_flight(n)


def clear_queued(n):
    n.update(queued_resume=None, resume_note=None)


def settle_queued(cid, nid, n, r):
    """`sync`'s part (r: the node's own fleet record, else None): a gone record ends your queued command, and so does
    a moved worker once no call of it is open; one never sent leaves a note."""
    moves = None if r is None else int(r.get("moves") or 0)
    if moves is not None and n.get("fleet_moves") is not None and moves != n["fleet_moves"]:
        n["resume_note"] = None
    q = n.get("queued_resume")
    if not q or (moves is not None and (claim_runs(q, moves) or moves <= int(q["moves"]))):
        return
    n["queued_resume"] = None
    if not q.get("sent_at"):
        drop_note(cid, nid, n, q, "the worker moved" if r is not None else "its fleet record is gone")


def drop_note(cid, nid, n, q, why):
    n["resume_note"] = f"queued {q['verb']} dropped: {why}"
    log(cid, f"{nid}: {n['resume_note']}")


def waits_answer(n):
    """A node WAITING on a question (also behind ORPHANED). A wait an older version left on a PR (gate-pr, merge, review) is
    none; a kind not read yet, or a wait with no waiting line, counts as one."""
    waiting = n["status"] == "WAITING" or (n["status"] == "ORPHANED" and orphan_status(n) == "WAITING")
    return waiting and n.get("wait_kind") not in ("gate-pr", "merge", "review")


def gave_place(n):
    """It waits for an answer for so long (tempo_asks.FREES_AFTER_S) that its weight and slot are free for other work: your
    answer goes through admission, first in line."""
    return waits_answer(n) and bool(n.get("asked_at")) and now() - float(n["asked_at"]) > tempo_asks.FREES_AFTER_S


def slots_taken(rec, fl, skip=(), every=False):
    """The keys that take a fleet slot: the records of `fl` in one that are of the campaign's repo (`every`: of any
    repo, for the machine-wide count), and each node that holds() (it comes back without admission), except one QUEUED
    in the fleet's own queue. Nodes in `skip` are left out both ways."""
    rid = None if every or not rec.get("repo") else tempo_procs.repo_id(rec["repo"])
    keys = {r.get("key") for r in slot_records(fl) if tempo_procs.of_repo(r, rid)}
    keys |= {plan_node(rec, i).get("key") for i, n in rec["nodes"].items() if holds(rec, n)
             and (orphan_status(n) if n["status"] == "ORPHANED" else n["status"]) != "QUEUED"}
    return keys - {plan_node(rec, i).get("key") for i in skip}


def no_slot(rec, fl, skip=(), started=(), sessions=None):
    """Why no slot is free, or None: the repo's cap first, then the machine-wide one when set. `started`: the keys
    started in this tick; `sessions`: gives tempo_procs.session_tasks(), so a caller can read it once."""
    cap = int(rec.get("cap") or 3)
    busy = sorted(slots_taken(rec, fl, skip=skip)) + list(started)
    if len(busy) >= cap:
        return f"waits for a fleet slot ({len(busy)} of {cap} busy), repo limit: {', '.join(busy)}"
    most = tempo_procs.machine_cap()
    if most:
        names = sorted(slots_taken(rec, fl, skip=skip, every=True)) + list(started)
        names += tempo_procs.hand_sessions(set(names), sessions() if sessions else None)
        if len(names) >= most:
            return f"waits for a machine slot ({len(names)} of {most} busy), machine-wide limit: {', '.join(names)}"
    return None


def session_list(rec, fl):
    """What no_slot reads of the sessions beside the fleet, read before a transaction: it lists the processes. The
    repo of the campaign and of each record of `fl` is named here too: naming one runs git, once."""
    for repo in [rec.get("repo"), *(r.get("repo") for r in fl or [] if not r.get("repo_id"))]:
        if repo:
            tempo_procs.repo_id(repo)
    got = tempo_procs.session_tasks() if tempo_procs.machine_cap() else []
    return lambda: got


def has_room(rec, nid, fl, sessions=None):
    """(True, "") when node nid may run now: it holds its room, or a slot is free and its weight fits beside the
    held nodes'; else (False, why)."""
    if holds(rec, rec["nodes"][nid]):
        return True, ""
    full = no_slot(rec, fl, skip=(nid,), sessions=sessions)
    if full:
        return False, full
    w = int(rec["weights"].get(nid) or 1)
    held = held_weight(rec)
    mx = int(rec["settings"].get("max_weight") or DEFAULTS["max_weight"])
    if held and held + w > mx:
        return False, f"waits for weight (w{held}+{w} over {mx})"
    return True, ""


def stays_running(j):
    """A resume of this worker leaves its status (RUNNING, holding its slot: the words are typed into its session),
    so fleet's `moves` never passes the claim's: exit 0 is what settles it."""
    return j.get("status") == "RUNNING" and bool(slot_records([j]))


def send_queued(cid, nid, fl):
    """Admission's send of your queued resume or answer, claimed under the lock only while it is still due, the
    campaign RUNNING and there is room."""
    rec = must_load(cid)
    n = rec["nodes"].get(nid)
    if not n or not queued_due(n):
        return
    q = dict(n["queued_resume"])
    key = plan_node(rec, nid)["key"]
    kind, j = own_fleet(n, key)
    if kind == "unknown":
        return
    if kind == "ours" and int(j.get("moves") or 0) > int(q["moves"]):
        return  # it moved by itself: the next `sync` drops the entry, and its note outlives that read
    claimed = []
    sessions = session_list(rec, fl)

    def claim(r):
        m = r["nodes"].get(nid)
        if not m or m.get("queued_resume") != q:
            return False
        if kind == "none":
            m["queued_resume"] = None
            drop_note(cid, nid, m, q, "its worker is gone")
            return None
        if r["state"] != "RUNNING" or replanning(r) or not has_room(r, nid, fl, sessions)[0]:
            return False
        claimed.append((holds(r, m), m))
        m["queued_resume"] = {**q, "sent_at": now(), "why": None, "open": True}
    update(cid, claim)
    if not claimed:
        return
    held, m = claimed[0]
    r = fleet(q["verb"], key, *(["--", q["words"]] if q["words"] else []), env={"TEMPO_FLEET_NOTIFY_LINE": "0"})
    note = None
    if r.returncode == 0:
        log(cid, f"{nid}: queued {q['verb']}: sent")
    elif r.returncode == 127:  # timed out or crashed: it may have arrived; unless it held, due again once lapsed
        log(cid, f"{nid}: queued {q['verb']}: no answer from fleet ({last_line(r)})")
    else:
        note = f"your queued {q['verb']} was refused by fleet: {last_line(r)}"
        log(cid, f"{nid}: queued {q['verb']} refused: {last_line(r)}")
    settle(cid, nid, m["queued_resume"], r.returncode, held, j, note)


def settle(cid, nid, claim, code, held, j, note=None):
    """Your command's fleet call returned `code`: what becomes of its claim. held: the node held its room before the
    claim; j: its record read before the call; note: the node's reason when the command did not get through."""
    note = note if code else None
    if code not in (0, 127):
        unclaim(cid, nid, claim, note)
    elif held:  # read the worker again, so the node never holds nothing between the claim and what it does now
        rec = load(cid)
        kind, read = own_fleet(rec["nodes"][nid], plan_node(rec, nid)["key"])
        unclaim(cid, nid, claim, note, read=read if kind == "ours" else None)
    elif code == 0 and stays_running(j):
        unclaim(cid, nid, claim)
    else:  # kept until the worker moves; with no answer, its wait starts now
        unclaim(cid, nid, claim, note, new={**claim, "open": False, **({"sent_at": now()} if code else {})})


def unclaim(cid, nid, claim, note=None, new=None, read=None):
    """Only while the entry is still this claim (admission's `why` and `open` do not make it another one): put `new`
    (or nothing) in its place, with `note`, then apply `read`, the node's record read just now."""
    def same(q):
        return q and all(q.get(k) == claim[k] for k in ("verb", "words", "moves", "sent_at"))

    def back(r):
        m = r["nodes"].get(nid)
        if not m or not same(m.get("queued_resume")):
            return False
        m.update(queued_resume=new, resume_note=note)
        if read is not None:
            key = plan_node(r, nid)["key"]
            read.setdefault("task_next", (read.get("task_state") or {}).get("next"))
            sync(r, {key: read}, now(), {p.get("key") for p in r["plan"]["nodes"]} - {key})
    update(cid, back)


def waited_on(rec, nid):
    return any(rec["nodes"].get(e["to"], {}).get("status") in ("PENDING", "READY", "BLOCKED-BY")
               for e in outgoing(rec["plan"], nid))


def poll_due(rec, nid, n, t):
    """Step 3: whether to read this node's PRs and question now through `fleet status KEY --json`."""
    if n["status"] == "RUNNING":
        # a worker at any other stage is not read; one at CI-WAIT with an unmerged PR is, for the row's ci word
        if n.get("stage") != "CI-WAIT" or (n.get("prs") and all(p.get("state") == "MERGED" for p in n["prs"])):
            return False
        return (n.get("polled_moves") != n.get("fleet_moves") or not n.get("prs_at")
                or t - float(n["prs_at"]) >= float(rec["settings"].get("pr_poll_seconds") or 120))
    elif n["status"] not in ("CI-WAIT", "WAITING", "DONE"):
        return False
    if n["status"] == "DONE" and plan_node(rec, nid).get("flow") == "plan":
        return False  # a plan has no PR, and its edges are met at DONE
    prs = n.get("prs") or []
    if n["status"] != "WAITING":
        if prs and all(p.get("state") == "MERGED" for p in prs):
            return False
        if (prs and n["status"] == "DONE" and all(p.get("state") in ("MERGED", "CLOSED") for p in prs)
                and not waited_on(rec, nid)):
            return False  # a DONE node is read on while a PR is open or a dependent still waits on it
    if n.get("polled_moves") != n.get("fleet_moves"):
        return True  # it moved since the last read: read it now
    return t - float(n.get("prs_at") or 0) >= float(rec["settings"].get("pr_poll_seconds") or 120)


def question_of(j, status):
    """(wait_kind, question path) from a `status KEY --json` object. A pr.md wait is one of an older version: `merge` at
    CI-WAIT, `gate-pr` before it."""
    ts = j.get("task_state") or {}
    if status not in ("WAITING", "CI-WAIT"):
        return None, None
    wl = (j.get("waiting_line") or "").splitlines()
    path = None
    if wl:
        parts = wl[0].split(None, 4)
        path = parts[4] if len(parts) == 5 else None
    if ts.get("status") == "WAITING-ON-JORGE" and Path(ts.get("waiting") or "").name == "pr.md":
        if ts.get("stage") == "CI-WAIT":
            return "merge", None
        return ("gate-pr", path) if status == "WAITING" else (None, None)
    return ("question", path) if path and status == "WAITING" else (None, None)


def left_over_due(rec, nid, n, t):
    """Whether to read the PRs of a node nothing more is done for, while a PR above holds its PR in one GitHub stack: what
    becomes of that PR decides whether the one above can merge."""
    if n["status"] not in ("SKIPPED", "BLOCKED-BY", "FAILED", "ABORTED") or not n.get("fleet_created") or not any(
            kind_of(e) == "code" and (rec["nodes"].get(e["to"]) or {}).get("linked") for e in outgoing(rec["plan"], nid)):
        return False
    return not n.get("prs_at") or (any(p.get("state") != "MERGED" for p in n.get("prs") or [])
                                   and t - float(n["prs_at"]) >= float(rec["settings"].get("pr_poll_seconds") or 120))


def polled_prs(j):
    """The PRs of a `status KEY --json` read, as a node keeps them."""
    return [{"url": p.get("url"), "state": p.get("state") or "?", "ci": p.get("ci") or "?",
             **{k: p[k] for k in ("merge", "review", "base", "head", "draft") if p.get(k)}}
            for p in j.get("pr_status") or [] if isinstance(p, dict)]


def read_prs(rec, t):
    """Step 3, outside the lock: fleet reads the PRs with gh."""
    cid = rec["id"]
    for nid, n in list(rec["nodes"].items()):
        full = poll_due(rec, nid, n, t)
        if not full and not left_over_due(rec, nid, n, t):
            continue
        j = fleet_one(plan_node(rec, nid)["key"])
        if j is None or not ours(n, j):
            continue

        def seen(r):
            m = r["nodes"].get(nid)
            if not m or m["status"] != n["status"]:
                return False
            if r["state"] in FINAL_STATES and m.get("prs") and (not polled_prs(j) or any("?" in (p["state"], p["ci"]) for p in polled_prs(j))):
                return False  # no tick follows that would read it again: the last good look stands, with its time
            if full:
                return apply_poll(r, nid, j, now())
            m.update(prs=polled_prs(j) or m.get("prs") or [], prs_at=now(),
                     branch=(j.get("task_state") or {}).get("task_branch") or m.get("branch"))
        rec = update(cid, seen) or rec
    return rec


def read_again(rec):
    """The PRs and the stacks of an ended campaign, read again for `status ID`: its supervisor is gone, and its merge requests
    outlive it."""
    if rec["state"] in ("DONE", "PARTIAL"):
        look_at_stacks(read_prs(rec, now()))


def apply_poll(rec, nid, j, t):
    """What a `status KEY --json` read says of the node's PRs and wait; nothing when it shows another move than the
    one applied, which says nothing of this wait."""
    n = rec["nodes"][nid]
    if int(j.get("moves") or 0) != int(n.get("fleet_moves") or 0):
        return False
    n["prs"] = polled_prs(j)
    n["prs_at"] = t
    n["polled_moves"] = n.get("fleet_moves")
    n["task"] = j.get("task") or n.get("task")
    n["task_dir"] = j.get("task_dir") or n.get("task_dir")
    st = j.get("task_state") or {}
    if st:
        n["branch"], n["below"] = st.get("task_branch"), [x["branch"] for x in st.get("below") or [] if x.get("url") != "-"]
    n["stage"] = st.get("stage") or n.get("stage")
    n["next"] = (j.get("task_state") or {}).get("next") or None
    if j.get("usd") is None and j.get("runs") is not None:
        read_cost(rec["id"], nid, n, j)
    n["wait_kind"], n["question"] = question_of(j, n["status"])


def request_text(rec, nid):
    """The node's request, its decisions, a note per dependency it does not stack on (section 4.4), and a note per
    PR of its own that was closed without a merge before a retry started it fresh."""
    p = plan_node(rec, nid)
    text = p["request"].strip()
    for d in p.get("decided") or []:
        d = d.strip()
        if d:
            text += f" Decided: {d}" + ("" if d.endswith((".", "!", "?")) else ".")
    for e in incoming(rec["plan"], nid):
        dep = rec["nodes"].get(e["from"]) or {}
        if stacks_on(rec, e) or dep.get("status") == "SKIPPED":
            continue
        dk = plan_node(rec, e["from"]).get("key") or e["from"]
        ref = next((x["url"] for x in dep.get("prs") or [] if x.get("url")), None) or dep.get("task") or dk
        text += f" Campaign {rec['id']} note: this comes after {dk} ({ref})."
    if (rec["nodes"].get(nid) or {}).get("landed_ok"):
        text += (f" {tempo_procs.LANDED_OK}: this ticket has merged work and Jorge wants it run all the same: build only what "
                 f"the merged work left out.")
    for url in (rec["nodes"].get(nid) or {}).get("closed_prs") or []:
        text += (f" Campaign {rec['id']} note: an earlier PR for this, {url}, was closed without a merge; read its "
                 f"comments for why before you start.")
    for url in (rec["nodes"].get(nid) or {}).get("stale_prs") or []:
        text += (f" Campaign {rec['id']} note: an earlier PR for this, {url}, conflicts with its base. It is yours to "
                 f"replace, not a duplicate: redo the change on the current base, using that PR as reference, and "
                 f"close it once yours is open.")
    return text


def stacks_on(rec, e):
    """Whether the edge starts its node with `--stack-on` the dependency: the worker's base is then picked from its branch
    (tempo_base.py pick). Not a SKIPPED dependency, nor a DONE one with no PR (fleet would queue the node for ever: its
    --after takes a DONE dependency only with a PR). When every PR it needs has merged, the base holds it all, unless one
    merged into the branch of a PR below it. While one is open, the merged ones are named too: that branch may lack them."""
    def dep(x):
        return rec["nodes"].get(x["from"]) or {}

    def usable(x):
        return kind_of(x) != "order" and dep(x).get("status") != "SKIPPED" and plan_node(rec, x["from"]).get("flow") != "plan" \
            and not (dep(x).get("status") == "DONE" and not dep(x).get("prs"))

    def waiting(x):
        prs = dep(x).get("prs") or []
        return kind_of(x) == "code" and usable(x) and not (
            prs and all(p.get("state") == "MERGED" for p in prs) and not stuck_in(rec, dep(x)))
    return usable(e) and any(waiting(x) for x in incoming(rec["plan"], e["to"]))


def start_argv(rec, nid):
    p = plan_node(rec, nid)
    argv = ["start", p["key"], "--repo", rec["repo"], "--flow", p["flow"], "--lane", p["lane"]]
    for e in incoming(rec["plan"], nid):
        if stacks_on(rec, e):
            argv += ["--stack-on", plan_node(rec, e["from"]).get("key") or e["from"]]
    if rec["plan"].get("backend"):
        argv += ["--backend", rec["plan"]["backend"]]
    return argv + ["--", request_text(rec, nid)]


def start_node(cid, nid, why="", fl=None):
    """Take the node (STARTING under the lock, only while READY and the campaign RUNNING, and, with admission's
    fleet list `fl`, only while there is still room), then `fleet start`.
    Returns True when fleet took it."""
    t = now()
    taken = {}
    sessions = None if fl is None else session_list(load(cid), fl)

    def take(rec):
        n = rec["nodes"].get(nid)
        if not n or n["status"] != "READY" or rec["state"] != "RUNNING" or replanning(rec):
            return False
        if fl is not None and not has_room(rec, nid, fl, sessions)[0]:
            return False  # your resume took the room since admission picked this node
        # a READY node read before a dependency changed (an automatic retry's fresh start comes straight here):
        # never start it onto a dependency that failed meanwhile; it waits, and propagate blocks it if need be
        unmet = [w for ok, w in (edge_met(rec, e) for e in incoming(rec["plan"], nid)) if not ok]
        if unmet:
            n.update(status="PENDING", reason=unmet[0])
            return None
        n.update(status="STARTING", started_at=t, fleet_created=None, reason=why or "starting", ended_at=None,
                 prs=[], prs_at=None, polled_moves=None, question=None, wait_kind=None, retry_moves=None,
                 retry_queued=None, retry_reason=None)
        clear_queued(n)
        taken["argv"] = start_argv(rec, nid)

    update(cid, take)
    if not taken:
        return False
    r = fleet(*taken["argv"])
    if r.returncode == 0:
        log(cid, f"{nid}: fleet start ok" + (f" ({why})" if why else ""))
        return True
    why = f"fleet start refused: {last_line(r)}"
    log(cid, f"{nid}: {why}")
    # a start that failed late (a timeout, a launch error) may have saved its record: adopt it now, while the node
    # is still STARTING, since once FAILED no record under the key is taken as its own (ours)
    # a refusal because the key is already in the fleet proves that record is someone else's: never adopt it
    clash = "is already in the fleet" in ((r.stderr or "") + (r.stdout or ""))
    known, j = (True, None) if clash else fleet_read(taken["argv"][1])

    def refused(rec):
        n = rec["nodes"][nid]
        if n["status"] != "STARTING" or n.get("started_at") != t or n.get("fleet_created"):
            return False
        if j is not None and ours(n, j):
            n.update(fleet_created=j.get("created"), reason=f"{why}; its worker is in the fleet: followed")
        elif not known:  # it may run: nothing is started over its key, and `sync` adopts it or finds the start lost
            n.update(reason=f"{why}; fleet could not be read: waiting to see its worker")
        else:
            n.update(status="FAILED", reason=why, ended_at=now())
            n.pop("stop_ended", None)  # this failure is the node's own, not a `stop`'s end
    update(cid, refused)
    return False


def retry_due(rec, n):
    """A FAILED node with automatic retries left: admission runs it again (step 8), like a READY node."""
    return (n["status"] == "FAILED" and n.get("retries", 0) < max_retries(rec) and not n.get("queued_resume")
            and not failed_without_folder(n) and not failed_landed(n))


def run_again(cid, nid, why, count=True, reset=False, auto=False, queued=False, fl=None, rebuild=False):
    """Retry a node (section 4.4): fleet resume of its ended record, else (no record, or a PR of its own closed
    without a merge) a fresh start through admission (READY).
    The node is claimed under the lock first (STARTING, or READY for a fresh start), only while its status is the
    one read here, so two callers (the supervisor and `retry`) never both run it. reset: the retry count starts
    over in that same write. auto (admission's automatic retry): the claim also needs the campaign RUNNING, so a
    pause or cap that came in while this read fleet holds it. queued (admission's run of your queued retry): the claim
    also needs the node still READY and queued, so a skip that came in since admission read it holds. Returns the node's new status, or None when another
    caller took it first or the claim was held."""
    rec = must_load(cid)
    n = rec["nodes"][nid]
    seen = (n["status"], n.get("moves"))
    key = plan_node(rec, nid)["key"]
    known, old = fleet_read(key)
    unread = f"fleet could not be read for {key}"
    if not known:  # not known to be gone: claim nothing, so no worker is started over it
        if not auto:
            raise Refused(f"{unread}; nothing sent")
        log(cid, f"{nid}: {why}: {unread}")

        def wait(rec):
            m = rec["nodes"].get(nid)
            if not m or m["status"] != "READY":
                return False
            m["reason"] = f"waits: {unread}"
        update(cid, wait)
        return None
    foreign = old is not None and not ours(n, old)  # the key now names a worker this node did not start
    if foreign:
        old = None
    reason = n.get("retry_reason") or n.get("reason") or n.get("fleet_reason") or "it failed"
    # a closed PR is redone from a fresh start, never resumed: a resumed task that ended DONE says it is done and
    # stops, and its closed PR cannot be reopened by the flow (the orchestrator's advice is a new task). The new
    # worker is told of the closed PR (request_text)
    stopped = n.get("retry_reason") == STOPPED_NOTE
    # after a stop nothing read the PRs: one closed meanwhile is only in fleet's read
    seen_prs = (n.get("prs") or []) + [p for p in (stopped and old and old.get("pr_status")) or []
                                       if isinstance(p, dict)]
    closed = list(dict.fromkeys(p["url"] for p in seen_prs if p.get("state") == "CLOSED" and p.get("url")))
    resume = old is not None and old.get("status") in FLEET_ENDED and not closed and not rebuild
    stale = [p["url"] for p in n.get("prs") or [] if p.get("state") == "OPEN" and p.get("url")] if rebuild else []
    moves = int(old.get("moves") or 0) if old is not None else None
    # the dollars spent so far: the record's, else (the record is gone) the last ones read from it
    prior = n.get("usd")
    if old:
        try:
            prior = fleet_usd(old)
        except tempo_state.StoreError as e:
            log(cid, f"{nid}: the cost of {key} cannot be read, so its last one is kept: {e}")
    got = {}

    spent = []

    def forget_spent():  # after the write: the cost record has a write of its own
        if spent:
            tempo_usage.forget_worker_usd(key)
            spent.clear()

    def fresh(m):
        if not foreign:  # `prior` holds its sum; the new worker starts at 0. A foreign worker's record is its own
            spent.append(1)
        if closed:
            m["closed_prs"] = list(dict.fromkeys((m.get("closed_prs") or []) + closed))
        if stale:
            m.update(stale_prs=stale, conflicts=None)
        m.update(status="READY", reason=f"{why}: starts fresh", started_at=None, fleet_created=None, ended_at=None,
                 prs=[], prs_at=None, polled_moves=None, question=None, wait_kind=None, blocked_by=None, usd=None,
                 usd_unknown=None, retry_moves=None, usd_prior=round(float(m.get("usd_prior") or 0) + (prior or 0), 2))

    sessions = None if fl is None else session_list(rec, fl)

    def claim(rec):
        m = rec["nodes"].get(nid)
        if (not m or (m["status"], m.get("moves")) != seen or rec["state"] == "STOPPED" or replanning(rec)
                or on_its_way(m, m.get("fleet_moves") if moves is None else moves)):
            return False
        if rebuild and built_on(rec, nid):
            return False
        if fl is not None and not has_room(rec, nid, fl, sessions)[0]:
            return False
        if auto and rec["state"] != "RUNNING":
            return False
        if queued and (m["status"] != "READY" or m.get("retry_queued") != "resume"):
            return False
        if reset:
            m["retries"] = 0
        if count:
            m["retries"] = m.get("retries", 0) + 1
        m.update(retry_queued=None, retry_reason=None)
        clear_queued(m)
        # the PRs it had (a closed one, a green one before it failed) are read again once it parks: until then
        # no edge counts them and no closed-pr need shows for a node at work
        if resume:
            m.update(status="STARTING", reason=why, retry_moves=moves, retry_at=now(), ended_at=None,
                     question=None, wait_kind=None, blocked_by=None, prs=[], prs_at=None, polled_moves=None)
        elif old is not None and old.get("status") not in FLEET_ENDED:
            # its worker runs again already (resumed through fleet): the next tick follows it
            m.update(status="STARTING", reason=why, retry_moves=None, ended_at=None, blocked_by=None, prs=[],
                     prs_at=None, polled_moves=None)
        else:
            fresh(m)
        got["status"] = m["status"]
    update(cid, claim)
    forget_spent()
    if not got:
        log(cid, f"{nid}: {why}: held, or another caller took it first")
        return None
    if not resume:
        return got["status"]
    words = ("The campaign was stopped and runs again. Continue the task." if stopped else
             f"The campaign retries this task after it failed: {reason}. Find what failed and continue.")
    r = fleet("resume", key, "--", RETRY_NOTE + words)
    if r.returncode == 0:
        log(cid, f"{nid}: {why}: fleet resume")
        return "STARTING"
    # a worker that failed with no task folder may still have its session open: no refusal starts a second one
    keep = old.get("reason") if failed_without_folder(old) else None
    log(cid, f"{nid}: fleet resume refused ({last_line(r)})" + ("" if keep else "; a fresh start"))
    known, now_rec = fleet_read(key)
    if not known:  # the claim stays (STARTING): `sync` reads the record later
        log(cid, f"{nid}: fleet could not be read for {key} after the refusal")
        if auto:
            return None
        revive(cid)  # a supervisor must run to read it
        raise Refused(f"fleet resume was sent for {key} and could not be confirmed (fleet could not be read)")
    mine = now_rec is not None and ours(n, now_rec)
    live = mine and now_rec.get("status") not in FLEET_ENDED
    # not sent: the record is gone or another worker's, or still shows the same end (one that moved is `sync`'s)
    unsent = bool(keep) and (not mine or (now_rec.get("status") == "FAILED" and int(now_rec.get("moves") or 0) == moves))
    note = None
    if unsent:
        keep = (now_rec.get("reason") if mine else None) or keep
        note = (f"{keep}; your retry was not sent: {last_line(r)}. Answer the dialog or run /tempo:fleet stop {key}, "
                f"then retry")

    def back(rec):
        m = rec["nodes"].get(nid)
        if not m or m["status"] != "STARTING" or m.get("retry_moves") != moves:
            return False  # a stop, skip or sync came in meanwhile
        if unsent:
            m.update(status="FAILED", reason=keep, retry_moves=None, retry_queued=None, retry_reason=None,
                     ended_at=now(), resume_note=note)
            m.pop("stop_ended", None)  # this failure is the node's own, not a `stop`'s end
        elif live or keep:  # it moved: follow that run, never start the key over it
            m["retry_moves"] = None
        else:
            fresh(m)
    rec = update(cid, back)
    forget_spent()
    if note and not auto:
        raise Refused(note)
    return rec["nodes"][nid]["status"] if rec and nid in rec["nodes"] else None


def ended_by_stop(n):
    """`stop` ended this node, so `resume ID` runs it again. One that ended before the stop, or was skipped, stays."""
    return n["status"] in ("ABORTED", "FAILED") and bool(n.get("stop_ended") or n.get("reason") in STOP_ENDS)


def unlanded(n, r):
    """The node is STARTING on a fleet resume or retry that its record `r` never took: it still shows the old end that
    was to be replaced, as `sync` reads it. That end is not the node's own."""
    return (n["status"] == "STARTING" and n.get("retry_moves") is not None
            and int(r.get("moves") or 0) == n["retry_moves"] and fleet_shown(r) in ("ABORTED", "FAILED")
            and not failed_without_folder(r))


def mark_ending(rec, recs):
    """Mark each node whose worker `stop` sets out to end, before it ends any, so a stop that fails or dies half way
    leaves them for `resume ID`. recs: the fleet list, None when unreadable (then every such node is marked).
    Returns the ids marked now that had no mark."""
    by_key = {r.get("key"): r for r in recs or []}
    new = []
    for nid, n in rec["nodes"].items():
        r = by_key.get(plan_node(rec, nid)["key"])
        if may_run(n) and not (r is not None and ours(n, r) and fleet_shown(r) in FLEET_ENDED and not unlanded(n, r)):
            if not n.get("stop_ended"):
                new.append(nid)
            n["stop_ended"] = True
    return new


def queue_stopped(rec, reads):
    """Put each node `stop` ended back in the queue, for a fleet resume of its own record (`run_again` starts it
    fresh when there is none), and drop every mark. reads: `own_fleet` of each marked node that may still run, which
    is queued only when its worker has ended or is gone; else it is followed. Returns the queued ids."""
    queued = []
    for nid, n in rec["nodes"].items():
        kind, j = reads.get(nid, (None, None))
        if n["status"] == "DONE":
            queue = False
        elif kind and may_run(n):
            queue = kind == "none" or (fleet_shown(j) in ("ABORTED", "FAILED")
                                       and not on_its_way(n, int(j.get("moves") or 0)))
        else:
            queue = ended_by_stop(n)
        n.pop("stop_ended", None)
        if not queue:
            continue
        queued.append(nid)
        if kind == "ours":
            n["fleet_created"] = j.get("created")
        clear_queued(n)
        n.update(status="READY", retry_queued="resume", retry_reason=STOPPED_NOTE, reason=STOPPED_NOTE, retries=0,
                 retry_moves=None, ended_at=None, blocked_by=None, question=None, wait_kind=None, polled_moves=None,
                 pause=None)
        if not any(p.get("state") == "CLOSED" for p in n.get("prs") or []):  # `run_again` reads a closed one
            n.update(prs=[], prs_at=None)
    return queued


def propagate(rec):
    """Step 5: every not-started transitive dependent of a final FAILED or ABORTED node, or of one whose PR was closed
    without a merge, becomes BLOCKED-BY the nearest one; a BLOCKED-BY node whose blocker is neither any more goes back to
    PENDING."""
    plan = rec["plan"]
    for nid, n in rec["nodes"].items():
        blocker = rec["nodes"].get(n.get("blocked_by")) or {"status": "?"}
        if n["status"] == "BLOCKED-BY" and not failed_final(rec, blocker) and not closed_pr(blocker):
            n.update(status="PENDING", blocked_by=None, reason="")
    frontier = [i for i in node_ids(plan) if failed_final(rec, rec["nodes"][i]) or closed_pr(rec["nodes"][i])]
    src = {i: i for i in frontier}
    while frontier:
        nxt = []
        for i in frontier:
            for e in outgoing(plan, i):
                m = rec["nodes"][e["to"]]
                if e["to"] in src or m["status"] not in ("PENDING", "READY", "BLOCKED-BY"):
                    continue
                src[e["to"]] = src[i]
                cause = rec["nodes"][src[i]]
                m.update(status="BLOCKED-BY", blocked_by=src[i], reason=f"{src[i]} {cause['status']}" if failed_final(rec, cause)
                         else f"{src[i]}: its PR {closed_pr(cause)} was closed without a merge")
                nxt.append(e["to"])
        frontier = nxt


def readiness(rec):
    """Step 6: PENDING <-> READY from the incoming edges; a PENDING node's reason names its first unmet edge."""
    for nid, n in rec["nodes"].items():
        if n["status"] not in ("PENDING", "READY"):
            continue
        unmet = [why for ok, why in (edge_met(rec, e) for e in incoming(rec["plan"], nid)) if not ok]
        if unmet:
            n.update(status="PENDING", reason=unmet[0])
        elif n["status"] == "PENDING":
            n.update(status="READY", reason="")


def total_usd(rec):
    vals = [float(n.get("usd_prior") or 0) + float(n.get("usd") or 0) for n in rec["nodes"].values()
            if n.get("usd") is not None or n.get("usd_prior")]
    return round(sum(vals), 2) if vals else None


def usage_stalled(n):
    """Fleet gave up waiting out a usage limit for this node's worker (it STALLED with a `usage limit` reason)."""
    return n["status"] == "STALLED" and str(n.get("fleet_reason") or "").lower().startswith("usage limit")


def cap_reason(rec, t):
    """Step 7: why the campaign is over a cap, else None."""
    s = rec["settings"]
    if s.get("max_hours") is not None and (t - rec["started"]) / 3600 >= float(s["max_hours"]):
        return f"cap: max_hours {s['max_hours']:g} reached ({(t - rec['started']) / 3600:.1f} h)"
    usd = total_usd(rec)
    if s.get("max_usd") is not None and usd is not None and usd >= float(s["max_usd"]):
        return f"cap: max_usd {s['max_usd']:g} reached (${usd:.2f})"
    return None


# ---------------------------------------------------------------- usage limits (section 4.12)

def when(t, ref=None):
    """A reset time: HH:MM within the next 20 hours, else the weekday too."""
    ref = now() if ref is None else ref
    x = dt.datetime.fromtimestamp(t).astimezone()
    return x.strftime("%H:%M") if t - ref < 20 * 3600 else x.strftime("%a %d %b %H:%M")


def thresholds(s):
    """{window: percent} from campaign.usage_max_pct: one number for both windows, one per window, or null (off)."""
    v = s.get("usage_max_pct")
    if v is None:
        return {}
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return {w: float(v) for w in WINDOWS}
    return {w: float(v[w]) for w in WINDOWS if isinstance(v, dict) and v.get(w) is not None}


def usage_now(s, t):
    """The account's usage as the campaign reads it (tempo_usage.readings: the workers' status lines, headless
    rate-limit events, the status line's own cache), per window {"used_pct", "resets_at", "at", "source", "fresh"}
    or None, and "state": fresh (a window read within usage_stale_minutes), stale (only older readings: the use
    now is unknown, so admission starts one node at a time) or none (no reading at all: no usage rule). A window
    whose reset passed counts as 0%."""
    try:
        got = tempo_usage.readings()
    except tempo_state.StoreError:  # cannot tell is not "no reading": nothing starts in this tick
        return {"state": "unreadable", **{w: None for w in WINDOWS}}
    except Exception:  # an unreadable file is no reading
        got = {}
    stale = float(s.get("usage_stale_minutes") or DEFAULTS["usage_stale_minutes"]) * 60
    out = {"state": "none"}
    for w in WINDOWS:
        x = got.get(w)
        if not x:
            out[w] = None
            continue
        x = dict(x)
        if x.get("resets_at") and x["resets_at"] <= t:
            x["used_pct"] = 0.0
        x["fresh"] = t - float(x["at"]) <= stale
        out[w] = x
    present = [out[w] for w in WINDOWS if out[w]]
    if present:
        out["state"] = "fresh" if any(x["fresh"] for x in present) else "stale"
    return out


def stalled_reset(n, use):
    """When the usage limit a worker gave up on resets: fleet's limit_reset_at, else the reset of a window read at
    100%, else STALLED_RESET_S after it stalled."""
    if n.get("limit_reset"):
        return float(n["limit_reset"])
    full = [x["resets_at"] for w in WINDOWS for x in [use.get(w)]
            if x and x.get("resets_at") and float(x["resets_at"]) > float(n.get("stalled_at") or 0)
            and float(x.get("used_pct") or 0) >= 100]
    if full:
        return max(full) + 60
    return float(n.get("stalled_at") or now()) + STALLED_RESET_S


def limit_waits_left(rec, n):
    return int(n.get("limit_waits") or 0) < int(rec["settings"].get("limit_max_waits", DEFAULTS["limit_max_waits"]))


def limit_claimed(n):
    """The campaign claimed this stall's resume (limit_resume_moves is this fleet_moves) and fleet has not moved
    the worker since: its `fleet resume` runs now, or was cut off (the supervisor died between the two)."""
    return n.get("limit_resume_moves") is not None and n["limit_resume_moves"] == n.get("fleet_moves")


def limit_refused(n):
    """What fleet answered when it refused to resume this stall ({"moves", "at", "n", "why"}), else None."""
    x = n.get("limit_refused") or {}
    return x if x.get("moves") is not None and x["moves"] == n.get("fleet_moves") else None


def campaign_resumes(rec, n):
    """The campaign itself resumes this node at its usage limit's reset: fleet gave up on it, and a claim is
    pending, or it has waits left and fleet did not refuse its resume LIMIT_REFUSALS times."""
    if not usage_stalled(n):
        return False
    if n.get("pause") and not paused_here(n, rec["id"]):
        return False  # paused by you (or another campaign) since: it waits for that owner
    if limit_claimed(n):
        return True
    ref = limit_refused(n)
    if ref and int(ref.get("n") or 0) >= LIMIT_REFUSALS:
        return False
    return limit_waits_left(rec, n)


def usage_limits(rec, use, t):
    """The limits the usage readings give (source `usage`): each window at or above its threshold."""
    cands, thr = [], thresholds(rec["settings"])
    for w in WINDOWS:
        x = use.get(w)
        # an old reading still counts here: a window's use only grows until its reset, so a reading at or above
        # the threshold holds until that reset, however old it is (staleness matters to admission only)
        if (x and w in thr and float(x.get("used_pct") or 0) >= thr[w]
                and float(x.get("resets_at") or 0) > t):
            cands.append({"window": w, "used_pct": x["used_pct"], "resets_at": float(x["resets_at"]),
                          "source": "usage", "reason": f"usage {w} {x['used_pct']:g}% (max {thr[w]:g}); "
                                                       f"resumes at {when(x['resets_at'], t)}"})
    return cands


def limit_of(rec, fl, use, t):
    """Step 7b: (the usage limit the campaign waits out, else None; the usage-stalled nodes to resume now).
    The limit is {"window", "used_pct", "resets_at", "reason", "source"}; the one that resets last wins:
    - source fleet: a fleet worker waits out the account's limit (status LIMIT, limit_until ahead)
    - source usage: a reading of a window at or above campaign.usage_max_pct, its reset ahead (of any age: use
      only grows within a window)
    - source gave-up: fleet gave up on a node's worker (STALLED, `usage limit` reason) and its reset is ahead; the
      campaign resumes it at the reset, up to campaign.limit_max_waits times. A claimed resume that fleet never
      took (START_LOST_S on, the worker not moved) is due again; one fleet refused is due LIMIT_RETRY_S later."""
    cands = []
    lim = [float(r.get("limit_until") or 0) for r in fl if r.get("status") == "LIMIT"]
    lim = [x for x in lim if x > t]
    if lim:
        cands.append({"window": "account", "used_pct": None, "resets_at": max(lim), "source": "fleet",
                      "reason": f"account usage limit: fleet workers wait for the reset at {when(max(lim), t)}"})
    cands += usage_limits(rec, use, t)
    due = []
    mx = int(rec["settings"].get("limit_max_waits", DEFAULTS["limit_max_waits"]))
    for nid in node_ids(rec["plan"]):
        n = rec["nodes"][nid]
        if not campaign_resumes(rec, n):
            continue
        if limit_claimed(n):
            # resumed already, fleet has not moved it yet; a claim this old never reached fleet: claim it again
            if t - float(n.get("limit_resume_at") or 0) >= START_LOST_S:
                due.append(nid)
            continue
        ref = limit_refused(n)
        if ref:  # fleet refused its resume: try again a little later; no limit holds the campaign meanwhile
            if t >= float(ref.get("at") or 0) + LIMIT_RETRY_S:
                due.append(nid)
            continue
        at = stalled_reset(n, use)
        if at > t:
            k = int(n.get("limit_waits") or 0) + 1
            cands.append({"window": "account", "used_pct": None, "resets_at": at, "source": "gave-up",
                          "reason": f"usage limit: fleet gave up on {nid}; the campaign resumes it at {when(at, t)} "
                                    f"(wait {k} of {mx})"})
        else:
            due.append(nid)
    if not cands:
        return None, due
    return max(cands, key=lambda c: c["resets_at"]), due


def resume_stalled(cid, nid, fl, due):
    """Resume a worker fleet gave up on, once its usage limit reset: `fleet resume KEY`. The wait is counted and the
    claim written (limit_resume_moves, limit_resume_at) under the lock first, only while the node is still that
    stall and the campaign RUNNING or LIMIT, so two ticks never resume it twice for one stall. A claim that fleet
    never took (the supervisor died before its `fleet resume`) is taken again after START_LOST_S, its wait not
    counted twice. None is sent without a free slot in `fl` (`due`: the stalls still to resume, which take none), nor
    to a node with your queued command: admission sends that. A refused resume counts no wait: it is tried again LIMIT_RETRY_S later, and after
    LIMIT_REFUSALS refusals the node is a `stalled` need that names fleet's answer."""
    rec = load(cid)
    n = rec["nodes"][nid]
    seen = n.get("fleet_moves")
    mx = int(rec["settings"].get("limit_max_waits", DEFAULTS["limit_max_waits"]))
    got = {}
    sessions = session_list(rec, fl)

    def claim(r):
        m = r["nodes"].get(nid)
        if (not m or m.get("fleet_moves") != seen or not campaign_resumes(r, m) or m.get("queued_resume")
                or r["state"] not in ("RUNNING", "LIMIT") or replanning(r)):
            return False
        t = now()
        if limit_claimed(m):
            if t - float(m.get("limit_resume_at") or 0) < START_LOST_S:
                return False  # another caller's resume runs now
            k = max(1, int(m.get("limit_waits") or 0))  # the lost claim counted this wait already
        else:
            ref = limit_refused(m)
            if ref and t < float(ref.get("at") or 0) + LIMIT_RETRY_S:
                return False
            k = int(m.get("limit_waits") or 0) + 1
        full = no_slot(r, fl, skip=due, sessions=sessions)
        if full:
            m["reason"] = full  # written: the node says what holds its resume back
            return
        m.update(limit_waits=k, limit_resume_moves=seen, limit_resume_at=t,
                 reason=f"usage limit reset: the campaign resumes it (wait {k} of {mx})")
        got["k"] = k
    update(cid, claim)
    if not got:
        return False
    key = plan_node(rec, nid)["key"]
    r = fleet("resume", key, "--by", campaign_owner(cid))
    if r.returncode in (0, 127):  # it runs, or may (timed out or crashed): its slot is taken for this tick
        fl.append({"key": key, "status": "RUNNING"})
    if r.returncode == 0:
        log(cid, f"{nid}: usage limit reset: fleet resume (wait {got['k']} of {mx})")
        return True
    said = last_line(r)
    why = f"usage limit reset; fleet resume refused: {said}"
    log(cid, f"{nid}: {why}")

    def back(x):
        m = x["nodes"].get(nid)
        if not m or m.get("limit_resume_moves") != seen or m.get("fleet_moves") != seen:
            return False
        ref = limit_refused(m) or {}
        m.update(limit_resume_moves=None, limit_resume_at=None, limit_waits=got["k"] - 1, reason=why,
                 limit_refused={"moves": seen, "at": now(), "n": int(ref.get("n") or 0) + 1, "why": said})
    update(cid, back)
    return r.returncode == 127


def campaign_owner(cid):
    return f"campaign:{cid}"


def paused_here(n, cid):
    """The node's pause is this campaign's (not yours, not another's)."""
    return (n.get("pause") or {}).get("by") == campaign_owner(cid)


def resume_refused(n):
    """What fleet answered when it refused to resume this pause ({"pause", "at", "n", "why"}), else None."""
    x = n.get("pause_refused") or {}
    return x if n.get("pause") and x.get("pause") == n["pause"].get("at") else None


def pause_given_up(n):
    """Fleet refused to resume the node's pause LIMIT_REFUSALS times: the campaign stopped trying."""
    x = resume_refused(n)
    return bool(x) and int(x.get("n") or 0) >= LIMIT_REFUSALS


def pause_running(cid, by_key, pressure=False):
    """At a usage window's LIMIT, ask fleet to pause each node at work, once per LIMIT: a node you resumed is left
    running until the next one. A failed call is tried again next tick. `pressure`: the same for critical swap,
    heavy and QA nodes only (parking stops a task's services)."""
    rec = load(cid)
    since = (rec.get("pressure" if pressure else "limit") or {}).get("since")
    mark, why = ("swap_since", "critical swap") if pressure else ("pause_since", "usage limit")
    for nid, n in rec["nodes"].items():
        r = by_key.get(plan_node(rec, nid).get("key"))
        if n["status"] in NOT_STARTED or r is None or not ours(n, r):
            continue
        if pressure:
            stage = fleet_stage(r) or n.get("stage")
            if not (plan_node(rec, nid).get("heavy") or stage in ("QA", "JOINT-QA")):
                continue
        status = n["status"]
        if status == "ORPHANED":
            if orphan_gone(n):
                continue
            status = orphan_status(n)
        pause = n.get("pause")
        if status == "PAUSED" and paused_here(n, cid) and n.get("pause_refused"):
            update(cid, lambda x: x["nodes"][nid].update(pause_refused=None))  # a new LIMIT: count refusals anew
        if status not in PAUSABLE:
            continue
        if pause:
            if n.get(mark) != since or n.get("pause_refused"):
                extra = {"swap_paused": True} if pressure and paused_here(n, cid) else {}
                update(cid, lambda x: x["nodes"][nid].update({mark: since, "pause_refused": None, **extra}))
            continue
        if n.get(mark) == since:
            continue  # you resumed it
        got = fleet("pause", plan_node(rec, nid)["key"], "--by", campaign_owner(cid))
        if got.returncode != 0:
            log(cid, f"{nid}: fleet pause refused: {last_line(got)}")
            continue
        log(cid, f"{nid}: {why}: fleet pause")
        extra = {"swap_paused": True} if pressure else {}  # `sync` clears it once the pause is gone
        update(cid, lambda x: x["nodes"][nid].update({mark: since, **extra}))


def plan_done(rec, nid):
    """A plan node whose plan is written: nothing of it is at work, whatever its worker does."""
    return rec["nodes"][nid]["status"] == "DONE" and plan_node(rec, nid).get("flow") == "plan"


def lift_pause(cid, rec, nid, why):
    """One `fleet resume --by` of the node's campaign pause, else it is left: a refused one is tried again
    LIMIT_RETRY_S later, LIMIT_REFUSALS times. Returns whether it was sent."""
    n = rec["nodes"][nid]
    ref = resume_refused(n)
    if ref and (pause_given_up(n) or now() < float(ref.get("at") or 0) + LIMIT_RETRY_S):
        return False
    r = fleet("resume", plan_node(rec, nid)["key"], "--by", campaign_owner(cid))
    if r.returncode == 0:
        log(cid, f"{nid}: {why}: fleet resume")
        update(cid, lambda x: x["nodes"][nid].update(pause_refused=None))  # `sync` reads the pause again
        return True
    said = last_line(r)
    log(cid, f"{nid}: fleet resume refused: {said}")
    note = {"pause": n["pause"].get("at"), "at": now(), "n": int((ref or {}).get("n") or 0) + 1, "why": said}
    update(cid, lambda x: x["nodes"][nid].update(pause_refused=note))
    return False


def lift_plan_pauses(cid):
    """A plan finished before its worker parked leaves nothing to stop: withdraw this campaign's pause at once, in
    any state, so a later build of the plan never parks for a limit that is over."""
    rec = load(cid)
    return sum(lift_pause(cid, rec, nid, "its plan is written") for nid, n in rec["nodes"].items()
               if plan_done(rec, nid) and paused_here(n, cid))


def resume_paused(cid):
    """With no limit and no critical swap left, resume every node this campaign paused, whatever its status. Fleet
    clears the pause in the write that resumes it, so nothing is claimed and nothing is sent twice. Nodes paused
    for swap come back one a tick, so they do not all start their services at once. Returns how many were sent."""
    sent, swapped = 0, 0
    for nid in list(load(cid)["nodes"]):
        rec = load(cid)  # read again before each: your `pause ID` may land between two resumes
        if rec["state"] not in ("RUNNING", "CAPPED") or rec.get("limit") or rec.get("pressure"):
            break
        n = rec["nodes"].get(nid)
        if (not n or n["status"] in NOT_STARTED or not paused_here(n, cid)
                or campaign_resumes(rec, n)):  # the last: resume_stalled's
            continue
        if not n.get("swap_paused"):
            sent += lift_pause(cid, rec, nid, "usage limit reset")
        elif not swapped and lift_pause(cid, rec, nid, "swap is down"):
            swapped, sent = 1, sent + 1
            update(cid, lambda x: x["nodes"][nid].update(swap_paused=None))
    return sent


def order_ready(rec, t):
    """The nodes admission may start, in start order: those with your queued resume or answer, then READY ones and FAILED
    ones with a retry due."""
    plan = rec["plan"]
    est = rec.get("est") or {}
    down = downstream(plan, lambda i: remaining(rec, i, t))
    crit = set(remaining_path(rec, t)[1])
    idx = {i: k for k, i in enumerate(node_ids(plan))}
    ready = [i for i in node_ids(plan) if rec["nodes"][i]["status"] == "READY" or retry_due(rec, rec["nodes"][i])
             or queued_due(rec["nodes"][i])]
    return sorted(ready, key=lambda i: (not queued_due(rec["nodes"][i]), -int(plan_node(rec, i).get("priority") or 0), i not in crit,
                                        -down.get(i, est.get(i, 0)), idx[i]))


USAGE_UNREADABLE = "the usage readings cannot be read; nothing starts"


def unknown_usage(rec, use, t):
    """Whether admission starts one node at a time for want of a fresh usage reading. Never with the usage rules
    off (campaign.usage_max_pct null). And only for hold_max_minutes after the readings went stale while the
    campaign ran (`stale_since`): a fresh one would have come by then if one could (a headless worker has no
    status line, and its events may carry no use), so the campaign goes on without it; a fleet worker still waits
    out a real limit."""
    if use.get("state") != "stale" or not thresholds(rec["settings"]):
        return False
    mx = int(rec["settings"].get("hold_max_minutes") or 0)
    since = rec.get("stale_since")
    return not (mx > 0 and since is not None and t - float(since) >= mx * 60)


def orphan_raw(n):
    """An ORPHANED node's fleet record's stored status (RUNNING when the node kept none): it decides what the node
    holds, as before its supervisor died. A dead supervisor changes who watches the worker, not what it holds."""
    return n.get("fleet_status") or "RUNNING"


def orphan_status(n):
    """The stored status as `sync` reads a shown one (RELAUNCH counts as RUNNING)."""
    return {"RELAUNCH": "RUNNING"}.get(orphan_raw(n), orphan_raw(n))


def orphan_gone(n):
    """The worker of an ORPHANED node is known to have ended, and it should be running now (PROBED): only then does
    the node free its weight and slot. LIMIT, QUEUED, RELAUNCH and a resumed STALLED come back by design whatever
    their old process does; a missing `worker_alive` counts as alive."""
    return orphan_raw(n) in PROBED and n.get("worker_alive") is False


def holds(rec, n):
    """The node's weight is held: it is at work (HOLDING), waits for your answer for at most 10 minutes (gave_place), has your resume or answer on its
    way, is parked by fleet at a usage limit (LIMIT), or is a worker
    fleet gave up on that the campaign resumes at the reset (its `fleet resume` ignores the fleet cap). An ORPHANED
    node (its fleet supervisor died) holds what its stored status held, unless its worker is known to have ended."""
    if in_flight(n) or waits_answer(n):
        return in_flight(n) or not gave_place(n)
    if n["status"] == "ORPHANED":
        eff = orphan_status(n)
        return not orphan_gone(n) and (
            eff in HOLDING or (eff == "STALLED" and campaign_resumes(rec, {**n, "status": "STALLED"})))
    return n["status"] in HOLDING or (n["status"] == "STALLED" and campaign_resumes(rec, n))


def counts_running(rec, n):
    """Whether status counts the node as running (RUNNING_COUNT); an ORPHANED one by its stored status."""
    if n["status"] == "ORPHANED":
        return not orphan_gone(n) and orphan_status(n) in RUNNING_COUNT
    return n["status"] in RUNNING_COUNT


def slot_records(fl):
    """The fleet records that hold a fleet slot (fleet's SLOT). One shown ORPHANED keeps it unless its worker is
    known to have ended (`worker_alive` false, and only for a stored status that should be running)."""
    return [r for r in fl if r.get("status") == UNREAD_RECORD or r.get("status") in FLEET_SLOT
            and not (fleet_shown(r) == "ORPHANED" and r.get("status") in PROBED and r.get("worker_alive") is False)]


def held_weight(rec):
    return sum(int(rec["weights"].get(i) or 1) for i, n in rec["nodes"].items() if holds(rec, n))


def admit(cid, fl, t):
    """Step 8: start what fits, and run again what has a retry due (step 4): a retry takes a slot and weight like
    a start, so a PAUSED or CAPPED campaign, a hold, a full fleet or the weight cap holds it too. Returns nothing;
    writes the hold and each waiting READY node's reason (a FAILED one keeps its failure as its reason).
    The emulator rule counts the emulators running, or the campaign's heavy nodes at work when more (one may be
    booting its emulator), plus the heavy nodes started in this tick. A heavy node counts only at BUILD, INTEGRATE,
    QA or JOINT-QA, or before its stage is known (fleet's record first); at CI-WAIT, in review or waiting on you
    it frees its slot, while the emulators running always count. When it is all that keeps every ready node
    waiting, it is the campaign's hold (`emulators: ...`), which hold_max_minutes overrides like a machine hold."""
    rec = load(cid)
    if rec is None or rec["state"] != "RUNNING":
        return
    s = rec["settings"]
    ready = order_ready(rec, t)
    # a queued command for a node that holds its room is sent whatever else waits; the rest need admission
    kept = [i for i in ready if holds(rec, rec["nodes"][i])]
    ready = [i for i in ready if i not in kept]
    # as fleet's slot_wait: a record whose fleet supervisor died (shown ORPHANED) keeps its slot while its worker
    # lives; only one fleet reports as ended (`worker_alive` false) frees it. A missing field counts as alive.
    nbusy, one = len(slots_taken(rec, fl)), False
    sessions = functools.lru_cache(maxsize=None)(tempo_procs.session_tasks)  # one process listing for each call
    hold, idle_since = None, rec.get("idle_since")
    held = held_weight(rec)
    # the weight at work: a node that just asked you holds its weight, but runs nothing
    active = held - sum(int(rec["weights"].get(i) or 1) for i, n in rec["nodes"].items()
                        if holds(rec, n) and waits_answer(n) and not in_flight(n))
    mx = int(s.get("max_weight") or DEFAULTS["max_weight"])
    emus = int(s.get("max_emulators") or 0)
    m = None
    use = rec.get("usage") or {}
    pressure = rec.get("pressure")
    if pressure:
        hold = pressure["why"]
    if use.get("state") == "unreadable":
        hold = USAGE_UNREADABLE
    # max_usd cannot be judged while a cost is unknown: nothing starts, as with the readings
    unpriced = next((i for i, n in rec["nodes"].items() if n.get("usd_unknown")), None)
    cost_unknown = s.get("max_usd") is not None and unpriced is not None
    if cost_unknown:
        hold = f"cost unknown: {unpriced} ({rec['nodes'][unpriced]['usd_unknown']}); nothing starts"
    if ready:
        m = machine()
        samples = [x for x in rec.get("swap") or [] if x[0] >= t - 900]
        hold = hold or machine_hold(m, s, samples, t)
        if m.get("swap_mb") is not None:
            samples.append([t, m["swap_mb"]])
        rec["swap"] = samples
        if not hold and unknown_usage(rec, use, t):
            # no fresh usage reading: one node at a time until one comes (its worker's status line brings it)
            one = True
            if active:
                age = min(t - float(use[w]["at"]) for w in WINDOWS if use.get(w))
                hold = f"usage unknown: the last reading is {int(age // 60)} min old; one node at a time"
    fleet_by_key = {r.get("key"): r for r in fl}

    def counts_as_emulator(i, n):
        if not (holds(rec, n) and plan_node(rec, i).get("heavy")) or (waits_answer(n) and not in_flight(n)):
            return False
        r = fleet_by_key.get(plan_node(rec, i).get("key"))
        # fleet's record first: a RUNNING node's stored stage is only set by the poll of CI-WAIT, WAITING, DONE nodes
        stage = (fleet_stage(r) if r else None) or n.get("stage")
        return stage is None or stage in DEVICE_STAGES

    live_heavy = sum(1 for i, n in rec["nodes"].items() if counts_as_emulator(i, n))

    def pick(override):
        """(starts, why, the emulator wait) for this tick; override: one node, the emulator rule ignored."""
        nonlocal m
        starts, why, emu_wait = [], {}, None
        slotted.clear()
        h, heavy_new = held, 0
        for nid in ready:
            full = no_slot(rec, fl, skip=(nid,), started=[plan_node(rec, i).get("key") for i in starts],
                           sessions=sessions)
            if full or (one and starts):
                why[nid] = full or "waits: no fresh usage reading; one node at a time"
                if full:
                    slotted[nid] = full
                continue
            w = int(rec["weights"].get(nid) or 1)
            heavy = bool(plan_node(rec, nid).get("heavy"))
            if heavy and emus and not override:
                if m is None:
                    m = machine()
                used = max(int(m.get("emulators") or 0), live_heavy) + heavy_new
                if used >= emus:
                    emu_wait = f"emulators: {used} in use (max {emus})"
                    why[nid] = f"waits: {used} emulators in use (max {emus})"
                    continue
            if h and h + w > mx:
                why[nid] = f"waits for weight (w{h}+{w} over {mx})"
                continue
            starts.append(nid)
            h += w
            heavy_new += heavy
            if override:
                break
        return starts, why, emu_wait

    starts, why, slotted = [], {}, {}
    if not hold:
        starts, why, emu_wait = pick(False)
        if not starts and emu_wait:
            hold = emu_wait  # only the emulator rule keeps the ready nodes waiting
    if hold and active == 0:
        idle_since = idle_since or t
    else:
        idle_since = None
    override = bool(hold and not pressure and hold != USAGE_UNREADABLE and not cost_unknown and not hold.startswith("usage unknown") and idle_since is not None
                    and int(s.get("hold_max_minutes") or 0) > 0 and t - idle_since >= int(s["hold_max_minutes"]) * 60)
    if override:
        starts, why, _ = pick(True)
    elif hold and not hold.startswith("emulators:"):
        why = {nid: f"held: {hold}" for nid in ready}

    def note(r):
        r["hold"] = hold
        if hold and not r.get("hold_since"):
            r["hold_since"] = t
        elif not hold:
            r["hold_since"] = None
        r["idle_since"] = idle_since
        r["swap"] = rec.get("swap") or []
        r["fleet_busy"] = nbusy
        note_idle(r, why, t)
        # a retry held by a slot says so beside its failure: `reason` stays what the retry's prompt quotes
        for nid, n in r["nodes"].items():
            n.pop("retry_wait", None)
            if nid in slotted and n["status"] == "FAILED" and not n.get("queued_resume"):  # that one says it
                n["retry_wait"] = slotted[nid]
        for nid, w in why.items():
            if r["nodes"][nid]["status"] == "READY":
                r["nodes"][nid]["reason"] = w
            elif r["nodes"][nid].get("queued_resume") and not in_flight(r["nodes"][nid]):  # never a claim made since
                r["nodes"][nid]["queued_resume"]["why"] = w
    update(cid, note)
    for nid in kept + starts:
        label = "held too long: started anyway" if override else ""
        if queued_due(rec["nodes"][nid]):
            send_queued(cid, nid, fl)
            continue
        if rec["nodes"][nid]["status"] == "FAILED":
            got = run_again(cid, nid, f"automatic retry {rec['nodes'][nid].get('retries', 0) + 1}", auto=True, fl=fl)
            if got != "READY":  # resumed through fleet, or taken by another caller
                continue
        elif rec["nodes"][nid].get("retry_queued") == "resume":
            if run_again(cid, nid, "retried by you", count=False, auto=True, queued=True, fl=fl) != "READY":
                continue
        start_node(cid, nid, label, fl=fl)


IDLE_S = 600  # ready work that waits longer than this for something that is not the campaign's own is told, once


def others_hold(rec, why):
    """What keeps a ready node from starting when it is not the campaign's own work, in a word or two; None when it is (its
    weight, its slots, its emulators, one node at a time)."""
    said = why.removeprefix("held: ")
    if said.startswith(("waits for weight", "waits: no fresh usage", "usage unknown")):
        return None
    names = re.search(r"limit: (.*)$", said) or re.search(r"\(([^()]*)\), (?:repo|machine-wide) limit$", said)  # the fleet's own words
    own = {p["key"] for p in rec["plan"]["nodes"]}
    if names:
        return None if set(names.group(1).split(", ")) <= own else said.split(" (")[0].split(":")[0].removeprefix("waits for ")
    if "emulators" in said:
        used = int((re.search(r"\d+", said) or [0])[0])
        return "emulators" if used > sum(1 for i, n in rec["nodes"].items() if plan_node(rec, i).get("heavy") and holds(rec, n)) else None
    return said.split(":")[0].split(" (")[0]


def note_idle(rec, why, t):
    """Keep on each node that could run since when what keeps it waiting (`idle`): the nodes of `why`, and those fleet queued."""
    for nid, n in rec["nodes"].items():
        said = why.get(nid) or (n.get("reason") if n["status"] == "QUEUED" else None)
        cause = others_hold(rec, said) if said else None
        n["idle"] = {"since": (n.get("idle") or {}).get("since") or t, "cause": cause, "why": said} if cause else None


def not_started(rec, t):
    """[{nodes, cause, minutes, why}]: the ready work that waited over IDLE_S for something that is not the campaign's own."""
    by = {}
    for nid, n in rec["nodes"].items():
        i = n.get("idle")
        if i and t - float(i["since"]) >= IDLE_S and (n["status"] in ("READY", "QUEUED", "FAILED") or queued_due(n)):
            by.setdefault(i["cause"], []).append((nid, i))
    return [{"nodes": [nid for nid, _ in rows], "cause": cause, "why": rows[0][1]["why"],
             "minutes": int((t - min(float(i["since"]) for _, i in rows)) // 60)} for cause, rows in by.items()]


def not_started_line(cid, x):
    return f"NOT STARTED: {cid} {', '.join(x['nodes'])} ready {x['minutes']} min: {x['why']}"


def tick(cid):
    """One supervisor step (section 4.3). Returns the seconds to sleep, or None when the campaign ended."""
    rec = load(cid)
    if rec is None or rec["state"] in FINAL_STATES:
        return None
    t = now()
    fl = fleet_records()
    if fl is None:
        log(cid, "fleet status --json failed; nothing changed this tick")
        return poll_seconds(rec)
    by_key = {r.get("key"): r for r in fl}
    # a live node missing from the list may only have been missed by that read: ask for it by name before `sync`
    # takes it as gone
    unknown = set()
    for nid, n in rec["nodes"].items():
        lost = n["status"] == "STARTING" and t - float(n.get("started_at") or t) > START_LOST_S
        key = plan_node(rec, nid)["key"]
        if key in by_key:
            continue
        if not n.get("queued_resume") and (n["status"] in NOT_STARTED or n["status"] in FLEET_ENDED
                                           or not (n.get("fleet_created") or lost)):
            unknown.add(key)  # not asked by name: nothing says its record is gone
            continue
        known, j = fleet_read(key)
        if not known:
            unknown.add(key)
        if j is not None and ours(n, j):
            j.setdefault("task_next", (j.get("task_state") or {}).get("next"))  # as the list carries it
            by_key[key] = j
            fl.append(j)
    mono = monotonic()
    slept = (t - float(rec.get("ticked_at") or t)) - (mono - float(rec.get("ticked_mono") or mono))
    jump = slept > CLOCK_JUMP_S or mono < float(rec.get("ticked_mono") or 0)  # asleep, or a reboot

    def first(r):
        if jump:  # the machine slept: the time asleep was no hold; machine samples from before say nothing now
            r.update(idle_since=None, swap=[], stale_since=None)
            (r.get("pressure") or {}).pop("eased", None)
        r.update(ticked_at=t, ticked_mono=mono)
        sync(r, by_key, t, unknown)
    if jump:
        log(cid, f"the machine slept or restarted ({int(slept // 60)} min): hold timers start over; limits and "
                 f"stalls are read again from the wall clock")
    rec = update(cid, first)
    rec = read_prs(rec, t)
    for nid, n in list(rec["nodes"].items()):  # which files a conflicting PR conflicts in, read once, outside the lock
        clash = any(p.get("state") == "OPEN" and p.get("merge") == "conflicts" for p in n.get("prs") or [])
        if clash and n.get("conflicts") is None:
            try:
                heads = node_branches(rec, nid)
            except tempo_state.StoreError as e:  # this node is left as it is until the next poll; the others go on
                log(cid, f"{nid}: {e}")
                continue
            files = [f for h in heads for f in conflict_files(h["repo"], h["base"], h["branch"])]
            rec = update(cid, lambda r: r["nodes"][nid].update(conflicts=files)) or rec
        elif not clash and n.get("conflicts") is not None:
            rec = update(cid, lambda r: r["nodes"][nid].update(conflicts=None)) or rec
        if n["status"] == "DONE" and n.get("task_dir") and any(kind_of(e) == "code" for e in incoming(rec["plan"], nid)):
            try:
                linked = (read_state(n["task_dir"]) or {}).get("linked")
            except tempo_state.StoreError:
                continue
            if linked != n.get("linked"):
                rec = update(cid, lambda r: r["nodes"][nid].update(linked=linked)) or rec
    rec = look_at_stacks(rec) or rec
    # step 4: a FAILED node with retries left is run again by admission (step 8), so caps, pause and holds apply
    use = usage_now(rec["settings"], t)  # files only, outside the lock
    due = []

    def steps(r):  # 5, 6, 7, 7b
        resume_left(r)
        propagate(r)
        readiness(r)
        if r["state"] in ("RUNNING", "LIMIT"):
            why = cap_reason(r, t)
            if why:
                r.update(state="CAPPED", reason=why, limit=None)
                log(cid, why)
        if use.get("state") == "unreadable":  # the stored limit stands: a reading that cannot be read lifts none
            due[:] = []
            r["usage"] = use
            if r["state"] == "LIMIT":
                r["reason"] = USAGE_UNREADABLE
        else:
            lim, due[:] = limit_of(r, fl, use, t)
            prev = r.get("limit") or {}
            r["usage"] = use
            if lim:
                lim["since"] = prev.get("since") or t
            r["limit"] = lim
            if r["state"] == "RUNNING" and lim:
                r.update(state="LIMIT", reason=lim["reason"])
                log(cid, f"LIMIT: {lim['reason']}")
            elif r["state"] == "LIMIT" and lim:
                r["reason"] = lim["reason"]
            elif r["state"] == "LIMIT":
                what = {"account": "the account's usage limit"}.get(prev.get("window"), f"the {prev.get('window')} window")
                r.update(state="RUNNING", reason=f"resumed: {what} reset" if prev else "resumed: no usage limit holds")
                log(cid, "the usage limit reset: running again")
        # the stale clock runs only while the campaign runs: a pause, cap or limit starts it over, so a resume
        # starts one node at a time until a fresh reading comes, however long it was stopped
        note_pressure(cid, r, load_m, t)
        if use.get("state") != "stale" or r["state"] != "RUNNING":
            r["stale_since"] = None
        elif not r.get("stale_since"):
            r["stale_since"] = t
    load_m = machine()  # outside the lock
    rec = update(cid, steps)
    if rec.get("pressure") and rec["state"] in ("RUNNING", "LIMIT", "CAPPED"):
        pause_running(cid, by_key, pressure=True)
    on = rec["settings"].get("limit_pause_running", DEFAULTS["limit_pause_running"])  # an older record lacks it
    if rec["state"] == "LIMIT" and on and usage_limits(rec, use, t):
        pause_running(cid, by_key)  # outside the lock, as every fleet call
    if lift_plan_pauses(cid):  # before the end check: a campaign that ends now leaves no pause of its own behind
        again = fleet_records()
        if again is not None:
            fl, by_key = again, {r.get("key"): r for r in again}
            rec = update(cid, lambda r: sync(r, by_key, t))
    if rec["state"] in ("RUNNING", "LIMIT") and not rec.get("limit") and not rec.get("pressure"):
        # its `fleet resume` ignores the fleet cap, so one is sent only while a slot is free; the rest stay due
        left = {i for i in due if not rec["nodes"][i].get("queued_resume")}
        for nid in [i for i in due if i in left]:  # fleet gave up on these; nothing else holds the account
            if resume_stalled(cid, nid, fl, left):
                left.discard(nid)
    fresh = True
    # before any new start; a CAPPED campaign resumes them too (a cap holds new starts only), a PAUSED one waits for you
    if rec["state"] in ("RUNNING", "CAPPED") and not rec.get("limit") and use.get("state") != "unreadable" \
            and resume_paused(cid):
        fl = fleet_records()
        fresh = fl is not None
        if fresh:
            by_key = {r.get("key"): r for r in fl}
            rec = update(cid, lambda r: sync(r, by_key, t))
    if rec["state"] == "RUNNING" and fresh:
        admit(cid, fl, t)
    kept = []

    def end(r):  # judged on the record as it is now: a command or retry that came in keeps the campaign going
        if r["state"] in FINAL_STATES or not all(is_final(r, n) for n in r["nodes"].values()):
            return False
        ok = all(n["status"] in ("DONE", "SKIPPED") for n in r["nodes"].values())
        r.update(state="DONE" if ok else "PARTIAL", ended=now(), reason="" if ok else "some nodes did not finish",
                 hold=None, supervisor_pid=None)
        kept[:] = [(nid, plan_node(r, nid)["key"]) for nid, n in r["nodes"].items()
                   if plan_done(r, nid) and paused_here(n, cid)]
    rec = close_summarized(cid, end)
    for nid, key in kept:
        log(cid, f"{nid}: its pause stays: run tempo_fleet.py resume {key}")
    if rec["state"] in FINAL_STATES:
        log(cid, f"campaign {rec['state']}")
        return None
    lim = rec.get("limit") or {}
    if rec["state"] == "LIMIT" and float(lim.get("resets_at") or 0) > now():  # wake at the reset, not a poll later
        return min(poll_seconds(rec), max(1.0, float(lim["resets_at"]) - now() + 1))
    return poll_seconds(rec)


# ---------------------------------------------------------------- supervisor

def sup_judged(rec):
    """Whether the record's supervisor runs: True, False, or None when that cannot be told. The fleet's rule."""
    import tempo_fleet
    return tempo_fleet.sup_judged({**rec, "key": rec["id"]})


def sup_alive(rec):
    """One that cannot be judged counts as alive: no second one starts beside it."""
    return sup_judged(rec) is not False


def shown_state(rec):
    """ORPHANED is shown, never stored: the state is not final and the supervisor is gone."""
    if rec["state"] in FINAL_STATES or not rec.get("supervisor_pid"):
        return rec["state"]
    return rec["state"] if sup_alive(rec) else "ORPHANED"


def sleep_until(cid, seconds):
    end = now() + seconds
    while now() < end:
        rec = load(cid)
        if rec is None or rec.get("stop") or rec.get("wake") or rec["state"] in FINAL_STATES:
            if rec and rec.get("wake"):
                update(cid, lambda r: r.update(wake=False))
            return
        sleep(min(1.0, max(0.0, end - now())))


def ended_unreadable(cid):
    """Whether the campaign whose record cannot be read is over by its row; then the supervisor says it is done."""
    if stored_status(cid) not in FINAL_STATES:
        return False
    log(cid, "supervisor done")
    return True


def supervise(cid):
    global OWNER
    signal.signal(signal.SIGTERM, _term)
    try:
        while True:
            try:
                owner = claim_supervisor(cid)
                if owner is None:
                    rec = load(cid)
                    if rec is None:
                        return 1
                    log(cid, f"supervisor {os.getpid()}: another one (pid {rec.get('supervisor_pid')}) runs; this one "
                             f"ends")
                    return 0
                break
            except tempo_os.Unreadable as e:
                if ended_unreadable(cid):
                    return 0
                log(cid, f"{e}; trying again")
                sleep(poll_seconds({"settings": {}}))
        OWNER = owner
        log(cid, f"supervisor {os.getpid()} up")
        return _supervise(cid, owner)
    except Deposed:
        log(cid, f"supervisor {os.getpid()}: the record names another; this one ends")
        return 0
    finally:
        OWNER = None


def tell_needs(cid, last):
    """Bring the waiting list in line, and send its alerts, when what the campaign waits for differs from `last`; returns
    what it waits for now."""
    try:
        rec = load(cid)
        needs = sorted(f"{nd['node']}|{nd['kind']}|{nd['pr']}|{nd['question']}" for nd in campaign_body(rec, now())["needs_you"]) if rec else []
        if needs != last:
            tempo_asks.spawn_sync()
        return needs
    except Exception as e:  # noqa: BLE001 - the scheduled job and the list itself look too
        log(cid, f"the waiting list was not told: {type(e).__name__}: {e}")
        return last


def _supervise(cid, owner):
    rec, needs = None, []
    while True:
        try:
            rec = load(cid)
            if rec is None or rec.get("stop"):
                return 0
            if not _names(rec, owner):
                raise Deposed(cid)
            try:
                wait = tick(cid)
                needs = tell_needs(cid, needs)
            except Exception as e:  # a bug must not leave the campaign unwatched without a word
                log(cid, f"supervisor error: {type(e).__name__}: {e}")
                wait = poll_seconds(rec)
            if wait is None:
                ended = load(cid)  # the write that ended the campaign took the pid off: nothing replaced this one
                if ended and ended["state"] in FINAL_STATES and not ended.get("supervisor_pid"):
                    log(cid, "supervisor done")
                    return 0
                # a supervisor that ends on purpose clears its pid: a pid left behind is a crash, shown as ORPHANED
                again = []

                def leave(r):
                    # a node was taken up again while this step ran, and its command saw this supervisor alive
                    if r.get("wake") and r["state"] not in FINAL_STATES:
                        r["wake"] = False
                        again.append(True)
                        return None
                    r["supervisor_pid"] = None
                update(cid, leave)
                if again:
                    continue
                log(cid, "supervisor done")
                return 0
            sleep_until(cid, wait)
        except tempo_os.Unreadable as e:  # never taken as gone: look again at the next poll
            if ended_unreadable(cid):  # `stop` of a damaged record sets the row's state alone
                return 0
            log(cid, f"{e}; trying again")
            sleep(poll_seconds(rec or {"settings": {}}))


def spawn_supervisor(cid):
    update(cid, lambda r: r.update(supervisor_ready=False, stop=False))  # the claim is the new supervisor's to take
    log_path(cid).parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path(cid), "a", encoding="utf-8")
    try:
        proc = tempo_os.spawn([sys.executable, str(Path(__file__).resolve()), "_supervise", cid],
                              stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    finally:
        out.close()
    deadline = time.time() + float(os.environ.get("TEMPO_CAMPAIGN_HANDSHAKE", "15"))
    while time.time() < deadline:
        rec = load(cid) or {}
        if rec.get("supervisor_ready") and rec.get("supervisor_pid") == proc.pid:
            return proc.pid
        if proc.poll() is not None:
            # it came up and ended on purpose before this look, or it yielded to the one that runs: neither is a
            # failure
            rec = load(cid) or {}
            if proc.poll() == 0 and (rec.get("supervisor_ready") or (rec.get("supervisor_pid") and sup_alive(rec))):
                return rec.get("supervisor_pid") or proc.pid
            break
        time.sleep(0.05)
    # keep its pid: a dead one shows the campaign ORPHANED (so repair and resume take it), a slow one that comes
    # up later runs as usual. A record with no pid would show RUNNING with nothing running it
    update(cid, lambda r: r.update(supervisor_pid=proc.pid, supervisor_start=None) if not r.get("supervisor_pid")
           else False)
    raise RuntimeError(f"the campaign supervisor did not answer (see {log_path(cid)})")


def ensure_supervisor(cid):
    rec = load(cid)
    if rec and rec["state"] not in FINAL_STATES and not sup_alive(rec):
        return spawn_supervisor(cid)
    if rec:
        update(cid, lambda r: r.update(wake=True))
    return rec.get("supervisor_pid") if rec else None


def kill_supervisor(rec):
    if sup_judged(rec) is not True:  # never a pid that cannot be told to be it
        return
    pid = rec["supervisor_pid"]
    # the supervisor alone: it ends after the fleet call it runs (a `fleet start` cut off would leave a worker no
    # node knows). Only one that does not end in time is killed with its children.
    tempo_os.kill(pid)
    end = time.time() + STOP_GRACE_S
    while time.time() < end:
        if not tempo_os.alive(pid):
            return
        time.sleep(0.1)
    tempo_os.kill(pid, force=True, group=True)


# ---------------------------------------------------------------- status body

def remaining(rec, nid, t):
    n = rec["nodes"][nid]
    est = float((rec.get("est") or {}).get(nid) or 0)
    if n["status"] in ("DONE", "SKIPPED"):
        return 0.0
    if n["status"] not in NOT_STARTED and n.get("started_at"):
        return max(est - (t - float(n["started_at"])) / 3600, est * 0.1)
    return est


def remaining_path(rec, t):
    return longest(rec["plan"], lambda i: remaining(rec, i, t))


def remaining_range(rec, t):
    """(low, high) hours left of the whole campaign. A node that runs longer than its range still counts a part of it."""
    est, spans = rec.get("est") or {}, rec.get("est_range") or {}  # a record of 0.54.0 or older has no ranges

    def left(nid):
        n = rec["nodes"][nid]
        low, high = spans.get(nid) or guessed(float(est.get(nid) or 0))
        if n["status"] in ("DONE", "SKIPPED"):
            return [0.0, 0.0]
        ran = (t - float(n["started_at"])) / 3600 if n["status"] not in NOT_STARTED and n.get("started_at") else 0
        return [max(low - ran, low * 0.1), max(high - ran, high * 0.25)] if ran else [low, high]
    return spread(rec["plan"], {i: left(i) for i in node_ids(rec["plan"])}, rec.get("weights") or {}, rec["settings"], rec.get("cap"))


def node_body(rec, nid, wave, t):
    p = plan_node(rec, nid)
    n = rec["nodes"][nid]
    started = n.get("started_at")
    usd = None
    if n.get("usd") is not None or n.get("usd_prior"):
        usd = round(float(n.get("usd_prior") or 0) + float(n.get("usd") or 0), 2)
    waits = []
    for e in incoming(rec["plan"], nid):
        ok, why = edge_met(rec, e)
        waits.append({"id": e["from"], "kind": e["kind"], "met": ok, "why": why})
    q = n.get("queued_resume")
    if q and q.get("why") and queued_due(n):
        reason = f"your {q['verb']} waits for admission ({q['why']})"
    else:
        reason = n.get("resume_note") or n.get("reason") or ""
    if n["status"] == "FAILED" and rec["state"] == "RUNNING" and n.get("retry_wait") and not q:
        reason = f"{reason} · {n['retry_wait']}"
    return {"id": nid, "key": p.get("key"), "ticket": p.get("ticket"), "title": p.get("title"), "flow": p.get("flow"),
            "lane": p.get("lane"), "heavy": bool(p.get("heavy")), "weight": int(rec["weights"].get(nid) or 1),
            "wave": wave, "status": n["status"], "reason": reason, "waits_on": waits,
            "blocked_by": n.get("blocked_by"), "retries": int(n.get("retries") or 0), "task": n.get("task"),
            "task_dir": n.get("task_dir"), "stage": n.get("stage"), "prs": list(n.get("prs") or []),
            "question": n.get("question") if n["status"] == "WAITING" and n.get("wait_kind") in ("question", "gate-pr")
            else None,
            "started": started, "ended": n.get("ended_at"),
            "minutes": round(((n.get("ended_at") or t) - started) / 60, 1) if started else None,
            "usd": usd, "estimate_hours": (rec.get("est") or {}).get(nid),
            "on_critical_path": nid in (rec.get("critical_path") or [])}


def sessions_own(rec, node, kind, text, question):
    """Whether the session that runs the campaign acts on this need by itself (commands/campaign.md step 10)."""
    if kind in ("question", "gate-pr"):
        refused = (rec["nodes"][node["id"]].get("not_taken") or "").startswith("answer not taken")
        return kind == "question" and tempo_asks.audience(question, refused) == "session"
    return kind in ("stalled", "campaign-orphaned", "orphaned") or (
        kind == "blocked-pr" and "conflicts" in text and not moves_it(rec, node["id"]))


def merge_notes(left):
    """What to know before the merge of these nodes' PRs: the drafts, which GitHub does not merge, the PRs whose
    base requires an approval they lack, and PRs with no check."""
    prs = [(x["id"], p) for x in left for p in x["prs"] if p.get("state") == "OPEN"]
    drafts, bare = [f"{i} {p['url']}" for i, p in prs if p.get("draft")], [i for i, p in prs if p.get("ci") == "none"]
    unapproved = [f"{i} {p['url']}" for i, p in prs if p.get("review") == "review-required"]
    return (f"; mark as ready first, a draft does not merge: {', '.join(drafts)}" if drafts else "") + (
        f"; {tempo_asks.APPROVAL_FIRST}: {', '.join(unapproved)}" if unapproved else "") + (
        f"; no checks ran on {', '.join(bare)}" if bare else "")


def record_of(x):
    """The record of a node's task, or None when there is none or it cannot be read."""
    try:
        return read_state(x["task_dir"]) if x.get("task_dir") else None
    except tempo_state.StoreError:
        return None


def base_on(rec, low, up):
    """The branch through which the PR of `up` sits on that of `low`, by the bases of the PRs between them ("?" when a base was
    not read); None when it does not: one of the two was moved to another base, or `up` started without `low`."""
    nodes, i, seen = rec["nodes"], up, set()
    while i not in seen:
        seen.add(i)
        prs = nodes[i].get("prs") or []
        base = (open_pr(nodes[i]) or (prs[0] if prs else {})).get("base")
        if not base:
            return "?"
        if base not in lower_branches(rec):
            return None
        i = next((k for k, m in nodes.items() if m.get("branch") == base), None)
        if i in (low, None):  # None: the branch of a node that a retry started afresh
            return base
    return None


def left_over(rec, low, up):
    """What of the node `low`, for which nothing more is done, still sits below the PR of `up` in its GitHub stack: a merge of
    `up` would take that PR along when it is open, and GitHub refuses it when it is closed. None when nothing does."""
    n = rec["nodes"][low]
    p = next((p for p in n.get("prs") or [] if p.get("state") != "MERGED"), None)
    if n["status"] == "DONE" and (p or {}).get("state") != "CLOSED":
        return None
    base = base_on(rec, low, up)
    if p and base:
        word = {"OPEN": "open", "CLOSED": "closed"}.get(p.get("state"), "not read")
        return f"{low}'s PR {p['url']} ({word}; {low} is {n['status']})"
    if not n.get("prs") and base not in (None, "?"):  # a retry forgets the PR: the one above still names its branch
        return f"the PR of {base} ({low} is {n['status']})"
    return None


def built_on(rec, nid):
    """The nodes whose work sits on the branch of `nid` and has not merged: a rebuild of `nid` would cut them off."""
    out = []
    for e in outgoing(rec["plan"], nid):
        n = rec["nodes"].get(e["to"]) or {}
        if kind_of(e) != "code":
            continue
        begun = n.get("status") not in NOT_STARTED or n.get("retry_queued") == "resume"
        if any(p.get("state") not in ("MERGED", "CLOSED") for p in n["prs"]) if n.get("prs") else begun:
            out.append(e["to"])
    return out


def moves_it(rec, nid):
    """What to run for the conflicting PR of a node in a chain; "" when the session has `retry --rebuild` redo it. One that
    builds on another most often conflicts because the PR below it moved or merged, which its rebase settles."""
    above, n = built_on(rec, nid), rec["nodes"][nid]
    why = f"{', '.join(above)} {'build' if above[1:] else 'builds'} on it" if above else "it builds on another PR" if n.get("below") else None
    return why and (f"{why}, so it is moved and not rebuilt: /tempo:feature --onto {n.get('task') or '<task-id>'} "
                    f"bring the PR up to date with its base") or ""


def needs_of(rec, nodes, state):
    """What waits on Jorge, in the order of section 5; `session` on those the campaign's session acts on by itself."""
    import tempo_base
    cid = rec["id"]
    out = []

    def need(kind, node, text, question=None, pr=None, actions=()):
        out.append({"node": node["id"] if node else None, "key": node["key"] if node else None, "kind": kind,
                    "text": text, "question": question, "pr": pr, "actions": [dict(a) for a in actions],
                    "session": sessions_own(rec, node, kind, text, question)})

    def act(label, fill):
        return {"label": label, "fill": fill}

    retry_skip = lambda nid: (act("Retry", f"/tempo:campaign retry {cid} {nid}"),  # noqa: E731
                              act("Skip", f"/tempo:campaign skip {cid} {nid}"))
    # a merge need: the node is DONE and every unmerged PR of it is OPEN and green
    def green(x):
        left = [p for p in x["prs"] if p.get("state") != "MERGED"]
        return bool(left) and pr_not_green(rec["nodes"][x["id"]], left, x["id"]) is None

    def blocked(x):  # an open PR with a conflict, a BEHIND base or a standing changes request waits on no merge
        return any(p.get("state") == "OPEN" and (p.get("merge") or p.get("review") == "changes-requested") for p in x["prs"])
    def blockers(x):
        """(url, words) of the node's first open PR that cannot merge, else None."""
        p = next((p for p in x["prs"] if p.get("state") == "OPEN" and (p.get("merge") or p.get("review") == "changes-requested")), None)
        return (p["url"], " · ".join(([p["merge"]] if p.get("merge") else []) + (["review changes-requested"] if p.get("review") == "changes-requested" else []))) if p else None
    merges, by_id = {}, {x["id"]: x for x in nodes}
    # nobody reads the PRs of an ended campaign, `status ID` apart: the tasks' own records say what happened since
    since = {x["id"]: record_of(x) for x in nodes if x["status"] == "DONE"} if state in FINAL_STATES else {}

    def settled(x):  # nothing of it is left to merge
        n = rec["nodes"][x["id"]]
        return n["status"] in ("SKIPPED", "BLOCKED-BY") or failed_final(rec, n) or (
            n["status"] == "DONE" and all(p.get("state") == "MERGED" for p in x["prs"])) or bool(
            since.get(x["id"]) and tempo_base.pr_state(since[x["id"]]) == "MERGED")

    def at_rest(x):
        """Whether an unready PR stays so until somebody acts on it: it is red or blocked, or its node does not start."""
        if settled(x):  # left over from a node nothing more is done for
            return True
        if x["status"] in NOT_STARTED:
            return state not in ("RUNNING", "LIMIT")
        if state in FINAL_STATES:  # nothing is read any more
            return True
        return x["status"] == "DONE" and (blocked(x) or not any(p.get("ci") in ("pending", "?") or p.get("state") == "?" for p in x["prs"]))

    # an unlinked PR on others keeps the branch below as its base when that one merges: a merge now would end in a dead branch
    lines, lower = github_lines(rec), lower_branches(rec)
    low_base = {}
    for line in lines:
        x = by_id[line["nodes"][0]]
        p = next((p for p in x["prs"] if p.get("state") == "OPEN" and p.get("base") in lower), None) if line["after"] else None
        if p and x["status"] == "DONE":
            low_base[x["id"]] = p
    def behind(x, low):
        """Why the PR of x does not count as ready above that of `low` in one stack, else None."""
        got = rec["nodes"][x["id"]].get("holds_below") or {}
        pair = f"{(open_pr(low) or {}).get('head')}..{(open_pr(x) or {}).get('head')}"
        ok = got.get("ok") if got.get("pair") == pair else None
        if since.get(x["id"]) and since.get(low["id"]):  # the branches may have moved since that answer
            fresh = tempo_base.holds(rec["repo"], since[x["id"]], since[low["id"]].get("task_branch"))
            ok = ok if fresh is None else fresh
        if ok:
            return None
        if ok is False:
            return (f"{rec['nodes'][x['id']].get('branch') or x['id']} lacks the last change of {low['id']}'s PR below it: update that branch "
                    f"first (/tempo:feature --onto {x['task'] or '<task-id>'} move the PR onto its new base)")
        if int(got.get("tries") or 0) < 3 and state not in FINAL_STATES:
            return ""  # asked again at the next tick
        return f"nobody can tell whether it holds {low['id']}'s PR below it ({got.get('why') or 'not looked at yet'})"

    # One request per line, for the highest PR that can merge: in a GitHub stack it merges those below it. While a PR above
    # may still become ready the request waits, and a stack that is out of line is no request but a branch to update.
    ready, apart, asked = {}, {}, {}  # asked: {node: the node whose merge request covers its PR}
    for line in lines if state != "STOPPED" else ():
        left, below = [], None
        merged = max((k for k, i in enumerate(line["nodes"]) if since.get(i) and tempo_base.pr_state(since[i]) == "MERGED"), default=-1)
        members, dropped = [], []  # a merge takes every PR below it along
        for i in line["nodes"][merged + 1:]:
            stuck = settled(by_id[i]) and any(left_over(rec, i, up) for up in line["nodes"][line["nodes"].index(i) + 1:])
            if stuck or not settled(by_id[i]):
                members.append(by_id[i])
        for x in members:
            if settled(x):
                dropped.append(x["id"])
                continue
            if x["status"] != "DONE" or not green(x) or blocked(x):
                break
            why = next((f"it is stacked on {w}, which a merge would take along: merge that PR first, or move {x['id']}'s PR "
                        f"to another base" if "(closed;" not in w else f"it is stacked on {w}: reopen that PR, or move {x['id']}'s PR to another base"
                        for w in (left_over(rec, i, x["id"]) for i in dropped) if w), None)
            if why is None and below:
                why = behind(x, below)
            if why is not None:
                apart[x["id"]] = why
                break
            left.append(x)
            below = x
            ready[x["id"]] = list(left)
        if line["nodes"][0] in low_base or not left or not all(settled(by_id[i]) for i in line["after"]):
            continue
        above = next((x for x in members if x["id"] not in {y["id"] for y in left}), None)
        if above and (above["id"] in apart or not at_rest(above)):
            continue
        if any(since.get(x["id"]) and (since[x["id"]].get("status") != "DONE" or tempo_base.pr_state(since[x["id"]]) != "OPEN")
               for x in left):
            continue  # its task is at work again, or the PR was closed
        top = left[-1]
        merges[top["id"]] = (top, f"{top['id']}: its green PR waits on your merge" + (
            f"; it is the top of {' > '.join(x['id'] for x in left)}, one GitHub stack: it merges those below it too" if left[1:] else "")
            + merge_notes(left) + (f"; {above['id']} above it is not ready" if above else "")
            + (f"; green at the last look, {stamp(rec['nodes'][top['id']].get('prs_at'))}: /tempo:campaign status {cid} looks again"
               if state in FINAL_STATES and rec["nodes"][top["id"]].get("prs_at") else ""), open_pr(top)["url"])
        for x in left:
            asked[x["id"]] = top["id"]
    for x in nodes if state not in FINAL_STATES else ():
        for w in x["waits_on"]:
            dep = by_id[w["id"]]
            if not w["met"] and ": waits for your merge of " in w["why"] and dep["id"] in ready and dep["id"] not in low_base:
                if dep["id"] in asked:  # one request per stack
                    top, text, pr = merges[asked[dep["id"]]]
                    merges[asked[dep["id"]]] = (top, f"{text}; {x['id']} waits for it", pr)
                    continue
                url, others = w["why"].split(": waits for your merge of ", 1)[1], [y["id"] for y in ready[dep["id"]][:-1]]
                merges.setdefault(w["id"], (dep, f"{x['id']} waits for your merge of {w['id']}'s PR {url}"
                                            + (f"; it merges {', '.join(others)} below it too" if others else "")
                                            + merge_notes(ready[dep["id"]]), url))
    for kind in NEED_ORDER:
        for x in nodes:
            n = rec["nodes"][x["id"]]
            st = x["status"]
            if n.get("queued_resume") and kind in ("question", "gate-pr", "stalled", "merge", "blocked-pr"):
                continue  # you gave your words: it waits for admission, not for you
            if kind == "question" and st == "WAITING" and n.get("wait_kind") == "question":
                need(kind, x, f"{x['id']} waits at {x.get('stage') or 'a question'}", x["question"],
                     actions=[act("Answer", f"/tempo:campaign answer {cid} {x['id']} ")])
            elif kind == "gate-pr" and st == "WAITING" and n.get("wait_kind") == "gate-pr":
                need(kind, x, f"{x['id']} waits at GATE-PR: only your words answer it", x["question"],
                     actions=[act("Answer", f"/tempo:campaign answer {cid} {x['id']} ")])
            elif kind == "blocked" and st == "BLOCKED":
                need(kind, x, f"{x['id']} is blocked by a dialog or permission prompt in its session",
                     actions=[act("Resume", f"/tempo:campaign resume {cid} {x['id']} ")])
            elif kind == "stalled" and pause_given_up(n):
                ref = resume_refused(n)
                need(kind, x, f"{x['id']} stays paused: fleet refused to resume it {ref['n']} times: "
                              f"{ref.get('why') or '-'}",
                     actions=[act("Resume", f"/tempo:campaign resume {cid} {x['id']} ")])
            elif kind == "stalled" and st == "STALLED" and campaign_resumes(rec, n):
                continue  # fleet gave up on its usage limit: the campaign resumes it at the reset (LIMIT)
            elif kind == "stalled" and st == "STALLED":
                ref = limit_refused(n) if usage_stalled(n) else None
                if ref and int(ref.get("n") or 0) >= LIMIT_REFUSALS:
                    waited = f"; fleet refused to resume it {ref['n']} times: {ref.get('why') or '-'}"
                elif usage_stalled(n):
                    waited = f"; the campaign waited out {n.get('limit_waits') or 0} resets (campaign.limit_max_waits)"
                else:
                    waited = ""
                need(kind, x, f"{x['id']} stalled: {x['reason'] or 'the session went quiet'}{waited}; read the "
                     f"worker's screen first",
                     actions=[act("Resume", f"/tempo:campaign resume {cid} {x['id']} ")])
            elif kind == "orphaned" and st == "ORPHANED":
                need(kind, x, f"{x['id']}'s fleet supervisor died; its worker is followed again after /tempo:fleet repair", actions=[act("Repair", "/tempo:fleet repair")])
            elif kind == "failed" and failed_final(rec, n):
                need(kind, x, f"{x['id']} {st}: {x['reason'] or '-'}", actions=retry_skip(x["id"]))
            elif kind == "closed-pr":
                closed = next((p["url"] for p in x["prs"] if p.get("state") == "CLOSED"), None)
                # retry takes only an ended node: a live one (a worker parked at GATE-PR whose PR you closed) is
                # offered the skip that stops its worker; an answer or resume reaches it through its other need
                if closed and st in FLEET_ENDED:
                    need(kind, x, f"{x['id']}'s PR {closed} was closed without a merge", pr=closed,
                         actions=retry_skip(x["id"])[::-1])
                elif closed and st not in NOT_STARTED:
                    need(kind, x, f"{x['id']}'s PR {closed} was closed without a merge; its worker still runs",
                         pr=closed, actions=[act("Skip", f"/tempo:campaign skip {cid} {x['id']} --stop")])
            elif kind == "blocked-pr" and blockers(x) and st == "DONE":
                url, words = blockers(x)  # the merge need is dropped for it: say what stops the merge
                files = n.get("conflicts") or []
                if "conflicts" in words and moves_it(rec, x["id"]):
                    words += (f" (in {', '.join(files)})" if files else "") + f"; {moves_it(rec, x['id'])}"
                elif "conflicts" in words and files:
                    words += (f" (only {', '.join(files)}: a rebase is enough)" if all(Path(f).name == "CHANGELOG.md" for f in files)
                              else f" (in {', '.join(files)}: a rebase may not be enough; retry --rebuild redoes it)")
                need(kind, x, f"{x['id']}'s PR {url} cannot merge: {words}", pr=url)
            elif kind == "blocked-pr" and x["id"] in low_base and all(
                    settled(by_id[i]) for line in lines if line["nodes"][0] == x["id"] for i in line["after"]):
                p = low_base[x["id"]]
                need(kind, x, f"{x['id']}'s PR {p['url']} cannot merge: its base is still {p['base']}, so a merge would not reach "
                     f"the base branch (once the PR of {p['base']} has merged, move it: /tempo:feature --onto {x['task'] or '<task-id>'} "
                     f"move the PR onto its new base)", pr=p["url"])
            elif kind == "blocked-pr" and apart.get(x["id"]):
                need(kind, x, f"{x['id']}'s PR {open_pr(x)['url']} cannot merge: {apart[x['id']]}", pr=open_pr(x)["url"])
            elif kind == "merge" and x["id"] in merges:
                # nothing to run once you merged: the supervisor reads the PRs again
                dep, text, url = merges[x["id"]]
                need(kind, dep, text, pr=url)
                out[-1]["head"] = next((p.get("head") for p in dep["prs"] if p.get("url") == url), None)
            elif kind == "blocked-by" and st == "BLOCKED-BY":
                closed = closed_pr(rec["nodes"].get(x["blocked_by"]) or {"status": "?"})
                need(kind, x, f"{x['id']} waits on {x['blocked_by']}, " + ("whose PR was closed" if closed else "which did not finish"),
                     actions=retry_skip(x["id"]))
        if kind == "cap" and state == "CAPPED":
            need(kind, None, rec.get("reason") or "cap reached",
                 actions=[act("Resume", f"/tempo:campaign resume {cid} --max-usd  --max-hours ")])
        if kind == "campaign-orphaned" and state == "ORPHANED":
            need(kind, None, f"campaign {cid}'s supervisor died; its workers keep running",
                 actions=[act("Repair", f"/tempo:campaign repair {cid}")])
    return out


def limit_body(rec, state):
    """The usage limit the campaign waits out (state LIMIT), or the one a PAUSED or CAPPED campaign would."""
    lim = rec.get("limit")
    if not lim or state in FINAL_STATES:
        return None
    return {"window": lim.get("window"), "used_pct": lim.get("used_pct"), "resets_at": lim.get("resets_at"),
            "reason": lim.get("reason") or "", "source": lim.get("source"), "since": lim.get("since")}


def usage_body(rec, t):
    """The last usage reading the supervisor took: per window {"used_pct", "resets_at", "age_s", "source"} or
    null, "age_s" of the freshest window, "state" fresh, stale or none, and "one_at_a_time": whether admission
    starts one node at a time now for want of a fresh reading (unknown_usage: never with the usage rules off, nor
    once the readings have been stale for hold_max_minutes; only while RUNNING, where admission runs)."""
    use = rec.get("usage") or {}
    out = {"state": use.get("state") or "none", "age_s": None,
           "one_at_a_time": shown_state(rec) == "RUNNING" and unknown_usage(rec, use, t)}
    for w in WINDOWS:
        x = use.get(w)
        if not x:
            out[w] = None
            continue
        pct = 0.0 if x.get("resets_at") and float(x["resets_at"]) <= t else x.get("used_pct")
        out[w] = {"used_pct": pct, "resets_at": x.get("resets_at"), "age_s": round(t - float(x["at"]), 1),
                  "source": x.get("source")}
        out["age_s"] = min(out["age_s"], out[w]["age_s"]) if out["age_s"] is not None else out[w]["age_s"]
    return out


def campaign_body(rec, t=None):
    t = now() if t is None else t
    state = shown_state(rec)
    wv = waves(rec["plan"])
    nodes = [node_body(rec, i, wv.get(i, 0), t) for i in node_ids(rec["plan"])]
    counts = {"total": len(nodes), "done": 0, "running": 0, "waiting": 0, "needs_you": 0, "pending": 0, "ready": 0,
              "failed": 0, "blocked_by": 0, "skipped": 0}
    for x in nodes:
        st = x["status"]
        counts["done"] += st == "DONE"
        counts["running"] += counts_running(rec, rec["nodes"][x["id"]])
        counts["waiting"] += st == "WAITING"
        counts["pending"] += st == "PENDING"
        counts["ready"] += st == "READY"
        counts["failed"] += st in ("FAILED", "ABORTED")
        counts["blocked_by"] += st == "BLOCKED-BY"
        counts["skipped"] += st == "SKIPPED"
    needs = needs_of(rec, nodes, state)
    counts["needs_you"] = len(needs)
    eta_h, _ = remaining_path(rec, t)
    est = rec.get("est") or {}
    if any(x["status"] not in ("DONE", "SKIPPED") and x["id"] not in est for x in nodes):
        eta_h = None  # a pending node without an estimate: the ETA cannot be computed
    timed = state not in FINAL_STATES and eta_h is not None
    low, high = remaining_range(rec, t) if timed else (None, None)
    eta_h = min(max(eta_h, low), high) if timed else None
    ended = rec.get("ended")
    columns = [[x for x in nodes if x["wave"] == w] for w in range(max(wv.values(), default=-1) + 1)]
    plan_path = rec.get("plan_path")
    return {"id": rec["id"], "title": rec.get("title") or "", "repo": rec["repo"], "plan": plan_path,
            "plan_md": rec.get("plan_md"), "summary": rec.get("summary"), "state": state,
            "reason": rec.get("reason") or "", "hold": rec.get("hold") if state == "RUNNING" else None,
            "started": rec.get("started"), "ended": ended,
            "elapsed_hours": round(((ended or t) - float(rec.get("started") or t)) / 3600, 1),
            "counts": counts,
            "progress": round((counts["done"] + counts["skipped"]) / counts["total"], 2) if counts["total"] else 0.0,
            "weight": {"used": held_weight(rec),
                       "max": int(rec["settings"].get("max_weight") or DEFAULTS["max_weight"])},
            "fleet": {"busy": int(rec.get("fleet_busy") or 0), "cap": int(rec.get("cap") or 3)},
            "usd": total_usd(rec),
            "caps": {"max_usd": rec["settings"].get("max_usd"), "max_hours": rec["settings"].get("max_hours")},
            "eta": round(t + eta_h * 3600, 1) if timed else None,
            "eta_hours": round(eta_h, 1) if timed else None,
            "eta_low": round(t + low * 3600, 1) if timed else None, "eta_high": round(t + high * 3600, 1) if timed else None,
            "eta_waits": sorted({nd["node"] for nd in needs if nd["node"] and not nd["session"] and rec["nodes"][nd["node"]]["status"] != "DONE"})
            if timed else [],
            "not_started": not_started(rec, t) if state == "RUNNING" else [],
            "critical_path": list(rec.get("critical_path") or []), "waves": columns, "needs_you": needs,
            "limit": limit_body(rec, state), "usage": usage_body(rec, t)}


def listed(rec, hours, t):
    """Live, or ended in the last `hours`; hours 0 (or None) lists every campaign, as /api/tasks reads ?hours=0."""
    return not hours or rec["state"] not in FINAL_STATES or float(rec.get("ended") or t) >= t - hours * 3600


def status_body(cid=None, hours=24, unreadable=None):
    """The status --json envelope (section 5): every live campaign and those ended in the last `hours` (0: every
    one), or just `cid`. Reads only the registry. In the list of every one, a record that cannot be read is listed
    last as {"id", "state": "UNREADABLE", "unreadable", "reason"}, and goes into `unreadable`."""
    t = now()
    bad = []
    if cid:
        rec = load(cid)
        recs = [rec] if rec else []
    else:
        recs = [r for r in records(bad) if listed(r, hours, t)]
    recs.sort(key=lambda r: -float(r.get("started") or 0))
    if unreadable is not None:
        unreadable.extend(bad)
    lost = [{"id": i, "state": UNREAD_RECORD, "unreadable": str(why), "reason": str(why)} for i, why in bad]
    return {"version": 1, "at": t, "campaigns": [campaign_body(r, t) for r in recs] + lost}


def person_waits(hours=24, unreadable=None):
    """(needs, taken) for the waiting list (tempo_dash.py waiting). needs: each needs_you entry of status_body's
    campaigns with its "campaign", "repo", "task_dir", "not_taken" and "run" (which cap, or which dead supervisor, it is
    about: a later one is another need), and of an ended one "last", its last look at the PR the need names, which nothing
    refreshes; one you stopped waits on nobody. taken: the task
    folders of the nodes that move without you: your answer or resume waits for admission (queued_resume), or the
    campaign resumes or retries them itself. Reads only the registry."""
    t = now()
    out, taken = [], []
    for rec in records(unreadable):
        if rec["state"] == "STOPPED" or not listed(rec, hours, t):
            continue
        for nd in campaign_body(rec, t)["needs_you"]:
            n = rec["nodes"].get(nd["node"]) or {}
            out.append({**nd, "campaign": rec["id"], "repo": rec["repo"], "task_dir": n.get("task_dir"),
                        "not_taken": n.get("not_taken"), "ended": n.get("ended_at"),
                        "last": {**next((p for p in n.get("prs") or [] if p.get("url") == nd["pr"]), {}), "at": n.get("prs_at")}
                        if rec["state"] in FINAL_STATES else None,
                        "run": f"{rec['settings'].get('max_usd')}/{rec['settings'].get('max_hours')}" if nd["kind"] == "cap" else
                        str(rec.get("supervisor_pid")) if nd["kind"] == "campaign-orphaned" else None})
        own = rec["state"] not in FINAL_STATES
        taken += [n["task_dir"] for n in rec["nodes"].values() if n.get("task_dir")
                  and (n.get("queued_resume") or own and (campaign_resumes(rec, n) or retry_due(rec, n)))]
    return out, taken


def campaign_line(c):
    k = c["counts"]
    usd = "-" if c["usd"] is None else f"{c['usd']:.2f}"
    eta = "-" if c.get("eta") is None else when(c["eta_low"]) if c["eta_high"] - c["eta_low"] < 600 else f"{when(c['eta_low'])}-{when(c['eta_high'])}"
    eta += f" once you answered {', '.join(c['eta_waits'])}" if c.get("eta_waits") else ""
    tail = c["hold"] and f"held: {c['hold']}" or c["reason"]
    return (f"CAMPAIGN: {c['id']}  {c['state']}  {k['done']}/{k['total']} done  {k['running']} running  "
            f"{k['needs_you']} need you  w{c['weight']['used']}/{c['weight']['max']}  ${usd}  "
            f"{c['elapsed_hours']:g}h  ETA {eta}  {tail}").rstrip()


def open_first(prs):
    """The PR a node row shows: the first OPEN one, else the first."""
    return next((p for p in prs if p.get("state") == "OPEN"), prs[0])


def ci_cell(prs):
    """The ci word of a node row, from the row's PR (the first OPEN one, else the first): merged, closed, the CI word of an open one, else -."""
    if not prs:
        return "-"
    pr = open_first(prs)
    if pr.get("state") == "MERGED":
        return "merged"
    if pr.get("state") == "CLOSED":
        return "closed"
    return pr.get("ci") or "-"


def node_line(x):
    pr = open_first(x["prs"]) if x["prs"] else None
    usd = "-" if x.get("usd") is None else f"{x['usd']:.2f}"
    return (f"  {x['id']}  {x['status']}  w{x['weight']}  wave {x['wave']}  {x['key']}  ${usd}  "
            f"{pr['url'] if pr else '-'}  ci {ci_cell(x['prs'])}  {x['reason']}").rstrip()


def need_line(nd):
    """One need of `status ID`: its kind and text, the question file when it has one, the PR when the text
    does not name it, and for a merge the commit of the PR that was found green."""
    q = f"  question {nd['question']}" if nd.get("question") else ""
    pr = f"  PR {nd['pr']}" if nd.get("pr") and nd["pr"] not in nd["text"] else ""
    head = f"  HEAD {nd['head']}" if nd.get("head") else ""
    return f"  NEED: {nd['kind']}  {nd['text']}{q}{pr}{head}"


def pr_lines(x):
    """`  PR: <url>  state <S>  ci <word>[ · conflicts| · behind][ · review <word>][ · draft]`, as the fleet prints it."""
    return [f"  PR: {p['url']}  state {p['state']}  ci {p['ci']}" + (f" · {p['merge']}" if p.get("merge") else "")
            + (f" · review {p['review']}" if p.get("review") else "") + (" · draft" if p.get("draft") else "") for p in x["prs"]]


def cmd_status(a):
    if a.watch or a.wait:
        if a.json:
            raise Refused("--watch and --wait print lines: no --json")
        try:
            missing = bool(a.id) and load(a.id) is None
        except tempo_os.Unreadable:  # a damaged record is the watcher's to name; a store that cannot be asked is not
            if stored_status(a.id) is None:
                raise
            missing = False
        if missing:
            raise Missing(f"no campaign {a.id}")
        return watch(once=not a.watch, max_s=a.max, cid=a.id)
    if a.id:
        try:
            found = load(a.id)
        except tempo_state.StoreError as e:
            if a.json:  # no record to print: a script asks again
                raise
            print(unreadable_line(a.id, e))
            return 0
        if found is None:
            raise Missing(f"no campaign {a.id}")
        if not a.json:
            read_again(found)
    bad = []
    body = status_body(a.id, a.hours, bad)
    if a.json:
        print(json.dumps(body, indent=1))
        for cid, why in bad:  # not listed: the body keeps its shape
            print(unreadable_line(cid, why), file=sys.stderr)
        return 0
    if not body["campaigns"]:
        print("CAMPAIGN: none")
    for c in body["campaigns"]:
        if c["state"] == UNREAD_RECORD:  # its line follows the others
            continue
        print(campaign_line(c))
        if a.id:
            for col in c["waves"]:
                for x in col:
                    print(node_line(x))
            for nd in c["needs_you"]:
                print(need_line(nd))
            for x in c["not_started"]:
                print("  " + not_started_line(c["id"], x))
            if c.get("summary"):
                print(f"  summary: {c['summary']}")
    for cid, why in bad:
        print(unreadable_line(cid, why))
    return 0


# ---------------------------------------------------------------- the watcher

def watch_cmd(*args):
    return shlex.join([sys.executable, str(Path(__file__).resolve()), "status", *args])


def watch_key(cid=None):
    """The key of the watcher's memory: one for the watcher that watches every campaign, one for each campaign's."""
    return f"campaign:{cid}" if cid else "campaign"


def watch_file(cid=None):
    """The watcher's memory, {} when there is none. One that cannot be read raises: an empty memory makes a watcher
    end as taken over."""
    return tempo_state.record("watcher", watch_key(cid)) or {}


def _save_watch(w, cid=None):
    def replace(held):
        held.clear()
        held.update(w)

    tempo_state.change_record("watcher", watch_key(cid), replace)


def watch_step(mem, since, only=None):
    """One look at every campaign (only: at that one): the lines to print, and whether any campaign it looks at
    is live. mem (id -> what was reported) is updated in place."""
    lines, live, t = [], False, now()
    bad = []
    recs = [r for r in records(bad) if only is None or r.get("id") == only]
    bad = [(cid, why) for cid, why in bad if only is None or cid in (only, "campaigns")]
    tempo_notify._SETTINGS.clear()  # the watcher lives for hours: each poll judges a hold by the settings of now
    for rec in recs:
        cid = rec["id"]
        c = campaign_body(rec, t)
        state = c["state"]
        live = live or state not in FINAL_STATES
        for n in rec["nodes"].values():
            if state not in FINAL_STATES and n.get("task_dir") and n.get("status") not in FLEET_ENDED:
                for folder, _ in tempo_notify.question_waits(n["task_dir"]):
                    tempo_notify.ensure_hold(folder)
        m = mem.get(cid)
        if m is not None and m.get("started") != rec.get("started"):
            m = None  # the id was used again: a new campaign
        if m is None:
            if state in FINAL_STATES and float(rec.get("ended") or 0) < since:
                mem[cid] = {"started": rec.get("started"), "state": state, "nodes": {}, "ran": [], "needs": [],
                            "hold": None}
                continue
            m = {"started": rec.get("started"), "state": None, "nodes": {}, "ran": [], "needs": [], "hold": None}
        mem[cid] = m
        m.pop("unread", None)
        for col in c["waves"]:
            for x in col:
                n = rec["nodes"][x["id"]]
                sig = f"{n.get('moves') or 0}|{x['status']}"
                prev = m["nodes"].get(x["id"])
                m["nodes"][x["id"]] = sig
                if prev == sig or x["status"] not in REPORTED:
                    continue
                if x["status"] == "RUNNING":
                    if x["id"] in m["ran"]:
                        continue
                    m["ran"].append(x["id"])
                if prev is None and x["status"] in FLEET_ENDED | {"SKIPPED", "BLOCKED-BY"} and \
                        float(x.get("ended") or t) < since:
                    continue
                lines.append(f"NODE: {cid}/{x['id']} {x['status']} {x['key']} {x['reason']}".rstrip())
                lines += pr_lines(x)
        qs, merges, closed, stalls, sigs, blocked_prs = [], [], [], [], [], []
        whose = {}  # the words of a need -> who acts on it
        for nd in c["needs_you"]:
            before = len(qs) + len(merges) + len(blocked_prs) + len(closed) + len(stalls)
            if nd["kind"] in ("question", "gate-pr"):
                why = rec["nodes"][nd["node"]].get("not_taken")  # it can change while the node stays WAITING
                sig = f"q|{nd['node']}|{rec['nodes'][nd['node']].get('fleet_moves')}|{nd['question']}" + \
                    (f"|{why}" if why else "")
                if sig not in m["needs"]:
                    qs.append(f"{nd['node']} {nd['question'] or nd['text']}" + (f" ({why})" if why else ""))
            elif nd["kind"] == "merge":
                sig = f"m|{nd['node']}|{nd['pr']}"
                if sig not in m["needs"]:
                    merges.append(f"{nd['node']} {nd['pr'] or '-'}")
            elif nd["kind"] == "blocked-pr":
                sig = f"b|{nd['node']}|{nd['text']}"
                if sig not in m["needs"]:
                    blocked_prs.append(f"{nd['node']} {nd['pr']} {nd['text'].split(' cannot merge: ', 1)[1]}")
            elif nd["kind"] == "closed-pr":
                # the node keeps its status: no NODE: line tells of it
                sig = f"c|{nd['node']}|{nd['pr']}"
                if sig not in m["needs"]:
                    live_w = len(nd["actions"]) == 1  # its worker still runs: only skip --stop
                    closed.append(f"{nd['node']} {nd['pr']}" + (" (its worker still runs)" if live_w else ""))
            elif nd["kind"] == "stalled" and pause_given_up(rec["nodes"][nd["node"]]):
                sig = f"s|{nd['node']}|{rec['nodes'][nd['node']]['pause'].get('at')}"
                if sig not in m["needs"]:
                    stalls.append(nd["text"])
            elif nd["kind"] == "stalled" and usage_stalled(rec["nodes"][nd["node"]]):
                # a usage-limit stall the campaign stopped resuming (waits used, or fleet refused it): its NODE:
                # line, if any, looked like the stalls the campaign waits out itself
                n = rec["nodes"][nd["node"]]
                sig = f"s|{nd['node']}|{n.get('fleet_moves')}|{n.get('limit_waits') or 0}"
                if sig not in m["needs"]:
                    stalls.append(nd["text"])
            else:
                continue
            sigs.append(sig)
            if len(qs) + len(merges) + len(blocked_prs) + len(closed) + len(stalls) > before:
                last = {"question": qs, "gate-pr": qs, "merge": merges, "blocked-pr": blocked_prs, "closed-pr": closed}.get(nd["kind"], stalls)
                whose[last[-1]] = "SESSION" if nd["session"] else "JORGE"
        m["needs"] = sigs
        for who in ("JORGE", "SESSION"):
            for word, found in (("", qs), ("merge", merges), ("blocked-pr", blocked_prs), ("closed-pr", closed), ("stalled", stalls)):
                own = [x for x in found if whose[x] == who]
                if own:
                    lines.append(f"NEEDS {who}: {cid} {word or f'{len(own)} new'}: " + "; ".join(own))
        told = m.get("idle") or []
        lines += [not_started_line(cid, x) for x in c["not_started"] if x["cause"] not in told]
        m["idle"] = sorted({*told, *(x["cause"] for x in c["not_started"])}) if c["not_started"] else []
        hold_kind = (c["hold"] or "").split(":")[0] or None
        if hold_kind != m.get("hold") and state in ("RUNNING",) + tuple(FINAL_STATES):
            # a hold is told only while RUNNING: LIMIT, PAUSED, CAPPED and ORPHANED have their own line
            if c["hold"]:
                lines.append(f"HOLD: {cid} new starts held: {c['hold']}")
            elif m.get("hold"):
                lines.append(f"HOLD: {cid} released")
            m["hold"] = hold_kind
        if state != m["state"]:
            k = c["counts"]
            if state in ("DONE", "PARTIAL"):
                lines.append(f"CAMPAIGN: {cid} {state} {k['done']}/{k['total']} summary: {c['summary'] or '-'}")
            elif m["state"] is not None or state != "RUNNING":
                why = c["reason"]
                if state == "ORPHANED":
                    why = f"its supervisor died; its workers keep running: repair {cid}"
                elif state == "RUNNING" and m["state"] == "ORPHANED" and not why.startswith("repaired"):
                    why = "resumed: a new supervisor took over"
                lines.append(f"CAMPAIGN: {cid} {state} {k['done']}/{k['total']} {why}".rstrip())
            m["state"] = state
    for cid, why in bad:  # said once; live unless its row says that it ended
        live = live or stored_status(cid) not in FINAL_STATES
        m = mem.setdefault(cid, {})
        if not m.get("unread"):
            m["unread"] = True
            lines.append(unreadable_line(cid, why))
    for cid in set(mem) - {r["id"] for r in recs} - {cid for cid, _ in bad}:
        del mem[cid]
    return lines, live


# routine lines, which `status` shows too: a printed one would wake the session that watches (#351)
QUIET_LINE = re.compile(r"HOLD: |NODE: \S+ (?:RUNNING|CI-WAIT|SKIPPED) |CAMPAIGN: \S+ RUNNING ")


def waking(lines):
    """The lines worth waking a session for: without the routine ones and the `  PR:` lines under them."""
    out, quiet = [], False
    for x in lines:
        if not x.startswith("  PR: "):
            quiet = bool(QUIET_LINE.match(x))
        if not quiet:
            out.append(x)
    return out


def open_lines(told, only=None):
    """`OPEN:` per live campaign: the needs that still stand and that the lines `told` do not name, so that a watcher
    started again, or a session after a compaction, sees them all. They wake nobody by themselves."""
    out = []
    for rec in records([]):
        if (only is not None and rec.get("id") != only) or shown_state(rec) in FINAL_STATES:
            continue
        left = [nd for nd in campaign_body(rec, now())["needs_you"]
                if not any(re.search(rf"(?:[ /]){re.escape(str(nd['node'] or rec['id']))}(?: |$)", x) for x in told
                           if x.startswith(("NEEDS ", "NODE: ", "CAMPAIGN: ")))]
        if left:
            out.append(f"OPEN: {rec['id']} {len(left)} still open: " + "; ".join(
                f"{nd['node'] or 'campaign'} {nd['kind']} {nd['question'] or nd['pr'] or nd['text']} ({'session' if nd['session'] else 'Jorge'})"
                for nd in left))
    return out


def watch_poll():
    env = os.environ.get("TEMPO_CAMPAIGN_POLL")
    return min(15.0, float(env) if env else 15.0)


def watch(once=False, max_s=None, cid=None):
    """The campaign watcher, as fleet's. Under the Monitor tool each line is a notification. cid: it watches that
    campaign only, with its own memory and its own one-at-a-time rule, so two sessions that each run a campaign
    never take each other's watcher (or each other's lines)."""
    me = os.getpid()
    deadline = now() + max_s if max_s else None
    name = f"campaign-watch:{cid or 'all'}"

    def claim(w):  # a change starts from {} where there is no memory yet, so nothing has to be read first
        w.update(pid=me, beat=now(), session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
        w.pop("handed", None)
        w.setdefault("since", now())
        w.setdefault("seen", {})

    claimed, first = False, True
    over = f"CAMPAIGN: the watcher ends after {max_s:g} s; start it again to keep watching" if max_s else None
    while True:
        end = None
        try:
            if not claimed:
                with tempo_state.lease(name):
                    tempo_state.change_record("watcher", watch_key(cid), claim)
                claimed = True
            with tempo_state.lease(name, wait=watch_poll()) as held:
                if not held:  # another watcher is at its step: the next poll looks again
                    raise tempo_state.StoreError(f"the lease {name} is held")
                w = watch_file(cid)
                if w.get("pid") != me:
                    print(f"CAMPAIGN: a newer watcher (pid {w.get('pid')}) took over; this one ends", flush=True)
                    return 0
                seen = w.get("seen") or {}
                try:
                    lines, live = watch_step(seen, float(w.get("since") or 0), cid)
                except tempo_os.Unreadable as e:  # skip this poll; what was reported is kept
                    print(f"tempo_campaign: {e}", file=sys.stderr, flush=True)
                    lines, live = [], True
                lines = waking(lines)
                if lines or first:
                    said, first = lines + open_lines(lines, cid), False
                    if said:
                        print("\n".join(said), flush=True)
                w.update(seen=seen, beat=now())
                if not live:
                    end = (f"CAMPAIGN: {cid} is not live; the watcher ends" if cid
                           else "CAMPAIGN: no campaign is live; the watcher ends")
                elif once and lines:
                    end = ""
                elif deadline and now() > deadline:
                    end = over
                if end is not None:
                    w.update(pid=None, beat=None)
                    if end == "":
                        w["handed"] = now()
                _save_watch(w, cid)
        except tempo_os.Unreadable as e:  # the memory cannot be read or written now: the next poll tries again
            print(f"tempo_campaign: {e}", file=sys.stderr, flush=True)
            end = over if deadline and now() > deadline else None
        if end is not None:
            if end:
                print(end, flush=True)
            return 0
        sleep(watch_poll())


# ---------------------------------------------------------------- summary

def ticket_lines(rec, order):
    """One line per ticket of the plan: what its ledger says is finished or left, else what its nodes cover, with no claim
    on the ticket itself."""
    import tempo_ticket
    by = {}
    for nid in order:
        by.setdefault(plan_node(rec, nid).get("ticket"), []).append(nid)
    out = []
    for key, nids in by.items():
        try:
            led = tempo_ticket.load(Path(rec["repo"]) / ".tempo", key) if key else None
        except (OSError, ValueError, SystemExit):  # the last: a key no ledger can have
            led = None
        if led:
            out.append(f"- {tempo_ticket.closing(key, led)}")
            continue
        states = ", ".join(f"{i} {rec['nodes'][i]['status']}" for i in nids)
        out += [f"- {f'Ticket {key}: ' if key else ''}no ledger; this campaign covered {states}"]
    return out


def autopilot_picks(n):
    """What the node's task decided without you, its children's too, as its PR lists it; the session's picks are listed apart."""
    out = []
    for st in [record_of(n), *(record_of({"task_dir": c.get("folder")}) for c in ((record_of(n) or {}).get("children") or {}).values()
                               if isinstance(c, dict))]:
        out += [f"{e['kind']}: {e['question']} Chose: {e['choice']}. Why: {e['why']}" for e in (st or {}).get("decisions") or []
                if e.get("by") != "session" and not e.get("superseded")]
    return [" ".join(x.split()) for x in out]


def write_summary(rec):
    """summary.md beside the plan: whether each ticket is finished, every node with its PRs, then the merge order of the
    open PRs."""
    plan = rec["plan"]
    order = topo(plan) or node_ids(plan)
    k = {s: sum(1 for n in rec["nodes"].values() if n["status"] == s) for s in ("DONE", "SKIPPED")}
    lines = [f"# Campaign {rec['id']}: {rec.get('title') or ''}".rstrip(), "",
             f"{rec['state']} at {stamp()}: {k['DONE']} of {len(order)} done, {k['SKIPPED']} skipped. "
             f"Plan: {rec.get('plan_path')}", "", "## Tickets", "", *ticket_lines(rec, order), "", "## Nodes", ""]
    for nid in order:
        n = rec["nodes"][nid]
        p = plan_node(rec, nid)
        reason = f": {n['reason']}" if n.get("reason") and n["status"] != "DONE" else ""
        lines.append(f"- {nid} {n['status']} {p.get('title') or ''}{reason}".rstrip())
        for pr in n.get("prs") or []:
            lines.append(f"  - PR {pr['url']}  state {pr['state']}  ci {pr['ci']}")
    picks = [(nid, d) for nid in order for d in rec["nodes"][nid].get("picks") or []]
    if picks:
        lines += ["", "## Decisions the campaign session took", ""]
        lines += [f"- {nid}: {d}" for nid, d in picks]
    taken = [f"- {nid}: {x}" for nid in order for x in autopilot_picks(rec["nodes"][nid])]
    if taken:
        lines += ["", "## Decisions the tasks took with their own recommendation", "", *taken]
    try:
        asked = [f"- {a['id']} {a['item']['what']}" for a in tempo_asks.of_campaign(rec["id"])]
    except tempo_state.StoreError as e:
        asked = [f"- not read: {e}"]
    if asked:
        lines += ["", "## Questions still open", "", *asked]
    lines += ["", "## Merge order", ""]
    k = 0
    open_prs = {i: [p["url"] for p in rec["nodes"][i].get("prs") or [] if p.get("state") in ("OPEN", "?")] for i in order}
    lower = lower_branches(rec)
    for line in github_lines(rec):
        left, over = [i for i in line["nodes"] if open_prs[i]], []
        while any(rec["nodes"][i]["status"] == "DONE" for i in left) and rec["nodes"][left[-1]]["status"] != "DONE":
            over.append(left.pop())  # the PR of a skipped or failed node is not the one to merge the stack from
        aside = [i for i in left[:-1] if rec["nodes"][i]["status"] != "DONE" and rec["nodes"][left[-1]]["status"] == "DONE"
                 and not left_over(rec, i, left[-1])]
        left = [i for i in left if i not in aside]
        first = [i for i in line["after"] if open_prs[i]]
        low = next((p["base"] for i in left[:1] for p in rec["nodes"][i].get("prs") or [] if p.get("state") == "OPEN" and p.get("base") in lower),
                   None) if line["after"] else None
        after = f"after {', '.join(first)}" if first else ""
        if low:
            after += (", then " if after else "") + (f"while its base is still {low}, first `/tempo:feature --onto "
                                                    f"{rec['nodes'][left[0]].get('task') or '<task-id>'} move the PR onto its new base`")
        apart = [rec["nodes"][i].get("branch") or i for i in left[1:] if (rec["nodes"][i].get("holds_below") or {}).get("ok") is False]
        notes = merge_notes([{"id": i, "prs": rec["nodes"][i].get("prs") or []} for i in left]).lstrip("; ")
        inside = line["nodes"][:line["nodes"].index(left[-1])] if left else []
        for w in [w for i in inside for w in [left_over(rec, i, left[-1])] if w]:
            notes += ("; " if notes else "") + f"it is stacked on {w}: decide on that PR first"
        for i in over:
            notes += ("; " if notes else "") + f"{i}'s PR {open_prs[i][0]} above it stays open: {i} is {rec['nodes'][i]['status']}"
        for i in aside:
            notes += ("; " if notes else "") + f"{i}'s PR {open_prs[i][0]} is not below it and stays open: {i} is {rec['nodes'][i]['status']}"
        if apart:
            notes += ("; " if notes else "") + f"update {', '.join(apart)} first: it lacks the last change of the PR below it"
        after = (f" ({after})" if after else "") + (f" ({notes})" if notes else "")
        if left[1:]:
            k += 1
            lines.append(f"{k}. {left[-1]} {open_prs[left[-1]][0]}{after}: the top of {' > '.join(left)}. They are one GitHub stack: "
                         f"it merges those below it too.")
            lines += [f"   - {i} {u}" for i in left for u in open_prs[i]]
        else:
            for u in (u for i in left for u in open_prs[i]):
                k += 1
                lines.append(f"{k}. {left[0]} {u}{after}")
    if not k:
        lines.append("Nothing to merge: no PR is open.")
    tops = [(line, left[-1]) for line in pr_lines_of(plan, True) for left in [[i for i in line["nodes"] if open_prs[i]]] if left[1:]]
    if tops:
        lines += ["", "## The whole suite", "", "Each task ran only the tests its change affects. To run everything on a stack before you "
                  "merge it, once, on its top branch:", ""]
        lines += [f"- {' > '.join(i for i in line['nodes'] if open_prs[i])}: `/tempo:verify {rec['nodes'][top].get('branch') or open_prs[top][0]}`"
                  for line, top in tops]
    out = Path(rec.get("plan_path") or rec_dir(rec["id"]) / "plan.json").with_name("summary.md")
    try:
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        out = rec_dir(rec["id"]) / "summary.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


# ---------------------------------------------------------------- node branches

def git(repo, *args, timeout=120):
    try:
        return subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env={**os.environ, "GIT_EDITOR": "true", "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


def read_state(d):
    return tempo_state.read(d)


def node_branches(rec, nid):
    """[{repo, branch, base, url}] for each task branch of the node with an open PR (a workspace task: each child's)."""
    n = rec["nodes"][nid]
    open_urls = [p["url"] for p in n.get("prs") or [] if p.get("state") == "OPEN"]
    if not open_urls:
        return []
    folders = []
    st = read_state(n.get("task_dir")) if n.get("task_dir") else None
    if st:
        folders.append((Path(n["task_dir"]), st))
        for child in (st.get("children") or {}).values():  # keyed by repo or slice; the folder is in the entry
            if isinstance(child, dict) and child.get("folder") and not child.get("dropped") \
                    and not tempo_state.archived(child["folder"]):
                cs = read_state(child["folder"])
                if cs:
                    folders.append((Path(child["folder"]), cs))
    heads = []
    for d, s in folders:
        main = next((e for e in s.get("prs") or [] if e.get("main")), None)
        url = s.get("pr") or (main or {}).get("url")
        if url in open_urls and s.get("task_branch"):
            heads.append({"repo": str((main or {}).get("checkout") or d.parent.parent), "branch": s["task_branch"],
                          "base": (main or {}).get("base") or s.get("pr_base") or s.get("base_branch"), "url": url})
    return heads


def head_ref(repo, branch):
    """The branch on origin (what its PR shows), else the local one."""
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        if git(repo, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
            return ref
    return None


def conflict_files(repo, base, branch):
    """The files a merge of the branch into origin/<base> conflicts in; [] when it merges or git cannot say."""
    git(repo, "fetch", "--quiet", "origin", base, branch)
    head = head_ref(repo, branch)
    if not head:
        return []
    r = git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", f"origin/{base}", head)
    return r.stdout.split()[1:] if r.returncode == 1 else []


def open_pr(n):
    return next((p for p in n.get("prs") or [] if p.get("state") == "OPEN"), None)


def line_pairs(rec):
    """(lower node, upper node, "<head>..<head>") of each two neighbours in a GitHub stack that ended with an open PR: GitHub
    merges the upper one only when it holds the lower one's head, and says nothing until then."""
    nodes, out = rec["nodes"], []
    for line in github_lines(rec):
        left = [i for i in line["nodes"] if open_pr(nodes[i]) and nodes[i]["status"] == "DONE"]
        out += [(low, up, f"{open_pr(nodes[low]).get('head')}..{open_pr(nodes[up]).get('head')}") for low, up in zip(left, left[1:])]
    return out


def look_at_stacks(rec):
    """Ask git, outside the lock, whether each PR of a stack holds the one below it. An answer stands until a head moves."""
    for low, up, pair in line_pairs(rec):
        got = rec["nodes"][up].get("holds_below") or {}
        if got.get("pair") == pair and got.get("ok") is not None:
            continue
        ok, why = contains(rec["repo"], *pair.split(".."), rec["nodes"][low].get("branch"), rec["nodes"][up].get("branch"))
        new = {"pair": pair, "ok": ok, "why": why, "tries": 0 if ok is not None else int(got.get("tries") or 0) + 1}
        rec = update(rec["id"], lambda r: r["nodes"][up].update(holds_below=new) if up in r["nodes"] else False) or rec
    return rec


def contains(repo, low, up, *branches):
    """(whether the commit `up` holds `low`, or None when git cannot say; why not)."""
    if "None" in (low, up):
        return None, "its PR was not read yet"
    known = lambda: all(git(repo, "cat-file", "-e", f"{c}^{{commit}}").returncode == 0 for c in (low, up))  # noqa: E731
    if not known():
        import tempo_base
        try:
            remote = tempo_base.pick_remote(str(repo), branches[-1] if branches else None, None) or "origin"
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
            return None, str(e)
        r = git(repo, "fetch", "--quiet", remote, *(b for b in branches if b))
        if not known():
            return None, ((r.stderr or "").strip().splitlines() or ["the PRs' commits could not be fetched"])[-1]
    r = git(repo, "merge-base", "--is-ancestor", low, up)
    return (r.returncode == 0, "") if r.returncode in (0, 1) else (None, (r.stderr or f"exit {r.returncode}").strip())


# ---------------------------------------------------------------- commands

def new_node():
    return {"status": "PENDING", "reason": "", "fleet_created": None, "started_at": None, "ended_at": None,
            "retries": 0, "usd_prior": 0.0, "usd": None, "prs": [], "prs_at": None, "polled_moves": None,
            "task": None, "task_dir": None, "stage": None, "question": None, "wait_kind": None, "blocked_by": None,
            "moves": 0, "fleet_moves": None, "fleet_reason": "", "required_checks": [], "retry_moves": None,
            "stalled_at": None, "limit_reset": None, "limit_waits": 0, "limit_resume_moves": None,
            "limit_resume_at": None, "limit_refused": None, "queued_resume": None, "resume_note": None,
            "pause": None, "pause_since": None, "pause_refused": None}


def new_record(plan, plan_path, repo, settings, cap, an):
    """The registry record of a campaign about to start."""
    return {"version": 1, "id": plan["id"], "title": plan.get("title") or "", "repo": str(repo), "plan": plan,
            "plan_path": str(plan_path), "plan_md": str(Path(plan_path).with_name("plan.md")), "summary": None,
            "settings": settings, "cap": cap, "state": "RUNNING", "reason": "", "hold": None, "hold_since": None,
            "idle_since": None, "stale_since": None, "supervisor_pid": None, "supervisor_ready": False,
            "started": now(), "ended": None, "moves": 0, "fleet_busy": 0, "est": an["est"], "est_range": an["est_range"], "weights": an["weight"],
            "critical_path": an["critical_path"], "swap": [], "limit": None, "usage": None, "ticked_at": None, "ticked_mono": None, "wake": False, "stop": False,
            "nodes": {n["id"]: new_node() for n in plan["nodes"]}}


def claims_path(rec):
    """One file per repo: the same campaign id in another repo claims other tickets, whose numbers may be the same."""
    return rec_dir(rec["id"]) / f"claims.{hashlib.sha256(rec['repo'].encode()).hexdigest()[:16]}.json"


def claim_nodes(rec, only=None):
    """Claim the tickets of every node still to finish (or of the nodes `only`), sub-tasks included, so nobody takes one
    that waits for its turn (#282). A `plan` node builds nothing: its ticket stays."""
    items, apart = [], []
    for p in rec["plan"]["nodes"]:
        text = f"{p.get('ticket') or ''} {p['request']}"
        takes = p["id"] in only if only else rec["nodes"][p["id"]]["status"] not in ("DONE", "SKIPPED", "FAILED", "ABORTED")
        if p["flow"] != "plan" and takes:
            items.append(f"{p['id']}={text}")
        else:
            apart.append(text)
    for x in tempo_procs.tickets(rec["repo"], "claim", claims_path(rec), *items, apart=apart,
                                 again=f"claim {rec['id']}") if items else []:
        print(x)


def held_back_by(rec, nid):
    """The nodes that go on once `nid` no longer holds them back."""
    return [i for i, m in rec["nodes"].items() if m["status"] == "BLOCKED-BY" and m.get("blocked_by") == nid]


def cmd_claim(a):
    rec = must_load(a.id)
    if rec["state"] in FINAL_STATES:
        raise Refused(f"{a.id} is {rec['state']}")
    claim_nodes(rec)
    return 0


def show_claimed(rec, nodes=None):
    """After a stop, a skip or a replan: the tickets still claimed for work that will not go on. `nodes`: of these,
    else of those that are given up."""
    try:
        nodes = given_up(rec) if nodes is None else nodes
        held = tempo_procs.claimed(claims_path(rec), nodes)
    except tempo_state.StoreError as e:
        print(f"WARN: the claim records cannot be read, so no ticket is named to hand back: {e}")
        return
    if held:
        one = f" {nodes[0]}" if len(nodes) == 1 else ""
        print(f"CLAIMED: {', '.join(held)} still in progress on the tracker; hand back with: unclaim {rec['id']}{one}")


def forget_done(record, items):
    try:
        tempo_procs.forget_claims(record, items)
    except tempo_state.StoreError as e:
        print(f"WARN: the claim records cannot be read, so the tickets of done nodes stay listed: {e}")


def given_up(rec):
    """The nodes whose tickets can be handed back: skipped or replanned out, and once the campaign is over each one
    neither done nor at work."""
    over = rec["state"] in FINAL_STATES
    held = {e.get("item") for e in claim_entries(rec)}
    return sorted(i for i in held if i not in rec["nodes"] or rec["nodes"][i]["status"] == "SKIPPED"
                  or (over and rec["nodes"][i]["status"] != "DONE" and not may_run(rec["nodes"][i])))


def claim_entries(rec):
    return list(tempo_state.records("claims", f"{tempo_procs.claims_name(claims_path(rec))}/").values())


def cmd_unclaim(a):
    rec = must_load(a.id)
    try:
        nodes, claims = given_up(rec), claim_entries(rec)
    except tempo_state.StoreError as e:
        print(f"WARN: the claim records cannot be read, so no ticket is handed back: {e}")
        return 1
    if a.node:
        if a.node not in nodes and any(e.get("item") == a.node for e in claims):
            raise Refused(f"{a.node} is {rec['nodes'][a.node]['status']} and {a.id} is {rec['state']}: skip it or stop "
                          f"the campaign first")
        nodes = [a.node] if a.node in nodes else []
    if not nodes:
        print("UNCLAIM: nothing to hand back")
        return 0
    print("\n".join(tempo_procs.tickets(rec["repo"], "unclaim", claims_path(rec), *nodes)))
    return 0


def live_campaign_keys(skip=None):
    """{key: campaign id} of the campaigns that are not over. Refused while one cannot be read that is not known to be
    over (the state column of its row): it may be live, and which keys it holds is not known."""
    out, bad = {}, []
    found = records(bad)
    bad = [(cid, why) for cid, why in bad if cid != skip and stored_status(cid) not in FINAL_STATES]
    if bad:
        raise Refused("\n".join(["a campaign cannot be read, so the keys it holds are not known; nothing was started",
                                 *(unreadable_line(cid, why) for cid, why in bad)]))
    for r in found:
        if r["id"] == skip or r["state"] in FINAL_STATES:
            continue
        for p in r["plan"]["nodes"]:
            out[p["key"]] = r["id"]
    return out


def cmd_start(a):
    p = Path(a.plan).expanduser().resolve()
    _, named = load_plan(p)
    if isinstance(named, dict) and ID_RE.match(str(named.get("id") or "")):
        load(named["id"])  # a record that cannot be read refuses the start before anything is written
    lines = []
    fl = fleet_records()
    live = {r.get("key") for r in fl or [] if r.get("status") not in FLEET_ENDED}
    got = run_check(p, live_keys=live, out=lines.append)
    for x in lines:
        print(x)
    if not got:
        raise Refused("the plan has errors; fix them and check again")
    plan, an, settings, _ = got
    asks = [n["id"] for n in plan["nodes"] if n.get("questions")]
    if asks:
        raise Refused(f"open questions on {', '.join(asks)}: answer them (into decided) or drop those nodes first")
    if an["landed"]:
        raise Refused(f"{', '.join(an['landed'])}: {LANDED} drop those nodes, or put `{tempo_procs.LANDED_OK}: <what is left>` "
                      f"into their decided")
    cid = plan["id"]
    old = load(cid)
    if old and old["state"] not in FINAL_STATES:
        raise Refused(f"campaign {cid} is already {shown_state(old)}; status {cid}, or stop {cid} first")
    taken = [n["key"] for n in plan["nodes"] if n["key"] in live]
    if taken:
        raise Refused(f"{', '.join(taken)} live in the fleet; wait for them, stop them, or drop them from the plan")
    other = live_campaign_keys(skip=cid)
    taken = [f"{n['key']} ({other[n['key']]})" for n in plan["nodes"] if n["key"] in other]
    if taken:
        raise Refused(f"{', '.join(taken)} belong to another live campaign")
    repo = Path(a.repo).expanduser().resolve() if a.repo else Path(plan["repo"])
    if not repo_ok(repo):
        raise Refused(f"{repo} is neither a git checkout nor a TEMPO workspace root")
    try:
        settings, cap = resolve_config(repo)
    except Exception as e:
        raise Refused(f"the repo's TEMPO config does not resolve: {str(e).strip()[:1000]}")
    settings["stacks_off"] = got[2]["stacks_off"]
    an = analyze(plan, settings, cap)
    rec = new_record(plan, p, repo, settings, cap, an)
    tempo_state.new_record("campaign", cid, rec)  # an ended campaign of the same id stays, replaced
    log(cid, f"start: {len(plan['nodes'])} nodes from {p}")
    if old:  # what the earlier campaign of this id finished is not this one's to hand back
        forget_done(claims_path(old), [i for i, n in old["nodes"].items() if n["status"] == "DONE"])
    claim_nodes(rec)  # before the supervisor: a worker's own start sync would hide what its card was
    rec = must_load(cid)
    if rec["state"] in FINAL_STATES:  # `stop` came during the claim
        show_claimed(rec)
        raise Refused(f"{cid} is {rec['state']}: {rec.get('reason')}; nothing was started")
    try:
        pid = spawn_supervisor(cid)
    except RuntimeError as e:
        msg = str(e)
        update(cid, lambda r: r.update(state="STOPPED", reason=msg, ended=now()))
        show_claimed(load(cid))
        raise Refused(msg)
    nw = max(an["waves"].values(), default=-1) + 1
    print(f"CAMPAIGN: {cid} RUNNING {len(plan['nodes'])} nodes, {nw} waves, supervisor {pid}")
    print(f"WATCH: {watch_cmd(cid, '--wait')}")
    return 0


def revive(cid):
    """A DONE or PARTIAL campaign whose node runs again is RUNNING again, with a supervisor."""
    rec = load(cid)
    if rec and rec["state"] in ("DONE", "PARTIAL"):
        update(cid, lambda r: r.update(state="RUNNING", ended=None, reason="")
               if r["state"] in ("DONE", "PARTIAL") else False)
        log(cid, "running again")
    try:
        ensure_supervisor(cid)
    except RuntimeError as e:
        print(f"WARN: {e}; run repair {cid}", file=sys.stderr)


def cmd_pause(a):
    rec = must_load(a.id)
    if rec["state"] in FINAL_STATES:
        raise Refused(f"{a.id} is {rec['state']}")
    # PAUSED outranks LIMIT: the supervisor keeps reading the limit (status shows it) but starts and resumes
    # nothing until `resume ID`, which hands it back (LIMIT again at once while the limit holds)
    update(a.id, lambda r: r.update(state="PAUSED", reason="paused by you", wake=True))
    print(f"CAMPAIGN: {a.id} PAUSED paused by you; running nodes go on to their own stops")
    return 0


def cmd_resume(a):
    if a.node:
        return node_cmd(a.id, a.node, "resume", a.words, a.by)
    must_load(a.id)  # before the lease: a missing id takes none
    with tempo_state.lease(f"campaign-stop:{a.id}"):  # a `stop` still at work ends first: its last writes would undo this resume
        return resume_campaign(a)


def resume_campaign(a):
    rec = must_load(a.id)
    shown = shown_state(rec)
    if rec["state"] in ("DONE", "PARTIAL"):
        raise Refused(f"{a.id} is {rec['state']}; resume one of its nodes with resume {a.id} NODE, or start again")
    if rec["state"] == "STOPPED":
        other = live_campaign_keys(skip=a.id)
        taken = [f"{p['key']} ({other[p['key']]})" for p in rec["plan"]["nodes"] if p["key"] in other]
        if taken:
            raise Refused(f"{', '.join(taken)} belong to another live campaign")
    try:
        _, cap = resolve_config(rec["repo"])
    except Exception as e:
        raise Refused(f"the repo's TEMPO config does not resolve: {str(e).strip()[:1000]}")
    old_cap = int(rec.get("cap") or 3)
    stopped = rec["state"] == "STOPPED"
    caps = a.max_usd is not None or a.max_hours is not None
    if rec["state"] in ("RUNNING", "LIMIT") and shown != "ORPHANED" and not caps and cap == old_cap:
        if rec["state"] == "LIMIT":
            raise Refused(f"{a.id} waits out a usage limit ({rec.get('reason')}); it resumes by itself")
        raise Refused(f"{a.id} is RUNNING; nothing to resume")
    reads = {}  # of the nodes `stop` set out to end and never wrote an end for
    for nid, n in rec["nodes"].items() if rec["state"] == "STOPPED" else ():
        if n.get("stop_ended") and may_run(n):
            key = plan_node(rec, nid)["key"]
            reads[nid] = own_fleet(n, key)
            if reads[nid][0] == "unknown":
                raise Refused(f"fleet could not be read for {key}; nothing changed")

    queued = []

    def go(r):
        if a.max_usd is not None:
            r["settings"]["max_usd"] = a.max_usd
        if a.max_hours is not None:
            r["settings"]["max_hours"] = a.max_hours
        still = cap_reason(r, now())
        if r["state"] in ("CAPPED", "STOPPED") and still:
            raise Refused(f"{a.id} is still over its cap ({still}); raise it with --max-usd N or --max-hours N")
        r["cap"] = cap
        if r["state"] == "STOPPED":
            r.update(ended=None, stop=False, limit=None, idle_since=None, stale_since=None)
            queued[:] = queue_stopped(r, reads)
        if r["state"] != "LIMIT":  # a usage limit is the supervisor's to lift, at the reset
            r.update(state="RUNNING", reason="resumed by you")
        r["wake"] = True
    rec = update(a.id, go)
    for nid in queued:
        log(a.id, f"{nid}: queued to run again: {STOPPED_NOTE}")
    if stopped:
        claim_nodes(rec)  # what was handed back since the stop
    try:
        pid = ensure_supervisor(a.id)
    except RuntimeError as e:
        raise Refused(str(e))
    if rec["state"] == "LIMIT":
        print(f"CAMPAIGN: {a.id} LIMIT {rec.get('reason')}; it resumes by itself; supervisor {pid}")
    else:
        print(f"CAMPAIGN: {a.id} RUNNING resumed by you; supervisor {pid}")
    if cap != old_cap:
        print(f"CAMPAIGN: {a.id} fleet cap {old_cap} -> {cap}")
    return 0


def node_cmd(cid, nid, verb, words, by=None):
    rec = must_load(cid)
    n = must_node(rec, nid)
    key = plan_node(rec, nid)["key"]
    text = " ".join(words or []).strip()
    if verb == "answer" and not text:
        raise Refused("no answer: answer ID NODE -- <text>")
    pick = text if by == "session" and text else None
    if pick:
        why = tempo_asks.pick_refused(n.get("task_dir"), pick)
        if why:
            raise Refused(f"{nid}: {why}; nothing sent")
        text = SESSION_PICK + pick
        asks = tempo_asks.asked_of(n.get("task_dir"))

    def picked():
        if pick:
            update(cid, lambda r: r["nodes"][nid].setdefault("picks", []).append(f"{asks}: {pick}" if asks else pick))

    def reclaim():  # an ended node goes on: its tickets may have been handed back since
        if n["status"] in ("FAILED", "ABORTED"):
            claim_nodes(must_load(cid), only=[nid, *held_back_by(rec, nid)])

    def refuse(r):
        m = must_node(r, nid)
        if r["state"] == "STOPPED":
            raise Refused(f"{cid} is STOPPED; resume {cid} continues it")
        if m["status"] in NOT_STARTED:
            raise Refused(f"{nid} is {m['status']}: it has not started" +
                          ("; retry it or skip it" if m["status"] == "BLOCKED-BY" else ""))
        if replanning(r):
            raise Refused(f"a replan of {cid} is being applied; try again once it is done")
        if verb == "resume" and not text and m["status"] == "DONE" and not m.get("pause"):
            # fleet would relaunch the finished task; a merge of its PR needs nothing (the supervisor reads it)
            raise Refused(f"{nid} is DONE: nothing to resume; the supervisor sees a merge of its PR by itself")
        if on_its_way(m, m.get("fleet_moves")):
            raise Refused(f"{nid} is being resumed now; try again in a minute")
        return m
    refuse(rec)
    fl = fleet_records()  # before the node's own record, which is then the newer of the two
    kind, j = own_fleet(n, key)
    if kind == "unknown":
        raise Refused(f"fleet could not be read for {key}; nothing sent")
    if kind == "none":
        raise Refused(f"{key} in the fleet is not {nid}'s worker (it is gone, or the key was used again): "
                      f"nothing sent")
    j.setdefault("task_next", (j.get("task_state") or {}).get("next"))  # as the list carries it
    by_key = {**{r.get("key"): r for r in fl or []}, key: j}
    rows = list(by_key.values())
    got = {}
    sessions = session_list(rec, rows)
    open_waits = tempo_notify.question_waits(j.get("task_dir") or n.get("task_dir")) if pick else []

    def claim(r):  # on the record as it is now, so two callers never take the same room
        sync(r, by_key, now(), {p.get("key") for p in r["plan"]["nodes"]} - set(by_key))
        m = must_node(r, nid)
        if m["status"] == "WAITING":
            apply_poll(r, nid, j, now())  # so its kind of wait is known
        refuse(r)
        # an `answer` to a worker neither WAITING nor RUNNING goes to fleet as it is: fleet refuses it and starts
        # nothing (a RUNNING one it hands to `resume`, so that one needs room). What is queued stays
        if verb == "answer" and j.get("status") not in ("WAITING", "RUNNING"):
            return None
        held = holds(r, m)
        if fl is None and not held:
            raise Refused(f"fleet could not be read for {key}; nothing sent")
        ok, why = has_room(r, nid, rows, sessions)
        old = m.get("queued_resume")
        clear_queued(m)
        m["queued_resume"] = {"verb": verb, "words": text, "moves": int(j.get("moves") or 0),
                              "sent_at": now() if ok else None, "why": None if ok else why, "open": ok}
        if pick and not ok:  # the one question it answers stays silent while the entry waits to be sent
            got["silenced"] = open_waits if len(open_waits) == 1 else []
            m["queued_resume"]["waits"] = [[str(f), s] for f, s in got["silenced"]]
        if ok:
            got.update(claim=dict(m["queued_resume"]), held=held, replaced=old and old["verb"])
        else:
            got["why"], got["status"] = why, m["status"]
            r["wake"] = True
    update(cid, claim)
    if "why" in got:
        for folder, seq in got.get("silenced") or []:  # outside the campaign lock: a cancel is a network call
            tempo_notify.cancel_emergency(folder, seq)
        picked()
        reclaim()
        revive(cid)
        rec = load(cid)
        state = "" if rec["state"] == "RUNNING" else f"; the campaign is {rec['state']} ({rec.get('reason') or '-'})"
        print(f"NODE: {cid}/{nid} {got['status']} queued: your {verb} is sent when admission lets it "
              f"({got['why']}){state}")
        return 0
    # A campaign node has no fleet-watcher line to act on: the campaign's own watcher reports it (the NOTIFY line off)
    r = fleet(verb, key, *(["--", text] if text else []), env={"TEMPO_FLEET_NOTIFY_LINE": "0"})
    if r.stdout:
        print(r.stdout.rstrip())
    if r.stderr:
        print(r.stderr.rstrip(), file=sys.stderr)
    if "claim" in got:
        note = got["replaced"] and (f"queued {got['replaced']} dropped: a second command replaced it, and that one "
                                    f"did not get through")
        settle(cid, nid, got["claim"], r.returncode, got["held"], j, note)
    if r.returncode == 0:
        picked()
        reclaim()
    # 127 (timed out or crashed) with a claim kept: a supervisor sends it again once it lapses
    if r.returncode == 0 or (r.returncode == 127 and got.get("held") is False):
        revive(cid)
    return 0 if r.returncode == 0 else 1


def cmd_answer(a):
    return node_cmd(a.id, a.node, "answer", a.text, a.by)


def release_pauses(rec, ids):
    """Nobody resumes these nodes' workers once they leave the campaign (`stop --keep-workers`, or a plan node that
    is DONE at any `stop` or replan): withdraw or resume this campaign's pause on each."""
    if not ids:
        return
    fl = fleet_records()
    by_key = {r.get("key"): r for r in fl or []}
    for nid in ids:
        n = rec["nodes"][nid]
        key = plan_node(rec, nid)["key"]
        hint = f"run tempo_fleet.py resume {key}"
        if fl is None:
            print(f"WARN: {nid}: the fleet could not be read; if it is paused, {hint}")
            continue
        r = by_key.get(key)
        if r is None or not ours(n, r) or (r.get("pause") or {}).get("by") != campaign_owner(rec["id"]):
            continue
        got = fleet("resume", key, "--by", campaign_owner(rec["id"]))
        if got.returncode != 0:
            print(f"WARN: {nid}: its pause stays ({last_line(got)}): {hint}")


def stop_unreadable(cid):
    """`stop` of a stored record that cannot be read: its row says STOPPED, and nothing else is read or written."""
    status = stored_status(cid)
    if status in FINAL_STATES:
        print(f"CAMPAIGN: {cid} already {status}")
        return 0
    tempo_state.set_row_status("campaign", cid, "STOPPED")
    print(f"CAMPAIGN: {cid} STOPPED; its record cannot be read, so its workers in the fleet are untouched: see them "
          f"with tempo_fleet.py status, and end one with tempo_fleet.py stop KEY")
    return 0


def cmd_stop(a):
    try:
        must_load(a.id)  # before the lease: a missing id takes none
    except tempo_state.StoreError:
        bad = []
        records(bad)  # a store that is busy or cannot be opened raises here: only a damaged row is stopped blind
        if a.id not in [cid for cid, _ in bad] or stored_status(a.id) is None:
            raise
        return stop_unreadable(a.id)
    with tempo_state.lease(f"campaign-stop:{a.id}"):  # held to the end, so `resume ID` waits for this stop
        return stop_campaign(a)


def stop_campaign(a):
    """A node is ABORTED only once fleet stopped its worker (or its record shows it ended). A stop that fails or
    times out leaves the node as it was, with a WARN: `stop ID` again tries those nodes once more."""
    rec = must_load(a.id)
    left = [i for i, n in rec["nodes"].items() if may_run(n)]
    if rec["state"] in FINAL_STATES and not (rec["state"] == "STOPPED" and left and not a.keep_workers):
        print(f"CAMPAIGN: {a.id} already {rec['state']}")
        return 0
    recs = fleet_records()  # before the first write: a worker it shows ended is not this stop's to mark
    new = []  # the marks this run sets
    if rec["state"] not in FINAL_STATES:
        def halt(r):
            r.update(state="STOPPED", reason="stopped by you", stop=True, ended=now(), hold=None)
            for n in r["nodes"].values():
                if not (n.get("queued_resume") or {}).get("sent_at"):  # a sent one: its worker may run by now
                    clear_queued(n)
            if not a.keep_workers:
                new[:] = mark_ending(r, recs)
        kill_supervisor(update(a.id, halt))  # the supervisor as the write that stops every later claim found it
    else:
        update(a.id, lambda r: new.extend(mark_ending(r, recs)))
    rec = load(a.id)
    release_pauses(rec, [i for i, n in rec["nodes"].items() if plan_done(rec, i) or (a.keep_workers and live_node(n))])
    failed = []
    for nid, n in rec["nodes"].items():
        # one still queued after `halt` was sent, lapsed or not: its worker may run by now
        if not may_run(n) or a.keep_workers:
            continue
        key = plan_node(rec, nid)["key"]
        adopted = {}
        if n["status"] == "STARTING" and not n.get("fleet_created"):
            # no tick read its record yet: keep it, or `resume ID` would take the worker as someone else's
            kind, j = own_fleet(n, key)
            if kind == "ours":
                adopted = {"fleet_created": j.get("created")}
        end, text = stop_own(n, key, "stopped with the campaign")
        if end is None:
            why = f"{text}; its worker may still run"
            failed.append(nid)
            print(f"WARN: {nid}: {why}: run stop {a.id} again, or tempo_fleet.py stop {key}")
            update(a.id, lambda x: x["nodes"][nid].update(reason=why))
            continue
        print(text)
        # it had ended and only your sent command made it one to stop: its own end stands
        ended = n["status"] in FLEET_ENDED and end[1] in ("ended before the stop",
                                                          "no worker of its own was left in the fleet")
        unmark = nid in new and (ended or (recs is None and end[1] == "ended before the stop"))

        def write(x):
            m = x["nodes"][nid]
            if unmark:
                m.pop("stop_ended", None)
            if ended:
                m["queued_resume"] = None
                return
            m.update(status=end[0], reason=end[1], queued_resume=None,
                     ended_at=None if end[0] == "READY" else now(), **adopted,
                     **({"started_at": None} if end[0] == "READY" else {}))
        update(a.id, write)

    close_summarized(a.id, lambda r: r.update(supervisor_pid=None, stop=False))
    kept = "; workers kept running" if a.keep_workers else ""
    if failed:
        kept = f"; {', '.join(failed)} may still run (fleet stop failed)"
    print(f"CAMPAIGN: {a.id} STOPPED stopped by you{kept}")
    show_claimed(load(a.id))
    return 1 if failed else 0


def cmd_retry(a):
    rec = must_load(a.id)
    n = must_node(rec, a.node)
    if rec["state"] == "STOPPED":
        raise Refused(f"{a.id} is STOPPED; resume {a.id} continues it")
    target = a.node
    if n["status"] == "BLOCKED-BY":
        target = n.get("blocked_by")
        print(f"NOTE: {a.node} waits on {target}, which did not finish: retrying {target}")
        n = rec["nodes"][target]
    closed = any(p.get("state") == "CLOSED" for p in n.get("prs") or [])
    rebuild = bool(a.rebuild)
    if rebuild and not (n["status"] == "DONE" and any(p.get("state") == "OPEN" and p.get("merge") == "conflicts"
                                                      for p in n.get("prs") or [])):
        raise Refused(f"{target} is {n['status']}; retry --rebuild takes a DONE node whose open PR conflicts")
    if rebuild and built_on(rec, target):
        raise Refused(f"{target}: {moves_it(rec, target)}")
    queued = n.get("retry_queued") if a.now and n["status"] in ("READY", "PENDING") else None
    if n["status"] == "PENDING" and queued != "resume":  # an unmet edge sent your queued resume back
        queued = None
    if not queued and not rebuild and n["status"] not in ("FAILED", "ABORTED") \
            and not (closed and n["status"] in FLEET_ENDED):
        raise Refused(f"{target} is {n['status']}; retry takes a FAILED, ABORTED or BLOCKED-BY node, or one whose "
                      f"PR was closed")
    if replanning(rec):
        raise Refused(f"a replan of {a.id} is being applied; retry once it is done")
    if failed_landed(n):  # your retry says that work is left on the merged ticket
        update(a.id, lambda r: r["nodes"][target].update(landed_ok=True))
    if on_its_way(n, n.get("fleet_moves")):
        raise Refused(f"{target} is being resumed now; try again in a minute")
    if queued == "fresh":  # a fresh start always goes through admission
        print_waiting(a.id, target)
        return 0

    def changed():
        return Refused(f"{target} changed meanwhile (now {load(a.id)['nodes'][target]['status']}); see status {a.id}")

    status = "READY"
    if a.now or closed or rebuild:
        # the count is reset in run_again's own claim: a separate write first would let a tick see a retry due and
        # run the node at the same time
        status = run_again(a.id, target, "retried by you", count=False, reset=True, rebuild=rebuild)
        if status is None:
            raise changed()
        if status == "READY":
            def mark(r):
                m = r["nodes"][target]
                if m["status"] != "READY":
                    return False
                m["retry_queued"] = "fresh"
            update(a.id, mark)
    else:
        seen = (n["status"], n.get("moves"))
        claimed = []

        def queue(r):
            m = r["nodes"].get(target)
            if (not m or (m["status"], m.get("moves")) != seen or r["state"] == "STOPPED" or replanning(r)
                    or on_its_way(m, m.get("fleet_moves"))):
                return False
            m.update(status="READY", retry_queued="resume", retry_reason=m.get("reason") or m.get("fleet_reason"),
                     retries=0, ended_at=None, blocked_by=None, question=None, wait_kind=None, prs=[], prs_at=None,
                     polled_moves=None)
            clear_queued(m)
            claimed.append(1)
        update(a.id, queue)
        if not claimed:
            raise changed()

    again = [target]  # their tickets may have been handed back since

    def unblock(r):
        for i, m in r["nodes"].items():
            if m["status"] == "BLOCKED-BY" and m.get("blocked_by") == target:
                again.append(i)
                m.update(status="PENDING", blocked_by=None, reason="")
    update(a.id, unblock)
    claim_nodes(must_load(a.id), only=again)
    revive(a.id)
    if status == "READY":
        print_waiting(a.id, target)
    else:
        print(f"NODE: {a.id}/{target} {status} fleet resumed it")
    return 0


def print_waiting(cid, nid):
    """Say that the node waits for admission, and why when the campaign admits nothing now; its reason says the
    same."""
    words = []

    def say(r):
        words[:] = ["it starts when admission lets it"]
        if r["state"] != "RUNNING":
            words[0] = f"waits: the campaign is {r['state']} ({r.get('reason') or '-'}); {words[0]}"
        m = r["nodes"][nid]
        if m["status"] != "READY":
            return False
        m["reason"] = words[0]
    update(cid, say)
    print(f"NODE: {cid}/{nid} READY {words[0]}")


def cmd_skip(a):
    rec = must_load(a.id)
    n = must_node(rec, a.node)
    if n["status"] == "SKIPPED":
        print(f"NODE: {a.id}/{a.node} SKIPPED")
        return 0
    if in_flight(n):
        raise Refused(f"{a.node} is being resumed now; try again in a minute")
    seen = (n["status"], n.get("moves"), n.get("started_at"))
    stopped = may_run(n)
    moves = None  # of the worker's record read after its stop
    if stopped:
        if not a.stop:
            why = (f" is {n['status']};" if live_node(n)
                   else f": your {n['queued_resume']['verb']} may have reached its worker;")
            raise Refused(f"{a.node}{why} skip it with --stop to stop its worker first")
        end, text = stop_own(n, plan_node(rec, a.node)["key"], "skipped by you", rec=rec)
        if end is None:
            raise Refused(text)
        print(text)
        kind, j = own_fleet(n, plan_node(rec, a.node)["key"])
        if kind == "unknown" or (kind == "ours" and fleet_shown(j) not in FLEET_ENDED):
            raise Refused(f"{a.node} may run again since its stop; see status {a.id}, then skip it again")
        moves = None if j is None else int(j.get("moves") or 0)
    left = {}

    def mark(r):
        # only the node as read here: never over a start or a retry the supervisor claimed meanwhile (STARTING, or
        # READY for a fresh start), whose worker would then run under a SKIPPED node. After a stop, the stopped
        # worker's own later moves (to its end, or a sync from RUNNING to WAITING) are no claim.
        m = r["nodes"][a.node]
        same = (m["status"], m.get("moves"), m.get("started_at")) == seen
        resumed = stopped and (on_its_way(m, m.get("fleet_moves") if moves is None else moves)
                               or (moves is not None and live_node(m) and int(m.get("fleet_moves") or 0) > moves))
        if in_flight(m) or resumed or (not same and not (stopped and m.get("started_at") == seen[2]
                                              and m["status"] not in ("STARTING", "READY"))):
            left["status"] = m["status"]
            return False
        m.update(status="SKIPPED", reason="skipped by you", blocked_by=None, ended_at=now())
        clear_queued(m)
    update(a.id, mark)
    if left:
        raise Refused(f"{a.node} changed meanwhile (now {left['status']}); see status {a.id}, then skip it again")
    print(f"NODE: {a.id}/{a.node} SKIPPED")
    for e in outgoing(rec["plan"], a.node):
        print(f"WARN: {e['to']} depends on {a.node} ({e['kind']}): its edge now counts as met")
    show_claimed(rec, [a.node])
    freed = held_back_by(rec, a.node)
    if rec["state"] != "STOPPED":
        if freed:
            claim_nodes(must_load(a.id), only=freed)
        revive(a.id)
    return 0


NODE_FIELDS = ("key", "ticket", "title", "flow", "lane", "heavy", "heavy_why", "weight", "estimate_hours", "priority",
               "request", "decided", "questions")
LOCKED_FIELDS = ("key", "flow", "lane", "request", "decided")


def plan_diff(old, new):
    """(lines, counts, changed fields per node, edge changes per target) of a replan."""
    ob = {n["id"]: n for n in old["nodes"]}
    nb = {n["id"]: n for n in new["nodes"]}
    lines, cnt = [], {"+": 0, "-": 0, "~": 0}
    changed, edge_to = {}, set()
    for i in nb:
        if i not in ob:
            lines.append(f"+ node {i}")
            cnt["+"] += 1
    for i in ob:
        if i not in nb:
            lines.append(f"- node {i}")
            cnt["-"] += 1
    for i in nb:
        if i in ob:
            f = []
            for k in NODE_FIELDS:
                a, b = ob[i].get(k), nb[i].get(k)
                if a != b:
                    f.append(f"{k} {a}>{b}" if k in ("lane", "flow", "priority", "weight", "heavy", "key")
                             else k)
                    changed.setdefault(i, []).append(k)
            if f:
                lines.append(f"~ node {i}: {', '.join(f)}")
                cnt["~"] += 1
    oe = {(e["from"], e["to"]): e for e in old.get("edges") or []}
    ne = {(e["from"], e["to"]): e for e in new.get("edges") or []}
    for k, e in ne.items():
        if k not in oe:
            lines.append(f"+ edge {k[0]} > {k[1]} ({e['kind']})")
            cnt["+"] += 1
            edge_to.add(k[1])
        elif kind_of(oe[k]) != kind_of(e):
            lines.append(f"~ edge {k[0]} > {k[1]} {oe[k]['kind']}>{e['kind']}")
            cnt["~"] += 1
            edge_to.add(k[1])
    for k in oe:
        if k not in ne:
            lines.append(f"- edge {k[0]} > {k[1]}")
            cnt["-"] += 1
            edge_to.add(k[1])
    return lines, cnt, changed, edge_to


def replan_refusal(rec, new, changed, edge_to, stopping=()):
    """Why this replan cannot apply to the record as it is now, else None. stopping: the removed nodes whose
    workers `--stop` stops."""
    for i in sorted(i for i, n in rec["nodes"].items() if n["status"] not in NOT_STARTED
                    or (n.get("retry_queued") == "resume" and n["status"] != "SKIPPED")):
        bad = [k for k in changed.get(i, []) if k in LOCKED_FIELDS]
        if i in edge_to:
            bad.append("incoming edges")
        if bad:
            return (f"{i} has started; its {', '.join(bad)} cannot change (only its priority and outgoing "
                    f"edges can): skip it and add a new node instead")
    keep = {n["id"] for n in new["nodes"]}
    live = [i for i, n in rec["nodes"].items() if i not in keep and i not in stopping and may_run(n)]
    if live:
        return (f"{', '.join(live)} {'is' if len(live) == 1 else 'are'} live; replan with --stop to stop "
                f"{'its worker' if len(live) == 1 else 'their workers'} first")
    return None


def cmd_replan(a):
    rec = must_load(a.id)
    if rec["state"] in FINAL_STATES:
        raise Refused(f"{a.id} is {rec['state']}; plan a new campaign instead")
    own = {n["key"] for n in rec["plan"]["nodes"]}
    lines = []
    got = run_check(a.plan, own_keys=own, write=False, out=lines.append)
    if not got:
        print("\n".join(lines))
        raise Refused("the new plan has errors")
    new, _, asked, _ = got
    if new["id"] != a.id:
        raise Refused(f"the new plan's id is {new['id']}, not {a.id}")
    if Path(new["repo"]).resolve() != Path(rec["plan"]["repo"]).resolve():
        raise Refused(f"the new plan's repo is {new['repo']}, not {rec['plan']['repo']}")
    diff, cnt, changed, edge_to = plan_diff(rec["plan"], new)
    rec = must_load(a.id)  # check took seconds (config, fleet): judge the nodes as they are now
    keep = {n["id"] for n in new["nodes"]}
    gone = [i for i in rec["nodes"] if i not in keep]
    live = [i for i in gone if may_run(rec["nodes"][i])]
    why = replan_refusal(rec, new, changed, edge_to, stopping=live if a.stop else ())
    if why:
        raise Refused(why)
    for x in diff:
        print(x)
    if a.dry_run:
        print("REPLAN: dry run, nothing changed")
        return 0
    try:
        return replan_apply(a, new, diff, cnt, changed, edge_to, gone, asked["stacks_off"])
    finally:
        me = os.getpid()
        update(a.id, lambda r: r.update(replanning=None) if (r.get("replanning") or {}).get("pid") == me else False)


def replan_apply(a, new, diff, cnt, changed, edge_to, gone, stacks_off=None):
    """The replan, under a hold on new starts and retries (`replanning`): judged again under the lock, then the
    removed live workers stopped (each must stop, else nothing is applied), then the plan applied. stacks_off: what
    GitHub said of its stacks (stack_check); None keeps the answer the campaign has."""
    live = []

    def hold(r):
        if replanning(r):
            raise Refused(f"another replan of {a.id} is being applied; try again once it is done")
        live[:] = [i for i in gone if may_run(r["nodes"][i])]
        why = replan_refusal(r, new, changed, edge_to, stopping=live if a.stop else ())
        if why:
            raise Refused(f"{why} (it changed during the replan; nothing was applied)")
        r["replanning"] = {"pid": os.getpid(), "at": now()}
    rec = update(a.id, hold)
    if rec is None:
        raise Missing(f"no campaign {a.id}")
    stopped, failed = {}, []
    for i in live:
        end, text = stop_own(rec["nodes"][i], plan_node(rec, i)["key"], "stopped by the replan", rec=rec)
        if end is None:
            failed.append(f"{i}: {text}")
        else:
            print(text)
            stopped[i] = end
    if failed:
        def note(r):
            for i, end in stopped.items():
                r["nodes"][i].update(status=end[0], reason=end[1], ended_at=now())
        update(a.id, note)
        done = f"; {', '.join(stopped)} stopped" if stopped else ""
        raise Refused(f"{'; '.join(failed)}; nothing was applied{done}")
    release_pauses(rec, [i for i in gone if i in rec["nodes"] and plan_done(rec, i)])  # before they leave the plan
    settings = dict(rec["settings"])
    if stacks_off is not None:
        settings["stacks_off"] = stacks_off
    an = analyze(new, settings, rec.get("cap"))

    def apply(r):
        # the supervisor may have started a node since the check above: judge again under the lock, so a node
        # never starts with an old request or leaves the plan while its worker runs
        why = replan_refusal(r, new, changed, edge_to, stopping=live)
        if why:
            raise Refused(f"{why} (it changed during the replan; nothing was applied)")
        r["plan"] = new
        r["settings"]["stacks_off"] = settings.get("stacks_off")
        r["title"] = new.get("title") or r.get("title")
        for i in gone:
            r["nodes"].pop(i, None)
        for n in new["nodes"]:
            r["nodes"].setdefault(n["id"], new_node())
        r.update(est=an["est"], est_range=an["est_range"], weights=an["weight"], critical_path=an["critical_path"], wake=True)
        r["replans"] = int(r.get("replans") or 0) + 1
    update(a.id, apply)
    plan_file = Path(rec["plan_path"])
    k = 1
    while plan_file.with_name(f"plan.{k}.json").exists():
        k += 1
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    if plan_file.exists():
        plan_file.with_name(f"plan.{k}.json").write_text(plan_file.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        plan_file.with_name(f"plan.{k}.json").write_text(json.dumps(rec["plan"], indent=1), encoding="utf-8")
    plan_file.write_text(json.dumps(new, indent=1) + "\n", encoding="utf-8")
    plan_file.with_name("plan.md").write_text(render_plan(new, an, settings), encoding="utf-8")
    log(a.id, f"replan {k}: +{cnt['+']} -{cnt['-']} ~{cnt['~']}")
    print(f"REPLAN: applied +{cnt['+']} -{cnt['-']} ~{cnt['~']}")
    if settings.get("stacks_off") and not rec["settings"].get("stacks_off"):
        print(f"WARN: this repo cannot use GitHub stacks ({settings['stacks_off']}): its PRs stay ordinary chained PRs, which you "
              f"merge one by one, bottom to top")
    if cnt["+"] or cnt["~"]:
        claim_nodes(must_load(a.id))
    if gone:
        forget_done(claims_path(rec), [i for i in gone if rec["nodes"].get(i, {}).get("status") == "DONE"])
        show_claimed(rec, gone)
    return 0


def cmd_repair(a):
    bad = []
    recs = [must_load(a.id)] if a.id else records(bad)
    for cid, why in bad:
        print(unreadable_line(cid, why), file=sys.stderr)
    n = 0
    for r in recs:
        if shown_state(r) != "ORPHANED":
            continue
        update(r["id"], lambda x: x.update(reason="repaired: a new supervisor took over")
               if x["state"] == "RUNNING" else False)
        try:
            pid = spawn_supervisor(r["id"])
        except RuntimeError as e:
            print(f"REPAIR: {r['id']} failed: {e}", file=sys.stderr)
            continue
        print(f"CAMPAIGN: {r['id']} {load(r['id'])['state']} supervisor {pid}")
        n += 1
    if not n:
        print("REPAIR: nothing orphaned")
    return 0


def main(argv=None):
    tempo_os.prepare_env()
    p = argparse.ArgumentParser(prog="tempo_campaign.py", description="TEMPO campaign: a planned batch on the fleet.")
    sp = p.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check")
    c.add_argument("plan")
    s = sp.add_parser("start")
    s.add_argument("plan")
    s.add_argument("--repo")
    st = sp.add_parser("status")
    st.add_argument("id", nargs="?")
    st.add_argument("--json", action="store_true")
    st.add_argument("--hours", type=float, default=24)
    st.add_argument("--watch", action="store_true")
    st.add_argument("--wait", action="store_true")
    st.add_argument("--max", type=float)
    pa = sp.add_parser("pause")
    pa.add_argument("id")
    rs = sp.add_parser("resume")
    rs.add_argument("id")
    rs.add_argument("node", nargs="?")
    rs.add_argument("words", nargs="*")
    rs.add_argument("--max-usd", type=float)
    rs.add_argument("--max-hours", type=float)
    rs.add_argument("--by", choices=["session"])
    an = sp.add_parser("answer")
    an.add_argument("id")
    an.add_argument("node")
    an.add_argument("text", nargs="*")
    an.add_argument("--by", choices=["session"])
    so = sp.add_parser("stop")
    so.add_argument("id")
    so.add_argument("--keep-workers", action="store_true")
    rt = sp.add_parser("retry")
    rt.add_argument("id")
    rt.add_argument("node")
    rt.add_argument("--now", action="store_true")
    rt.add_argument("--rebuild", action="store_true")
    sk = sp.add_parser("skip")
    sk.add_argument("id")
    sk.add_argument("node")
    sk.add_argument("--stop", action="store_true")
    rp = sp.add_parser("replan")
    rp.add_argument("id")
    rp.add_argument("plan")
    rp.add_argument("--dry-run", action="store_true")
    rp.add_argument("--stop", action="store_true")
    cl = sp.add_parser("claim")
    cl.add_argument("id")
    un = sp.add_parser("unclaim")
    un.add_argument("id")
    un.add_argument("node", nargs="?")
    rr = sp.add_parser("repair")
    rr.add_argument("id", nargs="?")
    su = sp.add_parser("_supervise")
    su.add_argument("id")
    argv = list(sys.argv[1:] if argv is None else argv)
    tail = []
    if "--" in argv:  # everything after -- is the answer or the words, flags included
        tail = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    if sys.platform == "win32":  # the console code page cannot carry every character a record holds
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    a = p.parse_args(argv)
    for name in ("text", "words"):
        if hasattr(a, name):
            setattr(a, name, (getattr(a, name) or []) + tail)
    # set by a script that never starts the import
    imported = os.environ.pop("TEMPO_NO_IMPORT", None)
    if not a.cmd.startswith("_") and not imported:
        try:
            tempo_state.start_import(getattr(a, "repo", None))
        except tempo_state.StoreError as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 5
    if a.cmd == "_supervise":
        return supervise(a.id)
    cmds = {"check": cmd_check, "start": cmd_start, "status": cmd_status, "pause": cmd_pause, "resume": cmd_resume,
            "answer": cmd_answer, "stop": cmd_stop, "retry": cmd_retry, "skip": cmd_skip, "replan": cmd_replan,
            "repair": cmd_repair, "claim": cmd_claim, "unclaim": cmd_unclaim}
    try:
        return cmds[a.cmd](a)
    except Refused as e:
        print(f"tempo_campaign: {e}", file=sys.stderr)
        return 1
    except Missing as e:
        print(f"tempo_campaign: {e}", file=sys.stderr)
        return 3
    except tempo_os.Unreadable as e:
        print(f"tempo_campaign: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
