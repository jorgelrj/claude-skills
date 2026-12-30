[Back to the README](../README.md)

# Campaign

Read this when you have a whole batch of tickets, some of which depend on others, and want it planned once and run to the end while you do something else.

## When to use it

- `/tempo:fleet` runs a batch you list. It starts every item at once, up to the cap, and orders two items only when you say so (`--after`, `--stack-on`).
- `/tempo:campaign` plans the batch first. It reads the tickets from Jira, GitHub or your list, finds the dependencies the tickets state, and starts each node only when what it waits on is ready and the machine has room. It runs 20 or 30 tickets to the end with one yes.

A campaign sits on top of the fleet. Every node runs as a fleet worker, so the backends, answers, resumes, usage limits and CI-WAIT work as in [fleet.md](fleet.md). The campaign adds the plan, the scheduler and the view.

## Start a campaign

```text
/tempo:campaign --sprint 42 --project AV
/tempo:campaign --epic AV-100
/tempo:campaign --jql "project = AV AND labels = export"
/tempo:campaign --board 17
/tempo:campaign --gh-issues "label:export"
/tempo:campaign --gh-project my-org/3
/tempo:campaign AV-101
AV-102 fix the export timeout
add a CSV download to the reports page
```

1. The tickets are listed with `tempo_config.py tickets` (Jira through the atlassian-multi plugin's `atl`, GitHub through `gh`). Done tickets are left out unless you pass `--all`. A pasted list works as in the fleet.
2. Each ticket is triaged with the triage rubric: flow, lane, clarity, whether it needs an emulator, a simulator or live QA (heavy), and the questions only you can answer. The code is not scouted at this point.
3. Dependencies come only from what the tickets say: tracker links, sub-tasks, a Story before its Sub-tasks (explicit), and sentences in a ticket's text (inferred, shown with the sentence).
4. The plan is written to `<repo>/.tempo/campaigns/<ID>/plan.json` and checked. `plan.md` beside it shows the waves, the critical path and a rough time.
5. GATE-CAMPAIGN: you see the plan and every NEEDS-JORGE question of the whole campaign in one message, and give one yes. Before it you can drop a node, pin one, reorder, or change an edge's kind. A node whose question you leave unanswered is dropped.
6. On your yes the campaign starts its supervisor, and the session watches it.

### Your tickets are claimed at the start

Where a tracker's `sync:` is set ([config.md](config.md#trackers-and-ticket-sync)), `start` claims every node's ticket and its sub-tasks right away, before a node's turn comes: assigned to you and moved to `sync.start`. A ticket that is already under way or done is left as it is, one assigned to someone else is left with a `WARN:`, and a `plan` node's ticket is not claimed. `resume` of a stopped campaign and a `replan` that adds nodes do the same, and `retry` does for its node. When the tracker is too slow a `WARN:` says so, and `tempo_campaign.py claim <ID>` goes on.

`skip`, `stop` and `replan` name the tickets still claimed and change none of them, since you may resume. `unclaim <ID> [node]` hands them back: each gets the status it had and loses the assignee TEMPO set. A ticket that moved on since is left alone.

## Delivery: one PR

Each node runs as its own task and opens its own PR; it is finished when that PR is green and quiet. A node that needs the code of another starts on that one's branch at once, without waiting for a merge, and its task links the PRs into **one GitHub stack** as they open (`campaign.delivery: stack`, the default). You get one merge request per stack, for its top PR, and GitHub merges those below it too, all or none. The request names any draft to mark as ready first, any PR that still needs an approving review, and any PR on which no checks ran. It waits while a PR above can still become ready. When somebody changes a lower PR after the one above it was done, GitHub still shows both as mergeable but refuses the merge; the campaign then asks for no merge and names the branch to update. It does the same when a skipped or failed node left its PR below: the merge would take that PR along, so you decide on it first. After the campaign has ended, the request says when the PR was last seen green, and `/tempo:campaign status <ID>` looks again. A merge takes only the commit that was found green.

With `per-node`, or in a repo without GitHub stacks, they stay ordinary chained PRs that you merge bottom to top. The plan says so before you approve it. It also names lines in the repo's `.github` that may not handle a stack, such as a job that merges with the old API. A bot that runs elsewhere is not seen.

When GitHub leaves the next one on the branch that just merged, the campaign does not offer its merge: it asks you to move it with `/tempo:feature --onto <task-id>` first. A node on several separate PRs starts on the first with the others merged in, is in no stack, and its PR names the merge order. While a task runs it notices that a PR below it moved or merged, and moves its own commits onto the new base ([flows.md](flows.md)). A DONE node whose PR conflicts can be redone on the current base with `retry <ID> <node> --rebuild`. A PR of a chain is moved instead, with `/tempo:feature --onto <task-id>`: a rebuild would cut off the PRs above it, so it is refused while there are any.

Workspace tasks are not stacked in this version, nor is a PR on one of another repo: its text names the PR it depends on.

## What your yes covers

The GATE-CAMPAIGN yes covers the whole run. The session answers a worker's question with its recommendation, applies replans that only reorder or connect approved nodes, resumes, retries once, repairs and delivers, and tells you what it did. It asks you only about the [critical list](flows.md#autopilot) and a change to the approved plan, and it keeps the rest running meanwhile. Likely questions on that list are asked with the plan, before the start. Its own picks are marked as such, and `summary.md` and each PR list every decision taken for you.

## The plan

Each node is one ticket or request: its flow, lane, weight, priority, the request its worker gets, and the answers you gave (each goes into the request as `Decided: <answer>.`).

Each edge says that one node waits on another. Its kind decides when the wait ends:

- `code`: the node needs the other's code. It is met when the dependency is DONE, which it is as soon as its PR is green and quiet ([CI-WAIT](review-and-qa.md#ci-wait)), or when every PR of its task is merged. The node starts with fleet's `--stack-on`, on the branch that `tempo_base.py pick` chooses. It may need the code of several. A dependency that ended DONE with no PR has no branch, and one whose PRs all merged into the base is there already: then the node starts on the base.
- `merged`: the node needs that PR merged or deployed. A merge into the branch of another open PR does not count until that one merges. Merges stay yours, so this one waits for you. The merge need appears once the dependency is DONE.

Order alone is no dependency, nor is a file that two nodes both edit. A plan or a campaign made by 0.54.0 or older keeps working: `stack` means `code`, `after-merge` means `merged`, and `after-pr` waits as `code` does but starts on the base.

A closed PR meets no edge. The nodes behind it, or behind a node that failed for good, are BLOCKED-BY it with the reason until it opens again, or you retry or skip it.

A `plan` node has no PR: any edge from it is met when it is DONE. It is DONE once its plan is written: a plan-only task stops at GATE-PLAN (stage PLANNED) and waits there for a `build` that is yours to give, not the campaign's. So the campaign asks nothing at that gate and stops following the worker. Its session may stay open; build the plan later with `/tempo:resume <task-id> build` if you want it. An edge from a skipped node is met, and a `code` edge from one starts the dependent on the base.

`tempo_campaign.py check plan.json` refuses a cycle, an unknown node, a self edge, or a `code` edge from a `plan` node. For each edge it prints what it costs (`EDGE: A > B (code): B starts 2 h later, the plan takes 1 h longer: ...`), marks the inferred ones, and sums each kind (`COST:`). It warns about an edge whose reason is only order, a shared file or a changelog, about `code` edges in a workspace, about a key the fleet already runs, about a node heavier than `max_weight`, about open questions, and about an item the tracker already shows done: a node's optional `tracker_state` (`status`, `category` todo, in-progress, done or `?`, `open_subtasks` an integer or null), which the session fills from the ticket read, says done (category `done`, or status `QA` or `In QA`) with `open_subtasks` 0 (`WARN: <id> (<key>) is already <status> with all its sub-tasks Done; it may have nothing left to build`; the plan stays valid and GATE-CAMPAIGN shows it). Unknown sub-tasks (null) give no warning, and a malformed `tracker_state` is an error. `check` reads no tracker.

`check` also warns when a node's words touch the critical list and nothing was asked or decided about it, and when a ticket is merged already (a merged PR or a commit on the base names it, and it is closed or in QA). `start` refuses the second: drop the node, or put `LANDED-OK: <what is left>` into its `decided`.

Estimates are ranges. A node's is the middle half of the times that finished tasks of its lane took, from the fleet ledger: this repo's with at least 5, else every repo's with at least 3. With fewer, or with an `estimate_hours` of its own, it is 0.6 to 1.6 times `campaign.lane_hours` or that estimate, marked `guess`. The campaign's range is its longest path, or the time its work needs at `max_weight` and the slots there are, whichever is longer. The ETA is the same for what is left, as `14:20-17:05`. The time you take to answer or merge is not in it: it names the nodes that wait for you.

## Weights and holds

A node's weight is its lane's (`S` 1, `M` 2, `L` 3), plus 1 when it is heavy. The nodes that hold a session (starting, queued, running, blocked or PAUSED) or have waited for your answer for at most 10 minutes may weigh at most `campaign.max_weight` (6) together. A node whose worker waits out a usage limit keeps its weight and its fleet slot: one the fleet parked (LIMIT), which the fleet wakes by itself, and one the fleet gave up on, which the campaign resumes at the reset. Both come back without a new start, so no new node takes their place. A node whose supervisor died (ORPHANED) keeps the weight and fleet slot its fleet record's stored status held before the crash, whatever its supervisor's state. A node at work (starting, running, blocked) frees them only when its worker is known to have ended (its terminal or session is gone, or its headless pid no longer runs it); a worker that cannot be probed (an `hc`, `tmux` or `ps` timeout, or a garbled reply) counts as alive. A node parked at a usage limit, PAUSED, queued, relaunching or resumed after a stall keeps them until `repair` or its end, whatever its old process does. The fleet counts such workers against `limits.max_parallel_tasks` the same way. A node that waits for your answer keeps its weight and fleet slot for 10 minutes, in the campaign's own count: a plain fleet worker or another campaign can still take the slot. After that both are free for other work. Your answer then waits for a free place, and goes before every new start. One at CI-WAIT holds none, and a node whose PR is green and quiet is DONE. A node heavier than that runs alone. The fleet's `limits.max_parallel_tasks` still caps the workers underneath: it counts the workers of the campaign's repo only (linked worktrees included), of every campaign and plain fleet workers. The optional [machine-wide cap](config.md#machine-wide-cap) also counts other repos' workers and the sessions you started by hand. A node that waits for a slot names the limit it waits on (`repo limit` or `machine-wide limit`) and who holds the slots.

Ready nodes start by priority, then the critical path first, then the longest work still behind them, then plan order.

New starts wait (a hold) while:

- free memory is under `min_free_pct` (on macOS the share of free + inactive + speculative pages, from `vm_stat`; on Linux `MemAvailable`; on Windows the available physical memory), swap grew by `swap_growth_mb` in the last 5 minutes, used swap is at or above `max_swap_pct` percent of installed memory, or the load per CPU is over `max_load`. On Windows only free memory is read: the swap and load checks stay off there;
- the usage readings are older than `usage_stale_minutes`: then one node at a time, for `hold_max_minutes` at most (see [Stops, resumes and usage limits](#stops-resumes-and-usage-limits));
- for a heavy node, `max_emulators` emulators or simulators are in use. The count is the emulators running on the machine (yours too), or the campaign's heavy nodes at work at BUILD, INTEGRATE, QA or JOINT-QA (or before their stage is known) when there are more (one may still be booting its emulator), plus the heavy nodes started in the same poll. A heavy node parked at CI-WAIT, waiting on you or in review frees its emulator slot unless an emulator is running (at a question, it keeps its weight and fleet slot for 10 minutes). When this alone keeps every ready node waiting, it shows as the hold `emulators: 1 in use (max 1)`.

Running nodes go on during a hold, except at critical swap: at `critical_swap_pct` (100% of installed memory) the campaign also pauses its heavy nodes and the ones at QA. Each parks at its next safe point, which stops its services. The episode ends once swap is under `max_swap_pct` (three quarters of `critical_swap_pct` when that is 0 or not below it), or has stayed under critical for `hold_max_minutes`; then they resume, one per poll. Until it ends nothing new starts. A node you resume yourself is left running.

A plain fleet holds its new workers on the same memory, swap and load rules ([fleet.md](fleet.md#a-busy-machine)); a campaign's workers are not held a second time there.

When a hold lasts `hold_max_minutes` with nothing of the campaign running (nodes that wait for your answer run nothing), one node that fits starts anyway. An unknown usage works its own way: it starts one node at a time for `hold_max_minutes` after the readings went stale, then lifts. That clock runs only while the campaign is RUNNING: a pause, a cap or a usage limit starts it over, so after a resume the campaign starts one node at a time again until a fresh reading comes. A usage limit is no hold: it is the LIMIT state.

## Statuses

The campaign:

- RUNNING: it starts nodes as they get ready.
- PAUSED: you paused it. Nothing new starts; running nodes go on, and a node paused at a usage limit stays paused until `resume <ID>`.
- LIMIT: it waits out a usage limit. Nothing new starts, running nodes are paused at a usage window's limit (`campaign.limit_pause_running`), and it goes back to RUNNING by itself at the reset.
- CAPPED: a cap was reached (`max_usd` or `max_hours`). Nothing new starts. Nodes the campaign paused at a usage limit are still resumed at the reset.
- DONE: every node is DONE or skipped. PARTIAL: it ended with nodes failed or blocked.
- STOPPED: you stopped it. `resume <ID>` continues it in the same record (see [Pause, stop, resume](#stops-resumes-and-usage-limits)).
- ORPHANED: its supervisor died. Run `/tempo:campaign repair`. It is shown, never stored. Nodes whose workers still run keep their weight and fleet slots until `repair` hands them to a new supervisor or their workers end.

A node is PENDING (waits on an edge; the reason names the first one not met), READY, or a fleet status once started (STARTING, QUEUED, RUNNING, WAITING, BLOCKED, STALLED, LIMIT, CI-WAIT, PAUSED, ORPHANED, DONE, FAILED, ABORTED). The campaign adds BLOCKED-BY, for a node that waits on a node that failed, and SKIPPED.

A failed node is retried once by itself (`campaign.retries`): the fleet resumes its task, or starts it again. A node whose worker is FAILED with `run ended with no task folder` is not retried by itself, since its work may be done and its PR open: read the worker's screen first, then `retry` or `skip` it. When the fleet refuses the resume your `retry` sends for it (a dialog in the still open session, a backend that does not answer), no new session starts: the node stays FAILED and says why; answer the dialog or run `/tempo:fleet stop <KEY>`, then retry. The words it sends open with `retry:`, a note `/tempo:resume` never takes as an answer to an open question. A node whose `fleet start` was refused never had a worker: a worker started later under its key (by you, by hand) is not the campaign's, so it never adopts, stops or answers it. A retry waits for admission like a start, so a paused or capped campaign, a hold or a full fleet holds it too. A retry by you (`retry <ID> <node>`, and the panel's Retry button) waits the same way, a usage limit and the weight cap included: the node is READY until it is admitted. `retry <ID> <node> --now` resumes it at once (also a retry you already queued, one that went back to PENDING on an unmet edge included), whatever the weight cap, the fleet slots, a hold, PAUSED, CAPPED or LIMIT say; a fresh start (its PR was closed, or its fleet record is gone) still waits for admission. When its retries are used, every node that waits on it becomes BLOCKED-BY, and the rest of the plan goes on. An ABORTED node is never retried by itself: you or `stop` ended it.

## Answer, resume, stop

| Do | Run |
|---|---|
| See every campaign, or one with its nodes | `/tempo:campaign status [ID]` |
| Answer a node's question | `/tempo:campaign answer <ID> <node> <text>` |
| Continue a node (a stalled worker, read its screen first) | `/tempo:campaign resume <ID> <node> [words]` |
| Pause, or resume a paused or capped campaign (a LIMIT one resumes by itself) | `/tempo:campaign pause <ID>`, `resume <ID>` |
| Run a failed or blocked node again | `/tempo:campaign retry <ID> <node>` (`--now`: at once) |
| Leave a node out | `/tempo:campaign skip <ID> <node>` |
| Hand back the tickets of a skipped node, or of a stopped campaign | `/tempo:campaign unclaim <ID> [node]` |
| Stop it: the supervisor and the workers end | `/tempo:campaign stop <ID>` |
| Continue a stopped campaign | `/tempo:campaign resume <ID>` |
| Take over a campaign whose supervisor died | `/tempo:campaign repair` |

A worker's question never stops the campaign: other nodes keep starting while there is room beside the one that waits. The watcher (`tempo_campaign.py status <ID> --wait`, run by the session as a background command, and again each time it returns) wakes the session only for what matters: one line per poll for every new question, `NEEDS JORGE:` when it needs you and `NEEDS SESSION:` when the session answers it itself (a script decides by the critical list), a `NODE:` line when a node turns BLOCKED, STALLED, ORPHANED, DONE, FAILED, ABORTED or BLOCKED-BY, and the campaign's own changes [below](#stops-resumes-and-usage-limits). A hold, a node that started, reached CI-WAIT or was skipped, a node you paused with `/tempo:fleet pause`, and a campaign that runs again print nothing: `status <ID>` shows them. When work that is ready has waited over 10 minutes for something that is not the campaign's own work (memory, other repos' workers, no usage reading), one `NOT STARTED: <ID> <nodes> ready <n> min: <why>` line says so, once per cause. A quiet hour prints nothing. A question whose answer was not used comes back in the `NEEDS JORGE:` line with why, within two minutes and once ([fleet.md](fleet.md#answers-that-were-not-used)). The session shows you each question that is yours and relays your answer through the fleet. When the watcher starts, and under each change it prints, an `OPEN:` line repeats what was told before and still waits, so a restarted watcher loses nothing. What the session asks you itself, such as a skip or a change of scope, is stored and is on `/tempo:waiting` too ([dashboard.md](dashboard.md#what-waits-on-you)). Each session watches its own campaign, so two sessions with a campaign each never take each other's watcher or lines. With no ID the watcher covers every campaign. `--watch` instead of `--wait` goes on after a change, for a session that uses the Monitor tool.

`answer <ID> <node>` and `resume <ID> <node>` reach a node that kept its slot (at work, or waiting for your answer for at most 10 minutes) at once, and any other while a slot is free and its weight fits. Else the command is queued: it prints `queued:` with what it waits for, and the same words are sent once, when admission lets it (the campaign RUNNING, no hold, room). A second command for the node replaces the queued one. `skip`, `retry` and `stop` drop it, and so does a worker that moved by itself (resumed by hand, say): the node's reason says so. When the fleet refuses a queued command, the node's reason quotes its answer, and it says so when a second command replaced a queued one and did not get through. A command is refused while a replan is applied, and while another resume of the node is on its way (yours, a retry's, or the one at a usage limit's reset). The Resume buttons behave the same way.

A DONE node whose PR is not merged counts as done. While the campaign runs, `NEEDS JORGE: <ID> merge: <node> <url>` names its green PR. For PRs that build on each other it names only the highest that is ready with all those below it. A PR with a conflict, a BEHIND base or a standing changes request raises `NEEDS JORGE: <ID> blocked-pr: <node> <url> <behind|review changes-requested|its base is still <branch>>` instead; for a conflict it is `NEEDS SESSION:`, and the session has the node rebuilt. After you merge, nothing needs running: the supervisor reads the PR again and starts the dependent, and the scheduled job ([Notifications](../README.md#notifications)) or `/tempo:cleanup` moves the ticket and cleans up. A node whose PR was closed without a merge keeps its dependents waiting and shows a need, and the watcher prints `NEEDS JORGE: <ID> closed-pr: <node> <url>`: retry or skip it once it ended, or skip it with `--stop` while its worker still runs. A retry of a closed PR starts the node fresh, never resumes it (a resumed task that ended DONE would only say it is done): its worker is told the earlier PR was closed, so it can read why. The node's PRs are read again when it stops. A node that failed never lets its dependents start, even when its last PR was green.

`skip` warns about each node that depends on the skipped one, since its edge now counts as met: skip or replan those too when they need its work. A started node is skipped only with `--stop`, and so is one whose sent resume or answer may have reached its worker. `skip --stop` is refused when the worker was resumed since its stop: skip it again. `skip` of a node FAILED with `run ended with no task folder` leaves its session open; `/tempo:fleet stop <KEY>` closes it. A node whose fleet start is still running (STARTING, no fleet record yet) is refused for up to 2 minutes: try again once it reached the fleet. `skip` is also refused when the supervisor started or retried the node while it ran.

`stop` marks a node ABORTED only once the fleet stopped its worker. When a stop fails or times out, the node stays as it was, `stop` prints a `WARN:` line and exits 1, and `stop <ID>` again tries that node once more. A node whose resume is on its way gets the same `WARN:` and exit 1, and `stop <ID>` again ends it. A queued retry that the fleet never took runs again. `stop` passes over a FAILED node, so the session of one FAILED with `run ended with no task folder` stays open; `/tempo:fleet stop <KEY>` closes it. Commands that reach a node's worker (answer, resume, stop, `skip --stop`, `replan --stop`) reach only the worker the campaign started: when its key was used again by another fleet worker, they send nothing to it.

## Replan

The plan is made without reading the code, so a worker may find what it missed: a dependency on another node, a file another node also changes, or a scope change in its Spec or Context Map. The session then writes a new plan and runs `replan <ID> <new.json> --dry-run`, which prints the diff (`+ node`, `- node`, `~ node`, `+ edge`, `- edge`, `~ edge`). You see only the diff and say yes.

A started node keeps its flow, lane, request and incoming edges; its priority and the edges out of it may change. Removing a node that still runs, or whose sent resume or answer may have reached its worker, needs `--stop`; if its worker does not stop, nothing is applied. No node starts while a replan is applied, and `resume` and `answer` are refused until then. The old plan is kept as `plan.<n>.json`. Editing `plan.json` after `start` changes nothing: only `replan` does.

## Stops, resumes and usage limits

**A usage limit.** The campaign goes to LIMIT when:

- a fleet worker waits out the account's usage limit (fleet status LIMIT, its `limit_until` ahead);
- a reading of the 5-hour or 7-day window is at or above `campaign.usage_max_pct` (95 for each), before the hard limit hits;
- the fleet gave up on a worker (STALLED with a `usage limit` reason: `fleet.limit_retries` used, or a reset further away than `fleet.limit_max_hours`).

In LIMIT nothing new starts, and no automatic retry runs. When a 5-hour or 7-day window is at its threshold, the campaign also pauses its running nodes (see below). For the account's limit alone, or with `campaign.limit_pause_running: false`, running nodes go on to their own stops; if they run out, the fleet parks and resumes them itself. The campaign goes back to RUNNING by itself at the reset, with a reason such as `resumed: the five_hour window reset`. It needs nothing from you: there is no NEEDS YOU entry and no Resume button for it, and `resume <ID>` refuses (it only takes new caps then). The 7-day window can mean waiting days; the view shows which window it waits on and when that resets.

A worker the fleet gave up on does not fail the campaign. The campaign waits for that limit's reset (the fleet's `limit_reset_at`, else a window read at 100%, else 15 minutes) and then runs `fleet resume` for it, once a fleet slot is free (no wait is counted before). It does this up to `campaign.limit_max_waits` (3) times per node; after that the node is a `stalled` need, with a Resume action, and the watcher prints `NEEDS SESSION: <ID> stalled: <need text>`. When the fleet refuses that resume, no wait is counted: the campaign tries again 5 minutes later, and after 3 refusals the node is a `stalled` need that quotes the fleet's answer (the same watcher line). A resume cut off by a crash (claimed, never sent) is sent again after 2 minutes.

**Pausing running nodes.** With `campaign.limit_pause_running` (default true) and a usage window at its threshold, the campaign runs `fleet pause <KEY>` for each node that is starting, queued, running, blocked or at CI-WAIT. A worker parks at its next safe point: it lets its agents finish, records its next action and stops, its session staying open (see [fleet.md](fleet.md#pause)). The node shows `pause pending`, then PAUSED, and keeps its weight and fleet slot. A node waiting on you stays waiting, and is paused once your answer set it running. A node you resume during that limit is not paused again. At the reset the campaign resumes every node it paused, before it starts anything new; a campaign that reached a cap meanwhile resumes them too and starts nothing new. A node you paused yourself stays paused, also when your pause replaced the campaign's, and `pause <ID>` of the campaign pauses no node. A `plan` node whose plan was written before its worker parked has its pause withdrawn at once. When the fleet refuses a resume, the campaign tries again 5 minutes later, and after 3 refusals the node is a `stalled` need with the fleet's answer. `stop <ID> --keep-workers` resumes the workers the campaign had paused.

**Where the readings come from.** Claude Code hands each status line the account's `rate_limits`: per window the percentage used and the reset time. Every fleet worker runs `tempo_usage.py record` as its status line, which keeps them in the store, one SQLite database for the machine (the fleet passes `$TEMPO_CACHE` on to its workers), per `CLAUDE_CONFIG_DIR` (see [fleet.md](fleet.md#usage-limits)). Headless runs add their `rate_limit_event`s when the run ends. Those events carry no time, so per window the newest window wins, and within one window the highest use: an early event read late never lowers a newer reading. and `<config dir>/statusline-rate-limits.json` is read when your own status line writes one. `tempo_usage.py show` prints what it has. A reading older than `usage_stale_minutes` (15) means the use now is unknown: the campaign starts one node at a time until a fresh reading comes, for `hold_max_minutes` (30) at most. A headless worker may never bring one, so after that the campaign goes on without it; the fleet still waits out a real limit. With `usage_max_pct: null` the usage rules are off, this one too. The panel and the dashboard mark a stale reading `unknown now`, and add `one node at a time` only while that rule holds. A window past its reset counts as 0%. While the stored readings cannot be read, nothing starts, and a limit the campaign waits out stays: no paused node is resumed. With no reading at all (an API-key account gets no `rate_limits`), the threshold rule is off and only the fleet's own limits count.

**Pause, stop, resume.**

- `pause <ID>`: nothing new starts, no retry, no resume after a usage limit. Running nodes go on to their next stop. It works from RUNNING, LIMIT or CAPPED, and wins over LIMIT until you resume.
- `resume <ID>`: a PAUSED or CAPPED campaign runs again (`resumed by you`). If a limit still holds, the next poll makes it LIMIT again. It also reads `limits.max_parallel_tasks` from the repo's config again and takes the new value, on a RUNNING campaign too, without stopping a worker; a config that does not resolve changes nothing.
- `stop <ID>`: the supervisor ends and every worker is stopped (`--keep-workers` keeps them). To only hold new starts, use `pause <ID>`.
- `resume <ID>` on a STOPPED campaign: it runs again in the same record, with its start time and cost. DONE and SKIPPED nodes stay, as do FAILED nodes with no retry left and nodes ABORTED before the stop. Each node `stop` ended is queued and, once admitted, its worker is resumed and told the campaign was stopped; it starts fresh when its fleet record is gone or its PR was closed. A node whose stop failed is continued the same way once its worker has ended ABORTED or FAILED (or its fleet record is gone), and is followed while it still runs; when the fleet cannot read it, the resume is refused and nothing changes. A task whose resume or retry had not reached the fleet when you stopped counts as at work, and is continued. Kept workers are followed again, with no second start. Nodes not started start when their edges are met. It is refused, and nothing changes, while the campaign is over `max_usd` or `max_hours` (raise it with `--max-usd` or `--max-hours`; hours count from the first start) or while one of its keys belongs to another live campaign. `resume <ID> <node>` and `retry` are refused on a STOPPED campaign. A campaign that ended DONE or PARTIAL is not resumed as a whole: retry or resume its nodes.

**A crash, a reboot, a closed laptop.** Every decision is written to the registry before it is acted on. When the supervisor is gone, the campaign shows ORPHANED with a `campaign-orphaned` need; the workers keep running under their own fleet supervisors. `repair <ID>` (or `resume <ID>`) starts a new supervisor, which picks up from the saved state and never starts a node twice. After a sleep, the hold timers start over.

**What you are told.** The panel gives one notification for each of these, and the watcher prints one line for each but the RUNNING ones:

- `CAMPAIGN: <ID> LIMIT 3/12 usage five_hour 96% (max 95); resumes at 15:00`
- `CAMPAIGN: <ID> RUNNING 3/12 resumed: the five_hour window reset`
- `CAMPAIGN: <ID> PAUSED 3/12 paused by you`, and `RUNNING ... resumed by you`
- `CAMPAIGN: <ID> ORPHANED 3/12 its supervisor died; its workers keep running: repair <ID>`, and `RUNNING ... repaired: a new supervisor took over`

The panel and the dashboard show a LIMIT campaign's window, percentage, reset time and how long until it, and the last usage reading of each window with its age.

**A node's question and your alerts.** While a watcher of the campaign runs (`status <ID> --wait`, or the all-campaigns one), a node's question sends nothing to Pushover, Slack or the desktop banner; a fleet watcher does not count for a campaign node. You are alerted when the session asks you (it runs `tempo_notify.py relay <file>`), when the question is `notify.session_hold_minutes` old (default 10, `0` holds nothing), or when the watcher stops. With no watcher the alert goes out at once. A `status --wait` that returned with a change counts as watching for one more time limit. A question the session answers with `--by session` stays silent, also while the answer is queued; if the queued answer is dropped or refused, the question alerts as any other.

## Caps

`campaign.max_usd` and `campaign.max_hours` stop new starts once reached; running nodes finish. The USD of a node comes from the fleet's records when a headless run reports it, else from the cost its worker's status line keeps (`tempo_usage.py record` sums the sessions of a worker, so hc and tmux workers count too); a node with neither counts as `$-`. A cost that cannot be read is unknown, not zero: the node keeps the last one read, the log says why, and with `max_usd` set nothing new starts until it can be read. A new fleet worker for a key starts at no cost: `start` clears the earlier worker's cost. `resume <ID> --max-usd N --max-hours N` raises a cap and goes on.

## The progress view

- `/tempo:campaign status` in the terminal: a line per campaign with done and total, running, needs, weight, USD, elapsed hours and ETA (from the low to the high end of its range, each a time of day, or its weekday and date, as `Sun 20 Dec 14:55`, when it is 20 hours or more ahead; `-` when a node has no estimate); with an ID, a line per node in wave order (id, status, weight, wave, key, `$<usd>` or `$-`, PR url, `ci <word>`, reason), then a `NEED:` line per thing that waits on you, with its question file or PR, and a `NOT STARTED:` line per cause that holds ready work.
- The node row's cost is the node's USD: the fleet's runs when a headless run reported it, else the worker's status-line cost (hc and tmux too); `$-` with neither. A node that holds several PRs shows the first OPEN one in its row (the first PR when none is open) and prints a `  PR:` line for every PR, in the order recorded. Its ci cell reads `merged` or `closed` when that PR is, the CI word (green, pending, red, none, `?`) while it is open, and `-` with no PR read. A PR is read when the node is at CI-WAIT, WAITING or DONE, and every `pr_poll_seconds` while a running worker watches it itself; a DONE node's open PR is read again every `pr_poll_seconds` until it is merged or closed, and while a node that waits on it has not started, so after your merge the row reads `ci merged`. A running node shows its last read, `-` before the first. Reads last while the supervisor runs; a campaign that ended keeps the last one.
- The panel's Campaign tab (hotkey `c`) and the dashboard's Campaigns section: a progress bar, the ETA and weight, a usage limit with its window, percentage and reset, the last usage reading, NEEDS YOU first with a button per action, then the waves as columns of nodes with their PR and CI. See [dashboard.md](dashboard.md).
- At the end, `summary.md` beside the plan says for each ticket whether it is finished (from its ledger; with none it says only what the campaign covered), and lists the questions still open, every decision taken for you, every PR with its state and CI, and the order to merge them: the top PR of each stack, with those below it listed. For each stack it gives the `/tempo:verify <top branch>` command that runs the whole suite once. TEMPO only offers it.

## Config

The keys are in [config.md](config.md#campaign) and, with their exact rules, in `skills/config/SKILL.md` §2.12. They are read from the repo at `start` and kept in the campaign, so a later edit does not reach a campaign that runs; raise its caps with `resume <ID> --max-usd N --max-hours N`. The one exception is `limits.max_parallel_tasks`, which `resume <ID>` reads again. Most describe this machine and belong in `config.local.yaml`.

## Inside

- **Supervisor.** `tempo_campaign.py _supervise <ID>` is a detached process. Each poll it reads the fleet's records once, marks which edges are met, propagates failures, checks the caps and the machine, and starts what fits through `tempo_fleet.py start`. It starts nothing any other way, so every node is a plain fleet worker.
- **Registry.** The campaign, each of its nodes and each watcher's memory are rows of the store ([internals.md](internals.md#task-state)). Every change is one transaction that writes only what differs, so a skip, a stop, a pause or a retry that comes in while the supervisor works is kept. The supervisor's log stays at `~/.cache/tempo/campaigns/<ID>/supervisor.log` (`$TEMPO_CACHE` moves it). A record that cannot be read shows as `CAMPAIGN: <ID> UNREADABLE` in `status`, and as a campaign with the state UNREADABLE in the panel and the dashboard. While one cannot be read, which tickets it holds is not known, so `start`, and `resume` of a stopped campaign, are refused; one whose row says DONE, PARTIAL or STOPPED is over and blocks nothing. `stop <ID>` of a damaged one writes STOPPED in its row without reading the record; its workers in the fleet are left as they are.
- **The plan folder.** `<repo>/.tempo/campaigns/<ID>/` holds `plan.json`, `plan.md`, old plans and `summary.md`. It holds no task, so the dashboard and other tools do not take it for a task.
- **One supervisor.** A campaign has one supervisor: it claims the record itself, a second one ends, and one the record no longer names writes, starts and stops nothing more.
- **ORPHANED and repair.** When the supervisor dies, the workers keep running under their own fleet supervisors. `status` shows the campaign ORPHANED; `repair` starts a new supervisor, which rebuilds every node from the fleet's records and starts nothing twice. Nodes whose workers still run keep their weight and slots meanwhile. A node left starting with no fleet record after 2 minutes goes back to READY.
