# TEMPO

Task Execution & Multi-agent Pipeline Orchestrator. A Claude Code plugin that takes a feature request or a bug report to an open pull request through fixed stages, each run by an agent with a fresh context. Agents hand work to each other only through structured markdown documents, and the run stops for you only where your word is needed.

[Install](docs/install.md) · [Commands](docs/commands.md) · [Flows](docs/flows.md) · [Config](docs/config.md) · [Review and QA](docs/review-and-qa.md) · [Fleet](docs/fleet.md) · [Safety](docs/safety.md) · [Changelog](CHANGELOG.md)

## What changes when you use it

- **You ask once and review a PR.** `/tempo:feature <request>` or `/tempo:bug <report>` runs triage, design, parallel builds, review and QA, and ends at an open pull request with the evidence attached.
- **You are asked only what the code cannot answer.** Every question comes with options found in the code and a recommended answer, so "yes" is always enough. With `--auto`, TEMPO takes its own recommendation wherever it is grounded and stops only for what truly needs you.
- **Bugs are reproduced before they are fixed.** A bug task writes a failing test first, and the fix must turn it green.
- **"Done" means shown working.** QA runs the product (the API, the web app in a browser, the mobile app on an emulator) and saves evidence per acceptance criterion. A passing test alone does not pass a criterion that changes behaviour.
- **The run is on disk.** Every stage writes a document in `.tempo/<task-id>/`, so a task survives a closed session and resumes where it stopped.
- **TEMPO never merges on its own.** It opens the PR, and you or your CI merge it. When you tell a session to merge a PR, it merges it: no hook stops `gh pr merge`, and the forge's branch protection and your permission rules decide.

## How it works

![The TEMPO stages: feature and bug flows, the gates that stop for you, and the fix loops](docs/assets/stages.svg)

Four ideas hold it together:

1. **One agent per stage, fresh context each time.** Triage, scouts, architect, builders, integrator, reviewers and QA are separate agents ([internals](docs/internals.md#agents)). The main session only orchestrates.
2. **Documents, not chat, between agents.** Each handoff has fixed numbered sections, tagged criteria (`AC-n`) and findings (`F-n`), and exact paths and commands. A checker refuses a document that is missing a section.
3. **Work Orders with their own files.** The Spec is cut into Work Orders whose file scopes do not overlap. Builders run in parallel, each in its own git worktree, and a script merges them into one task branch.
4. **Loops with limits.** Review findings and QA failures go back to the builders, round by round, up to the limits in your config. Past a limit, you decide.

## Start with project docs

TEMPO's agents read the project's own docs before they read the code: the architect and the scouts start from the index, the architect follows the ADRs and conventions, and reviewers hold the diff to the rule docs. Before your first task on a repo:

```text
/tempo:init          # write .tempo/config.yaml for this repo and this machine
/tempo:docs build    # write the project docs and ADRs from the code, after your yes
```

`/tempo:docs build` asks only what the code cannot answer, cites a path for every claim, writes `TO BE COMPLETED` instead of guessing, and never commits. The docs go to `.tempo/docs`, on your machine and out of git, unless you set `docs.home` to a tracked folder. After that, every task delivers the docs its own change made stale: in its PR for a tracked home, at the merge for a local one. See [project-docs.md](docs/project-docs.md).

## Choose where to start

| You have | Run |
|---|---|
| A feature to build | `/tempo:feature <request or ticket key>` |
| A bug with an error, stack trace, steps or a file | `/tempo:bug <report>` |
| Only a user's complaint | `/tempo:bug <their words>`: TEMPO investigates first |
| Something to think through before building | `/tempo:plan <request>`, then `/tempo:resume <task-id> build` |
| A small, clear change | `/tempo:feature --quick <request>`, or `--fast` for the shorter [fast lane](docs/flows.md#the-fast-lane) |
| A change across several repos | any of the above, from a [workspace](docs/workspaces.md) folder |
| A discussion that already settled what to build | `/tempo:brief`, then paste the command it prints into a terminal |
| Questions to answer before planning | `/tempo:investigate <questions>`, then `/tempo:feature --from <inv-id> <request>` |
| Someone's PR to check against its criteria | `/tempo:qa <PR>`: report only; `--post` puts the report on the PR |
| A change to an open TEMPO PR | `/tempo:feature --onto <task-id> <change>` |
| Work that must build on another branch, or stay a draft | `--needs <branch>`, `--base <branch>`, `--draft` on `/tempo:feature`, `/tempo:bug` or `/tempo:plan` |
| Several tickets to run at once | `/tempo:fleet <one per line>`: one session each, on autopilot ([fleet.md](docs/fleet.md)) |
| A sprint, epic or board with dependencies | `/tempo:campaign --sprint <ID>` (or `--epic`, `--jql`, `--board`, a GitHub project): planned once, run to the end on the fleet, waiting out usage limits by itself ([campaign.md](docs/campaign.md)) |

Triage sizes each task into a lane, and the lane decides which stages run:

| Lane | Size | Stages | Rough time |
|---|---|---|---|
| S | 1 to 3 production files | Work Order from the Task Card, Build, correctness review, QA, PR | ~15 min |
| M | 4 to 8 files in one area | Scripted search, one plan (Spec and Work Orders), Build, correctness and spec review, QA, PR | ~25 min |
| L | more, or a new design, schema or dependency | Scripted search, up to 2 scouts, one plan, an independent plan check, your approval, parallel Build, three-lens review, QA, PR | 60+ min |

Security review joins any lane when a script finds that the change deletes or overwrites data, migrates it, opens access, holds secrets, touches money, runs commands or kills processes, or when the task is Critical. QA runs in every lane. Every flag is in [commands.md](docs/commands.md).

## First steps

1. Install: `claude plugin marketplace add jorgelrj/claude-skills`, then `claude plugin install tempo@jorgelrj-skills`.
2. Make sure you have python3, git, and `gh` signed in (`gh auth login`). [uv](https://docs.astral.sh/uv/) is recommended: TEMPO's config script runs through `uv run` when it is there. Without uv, install `pyyaml` and `jsonschema` for your `python3`.
3. In your repo, run `/tempo:init`, then `/tempo:docs build`.
4. Start a small task: `/tempo:feature --quick <something clear>`.
5. Answer its stops, read the PR, and merge it yourself.
6. Optional: `/tempo:dash` opens a local page of every running task, and `/tempo:panel` shows the same beside the chat, for the session's own project by default (`a` or `--all` for every project): what needs you, what runs, and the open PRs' CI and review state. `/tempo:waiting` lists everything that waits on you, over every session, fleet and campaign.

Details, updates and loading from a checkout: [install.md](docs/install.md).

## Where it stops for you

| Gate | When |
|---|---|
| CLARIFY | the request is unclear: 1 to 3 questions with options |
| SPEC | lane L, or lane M with open decisions: approve the Spec |
| EXPLAIN (optional) | only with `--explain`: a plain-words account of what will be built, before it is |
| PLAN | a plan-only run, or a workspace task: approve the plan |
| CRITERIA | `/tempo:qa` without `--auto`: approve the criteria it will check |
| PR | only when a confirmed HIGH finding could not be fixed: open the PR with that risk, or not |

A task ends when its PR is green and quiet: every check passed and every comment is handled. You review it and merge it. To change it later, run the `/tempo:feature --onto <task-id> <change>` line the final message gives.

Escalations stop it too: a bug that will not reproduce, a fix that changes intended behaviour, anything hard to undo, a source it cannot open, a loop past its limit. With `--auto`, and in a campaign or a batch after your yes, only a short critical list still does: lost data, secrets or money, opened permissions, a HIGH finding shipped, changed scope, a missing source, and a question with no recommendation. The full table, and the list, are in [flows.md](docs/flows.md#where-you-are-needed).

## Notifications

A run that stops for you can go unseen. When a run waits on you, TEMPO's own script sends the alert, so it reaches your phone with or without a push tool in the session. Nothing is sent until you set a channel up, except the desktop banner.

- **What is sent.** An alert the moment a run waits on a question (a watched fleet or campaign worker's can come later, next point), then reminders after 15, 60 and 240 minutes. Reminders also show on the desktop and their title ends with `(waiting <age>)`. If the first alert was lost (the machine slept, the session ran an older plugin), the next scheduled check sends it. A wait on someone else is `external` (one reminder, at 240 minutes); a pause you asked for sends nothing. Everything else on the list of `/tempo:waiting` sends one alert too, and the same reminders until it is settled: a PR that waits on your merge (one reminder, at 240 minutes), a question a campaign or fleet session asked you by itself, a campaign that reached its cap, a session that ended in the middle of a task, a permission prompt that nobody answered for two minutes, a blocked, stalled or failed worker (its first alert is the fleet's own). A wait open more than 3 days gets no reminders. Fleet workers that get BLOCKED, STALLED or FAILED reach Pushover, and the Slack destination of the worker's repo, too.
- **Who is alerted when, for a fleet or campaign worker's question.** While a session watches the worker, its question is held: no alert, reminder or digest row on any channel. Watching means the watcher runs: for a fleet worker the fleet watcher of the session that started it or of its repo, for a campaign node a watcher of its campaign; a `status --wait` that returned with a change counts for one more time limit. The alert goes out when that session asks you (it runs `tempo_notify.py relay <file>`), when the question is `notify.session_hold_minutes` old (default 10, `0` holds nothing; it can come up to 1 minute early), or within 15 seconds of the watcher stopping, with no scheduled check needed. A watcher not heard from for 5 minutes counts as stopped. With no watching session the alert goes out at once. A question the session answered with its own pick stays silent, unless the queued answer is dropped or refused, the same question is reported again, or it is relayed; a pick made while two or more children of a workspace worker wait silences none. An answer in your own words changes nothing. `external` and `pause` waits, waits of a task that is no worker, and BLOCKED, STALLED and FAILED workers are never held. A held question still shows in `/tempo:notify list`.
- **Quiet hours.** With `quiet_hours`, nothing goes to Pushover or Slack inside it (the desktop banner is silent). At the first check after it ends, one digest per channel lists the open questions, the stale ones with their dismiss command, and the fleet workers blocked, stalled or failed overnight. It is sent even when no question is open, replaces the reminders due at that moment, and never replaces a Pushover emergency alert.

Pushover and the desktop banner are machine-wide: one setting serves every repo. Slack is set per repo: you name each Slack place once in the user notify file, and each repo says which one it uses.

Put your settings, secrets included, in the user notify file `~/.config/tempo/notify.yaml` (the keys of `notify:` at its top level, plus `slack_destinations`), then `chmod 600 ~/.config/tempo/notify.yaml`. A mistake in that file does not stop runs (TEMPO ignores it and warns); `tempo_config.py check` and `/tempo:notify test` show the error. Never in `.tempo/config.yaml`: `tempo_config.py check` refuses a secret there.

```yaml
pushover: {user_key: "u...", app_token: "a..."}
slack_destinations:
  acme: {bot_token: "xoxb-...", channel: "U123ABC", mention: U123ABC}
  beta: {webhook_url: "https://hooks.slack.com/services/..."}
quiet_hours: {start: "22:00", end: "07:00"}
```

**Pushover.** Create an application at pushover.net/apps/build and copy its API token (`app_token`). Copy your user key from the dashboard (`user_key`). Optional: `pushover.emergency_after_minutes: 60` re-sends a question that long open at emergency priority, repeating until you acknowledge it.

**Slack: a webhook or a bot.** Each sends to a place you choose once.

| | Webhook | Bot |
|---|---|---|
| Sends to | the one channel you pick when you create it | a channel, or you as a direct message |
| Set up | api.slack.com/apps, create an app, turn on **Incoming Webhooks**, add a webhook to the workspace, pick the channel, copy the URL | create an app; under **OAuth & Permissions** add the scope `chat:write` (plus `chat:write.public` for public channels the bot has not joined); install it; copy the `xoxb-` token |
| Keys | `webhook_url` | `bot_token` and `channel` |
| Channel | fixed by the webhook | `channel` is a member ID `U...` for a direct message, or a channel ID `C...`; for a private channel, `/invite @yourapp` first |

Find a member ID in Slack: open the profile, then the menu (⋮), then **Copy member ID**. Find a channel ID: open the channel details; the ID is at the bottom. Set `mention: U123ABC` (a bare member ID; TEMPO adds the `<@...>`) to ping you in a channel. With a token and a channel set, the bot is used; otherwise the webhook.

**Which repo uses which destination.** A destination is a named entry of `slack_destinations` (letters, digits, `_`, `.` and `-`; at most 64 characters), with the keys `enabled`, `webhook_url`, `bot_token`, `channel` and `mention`. A repo names one in its `.tempo/config.yaml` (the name is no secret, so it may be committed):

```yaml
notify: {slack: {destination: acme}}
```

A repo that names none sends nothing to Slack. A repo with no Slack setting of its own uses the one of its workspace (`defaults.notify` or `repos.<name>.notify` in `workspace.yaml`); the last layer that sets a `destination` decides. To keep a secret out of a shared destination, put it inline in the repo's `config.local.yaml` instead (`notify: {slack: {webhook_url: ...}}`); that Slack place belongs to the repo alone. A Slack block at the top level of the notify file (the 0.48.0 setup) counts as the destination `default` only when it sets a `webhook_url` or a `bot_token`: add `notify: {slack: {destination: default}}` to a repo to use it, and its `enabled: false` still turns Slack off for every repo. A block that only says `enabled: false` is no destination, only that switch. `/tempo:notify status` and `install` warn about a destination no repo names, with the line to add. The digest is one per Slack destination per day, listing that destination's own waits; Pushover and the desktop get one digest for the machine, which counts every wait. When several repos share a destination, its digest uses the notify settings of the first repo in path order.

**One channel, or both.** Set only what you want: Pushover alone, Slack alone, or both (each message goes to every active channel). A channel is active when its secrets are set and its `enabled` is not false; Slack is active for a repo only when the repo names a destination or holds an inline secret.

**Env vars.** `TEMPO_PUSHOVER_USER_KEY` and `TEMPO_PUSHOVER_APP_TOKEN` work too, as does `${env:NAME}` in the file, inside a Slack destination as well. `TEMPO_SLACK_WEBHOOK_URL`, `TEMPO_SLACK_BOT_TOKEN` and `TEMPO_SLACK_CHANNEL` are no longer read: a set one gives a `WARN:` that points to `${env:<VAR>}` inside a destination. A Slack key (`webhook_url`, `bot_token`, `channel` or `mention`) given as `${env:NAME}`, in a destination or in the repo's own Slack setting, reaches the alert at `wait` time but not the scheduled reminders and digests, which run outside your shell; `status` and `install` name each such key and say whether reminders and digests still reach Slack without it. Put the value in the user notify file (a destination) or in the repo's `.tempo/config.local.yaml` (its own setting). On Windows `install` adds a Task Scheduler task of your own user, no administrator needed; it runs while you are logged on.

| Command | Does |
|---|---|
| `/tempo:notify test` | sends one test message to each active channel; the Slack line names the destination |
| `/tempo:notify install` | installs the scheduled check (every `notify.tick_minutes`, 5 by default) for reminders and the digest, which also finishes each task after its PR merged (ticket, local docs, worktrees, branches); then tests `gh` and the ticket tool from the job itself; `status` shows it, `uninstall` removes it |
| `/tempo:notify list`, `dismiss <task>` | shows open waits, each with its Slack destination (`slack:<name>`, or `slack:inline`); stops the reminders for one (a task id two repos share needs the task folder, `dismiss <path>/.tempo/T-001`; TEMPO lists the folders when it cannot tell) |

To turn it all off: `notify.enabled: false`, or `enabled: false` on one channel (`pushover`, `slack`, `desktop`). Every key is in [docs/config.md](docs/config.md#notify).

## What a task leaves

Everything for a task lives in `.tempo/<task-id>/` in the target repo, which TEMPO keeps out of git. The id is the ticket key when the request names one (`AV-5696`), else a local `T-NNN`.

| File | What it is |
|---|---|
| `<state> show .tempo/<task-id>` | not a file: a command that prints the stage, status, stage log and next action from the store |
| `task.md` | the Task Card: what was asked, lane, sources, questions |
| `spec.md`, `wo-NN.md` | the design and its Work Orders |
| `findings-rN.md`, `qa-rN.md`, `qa/` | each review round's findings, each QA round's report and evidence |
| `esc-N.md`, `decisions.md` | each stop and its answer, and what autopilot accepted |
| `pr.md` | the PR body |

The state of every task on the machine is in one SQLite file, the store: `~/.tempo/tempo.db` unless you move it. `<state>` is `python3 <plugin>/skills/orchestrator/scripts/tempo_state.py`.

To pick a task up again:

| Situation | Run |
|---|---|
| The session closed mid-task | `/tempo:resume <task-id>` |
| It waits on a question | `/tempo:resume <task-id> <your answer>` |
| A plan is approved | `/tempo:resume <task-id> build` |
| Review hit its round limit | `/tempo:resume <task-id> review-limit <N>` |
| The PR ran out of fix rounds | `/tempo:resume <task-id> ci-limit <N>` |
| A bug reporter answered | `/tempo:resume <task-id> reporter: <their words>` |
| The PR got comments after the task ended | `/tempo:resume <task-id> <what to change>` |

When tasks pile up, `/tempo:cleanup` finishes merged tasks (ticket, local docs, worktrees, branches; the scheduled job of `/tempo:notify install` does it by itself), `/tempo:distill` saves the rules you gave into `.tempo/rules.md` and archives the sessions, `/tempo:stale` finds tasks nobody will resume, drops them on your yes and archives them, `/tempo:drop` drops one task with a reason, and `/tempo:sweep` stops leftover processes.

## Review and QA are different checks

Review reads the diff: one reviewer per lens (correctness, security, spec and conventions), each walking its own finding in the code before it raises it; a script merges and ranks them, and a second reviewer checks every HIGH one. A change that deletes, migrates, opens access, holds secrets, touches money or runs commands always gets the security lens. QA uses the product: it starts the app and checks each acceptance criterion as a user would, with a screenshot or a saved response as proof. A change can pass review and fail QA. A review lens that did not run blocks the PR until a full review round runs it, and a live QA failure is run twice from fresh state before it counts. The QA report goes on the PR as a comment, with the screenshots attached. TEMPO then watches the PR's checks and review comments, fixes what they report, and ends the task when the PR is green and quiet. See [review-and-qa.md](docs/review-and-qa.md).

## Several repos

Run any task command from a folder that holds several repos and has `.tempo/workspace.yaml`. TEMPO scouts each repo, writes one plan with a slice per repo and typed dependencies, stops for your approval, runs one child task per repo (each ending in its own PR), runs a joint QA across them, and marks the PRs ready, except one that must merge after another. See [workspaces.md](docs/workspaces.md).

## Before adopting

- **Hooks.** The plugin installs guards on Bash, PowerShell, Write and Edit (on PowerShell only for pushes and detached processes). In a TEMPO session they refuse a push to the base branch, a force push without a lease, a remote branch delete, detached processes and kills by name, and writes by a judging agent outside its own documents. Outside TEMPO sessions they only refuse pushing a `tempo/` branch. They guard against mistakes, not attacks: protect your base branch on the forge too. See [safety.md](docs/safety.md).
- **Network.** At each session start, `hooks/check_update.py` fetches TEMPO's `plugin.json` from GitHub to tell you about updates. PRs, checks and comments go through `gh` as your account.
- **`gh auth`.** Sign `gh` in on every machine that runs TEMPO.
- **Local files.** Task folders, config and saved rules stay in `.tempo/` in your repo (listed in `.git/info/exclude`) and in `~/.cache/tempo/`. The state of the tasks is in the store, `~/.tempo/tempo.db`. The first command of this version imports the state files and fleet records an older TEMPO wrote: it saves them in one Backup per group next to the store (`tempo.db.import-tasks-<date>-<digest>.tar.gz`, `tempo.db.import-fleet-<date>-<digest>.tar.gz`), then deletes them. An older TEMPO cannot read the store. A Backup holds private data, and TEMPO never deletes one. Read [safety.md](docs/safety.md#switching-from-0531-or-earlier) before you update.
- **Cost.** A task runs many agents, several on Opus. An L task can take an hour or more of agent time.
- **Draft PRs.** PRs open as draft by default (`pr.draft: true`). Keep it on a repo that auto-merges ready PRs.
- **Fleet workers.** `/tempo:fleet` runs its sessions with `--permission-mode bypassPermissions` by default; the guard hooks stay on. See [fleet.md](docs/fleet.md#permission-mode).

## Docs

| Page | Read it when |
|---|---|
| [install.md](docs/install.md) | installing, updating, loading from a checkout, running the tests |
| [commands.md](docs/commands.md) | you want every command, argument and flag |
| [flows.md](docs/flows.md) | you want the stages, lanes, gates, escalations and autopilot |
| [workspaces.md](docs/workspaces.md) | one request spans several repos |
| [config.md](docs/config.md) | setting up or tuning `.tempo/config.yaml` |
| [project-docs.md](docs/project-docs.md) | setting up the project's docs and ADRs |
| [review-and-qa.md](docs/review-and-qa.md) | you want to know what checks a change, and CI-WAIT |
| [dashboard.md](docs/dashboard.md) | watching several tasks at once, in the browser or the `/tempo:panel` pane |
| [fleet.md](docs/fleet.md) | running several tasks at once, each in its own session |
| [campaign.md](docs/campaign.md) | running a whole batch with dependencies, planned once |
| [safety.md](docs/safety.md) | before installing: hooks, network, cleanup |
| [internals.md](docs/internals.md) | changing TEMPO: agents, skills, scripts, state, tests |
| [CHANGELOG.md](CHANGELOG.md) | what changed in each version, and why |
