[Back to the README](../README.md)

# Commands

Read this when you want the exact arguments of a command or the flags the task commands take. For what happens inside a task, read [flows.md](flows.md).

## Every command

| Command | What it does |
|---|---|
| `/tempo:feature [flags] <request>` | Runs the feature flow: Triage, Explore, Spec, Work Orders, parallel Build, Integrate, Review, QA, PR. The lane (S, M, L) decides which stages run, and QA runs in every lane. |
| `/tempo:bug [flags] <report>` | Runs the bug flow from a known issue (error, stack trace, steps, file) or from user feedback alone: [Investigate], Reproduce with a failing test, Root cause, Fix, Integrate, Review with a sweep for the same bug elsewhere, QA, PR. |
| `/tempo:plan [flags] <request>` | Plans without building: Triage, Explore, Spec and Work Orders (or the cross-repo plan in a workspace), then stops at GATE-PLAN. `/tempo:feature --plan-only` does the same. |
| `/tempo:resume <task-id> [words]` | Continues a task from its last written artifact. The words after the id answer the question it waits on, or are `build` (build a planned task), `review-limit <N>`, `ci-limit <N>`, or `reporter: <their words>` (a bug reporter's answer you relay). `--auto` or `--no-auto` turns autopilot on or off for the rest of the task. With no id it lists the tasks. |
| `/tempo:init [repo \| workspace] [area] [notes]` | Writes or updates `.tempo/config.yaml` (a repo), `.tempo/workspace.yaml` (a folder of repos) and `.tempo/config.local.yaml` (this machine). Infers every key it can, asks about the rest in rounds, records where each value came from, then runs `check`. An area (`commands`, `git`, `pr`, `ci`, `task`, `style`, `machine`, `worktree`, `docs`, `qa`) redoes that area only. |
| `/tempo:docs [build \| update \| check] [--product] [--repo <path>] [--yes]` | Writes the project's docs and ADRs from the code (`build`), refreshes the ones whose code moved (`update`), or reports where docs and code disagree and writes nothing (`check`). With no word: `build` when the repo has no TEMPO docs yet, else `update`. Proposes every change first and never commits. See [project-docs.md](project-docs.md). |
| `/tempo:dash [stop \| status] [folder] [host]` | Starts the local, read-only dashboard and prints its URL; `stop` ends it, `status` says whether it runs. A folder adds checkouts whose tasks are not registered; a host name (a `*.ts.net` name) is accepted as an extra Host header. See [dashboard.md](dashboard.md). |
| `/tempo:ticket <KEY> [refresh]` | Says what is done and what is left of a ticket across every TEMPO task that worked on it, from its ledger (`.tempo/tickets/<KEY>/ledger.md`). Offers to build the ledger when there is none; `refresh` adds scope the tracker gained. |
| `/tempo:verify [branch]` | Runs the whole test suite, build, lint and every platform target once, on a branch (default the base), in this session. Fixes nothing. Use it before a release, or when you chose to skip the whole suite inside tasks. |
| `/tempo:cleanup [--yes]` | Finishes DONE tasks: removes their worktrees, deletes local work-order, repro and task branches whose work landed, and deletes remote task branches once their PR merged or closed with the content in the base. Shows a dry run and waits for your yes unless `--yes`. |
| `/tempo:sweep [--yes] [task-id]` | Lists processes TEMPO or a coding session left running (emulators, servers, watchers, Java stacks, Chrome test targets) with memory and age, and stops the ones you pick. Use it when the machine is slow or swapping. |
| `/tempo:distill [--yes] [--delete]` | Saves the rules you gave in finished sessions into `.tempo/rules.md`, which every later run loads, then archives (or with `--delete` deletes) those session folders. Offers project decisions for the docs, long-abandoned sessions and old archive folders only with your own yes, even with `--yes`. Never touches a running task or one whose PR is open. |
| `/tempo:report [--task <id>] [--dry-run] [--no-review] <what went wrong>` | Files a GitHub issue on the TEMPO repo about something TEMPO just did wrong, with a scrubbed context of the run. Shows the final text for your review first. The task carries on. |

## Flags of the task commands

`/tempo:feature`, `/tempo:bug` and `/tempo:plan` take these before the request. `/tempo:resume` takes `--auto` and `--no-auto`.

| Flag | Effect |
|---|---|
| `--auto` | Autopilot: TEMPO takes its own recommendation at every gate and escalation it can, logs each in `decisions.md`, and stops only where you are truly needed ([flows.md](flows.md#autopilot)). `task.autopilot: true` in config makes it the default; `--no-auto` turns it off for one task. |
| `--explain` | Before anything is built, TEMPO stops once and tells you in plain words what it will build, how, why this way, and where the app already does something like it. Reply yes, or say what to change. It stops on autopilot too. `task.explain: true` makes it the default; `--no-explain` turns it off for one task. |
| `--offline` | Skips the base fetch and uses the local base branch as it is. Without it every run first fetches the base and fast-forwards it, or stops and says why. |
| `--quick` | Runs lane S whatever triage says: one Work Order from the Task Card, build, correctness review (plus security when the change touches auth, input, secrets, money, a dependency, or the task is Critical), QA, PR. |
| `--lane S\|M\|L` | Runs that lane whatever triage says. |
| `--plan-only` | On `/tempo:feature` and `/tempo:bug`: stop at the plan, as `/tempo:plan` does. Build it later with `/tempo:resume <task-id> build`. |

## Task ids

The task id is the ticket key when the request names one (`AV-5696`), else `T-NNN`. A `T-NNN` id is local: each machine numbers its own tasks, so it never appears in a branch, commit, PR, issue or tracker. A second task on a ticket that already has one gets `<KEY>-2`, `<KEY>-3` and so on, and is listed on the ticket's ledger. Ids are claimed with an atomic folder create, so tasks started in parallel never share one.
