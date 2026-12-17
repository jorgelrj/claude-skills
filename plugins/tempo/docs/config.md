[Back to the README](../README.md)

# Config

Read this when you set TEMPO up for a repo, tune it after a few runs, or wonder where a value came from. Every key, with its exact rules, is in `skills/config/SKILL.md`; this page is the map.

## Files

YAML, checked against `skills/config/schema/tempo-config.schema.json`. Later files win:

1. `skills/config/defaults.yaml`, built in. Do not edit it per project.
2. `<workspace>/.tempo/workspace.yaml`: shared defaults, named toolchains, and the repos of a multi-repo workspace with their `depends_on` order ([workspaces.md](workspaces.md)).
3. `<repo>/.tempo/config.yaml`: this repo.
4. `<repo>/.tempo/config.local.yaml`: this machine. Kept out of git, merged last, and read from the main checkout by a worktree that has none. Concurrency, heavy-run limits and local commands belong here.

`/tempo:init` writes them ([commands.md](commands.md)). It infers what it can from the code, the CI files, the remote branches and the machine, asks about the rest, and records each value's source in `.tempo/init-answers.yaml`, so a rerun asks only about what is new, guessed or contradicted.

TEMPO lists `.tempo/` in `.git/info/exclude`, so the config and the task folders never show in a diff and never land in your team's repo. Each machine that runs TEMPO on the project keeps its own copy.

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
| `commands` | `test`, `test_one`, `test_local`, `build`, `build_scoped`, `typecheck`, `lint`, `lint_scoped`, `run_app`. Detected when unset. `{package}`, `{tests}` and similar placeholders are filled per run. |
| `targets` | Extra platform test runs (Flutter on Chrome, say), with the paths they cover, a `scoped_command`, `advisory` for one that is red on the base, and `run: routine \| critical \| final \| ci`. |
| `tests` | `always`: guard tests every narrow integrate runs. `slow`: files run name-filtered until the final integrate. |
| `qa` | `live`, `surfaces` (what QA starts: API, web, emulator), `accounts` (secrets as `${env:NAME}`, real values in `config.local.yaml`), `seed`, and `limitations` (`[{name, why}]`: what QA on this machine cannot reach; a criterion that needs one is written `Live: NONE (external: <name>)`). |
| `gates` | `full_bars`: when the whole suite runs (`on_demand` default, `integrate`, `verify`, `ci`). `full_paths`: changes wide enough for the whole suite (lockfiles, toolchain pins). `no_code_paths`: globs added to the doc-only set that runs no bars. |
| `git` | `base_branch`, `branch` (default `{type}/{ticket}`, or the repo's own convention read from its remote branches), `branch_types`, local work-order and repro branch names under `tempo/`, `worktree_root`, `fold_fixes`, commit message and language. |
| `pr` | `draft` (default true), `tool`, `title`, `language`, `qa_comment`, `required_checks`. |
| `worktree` | `copy`, `link`, `setup`, `teardown`, `before_run` and `env`: what makes a fresh worktree usable (an SDK link, an `.env`, an install from the lockfile). `tempo_config.py setup` also turns sparse-checkout off and fills submodules in a new worktree when the checkout needs it, and `check` warns on a sparse checkout. |
| `limits` | Builders and children at once, review, QA and CI rounds, the split thresholds, the per-order check, the narrow-fix size, and the heavy-run limits (`heavy_slots`, `heavy_max_load`, `heavy_min_free_mb`, `heavy_load_wait_minutes`). `max_parallel_tasks` (default 3): fleet workers at once, across every repo on the machine. |
| `task` | `id`, `trackers` with their `ticket_pattern` and opt-in `sync`, `standing_decisions` (answers you already gave, applied instead of asking), `autopilot`, `explain`. |
| `docs` | Where the project's docs live, the docs home (default `.tempo/docs` at the git toplevel, local and out of git; `docs.home: docs` for a tracked one), the ADR folder, and whether tasks keep them current ([project-docs.md](project-docs.md)). |
| `distill` | `suggest_after`, `abandoned_after_days`, `archive_days`. |
| `fleet` | How `/tempo:fleet` runs its workers ([below](#fleet)). |

## Fleet

Read by `tempo_fleet.py` from the repo a worker starts in, when it starts. Most describe this machine, so they belong in `config.local.yaml`. The exact rules are in `skills/config/SKILL.md` §2.11; the fleet itself is in [fleet.md](fleet.md).

| Key | Default | Sets |
|---|---|---|
| `fleet.backend` | `auto` | `hc`, `tmux` or `headless`; `auto` takes herdr when its server answers, else tmux, else headless |
| `fleet.permission_mode` | `bypassPermissions` | the workers' `--permission-mode`; `acceptEdits` or `default` keeps the prompts ([fleet.md](fleet.md#permission-mode)) |
| `fleet.models`, `fleet.effort` | empty | per lane (`S`, `M`, `L`): `--model` and `--effort`; a lane not listed uses the account's default |
| `fleet.keep_plugins` | empty | plugins a worker keeps besides tempo; every other one is turned off |
| `fleet.ci_detach` | `true` | a headless worker ends its run at CI-WAIT and the fleet watches its PR |
| `fleet.limit_retries`, `limit_max_hours`, `limit_wait_minutes` | 4, 6, 15 | how usage limits are waited out |
| `fleet.on_limit` | unset | a shell command run at each limit; exit 0 resumes at once |
| `fleet.max_usd` | unset | `--max-budget-usd` per headless run |
| `fleet.stall_minutes`, `poll_seconds`, `notify` | 45, 30, `true` | when a quiet worker is STALLED, how often the supervisor looks, and OS notifications |
| `limits.max_parallel_tasks` | 3 | workers holding a slot at once, machine-wide |

## Placeholders

`${env:NAME}` reads an environment variable when the config is resolved; `${workspace}` and `${repo}` are the roots. Single-brace placeholders (`{ticket}`, `{slug}`, `{type}`, `{scope}`, `{summary}`, `{package}` ...) are filled at run time. A local `T-NNN` id is never a placeholder value: `check` fails a commit or PR template that would put one in outward text.

## Trackers and ticket sync

`task.trackers` lists every tracker a project takes tickets from (GitHub issues and Jira in one repo, say), each with its own `ticket_pattern`. The ticket the request names first picks the tracker and becomes the task id. Jira goes through the atlassian-multi plugin's `atl.py`, found in the plugin cache; GitHub through `gh`.

A tracker's `sync:` is opt-in: `assign: true` assigns the ticket to the signed-in account (yours), `start:` moves it when the task starts building, `pr:` when the PR opens, `merged:` when CI-WAIT sees the merge. A tracker that refuses prints a warning and the task goes on. With a due `sync:`, the state refuses to enter BUILD until the start sync is recorded.

## Upgrade order

A config that uses a key newer than the TEMPO on some machine fails `check` there. Update TEMPO on every machine before such a config lands in a shared branch. The [CHANGELOG](../CHANGELOG.md) names the version each key arrived in.

## What to tune after a few runs

- Size thresholds in `skills/triage-rubric/SKILL.md` §3.
- Loop limits, review extensions, the narrow-fix size and the builder count in `limits:`.
- The split thresholds (`limits.split_orders`, `limits.split_criteria`) and `limits.spec_slice_kb`.
- Whether the per-order check pays for its time: `limits.order_check: false` turns it off.
- Whether scoped platform targets miss failures a whole-suite run would catch, once the base is green and `advisory` can go.
- The heavy-run defaults: read `load1`, `waited`, `load_wait` and `killed` in the `run-end` events after some runs.
