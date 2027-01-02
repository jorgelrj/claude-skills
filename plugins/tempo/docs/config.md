[Back to the README](../README.md)

# Config

Read this when you set TEMPO up for a repo, tune it after a few runs, or wonder where a value came from. Every key, with its exact rules, is in `skills/config/SKILL.md`; this page is the map.

## Files

YAML, checked against `skills/config/schema/tempo-config.schema.json`. Later files win:

1. `skills/config/defaults.yaml`, built in. Do not edit it per project.
2. The user config file, `~/.config/tempo/config.yaml` (`$XDG_CONFIG_HOME/tempo/config.yaml` when set): your own settings for every project. It takes the keys of `config.yaml`, `version` optional, except `docs:` and the keys of `notify.slack` other than `enabled`, which are ignored with a `WARN:`: docs and Slack are set per project. A literal `notify:` secret in it fails `check` as in a committed file; use `${env:NAME}`. `machine.json` (session cap, store location) and `notify.yaml` keep their keys and their own files, and `notify.yaml` wins over this file for `notify:` keys.
3. `<workspace>/.tempo/workspace.yaml`: shared defaults, named toolchains, and the repos of a multi-repo workspace with their `depends_on` order ([workspaces.md](workspaces.md)).
4. `<repo>/.tempo/config.yaml`: this repo.
5. The user notify file, `~/.config/tempo/notify.yaml` (`$XDG_CONFIG_HOME/tempo/notify.yaml` when set; `$TEMPO_NOTIFY_FILE` overrides both): the keys of `notify:` at its top level, secrets included, and `slack_destinations`, the named Slack destinations. It is read after the repo layers and before `config.local.yaml`; a missing file adds nothing ([Notify](#notify)).
6. `<repo>/.tempo/config.local.yaml`: this machine. Kept out of git, merged last, and read from the main checkout by a worktree that has none. Concurrency, heavy-run limits and local commands belong here.

`/tempo:init` writes them ([commands.md](commands.md)). It infers what it can from the code, the CI files, the remote branches and the machine, asks about the rest, and records each value's source in `.tempo/init-answers.yaml`, so a rerun asks only about what is new, guessed or contradicted.

`<cfg> exclude` keeps `.tempo/` in `.git/info/exclude` once, so the config and the task folders never show in a diff and never land in your team's repo, unless your `.gitignore` re-includes a path under it (`!.tempo/config.yaml`, `!.tempo/docs/`), which then wins. Each machine that runs TEMPO on the project keeps its own copy.

## The script

```bash
uv run skills/config/scripts/tempo_config.py --repo <repo> check      # validate every file that applies
uv run skills/config/scripts/tempo_config.py --repo <repo> resolve    # the merged result, with sources
uv run skills/config/scripts/tempo_config.py --repo <repo> keys       # every key: value, file, recorded source, flag
uv run skills/config/scripts/tempo_config.py migrate <repo>/.tempo/config.md > <repo>/.tempo/config.yaml
```

With uv, the script installs PyYAML and jsonschema by itself. Without it, run it with `python3`, which then needs `pip install pyyaml jsonschema` (jsonschema 4.18 or later). A legacy `.tempo/config.md` still works and is converted on the fly with a warning.

## Key groups

| Group | What it sets |
|---|---|
| `language` | The language TEMPO writes in for the project (BCP 47, default `en`): handoff prose, PRs, the QA comment, review replies, issues, tracker comments, commits. `git.commit.language` and `pr.language` override it. Headings, tags and result words in `.tempo/` stay English, since the checker reads them. TEMPO keeps talking to you in the language you write in. |
| `commands` | `test` (only `/tempo:verify` runs it), `test_one`, `test_local`, `test_related`, `build`, `build_scoped`, `typecheck`, `lint`, `lint_scoped`, `run_app`. Detected when unset. `{package}`, `{tests}` and similar placeholders are filled per run. |
| `targets` | Extra platform test runs (Flutter on Chrome, say), with the paths they cover, a `scoped_command`, `advisory` for one that is red on the base, and `run: routine \| critical \| final \| ci`. |
| `tests` | `always`: guard tests every integrate of a code change runs. `when`: a list of `{paths, run}`, test files to run when a change touches those paths, for tests no import leads to. `slow`: files run name-filtered until the integrate after the last wave. |
| `qa` | `live`, `surfaces` (what QA starts: API, web, emulator), `accounts` (secrets as `${env:NAME}`, real values in `config.local.yaml`), `seed`, and `limitations` (`[{name, why}]`: what QA on this machine cannot reach; a criterion that needs one is written `Live: NONE (external: <name>)`). |
| `gates` | `full_paths`: files whose change also runs the build (lockfiles, toolchain pins). `no_code_paths`: globs added to the doc-only set that runs nothing. |
| `git` | `base_branch`, `branch` (default `{type}/{ticket}`, or the repo's own convention read from its remote branches), `branch_types`, local work-order and repro branch names under `tempo/`, `worktree_root`, `fold_fixes`, commit message and language. |
| `pr` | `draft` (default true), `tool`, `title`, `language`, `qa_comment`, `review_max_lines` (default 2000) and `review_max_files` (default 100), above which TEMPO says that the PR is too large to review well and advises a split (0 = off; lockfiles and generated files do not count; it never stops a run), `required_checks`, and what CI-WAIT reads beside the checks: `ignored_checks`, `reviewers`, `reviewer_wait_minutes` (default 30), `open_findings` ([CI-WAIT](review-and-qa.md#ci-wait)). |
| `worktree` | `copy`, `link`, `setup`, `teardown`, `before_run` and `env`: what makes a fresh worktree usable (an SDK link, an `.env`, an install from the lockfile). `tempo_config.py setup` also turns sparse-checkout off and fills submodules in a new worktree when the checkout needs it, and `check` warns on a sparse checkout. |
| `limits` | Builders and children at once, review, QA and CI rounds, the split thresholds, the per-order check (L lane: a sensitive order that a later order builds on), the narrow-fix size, and the run limits (`heavy_slots`, `quick_slots`, `check_slots`, `heavy_max_load`, `heavy_nice`, `heavy_min_free_mb`, `heavy_load_wait_minutes`). `max_parallel_tasks` (default 3): fleet workers of this repo at once ([machine-wide cap](#machine-wide-cap)). `ci_rounds` (default 3, 0 = no watch): how many times a task may fix its PR before it asks ([CI-WAIT](review-and-qa.md#ci-wait)). |
| `task` | `id`, `trackers` with their `ticket_pattern` and opt-in `sync`, `standing_decisions` (answers you already gave, applied instead of asking), `autopilot`, `explain`. |
| `docs` | Where the project's docs live, the docs home (default `.tempo/docs` at the git toplevel, local and out of git; `docs.home: docs`, or a tracked `.tempo/docs` that `.gitignore` re-includes, for a tracked one), the ADR folder, and whether tasks keep them current ([project-docs.md](project-docs.md)). |
| `distill` | `suggest_after`, `abandoned_after_days`, `stale_after_days` (idle days before `/tempo:stale` counts a task as idle, 0 = off), `archive_days`. |
| `fleet` | How `/tempo:fleet` runs its workers ([below](#fleet)). |
| `notify` | Alerts when a run waits on you: Pushover, Slack, desktop, reminders, quiet hours, the digest ([below](#notify)). |
| `campaign` | How `/tempo:campaign` schedules its nodes: weights, machine holds, retries and caps. Its machine hold keys also hold a fleet's new workers ([below](#campaign)). |
| `state` | `db`: where the control state database lies ([below](#state-database)). |

`gates.fast_lane: true` sends every small, clear request through the [fast lane](flows.md#the-fast-lane); the default is false, and `--fast` or `--no-fast` decides for one request. `gates.full_bars` is gone: tasks run only affected tests. `check` prints a `NOTE:` line for it, and it changes nothing.

## Fleet

Read by `tempo_fleet.py` from the repo a worker starts in, when it starts. Most describe this machine, so they belong in `config.local.yaml`. The exact rules are in `skills/config/SKILL.md` §2.11; the fleet itself is in [fleet.md](fleet.md).

| Key | Default | Sets |
|---|---|---|
| `fleet.backend` | `auto` | `hc`, `tmux` or `headless`; `auto` takes herdr when its server answers, else tmux, else headless |
| `fleet.permission_mode` | `bypassPermissions` | the workers' `--permission-mode`; `acceptEdits` or `default` keeps the prompts ([fleet.md](fleet.md#permission-mode)) |
| `fleet.models`, `fleet.effort` | empty | per lane (`S`, `M`, `L`): `--model` and `--effort`; a lane not listed uses the account's default |
| `fleet.keep_plugins` | empty | plugins a worker keeps besides tempo; every other one is turned off |
| `fleet.chain_status_line` | `true` | a worker shows your own status line (its `statusLine` command) and TEMPO records the usage readings behind it; `false` gives workers the TEMPO status line |
| `fleet.ci_detach` | `true` | a headless worker ends its run at CI-WAIT and the fleet watches its PR |
| `fleet.limit_retries`, `limit_max_hours`, `limit_wait_minutes` | 4, 6, 15 | how usage limits are waited out |
| `fleet.on_limit` | unset | a shell command run at each limit; exit 0 resumes at once |
| `fleet.max_usd` | unset | `--max-budget-usd` per headless run |
| `fleet.stall_minutes`, `poll_seconds`, `notify` | 45, 30, `true` | when a quiet worker is STALLED (FAILED, `run ended with no task folder`, when it has none), how often the supervisor looks, and OS notifications |
| `limits.max_parallel_tasks` | 3 | workers of this repo (linked worktrees included) holding a slot at once; other repos' workers do not count |

### Machine-wide cap

`max_sessions` caps the whole machine. It is off by default, and it is not a config key: it lives in one user-level file, `$TEMPO_MACHINE_FILE`, else `$XDG_CONFIG_HOME/tempo/machine.json`, else `~/.config/tempo/machine.json`.

```json
{"max_sessions": 6}
```

It counts the fleet workers of every repo that hold a slot, plus each live Claude Code session you started by hand that holds an open TEMPO task (one that has not ended and is not at CI-WAIT). A fleet worker counts once. At the cap, new fleet and campaign starts wait, also when the repo's own cap has room. A session you start by hand is counted and never blocked, and a session that waits on your answer or sits idle with an unfinished task keeps its place: the wait reason names its task id, so you can finish or close it. A missing file, a missing key, `null` or `0` means no cap; any other value that is not a whole number of 1 or more prints a `WARN:` and applies none. The file is read on each poll, so a change reaches running supervisors.

## Notify

Read by `tempo_notify.py` (through `tempo_config.py notify-settings`) each time it runs. The README's [Notifications](../README.md#notifications) section says how to set each channel up; the exact rules are in `skills/config/SKILL.md` §2.13.

| Key | Default | Sets |
|---|---|---|
| `notify.enabled` | `true` | `false`: no alert is sent at all |
| `notify.session_hold_minutes` | 10 | minutes a fleet or campaign worker's question is held while a session watches it, before it alerts by itself; `tempo_notify.py relay` alerts at once. `0`: nothing is held |
| `notify.tick_minutes` | 5 | how often the scheduled check for due reminders runs |
| `notify.quiet_hours` | `null` | `{start: "22:00", end: "07:00"}`, local time, may cross midnight: Pushover and Slack hold sends inside it, the desktop banner is silent; the digest goes out after `end` |
| `notify.stale_after_days` | 3 | a wait open longer than this gets no reminders; the digest lists it as stale |
| `notify.desktop.enabled` | `true` | the OS banner; on native Windows a toast through `powershell.exe`, shown under the name "Windows PowerShell" |
| `notify.pushover.enabled` | `true` | on once `user_key` and `app_token` are set |
| `notify.pushover.user_key` | `null` | secret: the user key from the Pushover dashboard |
| `notify.pushover.app_token` | `null` | secret: the token of the application you created |
| `notify.pushover.priority` | 0 | -2 to 1 |
| `notify.pushover.sound` | `null` | a Pushover sound name; `null` uses the app's default |
| `notify.pushover.emergency_after_minutes` | `null` | off; a question open this long is re-sent at emergency priority |
| `notify.pushover.emergency_retry_seconds` | 300 | emergency priority: seconds between repeats |
| `notify.pushover.emergency_expire_seconds` | 3600 | emergency priority: seconds until Pushover stops repeating |
| `notify.slack.destination` | `null` | the name of a `slack_destinations` entry of the user notify file; no secret, so a committed file may carry it. A repo naming none (and with no inline secret) sends nothing to Slack |
| `notify.slack.enabled` | `true` | on once `webhook_url`, or `bot_token` and `channel`, are set |
| `notify.slack.webhook_url` | `null` | secret: an Incoming Webhook URL |
| `notify.slack.bot_token` | `null` | secret: a bot's `xoxb-` token; with `channel` it takes the place of the webhook |
| `notify.slack.channel` | `null` | a channel ID (`C...`) or a member ID (`U...`, a direct message); used with `bot_token` |
| `notify.slack.mention` | `null` | added to the message, a bare Slack member ID, for example `U123ABC`; TEMPO adds the `<@...>` itself |
| `notify.kinds.question.alert` | `true` | a question waiting on you |
| `notify.kinds.question.ladder` | `[15, 60, 240]` | minutes after the wait began at which a reminder is due |
| `notify.kinds.external.alert` | `true` | a wait on CI, a reviewer or another outside party |
| `notify.kinds.external.ladder` | `[240]` | minutes after the wait began at which a reminder is due |
| `notify.kinds.pause.alert` | `false` | a pause you asked for sends nothing |
| `notify.kinds.pause.ladder` | `[]` | minutes after the wait began at which a reminder is due |
| `notify.fleet.remote_statuses` | `[BLOCKED, STALLED, FAILED]` | fleet statuses also sent to Pushover and Slack |

- **Slack destinations.** `slack_destinations: {<name>: {enabled, webhook_url, bot_token, channel, mention}}` in the user notify file; `<name>` is letters, digits, `_`, `.` and `-`, at most 64 characters. A repo picks one with `notify.slack.destination` in `.tempo/config.yaml`, `config.local.yaml`, a package config, or the workspace file (`defaults.notify`, `repos.<name>.notify`). The last layer that sets a `destination` or an inline secret decides; a child repo with neither uses its workspace's. A top-level `slack:` block of the notify file is the destination `default` only when it sets a `webhook_url` or a `bot_token`; a block that only says `enabled: false` is no destination and stays the switch that turns Slack off for every repo. A name missing from the file gives a `WARN:` and sends nothing. An unset `${env:NAME}` in a Slack key of a destination, or of a repo's own `notify.slack`, costs only that key, with a `WARN:` (for a repo that names the destination, or for the repo itself) that says the variable is not set and whether Slack is still sent without it or nothing is sent (`enabled: false` counts); Pushover and the other keys keep working. Pushover and the desktop stay machine-wide.
- **Several repos.** The day's Slack digest is one per destination and lists that destination's own waits; the Pushover digest is one for the machine and counts every wait. When several repos share a destination, its digest uses the notify settings of one of them (the first in path order).
- **Secrets.** `notify.pushover.user_key`, `notify.pushover.app_token`, `notify.slack.webhook_url` and `notify.slack.bot_token` are the only secrets. They may sit in a destination of the user notify file, inline in `config.local.yaml`, in an env var (Pushover only), or as `${env:NAME}`; never as a literal in `.tempo/config.yaml` or `.tempo/workspace.yaml`: `tempo_config.py check` fails with `notify.<key>: a secret in a committed file` and says where to put it. `resolve`, `keys` and `notify-settings` show a set secret as `<set>`. The user notify file readable by group or others gets a `WARN:`; run `chmod 600` on it.
- **Env vars.** `TEMPO_PUSHOVER_USER_KEY` and `TEMPO_PUSHOVER_APP_TOKEN` set the key of the same name; they are read last and win. `TEMPO_SLACK_WEBHOOK_URL`, `TEMPO_SLACK_BOT_TOKEN` and `TEMPO_SLACK_CHANNEL` are no longer read: a set one gives a `WARN:` pointing to `${env:<VAR>}` inside a destination. A scheduled check does not see your shell's env vars; `status` and `install` warn for each Slack key that comes from `${env:NAME}` and say whether reminders and digests still reach Slack without it, and for each Pushover secret that comes only from the env. Put Slack values in the destination or in the repo's `config.local.yaml`, Pushover secrets in the user notify file.
- **`notify-settings [--reveal]`.** `tempo_config.py --repo <repo> notify-settings` prints the merged `notify:` block as JSON, with each secret as `<set>`, the files it came from, any warnings and `project` (the repo, or the workspace, the settings are for). `--reveal` is for the notifier only.
- **`notify-destinations`.** `tempo_config.py notify-destinations` lists the named destinations of the user notify file (the legacy block as `default`) without any secret.
- **Kill switches.** `TEMPO_NOTIFY=0` (no notifier runs, for tests), `notify.enabled: false`, and for the fleet only `TEMPO_FLEET_NOTIFY=0` and `fleet.notify: false`. For tests: `TEMPO_NOTIFY_SYNC=1` runs the alert inline at `wait`, `TEMPO_NOTIFY_NOW="YYYY-MM-DD HH:MM"` is the notifier's clock.

## Campaign

Read by `tempo_campaign.py` from the campaign's repo at `start`, and kept in the campaign: a later edit does not reach a campaign that runs. `tempo_fleet.py` also reads `min_free_pct`, `swap_growth_mb`, `max_swap_pct`, `critical_swap_pct`, `max_load` and `hold_max_minutes` from each worker's repo at its `start`, and keeps them in the worker's record ([a busy machine](fleet.md#a-busy-machine)). Raise its caps with `/tempo:campaign resume <ID> --max-usd N --max-hours N`; `resume <ID>` also takes a changed `limits.max_parallel_tasks`. Most describe this machine, so they belong in `config.local.yaml`. The fleet's `limits.max_parallel_tasks` still caps the workers underneath. The exact rules are in `skills/config/SKILL.md` §2.12; the campaign itself is in [campaign.md](campaign.md).

| Key | Default | Sets |
|---|---|---|
| `campaign.max_weight` | 6 | the weight the campaign's running nodes, and those waiting for your answer, may hold together |
| `campaign.lane_weight` | `{S: 1, M: 2, L: 3}` | a node's weight by lane |
| `campaign.heavy_weight` | 1 | added for a node that needs an emulator, a simulator or live QA |
| `campaign.lane_hours` | `{S: 0.75, M: 2, L: 4}` | the middle of the estimated range per node until the fleet ledger has 3 DONE runs of its lane |
| `campaign.retries` | 1 | automatic retries of a failed node (none for `run ended with no task folder`) |
| `campaign.max_usd`, `max_hours` | unset | caps on the campaign's USD (a node's headless runs' cost, else the session cost its hc or tmux worker's status line keeps) and wall-clock hours |
| `campaign.poll_seconds`, `pr_poll_seconds` | 60, 120 | how often the supervisor looks, and how often it reads one node's PRs |
| `campaign.min_free_pct`, `swap_growth_mb`, `max_load` | 10, 512, 1.5 | hold new starts (a campaign's nodes, and a [fleet's new workers](fleet.md#a-busy-machine)) under this free memory (on macOS the share of free + inactive + speculative pages, on Windows the available physical memory), over this swap growth in 5 minutes, or over this load per CPU (0 turns each off; Windows has no swap or load reading, so only `min_free_pct` holds there) |
| `campaign.max_swap_pct`, `critical_swap_pct` | 60, 100 | used swap as a percent of installed memory: at the first, hold new starts; at the second, also pause heavy and QA nodes until swap is back under the first, or has stayed under the second for `hold_max_minutes`; at the second a fleet starts no held worker anyway either (0 turns each off) |
| `fleet.preflight` | `list` | the process sweep before a campaign or fleet launches: `off`, `list` or `stop-leftovers`. The warning below 20 GB of free disk prints with each of them |
| `campaign.max_emulators` | 1 | hold heavy nodes while this many emulators or simulators are in use, the campaign's heavy nodes at work at BUILD, INTEGRATE, QA or JOINT-QA included, not at CI-WAIT, in review or waiting on you (0 turns it off) |
| `campaign.hold_max_minutes` | 30 | after this long held with nothing of the campaign running, start one node anyway; a fleet starts one held worker after this long with no other worker in a running slot (a usage limit is the LIMIT state, which starts nothing). It also ends the one-at-a-time rule of an unknown usage this long after the readings went stale while the campaign ran |
| `campaign.usage_max_pct` | `{five_hour: 95, seven_day: 95}` | at or above this plan usage the campaign is LIMIT: nothing new starts, running nodes are paused (`limit_pause_running`), and it goes on at that window's reset (one number sets both; null turns the usage rules off, the unknown-usage rule too) |
| `campaign.usage_stale_minutes` | 15 | a usage reading older than this is unknown: one node at a time until a fresh one comes, for `hold_max_minutes` at most |
| `campaign.limit_max_waits` | 3 | resets the campaign waits out for a worker the fleet gave up on (usage limit), resuming it at each, before it needs you |
| `campaign.limit_pause_running` | true | at a usage window's LIMIT, pause running nodes at their next safe point and resume them at the reset, before new starts; false lets them finish |

How the campaign uses these four is in [campaign.md](campaign.md#stops-resumes-and-usage-limits). The usage readings come from the fleet workers' status line (`tempo_usage.py record`); an API-key account gets none, and then only the fleet's own limits count.

## State database

TEMPO keeps its control state in one SQLite database per machine. Three keys say where that file is:

| Key | Default | Sets |
|---|---|---|
| `state.db.backend` | `sqlite` | the database engine; `sqlite` is the only one |
| `state.db.location` | unset | the database file, an absolute or `~` path; unset names no place, so the database stays where it is |
| `state.db.password_env` | unset | the name of an environment variable that holds the database password, never the password itself; SQLite ignores it |

A location for this machine goes in `config.local.yaml`; `config.yaml` or `workspace.yaml` may hold a team default. A relative path, or one that holds a password (`user:pass@`), fails `check`, which names the file and the key and does not print the value.

The database in use is found in this order: `$TEMPO_CACHE/tempo.db` when `TEMPO_CACHE` is set; else the location `machine.json` records; else `~/.tempo/tempo.db`. A machine has one active location, so editing the key moves nothing by itself: `python3 skills/orchestrator/scripts/tempo_state.py db use --repo <repo>`, which `/tempo:init` runs after it writes a location, copies the data to the location that repo's config resolves to and records it in `machine.json`.

With the key unset, `db use` moves nothing and no command warns. When a repo names a place other than the one in use, `<cfg> check` and `<cfg> resolve` print a `WARN:` line with the `db use` command. To move the database back to the default place, a repo names `~/.tempo/tempo.db`. The file the database moved from is still there, so `db use` refuses, names that file and prints the command that renames it; run it, then run `db use` again. `db use` never removes or overwrites the old file.

Put the database on a local disk, never on a network share or a cloud-synced folder: SQLite's write-ahead log is not safe there.

## Placeholders

`${env:NAME}` reads an environment variable when the config is resolved; `${workspace}` and `${repo}` are the roots. Single-brace placeholders (`{ticket}`, `{slug}`, `{type}`, `{scope}`, `{summary}`, `{package}` ...) are filled at run time. A local `T-NNN` id is never a placeholder value: `check` fails a commit or PR template that would put one in outward text.

## Trackers and ticket sync

`task.trackers` lists every tracker a project takes tickets from (GitHub issues and Jira in one repo, say), each with its own `ticket_pattern`. The ticket the request names first picks the tracker and becomes the task id. Jira goes through the atlassian-multi plugin's `atl.py`, found in the plugin cache; GitHub through `gh`.

A tracker's `sync:` is opt-in: `assign: true` assigns the ticket to the signed-in account (yours), `start:` moves it when the task starts building (a campaign or a fleet moves it, and its open sub-tasks, when the batch starts), `pr:` when the PR opens, `merged:` once the PR merged (the scheduled job or `/tempo:cleanup`), and `qa_comment: true` posts a short QA summary on the ticket when the PR opens. A tracker that refuses prints a warning and the task goes on. With a due `sync:`, the state refuses to enter BUILD until the start sync is recorded. `--no-sync` on `/tempo:feature` or `/tempo:bug` turns this sync off for that one task.

## Upgrade order

A config that uses a key newer than the TEMPO on some machine fails `check` there. Update TEMPO on every machine before such a config lands in a shared branch. The [CHANGELOG](../CHANGELOG.md) names the version each key arrived in.

## What to tune after a few runs

- Size thresholds in `skills/triage-rubric/SKILL.md` §3.
- Loop limits, review extensions, the narrow-fix size and the builder count in `limits:`.
- The split thresholds (`limits.split_orders`, `limits.split_criteria`) and `limits.spec_slice_kb`.
- Whether the per-order check pays for its time: `limits.order_check: false` turns it off.
- Whether scoped platform targets miss failures a whole-suite run would catch, once the base is green and `advisory` can go.
- The heavy-run defaults: read `load1`, `waited`, `load_wait` and `killed` in the `run-end` events after some runs.
