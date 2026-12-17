[Back to the README](../README.md)

# Commands

Read this when you want the exact arguments of a command or the flags the task commands take. For what happens inside a task, read [flows.md](flows.md).

## Every command

| Command | What it does |
|---|---|
| `/tempo:feature [flags] <request>` | Runs the feature flow: Triage, Explore, Spec, Work Orders, parallel Build, Integrate, Review, QA, PR. The lane (S, M, L) decides which stages run, and QA runs in every lane. |
| `/tempo:bug [flags] <report>` | Runs the bug flow from a known issue (error, stack trace, steps, file) or from user feedback alone: [Investigate], Reproduce with a failing test, Root cause, Fix, Integrate, Review with a sweep for the same bug elsewhere, QA, PR. |
| `/tempo:plan [flags] <request>` | Plans without building: Triage, Explore, Spec and Work Orders (or the cross-repo plan in a workspace), then stops at GATE-PLAN. `/tempo:feature --plan-only` does the same. |
| `/tempo:qa <PR url or number \| branch> [--auto] [--post] [<ticket key> \| <criteria file> \| "<focus>"]` | Report-only QA of any PR or branch, TEMPO's or anyone's, in the running product, in a detached worktree. Criteria come from the TEMPO task that owns the PR, else the ticket, else the PR body, else your words; you approve the list first (GATE-CRITERIA) unless `--auto`. Failures go to the PR author; nothing is fixed, pushed or marked ready. It posts its own redacted report on the PR only with `--post`, and that report may be a FAIL, marked "report only". Task id `QA-<KEY>`. See [review-and-qa.md](review-and-qa.md#standalone-qa). |
| `/tempo:investigate [--offline] <questions, or a ticket key and what you need to know>` | Read-only answers to up to six closed questions about the code, in `.tempo/INV-<KEY>/investigation.md`. Each answer is FACT (with a path:line or a command), INFERENCE or NOT FOUND; questions only people can answer are listed with who can. Changes nothing. A later task builds on it with `--from <inv-id>`. |
| `/tempo:fleet <batch> [--repo DIR] [--backend hc\|tmux\|headless] \| status [KEY] \| answer KEY <text> \| resume KEY [words] \| stop KEY\|--all \| repair` | Triages a batch of tickets or requests, asks every open question once, then runs each as its own Claude Code session on autopilot (herdr, else tmux, else headless `claude -p`), up to `limits.max_parallel_tasks` at a time. Shows, answers, resumes and stops them, and waits out usage limits. See [fleet.md](fleet.md). |
| `/tempo:resume <task-id> [words]` | Continues a task from its last written artifact. The words after the id answer the question it waits on, or are `build` (build a planned task), `review-limit <N>`, `ci-limit <N>`, or `reporter: <their words>` (a bug reporter's answer you relay). `--auto` or `--no-auto` turns autopilot on or off for the rest of the task. On a COSTLY stop, a resume with no words takes each recommendation as an assumption, tagged `(COSTLY <class>, taken without words)` ([flows.md](flows.md#costly-decisions)). With no id it lists the tasks, through `tempo_dash.py list`. |
| `/tempo:init [repo \| workspace] [area] [notes]` | Writes or updates `.tempo/config.yaml` (a repo), `.tempo/workspace.yaml` (a folder of repos) and `.tempo/config.local.yaml` (this machine). Infers every key it can, asks about the rest in rounds, records where each value came from, then runs `check`. An area (`commands`, `git`, `pr`, `ci`, `task`, `style`, `machine`, `worktree`, `docs`, `qa`) redoes that area only. |
| `/tempo:docs [build \| update \| check] [--product] [--repo <path>] [--yes]` | Writes the project's docs and ADRs from the code (`build`), refreshes the ones whose code moved (`update`), or reports where docs and code disagree and writes nothing (`check`). With no word: `build` when the repo has no TEMPO docs yet, else `update`. The docs go to `.tempo/docs` (local, out of git) unless `docs.home` names a tracked folder; an older `docs/` home gets a one-time move offer. In a monorepo `--repo <package>` covers that package's subtree; at a workspace root it also offers the cross-repo workspace docs. Proposes every change first and never commits. See [project-docs.md](project-docs.md). |
| `/tempo:dash [stop \| status \| list \| prs] [folder] [host]` | Starts the local, read-only dashboard and prints its URL; `stop` ends it, `status` says whether it runs, `list` prints the tasks by section and `prs` the open PRs with their live state. A folder adds checkouts whose tasks are not registered; a host name (a `*.ts.net` name) is accepted as an extra Host header. See [dashboard.md](dashboard.md). |
| `/tempo:ticket <KEY> [refresh]` | Says what is done and what is left of a ticket across every TEMPO task that worked on it, from its ledger (`.tempo/tickets/<KEY>/ledger.md`). Offers to build the ledger when there is none; `refresh` adds scope the tracker gained. |
| `/tempo:verify [branch]` | Runs the whole test suite, build, lint and every platform target once, on a branch (default the base), in this session. Fixes nothing. Use it before a release, or when you chose to skip the whole suite inside tasks. |
| `/tempo:cleanup [--yes]` | Finishes DONE tasks: applies the local docs a merged PR left staged, removes their worktrees, deletes local work-order, repro and task branches whose work landed, and deletes remote task branches once their PR merged or closed with the content in the base. First records PRs that merged or closed on GitHub (`tempo_state.py pr <dir> refresh`). Shows a dry run and waits for your yes unless `--yes`. An `IGNORED` line names the git-ignored files (build folders, `.env`, also inside submodules) that go with a worktree. A worktree whose submodules hold commits found on no remote is kept, and the commits are named. The branch a `/tempo:qa` or `/tempo:investigate` task looked at is never deleted. |
| `/tempo:sweep [--yes] [task-id]` | Lists processes TEMPO or a coding session left running (emulators, servers, watchers, Java stacks, Chrome test targets) with memory and age, and stops the ones you pick. Use it when the machine is slow or swapping. |
| `/tempo:distill [--yes] [--delete]` | Saves the rules you gave in finished sessions into `.tempo/rules.md`, which every later run loads, then archives (or with `--delete` deletes) those session folders. Offers project decisions for the docs, long-abandoned sessions and old archive folders only with your own yes, even with `--yes`. Never touches a running task or one whose PR is open. It also reads each session's corrections (external and CI findings, failed QA rounds) and `## Learned` lines, proposes every candidate at once, and corrects an existing rule (`tempo_distill.py rules edit N`) instead of adding a near-duplicate. |
| `/tempo:report [--task <id>] [--dry-run] [--no-review] <what went wrong>` | Files a GitHub issue on the TEMPO repo about something TEMPO just did wrong, with a scrubbed context of the run. Shows the final text for your review first. The task carries on. |

The plugin also adds a mod command, not a markdown command, in interactive sessions:

| Mod command | What it does |
|---|---|
| `/tempo-panel [task-id]` | Opens the TEMPO panel beside the chat: NEEDS YOU, RUNNING and DONE, a task's detail, and its open PRs. See [dashboard.md](dashboard.md#tempo-panel). |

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
| `--base <branch>` | This run builds on `<branch>` instead of `git.base_branch`, and its PR targets it. The run stops when `origin/<branch>` does not exist. When the branch is another open PR's head, the PR body gets a "Depends on" line. Not for a workspace task. |
| `--draft` | The PR opens as a draft, CI-WAIT is skipped, and the run ends at GATE-PR, on autopilot too. TEMPO never marks it ready; you do. Not for a workspace task: its child PRs already open as drafts. |
| `--onto <task-id>` | On `/tempo:feature` and `/tempo:bug`: change the open PR of an earlier task instead of starting a new one ([flows.md](flows.md#pr-adjustments)). Refused for a merged or closed PR, with uncommitted edits, with a diverged local branch, while another session drives the task (a CI-WAIT task's watcher in another session or a fleet worker included), while the task waits on a question (it shows the question), and with `--base` or `--draft`. A draft PR at GATE-PR and a green PR waiting on its merge are adjusted, then wait again. |
| `--from <inv-id>` | Build on a `/tempo:investigate` task: its answers go to triage, the scouts and the architect. An answer whose cited file changed, moved or was deleted since the investigation is marked stale and checked again. A resume checks it again and passes it on to the stages still ahead. Without `--from`, an investigation of the same ticket is only mentioned. |

## Task ids

The task id is the ticket key when the request names one (`AV-5696`), else `T-NNN`. `/tempo:qa` and `/tempo:investigate` tasks are `QA-<KEY>` and `INV-<KEY>` (or `T-NNN`). A `T-NNN` id is local: each machine numbers its own tasks, so it never appears in a branch, commit, PR, issue or tracker. A second task on a ticket that already has one gets `<KEY>-2`, `<KEY>-3` and so on, and is listed on the ticket's ledger. Ids are claimed with an atomic folder create, so tasks started in parallel never share one.

## Script commands you may run by hand

| Command | Does |
|---|---|
| `tempo_state.py reviews <dir> --head H [--repo R] [--order-check] [--record] [--accepts DIR]` | The review audit: did every lens the task owes run on a head that covers H? Prints `MISSING:`, `UNREVIEWED:` and `NOTE:` lines and `REVIEWS: OK`, `FAIL` or `ACCEPTED`; exit 1 on FAIL. ACCEPTED counts a check-6 accept of H in the task's folder, in each `--accepts` folder, or in its workspace parent. Writes only with `--record`. |
| `tempo_state.py decide <dir> --accept-audit 6 --hash <head> --gate <your answer>` | Records your acceptance of a missing review lens, for that head only. |
| `tempo_state.py decide <dir> KIND --question Q --choice C --why W --instead-of <other> --if-wrong <what changes>` | Records an autopilot decision in the three-part form. A COSTLY decision is refused. |
| `tempo_state.py pr <dir> refresh` | Asks GitHub once per open PR and records MERGED or CLOSED. |
| `tempo_fleet.py status [KEY] [--wait]` | The fleet's workers ([fleet.md](fleet.md)). |
| `tempo_inv.py find <.tempo> --ticket <KEY>`, `tempo_inv.py check <inv dir> --repo R --head H` | A ticket's investigations, and whether an investigation's answers are still fresh at H (`FRESH`, `STALE` with a `STALE: Q-n <file>` line per answer, or `NOT-READY`). |
