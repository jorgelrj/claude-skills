[Back to the README](../README.md)

# Fleet

Read this when you want several TEMPO tasks to run at once, each in its own Claude Code session, while you do something else.

## When to use it

| You want | Use |
|---|---|
| One task, and you will answer its stops as they come | `/tempo:feature`, `/tempo:bug` or `/tempo:plan` in your session |
| A batch of tickets or requests, approved once, run side by side on autopilot | `/tempo:fleet` |

For a larger batch with dependencies between tickets (a sprint, an epic, a board), planned once and run to the end in order, use `/tempo:campaign` ([campaign.md](campaign.md)). It runs every node as a fleet worker.

A fleet worker is a normal TEMPO task: the same stages, gates, guard hooks and documents in `.tempo/<task-id>/`. The difference is who runs the session. The fleet starts one Claude Code session per task, watches it, sends your answers into it, waits out usage limits and resumes it.

## Start a batch

```text
/tempo:fleet AV-101
AV-102 fix the export timeout
add a CSV download to the reports page
```

1. The batch is triaged with the triage rubric: lane, flow (feature, bug or plan), and which items need the code of others (`--stack-on`) or must only come later (`--after`).
2. Every question that needs you (NEEDS-JORGE) is asked once, in one message.
3. On your yes, each item starts as a worker. Each runs on autopilot (`--auto` is always added, and so is `--no-explain`, so `task.explain` in config never stops a worker; `--explain` is refused, since a worker cannot stop to explain, and so is `--onto`, which starts no task the fleet could follow: adjust a PR by hand with `/tempo:feature --onto`).
4. You get a notification when a worker waits on you, stalls or ends. Fleet banners go through the notifier, so BLOCKED, STALLED and FAILED also reach Pushover, and the Slack destination of the worker's repo only, when you set them up (`notify.fleet.remote_statuses`; [README](../README.md#notifications)); `fleet.notify: false` and `TEMPO_FLEET_NOTIFY=0` still silence the fleet. In quiet hours nothing goes to Pushover or Slack: the morning digest lists the workers that got blocked, stalled or failed during the night, and is sent even when no question is open. Reminders for a worker's open question also show on the desktop, and their title ends with `(waiting <age>)`. A worker's question does not alert you while the fleet watcher of the session that started it, or of its repo, runs: it is held until that session relays it to you (`tempo_notify.py relay <file>`), until it is `notify.session_hold_minutes` old (default 10, `0` holds nothing), or until the watcher stops; with no watcher it alerts at once. A `status --wait` that returned with a change counts as watching for one more time limit. BLOCKED, STALLED and FAILED alerts, and `external` and `pause` waits, are never held ([README](../README.md#notifications)). The fleet watcher, `status --wait`, follows the workers in scope (see [Scope](#scope)), one watcher for each session and repo (a session's watchers share what they reported of the workers it started): `/tempo:fleet` runs it as a background command. It prints a worker's line when its state changes into WAITING (a new question too, with its `TEMPO WAITING:` line naming the question's file), BLOCKED, STALLED, ORPHANED, DONE, FAILED or ABORTED (a worker whose task is DROPPED ends as ABORTED, with the reason `dropped: <why>`), or PAUSED by a pause you asked for (a campaign's pause is not told), and returns at that first change, which wakes the session; the session runs it again, and it prints what changed meanwhile and nothing twice. One watcher covers every worker, across answers and resumes. It also ends when no worker in scope is live. The first watcher of a new session or repo also prints the workers that ended with no watcher seeing it, and those this session started that already ended. `answer` and `resume` with words print `SENT: <key> <n> chars to <backend>:<terminal>` when the words were typed into the live session, and `NOT SENT: <key> <reason>` when they were not (the send failed, or no live session took them and a new run starts with them). `answer` on a RUNNING hc or tmux worker is a new decision, sent like `resume`. After an answer the status row ends with `answer sent HH:MM` (`answer queued HH:MM` while a new run waits to start with it) until the worker writes its next state or asks a new question. `start`, `answer` and `resume` end with a `NOTIFY:` line that says whether the watcher runs, and gives its command when it does not; `TEMPO_FLEET_NOTIFY_LINE=0` leaves it out (a campaign sets it). In a session that cannot run background commands, `status --watch` is the same watcher under Claude Code's Monitor tool: it goes on after a change, each line it prints is a notification, and it is started again when the Monitor expires (after 30 minutes or less). `status --wait <KEY>` still waits on one worker. When the worker has PRs, the line printed is followed by one line per PR (a workspace task's: each child's), read with gh at that moment: `  PR: <url>  state OPEN|MERGED|CLOSED  ci green|pending|red|none` (`ci -` for a merged or closed PR, `?` when gh is missing, fails or takes over 10 s), followed by ` · conflicts` (a merge conflict) or ` · behind` (the PR is behind its base) and ` · review changes-requested|approved|review-required` when the PR has them. `status <KEY>` prints the same lines, and `status <KEY> --json` gives them as `pr_status` (`merge` and `review` keys only when they have a word). The `review` word comes from the PR's review decision; on a base branch with no required-review rule GitHub leaves that empty, so the line then takes `review changes-requested` from the reviews themselves (the latest approving, requesting or dismissing review of each reviewer).

`--repo DIR` starts the workers in another checkout, or in a TEMPO workspace root (a folder with `.tempo/workspace.yaml`, not itself a git repo): the workers then run workspace tasks there, with the workspace's config. A worker `--after` a workspace worker starts once it is DONE. `--backend hc|tmux|headless` forces one backend for the batch.

### Tickets are claimed at the start

Where a tracker's `sync:` is set, `start` assigns the item's ticket and its open sub-tasks to you and moves them to `sync.start` at once, also when the worker queues (not for `--flow plan`). `stop` names the tickets still claimed, and `unclaim <KEY>` hands them back. The rules are the campaign's ([campaign.md](campaign.md#your-tickets-are-claimed-at-the-start)).

## Scope

`status`, `status <KEY>`, `answer`, `resume` and the watcher cover only the workers this session started or whose repo is the current folder's. Worktrees and subfolders are the same repo; outside git it is the workspace root, else the folder itself. Another project's worker is not listed, its task is not read and its question is not relayed; naming its KEY exits 1 with the repo to run from. After `/clear` or in a new chat the session id differs, so a worker started with `--repo` elsewhere is reached from its own repo. This session's watcher in another repo reports the workers this session started too, and each of their changes is printed once, by one of its watchers; `NOTIFY:` names that watcher for them. Another project's worker still counts toward the usage limit, `--after` and a machine-wide `max_sessions` cap (not this repo's `limits.max_parallel_tasks`), and `stop`, `repair`, the alerts and campaigns reach it as before. A record written by an older version is matched by its `repo`.

## Where a worker runs

The backend is picked at start and recorded per worker. `fleet.backend` or `--backend` forces one.

| Backend | Chosen when | The session | Attach |
|---|---|---|---|
| herdr (`hc`) | `hc` is on PATH and `hc server status` answers | an interactive `claude` session in a herdr terminal, labelled `tempo-fleet=<KEY>`. With the Herdr window open, the terminal is a space named `tempo: <KEY>`, so you can tell it from one you opened yourself; else a background terminal. Ending the worker, or parking it on its PR's merge, closes its space unless you opened another tab there | the space in the Herdr window, or `hc attach <terminal>` |
| tmux | `tmux` is on PATH | an interactive `claude` session in `tempo-fleet-<KEY>` (a key with a `.` gets a short hash after it, so no two keys share a session) | `tmux attach -t <session>` (`status KEY` prints it) |
| headless | neither | `claude -p --output-format stream-json`, which ends when the run stops | `claude --resume <session id>` |

`start` and `/tempo:fleet status <KEY>` print where to see that worker.

Prerequisites: `gh` signed in, and the tempo plugin installed at user scope, so a worker session in any repo loads it.

## Statuses

| Status | Means | Holds a slot |
|---|---|---|
| QUEUED | waits for a slot, a dependency, the account's usage limit or, a new worker, a [busy machine](#a-busy-machine); the reason says which | no |
| RUNNING | the session is working | yes |
| WAITING | the task asked you a question (a workspace task's child or a split task's slice included, and a PR that is stuck). A question whose answer was not used is WAITING again, with why ([Answers that were not used](#answers-that-were-not-used)) | no |
| BLOCKED | the session shows a dialog or permission prompt: attach to it. Also when a usage limit's reset could not type its resume past a dialog: the fleet types it once the dialog is gone | yes |
| STARTING | the session is launching (without a live supervisor, `status` says `a session may run, started HH:MM; repair`: see [the launch](#inside)), or words were typed into a session with no task folder yet and it has not been seen working (60 s at most once it sits idle; a second `resume` or `answer` is refused meanwhile) | yes |
| STALLED | a session may have been started and could not be looked for, or words may have been typed into it and not recorded (the reason says which and how to look), or the session went quiet (`fleet.stall_minutes`, default 45), or a headless run ended without the task ending or asking; an idle session or an ended run inside a CI round counts too. Or its Claude process ended (killed or crashed) while its hc or tmux terminal stayed open: `its Claude process ended about HH:MM at <STAGE> while the terminal stayed open: <attach>`, said after two looks in a row ([below](#a-worker-whose-claude-process-ended)). A worker with no task folder is not STALLED for this (it is FAILED, below), except when it sits idle after a `resume`, an `answer` or a limit's reset. A task state that cannot be read and could be its own also holds that end: once quiet for `stall_minutes` the worker is STALLED and the reason names the task folder, until the state can be read again (`tempo_state.py show <dir>` says why it cannot). Also a terminal left at a PowerShell prompt, with no task and no turn a minute after the launch: claude did not start (`resume` then opens a new session and types nothing into the shell). On Windows `claude` is taken from PATH only, never the checkout, and an npm `claude.cmd` or `claude.bat` is run as its real program, or refused; the same holds for a headless worker. On Windows the fleet and its workers also run no program from the current directory by its bare name | no |
| LIMIT | waits for the usage limit to reset, then resumes by itself | no |
| PAUSED | parked on a `pause`: the task keeps its next action, its session (hc, tmux) stays open; it waits for `resume` | yes |
| CI-WAIT | the task watches its PR's checks and reviews | no |
| DONE, FAILED, ABORTED | ended (a DROPPED task's worker is ABORTED, reason `dropped: <why>`). A worker with no task folder is FAILED, `run ended with no task folder`, when its session ends, its headless run ends, or it stays quiet for `fleet.stall_minutes` (its session is then left open); read its screen before a `resume`, since the work may be done | no |
| ORPHANED | shown by `status` when a worker's supervisor died: run `repair`. The record keeps the slot its stored status held: a starting, running or blocked worker keeps it while its session lives (one that cannot be probed counts as alive) and frees it once the worker is known ended; a relaunching or paused worker keeps it until `repair` or its end, whatever its process does | as its stored status: yes when starting, running, blocked, relaunching or paused, else no |

At most `limits.max_parallel_tasks` workers (default 3) of one repo (linked worktrees included) hold a slot at once; other repos' workers do not count against it. The optional [machine-wide cap](config.md#machine-wide-cap) also limits every repo's workers together with the sessions you started by hand, and holds back the same starts. A queued worker's reason names the limit it waits on (`repo limit` or `machine-wide limit`) and who holds the slots. A worker that comes back on its own (a headless worker's CI verdict, a usage limit's reset) waits for a slot, and for the account's usage limit, as a queued worker does. A worker you resume runs at once, even over the cap, and so does one you answer. The exception is an answer to a question over 10 minutes old while no slot is free: it is kept (`HELD:`), and the fleet sends it once a slot is. Through a campaign (`/tempo:campaign answer` or `resume`), a node that holds no slot waits for one: the command is sent when admission lets it (see [campaign.md](campaign.md#answer-resume-stop)). An hc or tmux worker's own CI watcher wakes its session without the fleet, so its CI rounds run even over the cap.

### A busy machine

A new worker also waits while the machine is saturated, on the rules of a campaign's [machine hold](campaign.md#weights-and-holds): free memory under `campaign.min_free_pct` (10), used swap at or above `campaign.max_swap_pct` (60) percent of installed memory or grown by `campaign.swap_growth_mb` (512) in 5 minutes, or a load per CPU over `campaign.max_load` (1.5). Its line says which, for example `machine: load: 2.3 per CPU (max 1.5)`. The fleet reads these `campaign.*` keys, `critical_swap_pct` and `hold_max_minutes`, from the worker's repo at `start`. When the hold has lasted `campaign.hold_max_minutes` (30) while no other fleet worker held a running slot (STARTING, RUNNING, RELAUNCH or BLOCKED; a PAUSED, WAITING, STALLED, LIMIT or CI-WAIT one does not count, though its session may stay open; a STALLED one whose launch could not be confirmed does count until you resume or stop it, since its session may run; so does one whose supervisor died, until `repair` or `stop`, and one whose record cannot be read; when only such workers are left, the queue line names them and what to do) and a slot was free for it, one worker starts anyway; 0 never starts one. At `campaign.critical_swap_pct` (100) none is started so, as in a campaign, and the line says so. The swap growth is measured from the readings taken while the worker waits for a slot, the usage limit or the machine (not for a dependency), so it can hold only after 5 minutes of such waiting. A pause restarts the `hold_max_minutes` clock.

Only new workers are held: a resume, an answer, a usage limit's reset and a CI verdict's new run are not. A campaign's workers are not held here, since the campaign holds its nodes itself, and a worker queued by an older version is not held. On Windows only free memory is read.

## Answer, resume, stop

| Do | Run |
|---|---|
| See your workers | `/tempo:fleet status` |
| See one, with its open question | `/tempo:fleet status <KEY>` |
| Answer its question | `/tempo:fleet answer <KEY> <text>` |
| Park a worker at its next safe point, keeping its slot | `/tempo:fleet pause <KEY>` |
| Continue a paused, stalled, failed, stopped or limited worker | `/tempo:fleet resume <KEY> [words]` |
| End a worker | `/tempo:fleet stop <KEY>` or `stop --all` |
| Take over workers whose supervisor died. Also takes a queued, starting or relaunching worker that has had no supervisor for a minute | `/tempo:fleet repair` |

### Answers that were not used

A question whose answer the worker did not use comes back as WAITING, with the reason after its `TEMPO WAITING:` line. With the time between two looks, that takes two minutes at most after the worker went idle. The fleet watcher prints it once more, with `NEEDS JORGE:`, and so does a campaign's `NEEDS JORGE:` line. The channels that alerted you to the question do it once more, one time per question:

| The text | What happened | What to do |
|---|---|---|
| `(answer not taken: <why>)` | the worker refused the answer, for example a session's pick where only your word counts (`tempo_state.py wait <dir> <file> --refused WHY`) | answer again; it is a new question, so a bare `resume` does not send the old answer, and it can send a new alert |
| `(answer sent HH:MM; the question is still open)` | the session has been idle for 75 seconds and the question is still open; it may have asked you back | look at its screen, then answer, or send the same answer again with a bare `resume <KEY>` |
| `(its Claude process ended before it used your answer; ...)` | see below | a bare `resume <KEY>` sends it again in a new session |

The 75 seconds are fixed and count for hc and tmux workers. A headless worker's question comes back when its run ends.

### A worker whose Claude process ended

An hc or tmux terminal can stay open after its Claude process was killed or crashed. After two looks in a row without that process the worker is STALLED, also when the terminal still says `working` and while it waits on CI. Nothing restarts by itself. `answer` and `resume` type nothing into such a terminal: they start a new session with your words, and the old terminal is closed. A Claude you start again by hand in that terminal is followed again. An open question you have not answered stays WAITING; your answer starts the new session. Where the fleet never saw the Claude process, or cannot list the processes, only `fleet.stall_minutes` applies.

### Pause

`pause <KEY>` writes the request into the worker's record and returns at once. The worker reads it after its next step (`tempo_state.py` prints a `PAUSE:` line), lets its agents finish, records its next action and parks; its services stop and its worktrees stay. The line shows `pause pending`, then PAUSED. A queued worker is PAUSED at once, one at a usage limit at the reset, one at a headless CI watch when the watch gives a verdict. One waiting on you stays WAITING: your answer is delivered and it parks after. When a worker parks on your pause, the fleet watcher prints its line once, so the session can tell you; a campaign's own pause is silent. `resume <KEY>` continues a PAUSED worker from its next action; while the pause is still pending it only withdraws it. An answer keeps the pause: the worker records it and parks again. A message from the fleet never lifts a pause when it is read, however long it waited in a busy session. A resume by hand of a parked worker, typed into its session, lifts the pause.

An answer goes into the live session as `/tempo:resume <task> <answer>`, so it is recorded in the task's escalation file like any answer. On a headless worker that is not running it starts a new run; a running headless worker refuses words until its run ends. A worker that stops for you stays put: an hc or tmux session stays live and waits for the answer; a headless one exits and is resumed with it.

A worker ends DONE as soon as its PR is green and quiet, and its session closes as for any DONE worker. A worker whose PR is stuck (a CI-STUCK question) keeps its question on the list, but the fleet closes its hc or tmux session once it sat idle for two minutes, and its Herdr space unless you opened another tab there; your `answer` starts a new session that picks the task up from its folder. To read the old conversation, run the `claude --resume <session id>` line `status <KEY>` prints, from the worker's folder. A session that works, shows a dialog, watches its PR's checks or waits on another question stays open.

The `/tempo:fleet` session answers a worker's question with its recommendation and tells you, marked as its own pick so it is never recorded as yours; it asks you only about the [critical list](flows.md#autopilot), and the fleet refuses its pick on such a question, and a pick of an option that is not the recommended one. The worker's own alert is held while this session watches it: when the session asks you, it runs `tempo_notify.py relay <file>` and the alert goes out then, and if it has not after `notify.session_hold_minutes` (default 10) the alert goes out by itself. A question the session answered with its own pick sends no alert.

After you answer, the worker keeps running. It is not reported as waiting again until it asks a new question or [does not use the answer](#answers-that-were-not-used). A new question includes the same gate asked again after your answer (say GATE-SPEC on `spec.md` once the change you asked for is in): each `tempo_state.py wait` numbers its question.

`resume` without words never continues a task that waits on a question: a bare `/tempo:resume` would take a COSTLY stop's recommendations as your go-ahead. If you already answered (say a usage limit cut that run short and the worker stalled), the fleet sends your answer again; otherwise it refuses and shows the question. A workspace task's child or a split task's slice that stops for you (its `esc-N.md` and wait stay in its own folder, orchestrator 6.6.8) counts as the worker's question: `status` shows its `TEMPO WAITING:` line, `answer` takes it, and a bare `resume` is refused. A worker that TEMPO 0.54.0 or older left waiting on a merge is resumed once by the fleet, and ends when its PR is green and quiet; a draft it left for your word (`pr.md` outside CI-WAIT) still takes only your words (`answer <KEY> <words>`). A stopped, failed or DONE task you resume keeps its old status until the new session's resume writes it, so the fleet keeps watching that session, or the new headless run, instead of taking the old status for its end: a usage limit that refuses that run is waited out, and your words go again after the reset (a DONE task whose bare resume writes nothing is DONE again: when its headless run ends, and in an hc or tmux session once it sits idle for a minute after saying so). `resume` on a worker that waits out a usage limit ends the wait now, and your words go with it. A worker whose session ended before its task folder existed starts again from its request, with your words after it. Words go into a live hc or tmux session as they are. Words that open with `retry:` (the campaign's retry) are a note, not an answer: the fleet does not mark the open question answered for them. A headless worker that is running takes none: `resume` refuses (a second run would work in the same checkout next to the first), so wait for it to stop or stop it first. A headless worker at CI-WAIT stops its watch and starts a new run with your words; a verdict that comes in meanwhile does not replace them, and the next CI-WAIT watches again. A worker starting a run (STARTING) or about to start a new one (RELAUNCH) refuses new words until it runs, so neither its first message nor the words it carries are lost; an answer recorded while a session starts is kept and runs next.

A worker has one supervisor: it claims the record for itself, and one that the record no longer names writes, starts and types nothing more and ends. A supervisor records a session before it starts it. When it died before it recorded the result, `repair` looks for the session (tmux by its run tag, hc by its label, headless by its session id) and prints what it found beside `REPAIRED: <KEY>`. A session that cannot be told is looked for until the record of its start is 300 s old, then the worker is STALLED and nothing is started. When none runs, a task it left behind decides: an ended one ends the worker, a live one goes on in the same conversation (`claude --resume`), and only with no task (and, headless, an empty run log) does the first message go out again. After a launch error that may be a time-out the same look runs for 300 s; an error that proves that nothing started is STALLED at once. A STALLED worker whose session could not be told goes on with `resume <KEY>`: it says that the earlier session may still run, and starts a new one.

Words are recorded as being sent before they are typed, and no second ones are typed in the 300 s after that. When the result was never recorded (the command or supervisor died, or the backend did not answer), the fleet judges the session and types nothing again: a worker that is not seen working or asking is STALLED, its reason holds your words so that you can send them again, and it stays so until the session works, asks or gets new words. `stop` ends the session it finds, and else says that one may still run and how to look. A record that cannot be read shows as `<KEY>  UNREADABLE` with the reason (`status --json` lists it as `key`, `status` `UNREADABLE` and `unreadable`, nothing more): its slot counts as taken and `start <KEY>` is refused. Repair the file and run `db import-files`, or delete it.

`stop` ends only sessions the fleet started (it checks the labels first, and for headless the session id on the process's command line; for a headless run that was never recorded also the worker's name there, so a session you resumed by hand is left alone) and marks the task ABORTED through `tempo_state.py`. A queued worker is just dropped. An ended worker is left as it is, with one exception: `stop <KEY>` also closes the open hc or tmux session of a worker FAILED with `run ended with no task folder`, which stays FAILED; `stop --all` passes over it. A worker that FAILED with a task folder keeps its session open, and the line says how to attach. A `stop` that comes while the session is being started waits up to 15 s for it to be recorded, then ends it. What it could not close follows the status on the `STOP:` line, and stays in the worker's reason: a session that is still open (`could not end the session, it may still run: <why>; end it yourself (<attach>, then exit)`), one that was not found (`a session started at HH:MM may still run: ...`), or a Herdr space (`its Herdr space "tempo: <KEY>" is still open`). A second `stop <KEY>` looks again and ends what it finds: `already ABORTED; its session is closed`, or `no session of its run was found` (for a run that was never recorded only from 5 minutes after the stop). The exit code stays 0, so read the line. `stop --all` with nothing to stop prints `STOP: no worker is live`. When hc does not answer (`hc get` fails with anything but `not_found`), the fleet never takes that for the session's end: the supervisor looks again later, and `stop` says the session may still run and how to end it yourself. A backend that stays down does not hide a stall: once a starting, running or blocked worker's task has been quiet past `stall_minutes`, the worker is STALLED ("the hc backend does not answer") and you are told once (a worker that waits on you, on a merge at CI-WAIT or on a usage limit stays as it is, so `answer` still works); the supervisor keeps looking, and a session that works again when the backend answers is RUNNING again. A read with no answer ends no worker: with no task folder, a screen, `ps` or run log that cannot be read leaves the worker as it is (a headless one is watched the same way, and STALLED after `stall_minutes`), and a `resume` of one FAILED with `run ended with no task folder` launches nothing until the backend answers that its session ended.

## Usage limits

When the account hits its usage limit, a worker waits for the reset and resumes by itself (an hc or tmux session in a CI round, or parked at its CI watch, included: a parked session whose watcher's verdict woke it into a refused turn would otherwise wait forever), up to `fleet.limit_retries` times (default 4), unless the reset is more than `fleet.limit_max_hours` away (default 6). A limit with no reset time waits `fleet.limit_wait_minutes` (default 15). Queued workers wait behind the same limit.

A worker that gives up (STALLED with a `usage limit` reason) keeps `limit_reset_at`, when that limit resets, in its record. A campaign resumes such a worker at that reset ([campaign.md](campaign.md#stops-resumes-and-usage-limits)).

Each worker's status line is `tempo_usage.py record`. When you have a status line of your own and `fleet.chain_status_line` is on (the default), the recorder runs your command with the same input and shows its output unchanged, so the worker keeps your status line; if your command fails, prints nothing or takes more than a few seconds, or you have none, or the key is off, it prints the TEMPO line below. Claude Code hands a status line the account's `rate_limits` (the 5-hour and 7-day windows, each with the percentage used and its reset time; subscription accounts only, after the session's first reply). The recorder keeps them in the TEMPO database (the fleet passes its `$TEMPO_CACHE` on to each worker, so it is the fleet's store), one entry per `CLAUDE_CONFIG_DIR`, and prints a short line such as `TEMPO AV-101  5h 42% @15:00 · 7d 59% @Mon 09:00` (a reset within 20 hours shows its time only, a later one its weekday and time). A headless worker has no status line: the fleet keeps the `rate_limit_event`s of its run log in the same entry when the run ends. Those events carry no time, so the entry keeps, per window, the newest window and within it the highest use: an early event read late never lowers a newer reading. `tempo_usage.py show` prints the readings. The fleet itself does not use the readings; a campaign does, to stop starting nodes before the limit hits. The recorder also keeps each session's cost (`cost.total_cost_usd`) in the database; `start` clears it for each new worker, so a campaign counts only that worker's cost (its node's `$` and `max_usd`).

`fleet.on_limit` is an optional shell command run at each limit, with `TEMPO_FLEET_KEY` and `TEMPO_FLEET_RESETS_AT` in its environment. Exit 0 resumes the worker at once (for example after switching `CLAUDE_CONFIG_DIR` to another account); any other exit waits for the reset.

## CI-WAIT

An hc or tmux worker runs its own CI watch, as any task does; the fleet only stops counting it toward the cap. A headless worker ends its run at CI-WAIT (`fleet.ci_detach`, on by default): the fleet runs `tempo_ci.py watch --task <dir> --pr <url>` on each of its OPEN PRs at once, and resumes it with `ci-verdict: <lines>` when the first verdict comes (`ci-verdict: PR <url>: <lines>` with several PRs; a green one waits for the task's others, and is looked at once more when it got older than 5 minutes). The other watches stop then, and start again at the next CI-WAIT. On `GREEN:` the resumed run finishes the task; on `STUCK:` it asks you once and ends.

Only a run that ended at its watch is detached: its §7 Next action reads `CI-WAIT: watch PR <n>` (orchestrator 3.12.1 step 1). The stage stays CI-WAIT through a whole CI round and an update of the branch, so a run that ends with Next `CI-WAIT: updating PR <n>` ended inside an update and is STALLED too (PAUSED with a pause set), and one that ends with Next `CI round <N>: ...` ended inside the round: the worker is STALLED, not watched (a watch would resume it with the old head's verdict and open a second round). `resume` continues the round.

A workspace parent has no PR of its own (orchestrator 6.8.1): the fleet watches the OPEN PRs of each child at its watch, in the child's repo with the child's own `ci/` files, and always names the PR in the verdict (`ci-verdict: PR <url>: <lines>`), so resume 4.2.1 handles it in that child. A child that 6.8 has not reached yet is not watched.

A workspace parent with a child that stops for you (a CI-STUCK, say) is not parked at the watch: it is WAITING on that child's question.

## Permission mode

Workers default to `--permission-mode bypassPermissions` (`fleet.permission_mode`). Nothing stops a worker for a permission while you are away. The risk: a worker can run any tool and command a session could, in its checkout and outside it, with nobody watching.

What still holds:

- TEMPO's guard hooks (`guard_push`, `guard_spawn`, `guard_write`) still apply ([safety.md](safety.md)).
- The task never merges, pushes only its task branch, and opens a draft PR by default.

To keep the prompts, set `fleet.permission_mode: acceptEdits` or `default`:

- an hc worker then waits BLOCKED for you at the prompt;
- a tmux worker waits at the prompt too, but tmux cannot tell a dialog from a quiet session, so it shows RUNNING and turns STALLED after `stall_minutes` (FAILED, `run ended with no task folder`, when it has no task folder yet);
- a headless worker is denied the tool.

Each worker also runs with every other plugin turned off (except `fleet.keep_plugins`), the default output style, no claude.ai connectors, and no ScheduleWakeup, CronCreate or AskUserQuestion. A worker asks only through the escalation file and the TEMPO wait, never a question dialog, so `answer` reaches it unless a permission prompt is open (a resumed worker too).

## Cost and the ledger

The fleet ledger, in the TEMPO database, gets one row per finished worker: when it ended, key, task, repo, flow, lane, backend, status, minutes, turns, USD, usage limits hit, permission denials, PR. A supervisor writes a row the database refused again at each poll, for 10 minutes, then logs it in full; a command such as `stop` prints the row it could not keep. Minutes and turns are always there (tmux has no turn counter, so its turns are 0). USD is filled only for headless runs that report it. `fleet.max_usd` caps each headless run (`--max-budget-usd`).

Model and effort are pinned per lane only when you set `fleet.models` and `fleet.effort`; otherwise the account's defaults apply.

## Config

The keys are in [config.md](config.md#fleet) and, with their exact rules, in `skills/config/SKILL.md` §2.11.

## Inside

- **Supervisor.** Each worker has a detached supervisor (`tempo_fleet.py _supervise <KEY>`) that queues it, launches it, watches it, waits out limits and records the end. One that ends on purpose clears its pid, so a leftover dead pid means it crashed: `status` shows ORPHANED and `repair` takes it over.
- **Registry.** One record per worker in the TEMPO database, shared by every repo (`$TEMPO_CACHE` moves it), with its status, runs and the finished-worker ledger, per-session cost, usage readings and what each watcher reported. `<state> show <task>` prints a task; `status <KEY> --json` prints a worker's record. The logs are files: `~/.cache/tempo/fleet/logs/<KEY>.log` for the supervisor, `logs/<KEY>.jsonl` for a headless worker's stream.
- **The launch.** The record says that a session is being started before the backend is called; when that write is refused nothing is launched. While a later write is refused the supervisor repeats it and starts and types nothing for that worker.
- **Finding the task.** `tempo_state.py init` records `$TEMPO_FLEET` in the task's state as `fleet: <KEY>`, and the fleet finds the worker's task folder by it. The fleet only reads a task's state; its one write of it is `stop`, through `tempo_state.py`.
- **Watching.** hc: `hc get --json` (nested status) and `hc wait` while the session works. tmux: the screen (`esc to interrupt` means working). Questions are seen from the task's state (`WAITING-ON-JORGE`). A usage limit is Claude Code's limit banner on its own line in the last 8 screen lines, read only while the session is not working, at its CI watch too (§7 `CI-WAIT: watch PR <n>`); task text that mentions limits and resets does not count. Headless: the stream-json log (`rate_limit_event`, a 429 or the limit message, cost, turns, denials, the final summary event).
- **CI detach.** `TEMPO_FLEET_CI=detach` in a headless worker's environment makes orchestrator 3.12.1 step 1.1 end the run at CI-WAIT; resume step 4.2.0 reads the `ci-verdict:` words.
