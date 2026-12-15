---
name: config
description: TEMPO's structured configuration. The YAML files (.tempo/config.yaml in a repo, .tempo/workspace.yaml in a multi-repo workspace), their JSON Schema, and tempo_config.py, which checks them, merges them and renders branch names and commands. Use when a TEMPO run starts, when /tempo:init writes a config, or when asked to change TEMPO settings for a repo or workspace.
---

# TEMPO config

## 1 Files

1.1 TEMPO reads these files. A later file wins, key by key.

| Order | File | Scope |
|---|---|---|
| 1 | `defaults.yaml` next to this file | built in, never edited per project |
| 2 | `<workspace>/.tempo/workspace.yaml` | every repo below that folder; found by walking up from the repo |
| 3 | `<repo>/.tempo/config.yaml` | one repo |
| 4 | `<repo>/.tempo/config.local.yaml` | this machine only; never committed |

1.2 Both project files live in `.tempo/`. TEMPO lists `.tempo/` in `.git/info/exclude`, so config never lands in a team's repo.
1.3 A workspace file holds `defaults:` (shared settings), `toolchains:` (named sets of env, commands and worktree setup) and `repos:` (path, `depends_on`, toolchain, per-repo overrides), and `validation:` (`steps` JOINT-QA runs from the workspace root to bring up the joint stack, and `teardown`, which stops it).
1.4 Inside the workspace file the merge order is: `defaults:`, then the toolchain the repo names, then the repo's own entry. The repo's `config.yaml` comes last.
1.5 Mappings merge key by key. Lists and scalars replace. An explicit `null` command means "not available". `docs:` is the exception (2.6).
1.5.1 The machine file. `config.local.yaml` takes the same keys as `config.yaml` except `docs:` (2.6.10), `version` optional, and holds what one machine needs: a slow laptop sets `limits.max_parallel_builders: 1` (and `limits.max_parallel_children: 1`: a workspace task runs up to children x builders builders at once, while `limits.heavy_slots` caps heavy runs machine-wide across them) and caps its test runs with its own `commands.test_one` (`cd {package} && flutter test -j 2 {tests}`), or its own `commands.test_local` under `gates.full_bars: ci`, since that is the one `cmd test_one` prints there. A machine that runs emulators or other work beside TEMPO sets its own `limits.heavy_max_load` and `limits.heavy_min_free_mb`, and its own `limits.heavy_slots` (heavy runs at once; 0 = CPUs / 4). `/tempo:init machine` suggests these from `machine` (3.2) and writes them here. Keep it out of git; `check` warns when it is committed. A linked worktree with no file of its own uses the main checkout's. A workspace root that is not a git repo reads `<workspace>/.tempo/config.local.yaml` as its machine file; set `limits.max_parallel_children` there, since only the workspace parent reads it.
1.6 The schema is `schema/tempo-config.schema.json`. Unknown keys are errors. Add this first line to a config file for editor completion: `# yaml-language-server: $schema=<absolute path to the schema>`.

## 2 Values

2.1 `${env:NAME}` is replaced with the environment variable when the config is resolved. Inside an `env:` map it stays `${NAME}` and the shell expands it, so `PATH: "/x/bin:${env:PATH}"` works. An unset variable fails `check` and `resolve`, except under `qa.accounts`: there it stays `${env:NAME}` and every command prints a WARN, since only QA needs it (2.8.3).
2.2 `${workspace}` and `${repo}` are the workspace root and the repo root.
2.3 Single-brace placeholders are filled at run time, not in the file: `{ticket}` `{slug}` `{branch}` `{nn}` `{type}` `{scope}` `{summary}` `{pattern}` `{module}`. `{type}` is the Conventional Commits type (2.4.1.1).
  - 2.3.1 `{ticket}` is the tracker key (`AV-5696`, a GitHub issue number). In a branch name, a task with no ticket gets its slug instead. In a commit message or PR title, an empty `{ticket}` is dropped with the brackets around it: `{type}({ticket}): {summary}` becomes `{type}: {summary}`.
  - 2.3.2 `{slug}` is a few kebab-case words on the change (`fix-safari-export`), chosen by the orchestrator from the request.
  - 2.3.3 `{scope}` is the area of code a commit touches (a module or package name), chosen per commit. It is never a task id.
  - 2.3.4 `{task}` is accepted from older configs and means the same as `{ticket}`. It is never the local `T-NNN` id.
  - 2.3.5 `{package}` is a package folder from the repo root (`.` for a root package), filled per package by the agent that runs the line: in `commands.test_one`, `commands.typecheck`, a target's `scoped_command`, and `commands.build_scoped` and `commands.lint_scoped`. Set those two to build and lint one package (`cd {package} && dart analyze`); NARROW and LOCAL integrates then run them per touched package, plus each package that depends on a touched shared module, instead of the repo-wide `build` and `lint`, and builders lint their order's packages only. A diff that touches a file in no package, or a root file the build or lint reads, still runs the repo-wide command. FULL bars always run the repo-wide `build` and `lint`. Unset, nothing changes. `check` fails a scoped command without `{package}`.
2.4 Branches:
  - 2.4.1 `git.branch` is the task branch. It is also the integration branch and the PR branch, and the only branch TEMPO pushes, so it follows the repo's convention. It SHALL contain `{ticket}` or `{slug}` and SHALL NOT start with `tempo/`. A slug-named branch that already exists locally or on a remote gets `-2`, `-3` ... Default: `{type}/{ticket}`.
  - 2.4.1.1 `{type}` in a branch is the change's Conventional Commits type (`feat`, `fix`, `chore`, `docs`, `refactor`, `test`, `perf`, `build`, `ci`, `style`, `revert`), passed to `names --type`. `git.branch_types` maps a type to the word the repo uses instead (`{feat: feature, fix: bugfix}`); types it does not list keep their own name.
  - 2.4.1.2 When no file sets `git.branch` or `git.branch_types`, `names` reads the type words from the 200 most recent remote branches (`story/`, `bugfix/` ...; `tempo/` and unknown words are ignored) and prints the source as `branch_convention`. A file that sets `git.branch` to the default `{type}/{ticket}` still sets it, and keeps the type names. A `git.branch` with a fixed type word (`feat/{ticket}`) warns: bug fixes would get `feat/` too.
  - 2.4.2 `git.work_order_branch` and `git.repro_branch` are local work branches. They are never pushed. Default: `tempo/{name}-wo-{nn}` and `tempo/{name}-repro`, where `{name}` is the task branch without its type word (`feat/AV-1` gives `tempo/AV-1-wo-01`); `{branch}` is the whole task branch, as before 0.15.0. They SHALL NOT start with `{branch}/`: git cannot hold `feat/X` and `feat/X/wo-01` at once.
  - 2.4.3 `tempo/` marks a branch that never leaves the machine. The plugin's push hook (`hooks/guard_push.py`) denies a push to any `tempo/` name.
2.5 Task IDs: with `task.id: ticket`, a ticket key matching `task.ticket_pattern` in the request becomes the task ID (`AV-5696`). When the pattern has a capture group, the group is the key (`(?:#|/issues/)(\d+)` turns `#215` into `215`). Without a match, or with `task.id: sequence`, the ID is `T-NNN`.
2.5.1 Local IDs stay local. A `T-NNN` id is numbered per checkout: another machine running TEMPO on the same project has its own `T-004`. It names the `.tempo/` folder and nothing else. `names` never puts it in a branch, commit message or PR title, and `check` fails a config whose templates hold one.
2.5.2 Trackers. `task.trackers` lists every tracker a project takes tickets from, each with its own `type` and `ticket_pattern`; it replaces `task.tracker` and `task.ticket_pattern`, which still work as a list of one. `ticket --text <request>` prints the ticket the request names first and its tracker (a tie goes to the tracker listed first).
2.5.3 Sync, opt-in per tracker. A tracker's `sync:` lets TEMPO write to it: `assign: true` assigns the ticket to the account signed in to the tracker's tool (`me` in `atl.py`, `@me` in gh) and `start: <status>` moves it when the task starts building; that account is Jorge's, by design: he owns the work, so no agent is the assignee; `pr: <status>` moves it when the PR opens; `merged: <status>` moves it when CI-WAIT sees the PR merged (2.7). Leave `merged` out when the repo's CI moves the ticket on merge. Jira goes through atlassian-multi's `atl.py` (a transition name or the status it leads to). GitHub assigns with `gh issue edit` and moves the issue on the Projects board `project: <owner>/<number>` by its Status field (gh needs the `project` scope: `gh auth refresh -s project`). `sync start|pr|merged --text <request>` does it and always exits 0; what failed prints `WARN:`. `--task <task dir>` records in the task's state that the sync ran (a `RECORDED:` line); `tempo_state.py` refuses to move a task with no parent into BUILD, SLICES or REPOS while its start sync is due and unrecorded (orchestrator 1.9.1). `--check` writes nothing and prints `SYNC: DUE` or `SYNC: OFF`.

```yaml
task:
  trackers:
    - type: github
      ticket_pattern: "(?:#|/issues/)(\\d+)"
      sync: {assign: true, start: In progress, pr: In review, project: my-org/4}
    - type: jira
      ticket_pattern: "\\b(POD-\\d+)\\b"
      sync: {assign: true, start: In Progress}
```
2.6 Docs. `docs:` says where the project's own documentation lives. It MAY appear at the top of a workspace file (shared docs, relative to the workspace root), under the workspace `defaults:`, in a repo entry and in a repo's `config.yaml` (relative to the repo root). The paths of every block add up; `index`, `rules`, `home`, `adr` and `update` come from the last block that sets them.
  - 2.6.1 `paths`: each entry is a folder (every `.md`, `.mdx`, `.markdown`, `.rst`, `.txt`, `.adoc` file under it), a file, a glob (`docs/**/*.md`) or a regex over the root-relative path written `re:<regex>`.
  - 2.6.2 `exclude`: globs or `re:` regexes removed from the block's own `paths` matches, on the root-relative path or its tail (`README.md` drops `shared/README.md`); for the home and ADR files, 2.6.8.
  - 2.6.3 `index`: file names listed first (default `index.md`, `README.md`).
  - 2.6.4 `rules`: true (default) makes rule-stating docs count for review (review-rules §1.6).
  - 2.6.5 Build output, dependency and VCS folders (`node_modules`, `build`, `.git`, `.tempo` ...) are never walked.
  - 2.6.6 `home` (default `docs`): the repo-relative folder `/tempo:docs` writes the project docs in (docs skill §1). The home is ACTIVE when `<home>/index.md` holds a line starting `<!-- tempo-docs: refreshed` (docs skill §1.4) and no line `<!-- tempo-docs: building -->` (a build in progress; its `stamp` replaces that line); only `/tempo:docs` build makes it so.
  - 2.6.7 `adr` (default `<home>/adr`): the repo-relative ADR folder (docs skill §3). Unset, it follows `home`, so a new home moves it and `keys` never shows it CHANGED. It SHALL NOT be the home or a folder holding the home (their index.md files would be one); a folder inside the home is fine.
  - 2.6.7.1 Areas. `adr` MAY instead map repo-relative code path prefixes to ADR folders, `"*"` the default (without it, `<home>/adr`): `adr: {"*": docs/adr, services/api: services/api/adr}`. An ADR goes to the folder of the longest prefix matching the code its decision is about, else the default. Numbers are per folder. `check` fails a key that is not a prefix inside the repo or `"*"`, a folder outside the repo or at its root, two areas sharing a folder, and any area folder that is the home or holds it. `docs` prints `adr` as the default folder and the rest as `adr_areas`.
  - 2.6.8 Listing. With the home ACTIVE, or `home` set in a config block, every doc file under the home and the ADR folder is listed, whatever `paths` says; with `adr` set, its files are (every area folder's too). Otherwise the list is `paths` alone: an unmarked `docs/` adds nothing. `exclude` of every block whose root holds the repo still applies, matched from that block's root: a block rooted at the repo also matches a path's tail (`README.md` drops `docs/README.md`), any other block (the workspace's) only the whole path from its root (`docs/old/*` there never drops `repo/docs/old/x.md`).
  - 2.6.8.1 `docs --ref <commit>` reads the repo's files and the home's index.md from that commit, never the working tree: a task runs it with its base commit, so its agents read only the committed docs its worktrees hold. A workspace root that is not a git repo has no commit: it runs `docs` without `--ref` for the shared docs (JSON `home` and `adr` null), and each repo reads its own with its own base.
  - 2.6.9 `update` (default true): TEMPO flows keep the docs current in the task branch (docs skill §7). With the home INACTIVE they keep only the docs already listed current and create no doc and no ADR (docs skill §7.6). false: TEMPO's own doc upkeep is off (Spec §10 items, the builder's grep rule, the review's docs checks, the docs sweep, QA docs routing; docs skill §7.6.1); flows still read the docs, and a doc edit the request or a criterion asks for is a normal change.
  - 2.6.10 `home`, `adr` and `update` are per repo. `check` fails them in a workspace file's top-level `docs:`, and fails a `home` or `adr` outside the repo or at its root. `docs:` never goes in `config.local.yaml`: the docs are shared, not per machine. A `docs:` block there is ignored and `check` warns about it (before 0.42.0 it was ignored silently).

2.7 The CI tier. For a repo whose PR checks run the suites and a review:
  - `gates.full_bars: ci` makes every integrate LOCAL: the touched tests and their mirrors, one typecheck of the touched packages, lint. The final integrate alone also runs each touched package's whole unit-test folder and any LAST commands the standing decisions add, once per task, after the targeted set passes. Review, QA and CI fix rounds run the targeted set on the fix diff only; the PR's CI runs the whole suites. No build, no platform target, critical or not.
  - `commands.test_local` is the test-one command for that tier, with the same placeholders, pointed at a runner that skips what only CI runs (widget or browser tests). Under `ci`, `cmd test_one` prints it.
  - `targets[].run: ci` marks a target only CI runs; it never prints here, `/tempo:verify` included.
  - `limits.ci_rounds` above 0 adds the CI-WAIT stage after SHIP (orchestrator 3.12.1; a workspace child waits from 6.8, in blocks-merge order, and a split slice never): TEMPO watches the PR's checks, fixes red checks and blocking review findings in plain commits, at most that many rounds, and ends the task once the PR is merged. TEMPO never merges. List the checks that report late, such as a commit status posted when its run ends, in `pr.required_checks`, so a round waits for them. Set `pr.draft: false`; `check` warns about a draft, about `ci` without `ci_rounds`, and about `pr.tool: none`.
  - `limits.heavy_max_load` (default 1.5), `limits.heavy_min_free_mb` (default 0) and `limits.heavy_load_wait_minutes` (default 20) are read by `tempo_run.py`: a heavy run that holds its slot waits while the 1-minute load per CPU is above the first or free memory is under the second, for at most the third, then starts anyway. Its summary names the wait (`WAITED FOR: load 14.2 / 10 CPUs`). 0 turns either check off. Scoped runs never wait for load. Windows has no load average, so there only the memory check holds a heavy run. The env variables `TEMPO_HEAVY_MAX_LOAD`, `TEMPO_HEAVY_MIN_FREE_MB` and `TEMPO_HEAVY_LOAD_WAIT_MINUTES` override the config.
  - None of these set, a repo runs as before.

2.8 QA. `qa:` says how QA brings up the product and shows each acceptance criterion working in it.
  - 2.8.1 `surfaces` lists what QA starts, in start order: a db or emulator `service`, an `api` with `url` and `health`, a `web` app with `url`, an `android` or `ios` app with `screenshot` (`{out}` is the file it writes), a `cli`. Each has `start` and MAY have `ready` (a regex in its output), `stop`, `needs` and `paths`. A `stop` names only what `start` started (`docker compose -p <project>`, `adb -s <serial>`): `tempo_procs.py start` refuses a bare `docker compose down` or `adb emu kill`.
  - 2.8.2 A `needs` entry SHALL name a surface listed before it; `check` fails otherwise. A surface with `paths` applies only when a changed file matches; the surfaces it needs come with it.
  - 2.8.3 `accounts` (`role`, `user`, `password`) are the sign-ins QA uses, and `seed` is the command that creates them and their data, run once after the surfaces are up. Real passwords go in `config.local.yaml` or `${env:NAME}`, never in `config.yaml`. An account value that still reads `${env:NAME}` in `qa` output names an unset variable.
  - 2.8.4 `live: true` is the default. Set `live: false` only for a repo with nothing to run (a library).
  - 2.8.5 A config with no `qa.surfaces` and a `commands.run_app` still works: `qa` prints it as one surface named `app`.

```yaml
qa:
  surfaces:
    - {name: db, kind: service, start: docker compose -p app-qa up db, stop: docker compose -p app-qa down}
    - {name: api, kind: api, needs: [db], start: npm run dev, ready: "listening on", url: http://localhost:3000,
       health: curl -fsS http://localhost:3000/health, paths: [server/**]}
  accounts:
    - {role: admin, user: "${env:QA_ADMIN_EMAIL}", password: "${env:QA_PASSWORD}"}
  seed: npm run seed
```

2.9 Distill. `distill.suggest_after` (default 10) is how many finished sessions may pile up under `.tempo/` before the orchestrator suggests `/tempo:distill`, once per pile, at the end of a task. 0 never suggests it. A finished session is one `/tempo:distill` may clear: DONE with its PR merged, or a plan delivered (the distill skill, §2).
  - 2.9.1 `distill.abandoned_after_days` (default 30): a session that never shipped (FAILED, ABORTED, PR closed without merge, DONE with no PR) and has had no write for this many days is offered by `/tempo:distill` in its own list, cleared only with Jorge's explicit yes. 0 never offers them.
  - 2.9.2 `distill.archive_days` (default 90): folders in `.tempo/archive/` archived this many days ago are offered for deletion, with Jorge's explicit yes. 0 never prunes the archive.
2.10 Language. `language` (top level; in a workspace file under `defaults:` or a repo entry) is a BCP 47 tag (`en`, `pt-BR`, `es`), default `en`. It is the language of everything TEMPO writes for the project. `language` covers the prose of the handoff documents in `.tempo/` (their fixed parts stay in English: document-standard §1.5), issues and tracker comments. Project docs follow the language of the docs already there, else `language`. `git.commit.language` covers commits. `pr.language` covers PR titles and bodies, the QA comment and every other PR comment.
  - 2.10.1 `git.commit.language` and `pr.language` default to `null`, which means `language`; set either only when commits or PRs use another language than the rest (a team that writes Jira in Portuguese and commits in English: `language: pt-BR`, `git.commit.language: en`). `resolve` and `names` print them filled in.
  - 2.10.1.1 Quote a tag YAML reads as something else: `language: "no"` (Norwegian; bare `no` is false).
  - 2.10.1.2 Before 0.41.0. A config `/tempo:init` wrote then may hold `git.commit.language: en` (it kept the `git` block whole); that pin still wins, so delete it when commits should follow `language`. A `pr.language: en` it detected was left out of the file as the old default, so PRs now follow `language`; `keys` shows it CHANGED, and an init rerun asks whether to pin it (init 3.3.1).
  - 2.10.2 It never changes the language TEMPO talks to Jorge in: sessions, progress lines, gates and questions follow the language he writes in (orchestrator 1.7.3).

```yaml
language: pt-BR
git:
  commit:
    language: en      # commits stay English; everything else is pt-BR
```

## 3 The script

3.1 Call it as `<cfg>`, defined as:
  - `uv run --quiet <this skill>/scripts/tempo_config.py` when `uv` is on PATH. uv installs PyYAML and jsonschema by itself.
  - Otherwise `python3 <this skill>/scripts/tempo_config.py`. It needs `pyyaml` and `jsonschema` 4.18 or later; on exit code 2 it says what is missing.
3.2 Every subcommand takes `--repo <path>` (default: current directory).

| Command | Output |
|---|---|
| `<cfg> check [<file> ...]` | validates every file that applies to the repo, or the named files; `PASS` or one `file: key: message` per line, exit 1. Warns when the repo path holds a space (melos splits it on Windows) |
| `<cfg> resolve` | merged config and its sources as JSON (`--format yaml` to read it) |
| `<cfg> names [--type <feat\|fix\|chore ...>] [--ticket <KEY>] [--slug <words>] [--wo 1 2 ...]` | task, work-order and repro branch names, the branch convention used, commit and PR title templates, PR base and draft, and `language`, `commit_language` and `pr_language` (2.10). Needs a ticket or a slug; a `T-NNN` given as `--ticket` is ignored. `--suffix s2` names a split task's slice branch; `--branch <task branch>` derives work-order and repro names from an existing task branch |
| `<cfg> cmd <name> [--var pattern=X --var module=Y]` | one command as a shell line, with `export ...;` for the env first. Under `gates.full_bars: ci`, `test_one` prints `commands.test_local` when it is set |
| `<cfg> qa [--paths <changed files> ...]` | the surfaces QA starts for this change, in start order (the matching ones plus what they need), with env exported on each command, plus `accounts` and `seed`, as JSON. No `--paths`: every surface. NIL and exit 1 when `qa.live` is true and neither `qa.surfaces` nor `commands.run_app` is set |
| `<cfg> bars [--paths <changed files> ...] [--critical] [--final]` | the bars an integrate runs: `BARS: FULL` or `BARS: NARROW`, and why. `BARS: NONE  WHY: no code paths (docs only)` and nothing more (0.31.0) when every path matches the no-code set (`*.md`; `.rst`, `.txt` and `.adoc` under `docs/`; images; `LICENSE`; plus `gates.no_code_paths`) and none matches `gates.full_paths`; it wins over every `gates.full_bars` value and `--critical`. FULL when `gates.full_bars` is `integrate`, the change is critical, or a path matches `gates.full_paths`, and `--final` says this is the final integrate; without it the same reasons print `BARS: NARROW` with `FULL runs at the final integrate (--final)` in the WHY, so FULL runs at most once per task. A fix round passes `--final` while FULL has not run yet (orchestrator 3.9); `--final` decides FULL only: a NARROW or LOCAL fix round runs no whole folder. With `gates.full_bars: ci` (0.27.0) it is always `BARS: LOCAL` plus `DEFERRED: ci`. With `gates.full_bars: verify` (0.23.0) it is always NARROW, and a second line, `DEFERRED: critical change` or `DEFERRED: gates.full_paths matches ...`, says the whole suite was owed and is left to the branch the task merges into or to `/tempo:verify`. Then `ALWAYS: <file>` per `tests.always` entry (run at every NARROW integrate, whatever packages it touches) and `SLOW: <file>` per `tests.slow` entry that `--paths` changes or mirrors (run filtered while building, whole once at the integrate after the last wave) |
| `<cfg> dupes --ticket <KEY> --branch <task branch> ...` | `DUPE: pr\|branch <ref> <url>` per open PR or remote branch that names the ticket, other than the task's own branches (repeat `--branch` for slices) and branches whose PRs all merged or closed; exit 3 when any. `WARN:` and exit 0 when gh or the remote cannot answer |
| `<cfg> targets [--paths <changed files> ...] [--ref <commit>] [--full] [--critical] [--final] [--fix] [--scoped-only]` | the platform test runs for the changed files, as `name<TAB>command` with the env exported, plus `<TAB>advisory` for a target marked so. A target with `run: critical` (an advisory target's default) prints only with `--critical` or `--full`; `run: final` also with `--final` (the integrate after the last wave) or `--fix` (a fix round); under `--fix`, without `--critical` or `--full`, a `run: final` target with no `scoped_command` prints `name<TAB># DEFERRED whole suite`, since it ran whole at the final integrate. A target with `scoped_command` prints one run per package, limited to the changed test files and the tests whose names mirror changed files (`foo.dart` → `foo_test.dart`), found in `--ref` (default: the checkout); changed files no test maps to print as `name<TAB># NO-TESTS ...`. `--full`, or no `--paths`, prints the full commands. `--scoped-only` (the orchestrator adds it under `gates.full_bars: verify`) never prints one: a target that would prints `name<TAB># DEFERRED whole suite`. Under `gates.full_bars: ci` a target prints `name<TAB># DEFERRED to CI` (its command with `--verify`), and a `run: ci` target prints nothing |
| `<cfg> setup --worktree <path>` | shell steps that make a new worktree usable: exclude the link and copy paths in the repo's `info/exclude` (anchored, no trailing slash, so a symlink matches), then copy, link, setup commands. Each link is checked to resolve to the main checkout's path; on Windows (Git Bash) a link that cannot be a symlink becomes a directory junction, else a copy with a WARN (a rerun replaces such a copy, trying the link again), and one that still does not resolve prints `ERROR: worktree.link: ...` and exits 1. A link whose source is missing gets a WARN and no link. A rerun refreshes each copy (a folder's contents into the folder, never nested; a file overwritten). Paths in the printed lines use forward slashes, also on Windows. `check` warns about git-ignored setup files (`.fvm`, `.env`, `local.properties` ...) that `worktree.copy`/`link` do not cover, about git-ignored dependency folders (`node_modules`, `Pods`, `.venv` beside their manifest) that neither those nor a `worktree.setup` install line bring (a line naming the folder, or a root install for the top folder and the root JS workspace's members; an install is `npm`/`pnpm`/`yarn`/`bun` install, i or ci, a bare `yarn`, `pod install`, `uv sync`, `pip install`, `python -m venv`, `poetry install`, never `pnpm exec` or `npm run`), naming the install the nearest lockfile or manifest asks for (`pnpm install --frozen-lockfile`, `npm ci`, `yarn install --frozen-lockfile`, `bun install`, `uv sync`, `poetry install`, a venv and `pip install -r requirements.txt`, `pod install`) or saying none names the manager; a Flutter app's `ios/Pods` and `macos/Pods` are left out (Flutter runs pod install when it builds), and about a `worktree.link` path that `.gitignore` ignores only as a folder (`node_modules/`) or not at all, or whose source path the main checkout lacks |
| `<cfg> teardown --worktree <path>` | shell steps from `worktree.teardown`, run before SHIP removes a worktree. In `setup` and `teardown` commands, `{worktree}` is the worktree's name as a safe identifier, so `createdb app_{worktree}` gives each task its own database |
| `worktree.before_run` (no subcommand) | commands `tempo_run.py` runs at the root of a linked worktree before each command, never in the main checkout, with `env` and `worktree.env` exported: clears what one run leaves that breaks the next. The command itself gets `env` exported, as `cmd` prints it. A failed step prints `BEFORE RUN: exit <n>: <step>` and the command still runs |
| `<cfg> repos` | workspace repos in dependency order, with paths |
| `<cfg> validation` | the workspace's `validation.steps` and `validation.teardown`, with `root` (the folder they run from), as JSON. NIL and exit 1 outside a workspace |
| `<cfg> docs [--format json] [--ref <commit>]` | the doc files `docs:` matches (2.6.8 adds the home and ADR folders), one absolute path per line, index files first; warns on a path that does not exist. `--format json`: `{"rules", "files", "home", "adr", "adr_areas", "home_active", "update"}`, `files` absolute, `home` and `adr` (the default ADR folder) repo-relative (posix), `adr_areas` a list of `{"area", "adr"}`, longest prefix first, `[]` without areas (2.6.7.1). `--ref`: the repo's files and the home's stamp from that commit (2.6.8.1) |
| `<cfg> migrate <.tempo/config.md>` | the legacy markdown config as YAML on stdout; unmapped lines as comments |
| `<cfg> keys [<prefix> ...] [--format json]` | one line per schema key: `key  value  file  source  flag`. `file` is the last file that sets it (`default`, `workspace`, `config`, `local`, `unset`); `source` is what `/tempo:init` recorded; `flag` is `CHANGED` (the value differs from the record), `GUESS`, `UNRECORDED` or `-`. A prefix matches whole parts (`limits`, `pr.draft`) |
| `<cfg> record --source detected\|answered\|guess\|default\|machine <key> ... [--note <why>]` | writes each key's resolved value and source to `.tempo/init-answers.yaml` (the main checkout's from a linked worktree). An unchanged entry keeps its date and the file is not rewritten. Exit 1 on a key the schema lacks |
| `<cfg> machine [--format json]` | `MACHINE:` CPUs, memory, free memory, load; `SUGGEST: limits.<key>: <n>` for `max_parallel_builders`, `max_parallel_children` (so children x builders fits the machine), `heavy_slots` and `heavy_min_free_mb` (about 3 CPUs and 6 GB per builder, 4 CPUs and 8 GB per heavy run); `TEST_WORKERS: <n>` per test run; `NOTE:` for what could not be read (Windows: no load average) |

## 4 Legacy config.md

4.1 A repo with `.tempo/config.md` and no `.tempo/config.yaml` still works. The script converts it on the fly and warns.
4.2 To convert: `<cfg> migrate .tempo/config.md > .tempo/config.yaml`, review the `UNMAPPED` comments, then delete `config.md`.

## 5 Starters

5.1 `templates/config.yaml`: a commented repo config.
5.2 `templates/workspace.yaml`: a commented workspace config.
5.3 `/tempo:init` fills one of them from what it detects in the repo or workspace, asks about the rest, writes this machine's keys to `config.local.yaml`, and records each key's source with `record`.
