[Back to the README](../README.md)

# Dashboard

Read this when you run several tasks at once, or want to see what a task is doing without asking it.

`/tempo:dash` serves one local page for every TEMPO task on this machine that is running, waits on you, or changed in the last 24 hours. For each task it shows:

- the stage and status, and the stage log with times;
- the agents, in flight and finished, with their model;
- the test and build runs, and the long-lived processes;
- the question the task waits on, and what to run to answer it: `/tempo:resume <task folder>` and the folder to open a session in (a workspace child's line names its parent's folder, since the parent runs its children). The page lists every repo's tasks, and a task folder cannot name the wrong one, where a bare `T-NNN` id or a project name could;
- QA progress, the verdict of each document, and the documents themselves;
- a chip for each PR the task recorded;
- which section it belongs in, NEEDS YOU, RUNNING or DONE, with a one-line reason.

`/tempo:panel` shows the session's project's tasks from the same list in a pane beside the chat, or every project's with `--all` ([below](#tempo-panel)), and `tempo_dash.py list` prints it in the terminal.

## Sections and chips

Each task is judged once, in `tempo_dash.py`, so the page, `list`, the panel and its tool always agree.

| Section | A task goes here when |
|---|---|
| NEEDS YOU | it waits on you; it FAILED or was ABORTED (a worker ended with `/tempo:fleet stop` included; the reason reads `failed:` or `aborted:` and the task's next step); it is RUNNING but no live session holds it (`session gone: resume or drop it`); or it ended, but its criteria are not all met, a follow-up is ready, or one of its PRs has red CI, a conflict, has fallen behind its base, or has changes requested. A workspace parent moves here when a child does. |
| RUNNING | it runs, and the session that held it is not known to be gone |
| DONE | it ended and nothing above holds. A DROPPED task (one given up on with `/tempo:drop`) is always here, with the reason `dropped: <why>`, whatever follow-up or PR it still carries; its chip reads `dropped`, not a failure. A `/tempo:qa` or `/tempo:investigate` run with no PR counts as finished; a feature or bug task that ended without a PR gets a note, not a stop. |

| Chip | Reads |
|---|---|
| AC x/y | criteria met, from the newest QA report's §3 (`qa-rN.md` or `qa-joint-rN.md`); PASS and STAGE count as met |
| PR: CI red, pending or green; conflict; behind base; changes requested; draft | the cached live look at the PR (below) |
| unverified | gh failed on the last look, or nobody has asked in the last 10 minutes |
| review not run | the review audit TEMPO recorded for the task (the state's `review_audit`, written by `tempo_state.py reviews <dir> --head H --record`). A FAIL shows each lens that did not run and the files changed since the newest reviewed head; an OK or accepted audit shows nothing. The dashboard never runs the audit itself. |
| done with issues | a finished task with one of the problems above; its card gets a warning border |

A task stays listed past `--hours` while any of its PRs is not recorded MERGED or CLOSED (a PR with no recorded state counts as open). It drops off once GitHub's last good answer says merged or closed, and stays off when a later look fails. Task folders whose state cannot be read are listed as unreadable, not dropped.

## Open PRs

The Open PRs strip, and `tempo_dash.py prs`, show the open PRs of the listed tasks, grouped by repo and in `depends_on` merge order, with what GitHub says now: CI, mergeability, review.

- gh runs only when something asks: the page, the panel, or `tempo_dash.py prs` (`/tempo:dash prs`) from a terminal. The strip asks only while a listed task has an open PR and the tab is visible.
- Only PRs that are neither recorded MERGED or CLOSED in the task's state nor seen merged or closed by GitHub's last good answer are asked about, at most once per PR every 120 seconds. The answers are cached in `~/.cache/tempo/pr-live.json`, shared by the server, the CLI and every panel.
- It only reads. `tempo_land.py` (run by the scheduled job and `/tempo:cleanup`) is what records a PR as MERGED or CLOSED in the task's state.

## Campaigns

When a [campaign](campaign.md) is live or ended in the last 24 hours, the page shows a Campaigns section above the tasks. Each campaign gets:

- a header with its title, state, done of total (skipped nodes count as done), a progress bar, the ETA (from the low to the high end of its range; its weekday and date, as `Sun 20 Dec 14:55`, when 20 hours or more ahead; `-` when there is no estimate), the weight in use, and the hold or cap reason when there is one;
- under it, when the campaign waits out a usage limit (LIMIT), the window, its percentage, the reset time and how long until it, and that it resumes by itself; a PAUSED or CAPPED campaign shows the limit it would wait on too. Then the last usage reading of each window (`usage 5h 42% @15:00 · 7d 59% · read 2 min ago`), marked unknown when it is older than `campaign.usage_stale_minutes`, with `one node at a time` only while admission applies that rule (not with `usage_max_pct: null`, not once the readings have been stale for `hold_max_minutes`, not while the campaign is stopped);
- NEEDS YOU first, in the order the engine gave: what each need is, the question file (it opens in the task's drawer when that task is listed), and the command to run, with a copy button;
- the waves as columns, one chip per node: its status, its key, its PR and CI, and each edge it still waits on.

The page asks `/api/campaigns` with every `/api/tasks` poll. It reads only the campaign registry, never gh. An action is text to copy into a session in the campaign's folder; the page runs nothing. The ETA leaves out the time you take to answer or merge.

## What waits on you

`/tempo:waiting` (or `python3 skills/orchestrator/scripts/tempo_dash.py waiting [--json]`) prints one `WAITS: A-7 ...` line per thing that waits on a person now, over every session, fleet and campaign on this machine: its name, where, for how long, from whom, what, and the command that answers it. Permission prompts, questions and gates come first, PRs to merge last, else the longest wait first. Listed are:

- open questions and gates, a campaign node's included, and a question that a campaign or fleet session asked by itself (the start of a campaign, a skip, a change of scope);
- PRs you have to merge: a campaign's, and those of every other finished task. For a stack that GitHub linked it names only the top one, whose merge takes those below it too. A chained PR that could not be linked appears once the one below has merged;
- PRs that cannot merge (a conflict, a base that moved on, a red check, a changes request, a branch of a stack that lacks the last change of the PR below it), and PRs that are stuck in CI;
- permission prompts of a session in a TEMPO project that nobody answered for two minutes;
- workers that are blocked, stalled or lost their supervisor, failed campaign nodes, sessions that ended in the middle of a task, and answers a worker did not take;
- what a merge left for you: a local doc you changed too, a ticket that could not be moved, work that never shipped, a PR that merged into a branch which had merged or closed already. One item per task, until `/tempo:cleanup` finds it settled.

Each wait is listed once: by its campaign, else its fleet worker, else its task. A task that ended with something else left (an unmet criterion, say) is under NEEDS YOU in `list`, not here.

- **PRs are checked first.** The command asks GitHub about each PR on the list, at most once every 120 s. A merged or closed one is gone, but a question about its checks stays until you answer it. When GitHub does not answer, the line stays and says so.
- **What a session does by itself is a `SESSION:` line, at the end.** That is a conflict in a running campaign (it rebuilds the node, unless its PR is in a chain: then the `--onto` command that moves it is yours), a stalled worker, and a question the session may answer for you with the recommendation, for as long as it watches its workers. After 10 minutes such a question is yours.
- **Every item is a record in the store.** It is written when the wait starts and closed when the wait is settled, so it survives a compaction and a restart of the watcher.
- **One alert per item.** It goes to the channels of [Notifications](../README.md#notifications), and its reminders stop when the item is settled. Questions remind after 15, 60 and 240 minutes, PRs to merge after 240. When every try of the alert failed, the next reminder tries again. A need that was settled and comes back more than 30 minutes later is alerted anew.
- **The full list comes to you** when you write in any session after 30 minutes away from all of them, and after a compaction (the first five, and how many more).
- **"All merged" is checked.** When you say so and TEMPO knows of an open PR in that repo, the session checks GitHub and tells you which one is still open before it goes on.
- **A permission prompt is answered in its session.** The line names the session, the folder and the call it asks about, also a subagent's (secrets redacted). When several calls are open at once it names each, joined with `or`. TEMPO never allows or refuses it. Any later look at the list, and each check of the scheduled job, asks Claude Code (`claude agents --json`) whether it is still open, and drops it once you answered or the session ended (a session that Claude Code does not list counts as ended). When Claude Code cannot be asked, the session's transcript decides, and then the line goes only when the call has its result. A prompt you keep typing at is not listed, since Claude Code reports a prompt only after 6 seconds without a key.
- **Take something off the list** with `tempo_asks.py close A-7 --why "..."`: a PR you leave open, an ended session, what a merge left, or a question a session asked. A task's own question ends with its answer.

With nothing waiting it prints `WAITS: nothing waits on you`. A record that cannot be read is an `UNREADABLE:` line and the command never says "nothing" then; a store that cannot be used ends it with exit 5, old files that wait for their import with exit 4.

In an interactive session the panel shows the same under each answer as one line: the first item, and how many more there are. While a PR is on the list, the panel has it checked on GitHub every 2 minutes. Nothing is shown while nothing waits. The line is only drawn: the transcript and the model do not get it. A read that failed is said once.

## Start and stop

| Do | How |
|---|---|
| Start | `/tempo:dash`, or `python3 skills/orchestrator/scripts/tempo_dash.py start [--port N] [--root DIR ...]`. It prints `DASH: http://127.0.0.1:4310/`. A server that already runs prints the same line. A server of another plugin version or script path is stopped first, and this one starts its own. |
| Stop | `/tempo:dash stop`. The server outlives the session until then. |
| Check | `/tempo:dash status`. |
| Add tasks from elsewhere | `--root DIR` (or a folder after `/tempo:dash`) adds a checkout, or a folder of checkouts, whose `.tempo/` tasks are not among the store's tasks of this machine. |
| Reach it from another device | `--allow-host NAME` (or a host after `/tempo:dash`) accepts one more Host header, such as your `*.ts.net` name behind `tailscale serve`. The page has no login: anyone who can reach that name can read it. |

When the port is taken by something else it exits 1 and says so; it never picks another port, and the one process `start` stops on its own is a TEMPO dashboard server of another version or path recorded in `~/.cache/tempo/dash.json`. That file names the server's `pid`, `port`, `roots`, `script` and `version`. `start` and `stop` signal the recorded pid only when it runs `tempo_dash.py serve` on the recorded port and that port answers; any other record is dropped. The panel uses a server only when its `script` is the panel's own `tempo_dash.py` and its `version` is the panel's plugin version.

## What it reads, and what it never does

- It changes nothing. It reads each task's state, events and processes from the store, and its documents from the task folder. `tempo_state.py` adds one event for every state change and `tempo_run.py` one per run, so the orchestrator and the agents do nothing extra for the page.
- It never imports the old files of an older TEMPO. Until they are imported, `list` and `prs` print `NOT IMPORTED:` with the command to run and exit 4, and the server gives no task list. After the import, a folder that still holds old files the store does not know gets its own `NOT IMPORTED:` line beside the list.
- It listens on `127.0.0.1` only, answers GET only, and refuses a request whose Host is not `127.0.0.1`, `localhost` or a name you allowed.
- It serves only document types inside a listed task folder. A process row never carries its command line, which can hold passwords, and the files that repeat it (`procs.log`, the service logs under `procs/`) are never listed or served. A run shows its label, which is its command unless the run was given a `--label`.
- A task started before 0.22.0 has no events: it shows its state, documents and the agents still in flight, and no finished agents or runs.

## For scripts

| Endpoint | Returns |
|---|---|
| `/api/tasks[?hours=N]` | the listed tasks as JSON: RUNNING or WAITING-ON-JORGE, or changed in the last N hours (default 24; 0 for all) |
| `/api/file?tag=T&path=P` | one document of a listed task, as text (the last 512 KB) |
| `/api/tasks` `owners` | on each task, the pids of the live Claude sessions on this machine that registered it, `[]` for none. `list --json` gives the same. The panel sends no notification for a task whose `owners` holds its own session's pid |
| `/api/tasks` `unreadable` | `[{dir, why}]` for task folders whose state cannot be read, or whose old files are not imported |
| `/api/tasks` `waiting` | `{items, unreadable}`, what waits on a person ([above](#what-waits-on-you)); `list --json` and `waiting --json` give the same |
| `/api/prs` | the open PRs of the listed tasks with their live state (above); the only endpoint that calls gh |
| `/api/campaigns[?hours=N]` | the campaigns, live or ended in the last N hours (default 24; 0 for all), as `tempo_campaign.py status --json` gives them. When the campaign script is missing or fails: no campaign and an `error`, never a 500 |

From a terminal:

| Command | Prints |
|---|---|
| `tempo_dash.py list [--json] [--hours N] [--lite] [--only-roots]` | the tasks by section, with their reason. `--only-roots` lists only the `--root` folders' tasks, not every one registered on the machine: `/tempo:resume` with no id uses it that way, so a task from another repo is never offered; `--lite` skips what costs a scan (the folder's file list, the processes, the agents' models); it still reads the documents that hold verdicts, the QA criteria and the open question. |
| `tempo_dash.py prs [--json]` | the open PRs, as the strip shows them |
| `tempo_dash.py campaigns [--json] [--hours N]` | the campaigns: the lines of `tempo_campaign.py status`, or the body of `/api/campaigns` |
| `tempo_ci.py snapshot --pr URL [--repo DIR]... [--json]` | one read-only look at each PR: state, draft, merge state, review decision and check buckets, or `UNVERIFIED` with gh's error |

A watcher can poll `/api/tasks` for `WAITING-ON-JORGE`, or match the `TEMPO WAITING:` line a stop prints in the session.

## TEMPO panel

The panel is a Claude Code mod that ships inside the tempo plugin (`hooks/panel/`). It works only in an interactive session; in `claude -p` and in fleet workers (the fleet sets `TEMPO_FLEET` in their environment) it does nothing, and it stays quiet when the tempo scripts are missing.

- **Status line.** Always on in an interactive session: for example `1 needs you (tempo/T-3) · 2 running`. Every task is named `<project>/<id>` (its checkout's folder name, then its id) in the status line, notifications and rows, because a `T-NNN` id is numbered per repo.
- **`/tempo:panel [--all] [project/task-id]`.** Opens a pane beside the chat with NEEDS YOU, RUNNING and DONE (a workspace's children under their parent), a detail view for one task, and an Open PRs tab. Its look follows keel-ai's Ships panel: a colored icon per state, the stage or the PR's trouble at the right of each row, and Resume, Follow-up and Open PR under each NEEDS YOU row. It never opens on its own. A task is named `<project>/<id>`; a bare id that two projects share opens the list and names both. The Tasks list shows only the project the session runs in: the tasks whose `.tempo/` is in the session's folder, and, in a workspace's folder, its children in the other repos (found through the parent task, so a child whose parent is outside the 24-hour list is not shown). A line under the tabs says what is hidden, for example `+3 in other projects, 1 needs you` (counted in top-level tasks, and shown only while something is hidden). The `a` key (the button `All projects`, then `This project`) switches to every project and back, and `/tempo:panel --all` opens the pane on every project; the choice is kept until the session ends, and a plain `/tempo:panel` does not reset it. `/tempo:panel --all <id>` does both. A task named by id opens even when its project is hidden. When the session's folder is unknown the pane lists every project, with no key and no line. The status line, notifications, the `tasks` tool, the PRs tab and the Campaign tab are not filtered. Only you run it: the model cannot start it, and reads tasks through the panel's `tasks` tool instead.
- **Data.** Every 20 seconds it reads the dashboard's `/api/tasks` when a server of its own install and version runs, else `tempo_dash.py list --json --lite`. The Open PRs tab runs `tempo_dash.py prs` only while its list is on screen (a task opened from it does not count), at most every 3 minutes, and at once when you press Refresh (`u`) there. The script still asks GitHub about a PR at most once every 120 s.
- **Campaign tab.** Shown only while a campaign is listed, with hotkey `c`. Its label reads `Campaign 5/12`, plus `· 2 !` when needs wait on you. Each campaign shows a bar line (`[####------] 5/12  ETA 16:40-18:10  w4/6`; an ETA 20 hours or more ahead shows its weekday and date, as `ETA Sun 20 Dec 14:55`, and `-` means no estimate), the hold or cap reason, a usage limit's window, percentage and reset with a countdown (`5h window 96% · resets 15:00 (in 1h 12m) · resumes by itself`), the last usage reading, NEEDS YOU with one button per action, then its waves as columns, a node per line (status, key, PR `#n` and CI). The tab reads `tempo_dash.py campaigns --json` on the same 20-second tick, or `/api/campaigns` when the dashboard runs. A new need gives one notification, and so does a campaign that turns LIMIT or PAUSED, or runs again after one of those, a cap or ORPHANED. Its buttons follow the Resume rule below: they fill the prompt only when the campaign's folder is this session's folder; else the tab says where to run each one and offers Copy its folder.
- **Notifications.** Only for changes seen while the panel watches: never on the first read or for a task it sees for the first time, and no "waits on you" for the task this session runs (a workspace parent's session runs its children too). One child stop gives one note: the child's, or the workspace parent's when the child is new to the panel, and none in the session that runs that parent.
- **Tool.** The model can call a read-only `tasks` tool (`mcp__tempo__tasks`) that lists every task, or one in detail.
- **Actions.** They only fill the prompt or copy a path; nothing runs until you send it. Resume fills `/tempo:resume <id> `. Follow-up fills `/tempo:resume <id> fix <the PR trouble or unmet criteria>. `. Copy path copies the waiting file's path, or the task folder. Resume and Follow-up fill the prompt only when the task's `.tempo/` is in this session's folder (compared by real path; a task in a subfolder of the session, or in git's top folder above it, is not), because `/tempo:resume <id>` reads `.tempo/<id>` there and a `T-NNN` id repeats across repos. For any other task the pane shows what to run and where instead (`open a session in <folder> and run /tempo:resume T-007`), with Copy its folder (`o`); the `tasks` tool says the same. Only a workspace child's Resume goes to its parent (`/tempo:resume <parent id>`, in the parent's folder), which runs its children; its Follow-up stays on the child, in the child's folder, since it fixes the child's own PR.
