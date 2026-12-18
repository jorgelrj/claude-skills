# TEMPO

Task Execution & Multi-agent Pipeline Orchestrator. A Claude Code plugin that takes a feature request or a bug report to an open pull request through fixed stages, each run by an agent with a fresh context. Agents hand work to each other only through structured markdown documents, and the run stops for you only where your word is needed.

[Install](docs/install.md) · [Commands](docs/commands.md) · [Flows](docs/flows.md) · [Config](docs/config.md) · [Review and QA](docs/review-and-qa.md) · [Fleet](docs/fleet.md) · [Safety](docs/safety.md) · [Changelog](CHANGELOG.md)

## What changes when you use it

- **You ask once and review a PR.** `/tempo:feature <request>` or `/tempo:bug <report>` runs triage, design, parallel builds, review and QA, and ends at an open pull request with the evidence attached.
- **You are asked only what the code cannot answer.** Every question comes with options found in the code and a recommended answer, so "yes" is always enough. With `--auto`, TEMPO takes its own recommendation wherever it is grounded and stops only for what truly needs you.
- **Bugs are reproduced before they are fixed.** A bug task writes a failing test first, and the fix must turn it green.
- **"Done" means shown working.** QA runs the product (the API, the web app in a browser, the mobile app on an emulator) and saves evidence per acceptance criterion. A passing test alone does not pass a criterion that changes behaviour.
- **The run is on disk.** Every stage writes a document in `.tempo/<task-id>/`, so a task survives a closed session and resumes where it stopped.
- **TEMPO never merges.** It opens the PR, and you or your CI merge it.

## How it works

![The TEMPO stages: feature and bug flows, the gates that stop for you, and the fix loops](docs/assets/stages.svg)

Four ideas hold it together:

1. **One agent per stage, fresh context each time.** Triage, scouts, architect, builders, integrator, reviewers, verifier and QA are separate agents ([internals](docs/internals.md#agents)). The main session only orchestrates.
2. **Documents, not chat, between agents.** Each handoff has fixed numbered sections, tagged criteria (`AC-n`) and findings (`F-n`), and exact paths and commands. A checker refuses a document that is missing a section.
3. **Work Orders with their own files.** The Spec is cut into Work Orders whose file scopes do not overlap. Builders run in parallel, each in its own git worktree, and the integrator merges them into one task branch.
4. **Loops with limits.** Review findings and QA failures go back to the builders, round by round, up to the limits in your config. Past a limit, you decide.

## Start with project docs

TEMPO's agents read the project's own docs before they read the code: scouts start from the index, the architect follows the ADRs and conventions, and reviewers hold the diff to the rule docs. Before your first task on a repo:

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
| A small, clear change | `/tempo:feature --quick <request>` |
| A change across several repos | any of the above, from a [workspace](docs/workspaces.md) folder |
| Questions to answer before planning | `/tempo:investigate <questions>`, then `/tempo:feature --from <inv-id> <request>` |
| Someone's PR to check against its criteria | `/tempo:qa <PR>`: report only; `--post` puts the report on the PR |
| A change to an open TEMPO PR | `/tempo:feature --onto <task-id> <change>` |
| Work that must build on another branch, or stay a draft | `--base <branch>`, `--draft` on `/tempo:feature`, `/tempo:bug` or `/tempo:plan` |
| Several tickets to run at once | `/tempo:fleet <one per line>`: one session each, on autopilot ([fleet.md](docs/fleet.md)) |
| A sprint, epic or board with dependencies | `/tempo:campaign --sprint <ID>` (or `--epic`, `--jql`, `--board`, a GitHub project): planned once, run to the end on the fleet, waiting out usage limits by itself ([campaign.md](docs/campaign.md)) |

Triage sizes each task into a lane, and the lane decides which stages run:

| Lane | Size | Stages | Rough time |
|---|---|---|---|
| S | 1 to 3 production files | Work Order from the Task Card, Build, correctness review, QA, PR | ~15 min |
| M | 4 to 8 files in one area | 2 scouts, Spec and Work Orders, Build, correctness and spec review, QA, PR | ~25 min |
| L | more, or a new design, schema or dependency | 3 scouts, Spec, spec pre-check, your approval, parallel Build, three-lens review, QA, PR | 60+ min |

Security review joins any lane when the change touches auth, external input, secrets, money or a dependency. QA runs in every lane. Every flag is in [commands.md](docs/commands.md).

## First steps

1. Install: `claude plugin marketplace add jorgelrj/claude-skills`, then `claude plugin install tempo@jorgelrj-skills`.
2. Make sure you have python3, git, and `gh` signed in (`gh auth login`). [uv](https://docs.astral.sh/uv/) is recommended: TEMPO's config script runs through `uv run` when it is there. Without uv, install `pyyaml` and `jsonschema` for your `python3`.
3. In your repo, run `/tempo:init`, then `/tempo:docs build`.
4. Start a small task: `/tempo:feature --quick <something clear>`.
5. Answer its stops, read the PR, and merge it yourself.
6. Optional: `/tempo:dash` opens a local page of every running task, and `/tempo:panel` shows the same beside the chat: what needs you, what runs, and the open PRs' CI and review state.

Details, updates and loading from a checkout: [install.md](docs/install.md).

## Where it stops for you

| Gate | When |
|---|---|
| CLARIFY | the request is unclear: 1 to 3 questions with options |
| SPEC | lane L, or lane M with open decisions: approve the Spec |
| EXPLAIN (optional) | only with `--explain`: a plain-words account of what will be built, before it is |
| PLAN | a plan-only run, or a workspace task: approve the plan |
| CRITERIA | `/tempo:qa` without `--auto`: approve the criteria it will check |
| PR | always: review the PR and the decisions TEMPO took, and merge |

Escalations stop it too, on autopilot as well for the ones that need you: a COSTLY decision (a wrong reading that would cost data, access or a cross-repo contract), a bug that will not reproduce, a fix that changes intended behaviour, anything hard to undo, a source it cannot open, a loop past its limit. The full table, and what autopilot changes, is in [flows.md](docs/flows.md#where-you-are-needed).

## What a task leaves

Everything for a task lives in `.tempo/<task-id>/` in the target repo, which TEMPO keeps out of git. The id is the ticket key when the request names one (`AV-5696`), else a local `T-NNN`.

| File | What it is |
|---|---|
| `state.md` | stage, status, stage log, and the next action |
| `task.md` | the Task Card: what was asked, lane, sources, questions |
| `spec.md`, `wo-NN.md` | the design and its Work Orders |
| `findings-rN.md`, `qa-rN.md`, `qa/` | each review round's findings, each QA round's report and evidence |
| `esc-N.md`, `decisions.md` | each stop and its answer, and what autopilot accepted |
| `pr.md` | the PR body |

To pick a task up again:

| Situation | Run |
|---|---|
| The session closed mid-task | `/tempo:resume <task-id>` |
| It waits on a question | `/tempo:resume <task-id> <your answer>` |
| A plan is approved | `/tempo:resume <task-id> build` |
| Review hit its round limit | `/tempo:resume <task-id> review-limit <N>` |
| CI-WAIT ran out of rounds | `/tempo:resume <task-id> ci-limit <N>` |
| A bug reporter answered | `/tempo:resume <task-id> reporter: <their words>` |
| The PR got comments after the task ended | `/tempo:resume <task-id> <what to change>` |

When tasks pile up, `/tempo:cleanup` removes finished worktrees and branches, `/tempo:distill` saves the rules you gave into `.tempo/rules.md` and archives the sessions, and `/tempo:sweep` stops leftover processes.

## Review and QA are different checks

Review reads the diff: one reviewer per lens (correctness, security, spec and conventions), then a verifier that drops false positives and ranks the rest. QA uses the product: it starts the app and checks each acceptance criterion as a user would, with a screenshot or a saved response as proof. A change can pass review and fail QA. A review lens that did not run blocks the PR until a full review round runs it, and a live QA failure is run twice from fresh state before it counts. The QA report goes on the PR as a comment, with the screenshots attached. With CI-WAIT on, TEMPO also watches the PR's checks and review comments and fixes what they report. See [review-and-qa.md](docs/review-and-qa.md).

## Several repos

Run any task command from a folder that holds several repos and has `.tempo/workspace.yaml`. TEMPO scouts each repo, writes one plan with a slice per repo and typed dependencies, stops for your approval, runs one child task per repo (each ending in its own PR), runs a joint QA across them, and marks the PRs ready in merge order. See [workspaces.md](docs/workspaces.md).

## Before adopting

- **Hooks.** The plugin installs guards on Bash, Write and Edit. In a TEMPO session they refuse a push to the base branch, a force push without a lease, a remote branch delete, `gh pr merge`, detached processes and kills by name, and writes by a judging agent outside its own documents. Outside TEMPO sessions they only refuse pushing a `tempo/` branch. They guard against mistakes, not attacks: protect your base branch on the forge too. See [safety.md](docs/safety.md).
- **Network.** At each session start, `hooks/check_update.py` fetches TEMPO's `plugin.json` from GitHub to tell you about updates. PRs, checks and comments go through `gh` as your account.
- **`gh auth`.** Sign `gh` in on every machine that runs TEMPO.
- **Local files.** Task folders, config and saved rules stay in `.tempo/` in your repo (listed in `.git/info/exclude`) and in `~/.cache/tempo/`.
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
