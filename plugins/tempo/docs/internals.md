[Back to the README](../README.md)

# Internals

Read this when you change TEMPO itself, or need to know which file does what. Architecture notes (draft 2, a private page): https://claude.ai/artifact/AuXx9nGXWqDxLeG72K1abT

## How it runs inside Claude Code

- The main session is the orchestrator. Subagents cannot start other subagents, so the orchestrator starts every agent, including parallel scouts, builders and reviewers. Its rules are in three places ([below](#where-the-rules-are)).
- Agents hand work to each other only through structured markdown documents in `.tempo/<task-id>/`: fixed numbered sections per document type, tagged criteria and findings (`AC-n`, `F-n`), and exact paths and commands. The templates are in `skills/artifact-templates/templates/`; `check_doc.py` checks their structure.
- A run that stops for you prints a message whose first line is `TEMPO WAITING: <task-id> <stage> <file>` (the line `tempo_state.py wait` prints), asks with AskUserQuestion when the session has it and is not a fleet worker. The same `wait` sends the alert through the notifier (`tempo_notify.py`) to the channels you configured (Pushover, Slack, the desktop banner; [the README](../README.md#notifications)); a push notification from the model is only a backup, sent when the tool is at hand. A fleet or campaign worker's question is held while a session watches it, and such a worker sends no model push ([the README](../README.md#notifications)). A progress line never holds a question. A watcher can match that line, poll `tempo_dash.py list --json` (`state.status` is `WAITING-ON-JORGE`, `state.waiting` the file), or poll the dashboard's `/api/tasks`.
- Judges never edit: `guard_write.py` holds the reviewer, QA and scout to their own documents ([safety.md](safety.md)).
- Each builder gets its own git worktree at `.tempo/worktrees/<task-id>-wo-NN` on a local work-order branch (default `tempo/{name}-wo-{nn}`: `tempo/AV-1-wo-01` for `feat/AV-1`), prepared by the config's `worktree:` steps. The integrate script merges them into the task branch (`git.branch`, default `{type}/{ticket}` or the repo's own convention), which becomes the PR branch and is the only branch pushed.
- After a compaction, `hooks/reorient.py` reminds the session of each open task's stage, what to re-read and the next action, and sends the session to `tempo_next.py` for the one thing to do. For a stage from TRIAGE to CI-WAIT it names no section of the orchestrator skill, only the files under `references/` to read again (`after-stage.md` and those the task's state calls for): the script prints the step. For a stage with no rule of its own (a workspace task's PLAN, REPOS and JOINT-QA, its late stages, SLICES, PLANNED and the report-only flows) it names the skill's sections and §4 too. A claimed folder with no state gets the same command. Agents in flight keep running: a compaction is not a restart.
- An agent's reply whose file write was refused starts `WRITE-REFUSED: <path>` and carries the whole file; the orchestrator saves it (document-standard §7).

## Where the rules are

- **The engine.** `tempo_next.py` prints the one next action of a task from its stored state. It raises the stops of its stage rules and the gates on `spec.md` and `plan.md`, and judges every written one: on autopilot it prints `RUN accept-stop` or `RUN accept-gate` with one `decide` command for each open question when the critical script finds nothing, else the question ([flows.md](flows.md#autopilot)).
- **The skill.** `skills/orchestrator/SKILL.md` is short: one line per rule that the session must hold at all times, with the loop, the gates and autopilot.
- **`references/`.** The whole rule of each short line, under the same number, and the rules of the rare cases. The skill or an answer of the engine names the file when it is needed.
- **`modes/`.** What one mode of an agent follows, one file per mode (for the reviewer, one group of lenses). The agent's own file holds what its modes share. `tempo_prompt.py make` writes one `- Mode file: <absolute path>` line per file into the prompt, and the agent reads it first. A prompt of an older TEMPO has no such line: the agent finds the file from the plugin path in its `Checker:` line. The integrator's START call has no prompt file, so it passes the line itself.

## Models

Each agent's model is set in its frontmatter: `opus` for the architect, investigator, reproducer, reviewer and QA; `sonnet` for triage, scout, builder and integrator. The orchestrator passes `sonnet` only where it names an override (orchestrator §5.8): the architect in S and M and on an L amend with only LOW notes, the correctness and spec reviewers in S and M on diffs of 150 lines or fewer, and the per-order reviewer. The investigator, reproducer, security reviewer and QA stay on Opus.

### Agent effort

Plugin agents honour `effort:` in their frontmatter. This was measured on Claude Code 2.1.351 with a throwaway probe plugin: two plugin agents with `effort: low` and `effort: max`, run headless with `claude -p --plugin-dir`. Each subagent transcript recorded its frontmatter effort, and the debug log showed no "ignored for plugin agents" warning. The Agent tool also takes a per-call `effort`.

No agent has an `effort:` line yet, so they all run at the session's effort. Lowering one needs proof that outcomes hold: replay 3 to 5 past S and M tasks with the reviewer and architect at `effort: medium`, compare their findings and QA results, and change the frontmatter only if they match. `test_agents.py` fails on a frontmatter key Claude Code does not apply to plugin agents.

## Task state

The state of every task is in the store, one SQLite file per machine. The store is `$TEMPO_CACHE/tempo.db` when `TEMPO_CACHE` is set, else the place `machine.json` records, else `~/.tempo/tempo.db`.

`skills/orchestrator/scripts/tempo_state.py` is the access module: every other script gets the state from its functions and writes no SQL. It stamps the stage log with this machine's clock, keeps loop counters, work orders, PRs and follow-ups, and records agents in flight with their saved prompts, so `/tempo:resume` can restart them after a session restart. `show <dir>` prints a task in the layout of the template `task-state.md`. A command changes a task in one transaction and adds an event, so parallel commands never lose a change; what is slow (git, `ps`, `gh`) is read before the transaction.

Two private parts sit behind it. `tempo_db.py` is the SQLite backend: WAL mode, `synchronous=FULL`, the schema and its migrations. The store holds a schema `version` and a `min_plugin`, so a migration that only adds leaves older open sessions working. `tempo_import.py` is the one-time import of old files.

**Tables.** `tasks`, `task_items` and `events` hold a task; `agent_runs` what each of its agents used ([below](#agent-runs)); `sessions` and `session_tasks` the Claude sessions that work on it; `procs` its processes; `checkouts`, `repos` and `machines` where it lives; `imports` and `imported_files` what was imported; `leases` the named locks held by a running process; `fleets`, `fleet_ledger`, `worker_usd` and `usage` the fleet's records and the usage readings; `campaigns` and `campaign_nodes` the campaigns, one row per node; `watchers` what each fleet and campaign watcher reported; `waits` the notifier's ledger of each task (what was sent for its wait, the receipts to cancel, a dismissal), `held_events` the fleet events held for a digest and `digests` which digest of a day went out; `claims` the tickets each fleet worker and campaign claimed; `asks` what waits on a person or on the session that runs the work, one row per item with what was sent for it ([dashboard.md](dashboard.md#what-waits-on-you)).

Schema 1 is never edited, and every later migration only adds: a table, a nullable column or an index. `test_db.py` fails when one does more, or when schema 1 changes.

A task is found by its folder. The `.task` file in the folder holds the task's id in the store, so a task whose folder moved is still the same one. A task whose folder is gone keeps its rows; lists leave it out and `db status` counts it.

**Leases.** `tempo_state.lease(name)` holds a named lock as a row with the holder's process id, and a dead holder's lease can be taken. The fleet holds `fleet-slots` and `fleet-watch:all` as leases, the campaign `campaign-watch:all` or `campaign-watch:<ID>` and `campaign-stop:<ID>`. The hold timer of a held question is `hold:<tag>:<seq>`, one per wait, where `<tag>` names the task's folder. `tempo_run.py` holds a heavy slot as `heavy:<i>`, a check slot as `check:<i>`, the turn of the one waiter looking at the load as `admit` and `--lock NAME` as `run:<NAME>`; these are in `$TEMPO_LOCK_DIR/tempo.db` when that is set, else in the machine's store, also under `TEMPO_CACHE`, so an isolated session still shares the machine's slots (a git checkout with `TEMPO_CACHE` has its own, in that folder). A slot or name whose lock file a run of an older version holds counts as taken. One claim or unclaim at a time has a record's `claims:<record>`, and one writer a ticket ledger's `ledger:<tag>`.

**Import.** The first `tempo_state.py`, `tempo_fleet.py` or `tempo_campaign.py` command (not `watch`, not `db status`, `export`, `load`, `use` or `new`) imports the old task, fleet, campaign and notifier files; `db import-files` does it on demand. It waits while a session of an older TEMPO runs, rebuilds every record from the new rows and compares it with its file, saves a Backup (`tempo.db.import-<group>-<YYYYMMDD>-<digest>.tar.gz`, beside the store), and only then deletes the files. A run that was killed is finished by the next command. Hooks, the dashboard, the notifier and the other scripts never import: they print `NOT IMPORTED:` (a scheduled `tick` writes that line to `notify/tick.log`, exits 0 and sends nothing). [safety.md](safety.md#switching-from-0531-or-earlier) lists what is deleted.

**Python.** `tempo_python.py` says which Python may open the store: 3.9 or later with a SQLite that has no WAL-reset bug. A script on another one starts again on a fixed one, recorded in `python.json`; a hook uses only that record. It also refuses the machine's store to a TEMPO that runs from a git checkout, unless `TEMPO_CACHE` or `TEMPO_CHECKOUT_STORE=1` is set.

A task ends as DONE, FAILED, ABORTED or DROPPED. DROPPED is written only by `tempo_state.py drop` (through `tempo_stale.py drop`): the task is given up on, its folder stays until it is archived, and `tempo_state.py wait` refuses it. Its `dropped` field holds `at`, `why`, `by`, the `evidence` and `guards` the scan found, the `followups` it carried and the `children` dropped with it. A `drop` and a `revive` event are added; `revive` (only through `/tempo:resume <task> revive`) clears the field and sets the task RUNNING again.

Key `below`: the unmerged work a task builds on, one `branch`, `head` and `url` per PR (`--below`, which `tempo_base.py pick` and `below` print). Its base is `base_branch` at `base_commit`. `linked`: whether its PR is in one GitHub stack with those below; a campaign names the top PR of a stack only then.

Keys added in 0.44.0: `pr_base` and `draft` (`--base`, `--draft`), `from` (`--from <inv-id>`), `fleet` (the fleet key, copied from `$TEMPO_FLEET` at `init`), and `review_audit` (`result` OK, FAIL or ACCEPTED, `missing`, `unreviewed`, `head`, `at`), written by `reviews --record`. Flows `QA` and `INV` start at QA and INVESTIGATE and may move only to DONE; they refuse `--parent`, `--mode PLAN-ONLY`, `--explain`, `--draft`, `--pr-base` and `--from`, and a QA FAIL prints no LOOP-LIMIT line. A PR entry's `quiet` (`at`, `head`, `notes`, `base_red`) is what the watch found when the PR was green and quiet.

The state key `brief` holds the absolute `brief.md` of a run started with `--brief <path>` (`init --brief`), absent without the flag; `show` prints it in §1 as `Brief:`. The brief check (`tempo_brief.py read`) runs before the claim and on a resume before BUILD, and its output is `brief-check.txt` in the task folder. It reports a `[USER]` decision or conflict as settled, and an `[OPEN]` or unmarked conflict as not settled.

### The review audit's agent check

`reviews` counts a lens as run only when an `agent start` event wrote its raw findings file (its `--output` is `review/<lens>-<round>.md`; an older event that recorded the Agent tool's live output file is read by its `reviewer-<name>` label instead, and `agent start` now refuses such an output for a reviewer) with an agent id found as `~/.claude/projects/*/*/subagents/agent-<id>.meta.json` (`CLAUDE_CONFIG_DIR` moves `~/.claude`; `TEMPO_SUBAGENTS` overrides the `projects` folder), or that an earlier `agent start`, `agent done` or `reviews --record` found there and kept in the state's `agents_seen` (by the id's first word: an older reviewer event's id carries its lens after a space): Claude Code deletes old sessions' metadata, and a review that ran stays counted after that cleanup. When the machine keeps no such metadata at all, it prints `NOTE: AGENTS: UNVERIFIED` and does not fail. Rounds are ordered by the findings files' times, since `rN`, `ciN` and `qaM` rounds share no counter. The head check tolerates rebases: a path counts as unreviewed only when the task's own changed lines for it differ between the reviewed range and the current one, and doc-only paths are left out.

## Agent runs

`agent_runs` has one row per agent of a task: role, stage, lane, model, tokens (input, output, cache read, cache write), start, end and result. They come from the transcripts Claude Code keeps on this machine for each subagent, where one message is repeated once per content block, so `tempo_usage.py` counts usage once per message id. An agent belongs to a task by its `agent start`, or by the task folder its prompt names. `tempo_state.py` looks at each stage move and when a task ends, for about a second (three at the end), and a look that fails never fails the command; what is left, and an agent that still runs (a row with no end), is completed by the next look. The row's result is that of the stage log entry that closed the agent, else `DONE`. The tokens of the session itself are not counted. Rows hold numbers and names, no text of a prompt or reply, and nothing is sent anywhere. A row stays after Claude Code deletes the transcript.

## What a task folder holds

| File | Written by | Holds |
|---|---|---|
| `.task` | `tempo_state.py` | the task's id in the store; the state itself is in the store |
| `task.md` | triage | the Task Card: type, clarity, lane, sources, Done-when steps, questions |
| `prompts/` | `tempo_prompt.py`, orchestrator | each agent's prompt, and the facts they share (`common.json`) |
| `context.md`, `explore/<LENS>.md` | `tempo_search.py`, scouts, orchestrator | files a change could touch, existing code that already does part of it |
| `hypotheses.md`, `repro.md` | investigator, reproducer | bug hypotheses; the failing test and root cause |
| `spec.md`, `explain.md`, `plan.md` | architect, orchestrator | criteria, design, state model; the plain-words explanation; the cross-repo or plan-only plan |
| `wo-NN.md`, `report-NN.md` | architect, builders | Work Orders and their reports |
| `integration.md` | `tempo_integrate.py` | merge result, the runs, and what did not run |
| `base-moves.jsonl`, `stamp-moves.txt` | `tempo_integrate.py`, `tempo_base.py` | each move onto a newer base with the files both sides changed; the moves over which the last QA pass still holds |
| `review/<lens>-rN.md`, `findings-rN.md` | reviewers, `tempo_findings.py` | raw and merged findings per round |
| `review/check-rN.md` | reviewer (lens HIGH-CHECK) | the second look at each HIGH candidate of a round |
| `qa-rN.md`, `qa/` | QA | the QA report per round, evidence |
| `esc-N.md`, `decisions.md` | orchestrator, `tempo_state.py decide` | each stop and its answer; what autopilot accepted |
| `pr.md` | orchestrator | the PR body |
| `lane.md` | orchestrator | the `Lane S → M` or `Lane S kept` line, until Ship copies it into the PR summary |
| `criteria.md` | orchestrator | a `/tempo:qa` task's criteria list (template `qa-criteria.md`) |
| `investigation.md` | investigator | a `/tempo:investigate` task's questions and answers (template `investigation.md`) |
| `procs/` | `tempo_procs.py` | the logs of long-lived processes |

## Agents

| Agent | Role | Mode files |
|---|---|---|
| `agents/triage.md` | Classifies the request (feature, known bug, user-feedback bug), checks clarity, sizes it S, M or L, picks the route, writes the Task Card. | NIL |
| `agents/scout.md` | Explores through one lens (CODE-PATHS, DATA-MODEL, PATTERNS-AND-TESTS, CONSUMED-BEHAVIOUR, CROSS-REPO) and writes only its `explore/` file; several run in parallel. | NIL |
| `agents/investigator.md` | Turns user feedback about a bug into facts, signals and ranked, testable hypotheses (mode HYPOTHESES); answers closed questions about the code with evidence for `/tempo:investigate` (mode QUESTIONS). Has no Edit tool. | `modes/investigator-hypotheses.md`, `modes/investigator-questions.md` |
| `agents/reproducer.md` | Goes from a bug report to its root cause in one run (mode BUG): the hypotheses when the report is user feedback, the failing test, then the cause and the bug's criteria. | `modes/reproducer-bug.md`, `modes/reproducer-reproduce.md`, `modes/reproducer-root-cause.md` |
| `agents/architect.md` | Writes the plan in one run (the Spec and its Work Orders, or stacked slices), writes the cross-repo plan, and amends any of them. | `modes/architect-spec.md`, `modes/architect-handoff.md`, `modes/architect-spec-handoff.md`, `modes/architect-plan.md`, `modes/architect-amend.md` |
| `agents/builder.md` | Builds one Work Order in its own worktree: preflight, stop on anything unclear, test-first build, report; fixes findings. | `modes/builder-preflight.md`, `modes/builder-build.md`, `modes/builder-fix.md` |
| `agents/integrator.md` | Resolves a merge conflict or places a failure when `tempo_integrate.py` hands one over, then runs the script again; does a rebase the script gave up on. | `modes/integrator-merge.md`, `modes/integrator-rebase.md`, `modes/integrator-update.md`, `modes/integrator-start.md` |
| `agents/reviewer.md` | Reviews the diff through one lens, or pre-checks a plan; writes candidate findings only. | `modes/reviewer-diff.md` (CORRECTNESS, SECURITY, SPEC, ORDER), `modes/reviewer-spec-precheck.md`, `modes/reviewer-high-check.md`, `modes/reviewer-repro-change.md`, `modes/reviewer-docs-delivery.md` |
| `agents/qa.md` | Runs the product and checks each criterion at its depth, with evidence; in JOINT mode checks a workspace task's branches together; in STANDALONE mode runs `/tempo:qa` on any PR and sends failures to its author. | `modes/qa-joint.md`, `modes/qa-standalone.md` |

## Skills

| Skill | Role |
|---|---|
| `skills/orchestrator/SKILL.md` | The stage machine every task command runs, under 20,000 characters: short lines for the scripts, the start of a run, the loop on `tempo_next.py`, gates, autopilot and the rules of the session. The whole rules, and the rare cases (workspaces, split tasks, standalone QA, investigations, CI rounds, ledgers and others), are in `skills/orchestrator/references/`, read when they come up. |
| `skills/config/SKILL.md` | The config files, their schema, defaults and starters, and `tempo_config.py`. |
| `skills/triage-rubric/SKILL.md` | The clarity rubric (Target, Outcome, Anchor, Check), task types, lanes and routes. |
| `skills/review-rules/SKILL.md` | Which rules files apply, review depth, and the lenses; a starter `REVIEW.md`. |
| `skills/document-standard/SKILL.md` | The shape every handoff document follows, and `check_doc.py`. |
| `skills/artifact-templates/SKILL.md` | One template per handoff document. |
| `skills/docs/SKILL.md` | The project's docs and ADRs: local and tracked homes, layout, writing rules, `/tempo:docs`, when a task updates them and how it delivers them; `tempo_docs.py`. |
| `skills/distill/SKILL.md` | Saved rules in `.tempo/rules.md`, and clearing finished session folders; `tempo_distill.py`. |

## Scripts

All are Python, standard library only, except `tempo_config.py` (PyYAML, jsonschema).

| Script | Does |
|---|---|
| `orchestrator/scripts/tempo_state.py` | the access to the control state (`show`, `db ...`); the only writer of the task state; claims task ids; workspace tracker; decisions; PRs and follow-ups; `pr <dir> refresh`; the review audit (`reviews`) |
| `orchestrator/scripts/tempo_next.py` | prints the one next action of a task from its stored state; writes nothing |
| `orchestrator/scripts/tempo_flow.py` | the rules behind `tempo_next.py`, with no input or output: the order of precedence, which stages have a rule of their own, and the registry of the rules that left the orchestrator skill |
| `orchestrator/scripts/tempo_flow_gates.py` | the stops: raises a question, answers an open one, the gates on `spec.md` and `plan.md`, and what autopilot accepts |
| `orchestrator/scripts/tempo_ledger.py` | the registry rows of the rules that left the skill when it was cut to short lines; no run imports it, the skill reference tests read it |
| `orchestrator/scripts/tempo_flow_plan.py` | the stage rules from TRIAGE to HANDOFF and of the fast lane |
| `orchestrator/scripts/tempo_flow_build.py` | the stage rules of BUILD and INTEGRATE |
| `orchestrator/scripts/tempo_flow_review.py` | the stage rules of REVIEW and QA, the fast lane's review and criteria included |
| `orchestrator/scripts/tempo_flow_ship.py` | the stage rules of SHIP and CI-WAIT and of the end of a task |
| `orchestrator/scripts/tempo_say.py` | what the stage rules share to word an answer, and the judgements `tempo_state.py judge` takes |
| `orchestrator/scripts/tempo_facts.py` | gathers what the stage rules read from the task folder, git, the events and the config, with the position of each judgement, the times of the integrate report and run, the open stop and the gates with the critical script's verdict; writes nothing |
| `orchestrator/scripts/tempo_replay.py` | compares what the engine would have answered with what past tasks did next, on a copy of a store |
| `orchestrator/scripts/tempo_replay_explained.py` | the mismatches of the replay where the engine is right, each with its class, rule and reason |
| `orchestrator/scripts/tempo_db.py` | the SQLite backend of the store; only `tempo_state.py` and `tempo_import.py` import it |
| `orchestrator/scripts/tempo_import.py` | the one-time import of an older TEMPO's state files, its Backup and the deletion |
| `orchestrator/scripts/tempo_python.py` | which Python may open the store, the start again on a fixed one, and the refusal to a git checkout |
| `orchestrator/scripts/tempo_run.py` | runs one test, build or lint command; prints a summary; waits for load and for a heavy or check slot; stops what it left; joins the same run when it still goes, and reuses a test, typecheck or lint that passed on the same commit |
| `orchestrator/scripts/tempo_procs.py` | starts and tracks long-lived processes, tears a task down, sweeps for leftovers, the list of this machine's tasks |
| `orchestrator/scripts/tempo_stale.py` | finds tasks nobody will resume, drops them with their children, archives and revives them |
| `orchestrator/scripts/tempo_branches.py` | `prune`, `shipped` and `finish`: ends a task's worktrees and branches, remote ones too; `pushed` lists `tempo/` branches on a remote |
| `orchestrator/scripts/tempo_prompt.py` | writes an agent's prompt file from the task's shared facts, with the `Mode file:` lines of its mode, and refuses one that lacks something the role needs |
| `orchestrator/scripts/tempo_spec_slice.py` | copies the Spec's criteria into the Work Orders word for word, each in exactly one order; refuses a file that two orders would change, unless one is built and the other builds on it |
| `orchestrator/scripts/tempo_search.py` | looks up the Task Card's words in the base commit and writes `context.md`: files, tests, importers, siblings, docs, last commits |
| `orchestrator/scripts/tempo_cost.py` | what a plan's expensive criteria cost QA, from this machine's past QA runs or a marked default |
| `orchestrator/scripts/tempo_integrate.py` | the integrate: merges the orders, runs the affected tests, typecheck and lint, compares a failure with the base, writes the report; hands over a conflict or a failure it cannot place; `--kind REBASE` moves the task onto a newer base |
| `orchestrator/scripts/tempo_affected.py` | the one lookup of the tests a change affects, and which command is a whole folder or suite |
| `orchestrator/scripts/tempo_audit.py` | the whole audit after QA, before the PR and before a push: decisions, escalations, QA, repro test, docs, reviews, and the fast lane's limits |
| `orchestrator/scripts/tempo_sensitive.py` | which changed lines delete, open access, hold secrets, touch money, migrate, run commands or kill processes: they owe a security review |
| `orchestrator/scripts/tempo_lane.py` | whether a change still fits the fast lane, read from the diff: size, sensitive code, dependencies, CI, screens, concurrency |
| `orchestrator/scripts/tempo_criteria.py` | checks the criteria a test or one command proves, and writes the QA report; names those left for the QA agent |
| `orchestrator/scripts/tempo_findings.py` | `merge`: one findings file from the reviewers' candidates, with owners, and what comes next (PASS, FIX or PLAN) |
| `orchestrator/scripts/tempo_brief.py` | the exact half of `/tempo:brief`: makes the brief folder, copies evidence and refuses secrets, checks the brief, composes the command that starts a run on it; `read` is the brief check of a run started with `--brief`: it prints what is settled and which facts to read again |
| `orchestrator/scripts/tempo_base.py` | fetches the base and fast-forwards the local branch, or stops; `moved` lists the files a task and its new base both changed; `carry` keeps a QA pass over a base update; `pick` finds the base of a task that needs unmerged work, `below` says whether that work moved, `link` puts the PRs into one GitHub stack; its `out_of_line` finds the ended tasks whose PR lacks the last push of the PR below it, for the waiting list |
| `orchestrator/scripts/tempo_baseline.py` | which tests and checks already fail on the base commit; reads the failing names from a log |
| `orchestrator/scripts/tempo_ci.py` | CI-WAIT: watches a PR until it is green and quiet, keeps which checks are red on the base (`.tempo/baselines/base-red.json`, shared by the repo's tasks), collects what a red check says, reads approvals, settles several PRs; `snapshot` takes one read-only look at each PR |
| `orchestrator/scripts/tempo_stack.py` | GitHub stacks of pull requests: `check` says whether a repo can use them, `status` shows a PR's stack, `link` puts PRs into one, `merge` merges a PR and the open ones below it, only when a person says merge; `tempo_base.py link` calls `link` |
| `orchestrator/scripts/tempo_evidence.py` | posts the QA report a push rests on as a PR comment, screenshots attached through gh; `render --standalone` for a `/tempo:qa` report |
| `orchestrator/scripts/tempo_report.py` | collects a run's context and files a TEMPO issue |
| `orchestrator/scripts/tempo_notify.py` | the notifier: `wait` starts its `alert`; a scheduler runs `tick` (reminders, quiet hours, the daily digest, one per Slack destination and one Pushover digest for the machine); `relay` alerts a held worker question at once, `hold` is the timer that alerts it when the hold ends; `test`, `list`, `dismiss`, `preview`, and `install`, `uninstall`, `status` for the scheduler |
| `orchestrator/scripts/tempo_notify_channels.py` | the channels the notifier sends through: Pushover, Slack (webhook or bot), the desktop banner; redacts secrets from what it prints |
| `orchestrator/scripts/tempo_notify_install.py` | installs, removes and reports the scheduled `tick` (launchd, systemd, cron or schtasks), and tests `gh` and the ticket tool from the job itself |
| `orchestrator/scripts/tempo_land.py` | after a merge, with no session: moves the ticket, applies the staged local docs, ends a task an older version left waiting, removes its worktrees and branches; run by `tick` and `/tempo:cleanup` |
| `orchestrator/scripts/tempo_ticket.py` | the ticket ledger, and which cards the tracker sync may move |
| `orchestrator/scripts/tempo_asks.py` | the rows behind the waiting list: brings them in line, stores a session's own questions and open permission prompts, checks the recorded PRs, and decides whose word a question needs |
| `orchestrator/scripts/tempo_dash.py` | the dashboard's local, read-only server; serves `dashboard.html`, `/api/tasks` and `/api/prs`; `list`, `prs` and `waiting` (the waiting list) in the terminal |
| `orchestrator/scripts/tempo_inv.py` | `find` lists a ticket's investigations; `check` says which answers are stale at a run's head. Writes nothing |
| `orchestrator/scripts/tempo_fleet.py` | the fleet: starts, supervises, answers, resumes and stops worker sessions through hc, tmux or headless `claude -p` ([fleet.md](fleet.md#inside)) |
| `orchestrator/scripts/tempo_campaign.py` | the campaign: checks a plan, and its supervisor starts each node through the fleet when its edges are met and the machine has room; status, watcher, replan, retry, skip ([campaign.md](campaign.md#inside)) |
| `orchestrator/scripts/tempo_machine.py` | the machine reading and the hold rule shared by the campaign's admission and the fleet's new workers ([fleet.md](fleet.md#a-busy-machine)) |
| `orchestrator/scripts/tempo_usage.py` | the account's plan usage: fleet workers run `tempo_usage.py record` as their status line, which keeps the 5-hour and 7-day `rate_limits` in the store; headless runs' rate-limit events go there too; the campaign reads them ([campaign.md](campaign.md#stops-resumes-and-usage-limits)). `runs` reads the agents' transcripts and prints what each task used |
| `orchestrator/scripts/tempo_os.py` | the calls that differ between macOS, Linux and native Windows |
| `config/scripts/tempo_config.py` | checks, merges and renders the config: names, commands, bars, targets, QA surfaces, setup, docs, tickets, sync |
| `document-standard/scripts/check_doc.py` | the structure check of handoff documents |
| `docs/scripts/tempo_docs.py` | stale, gone and broken docs (and which a task caused), moves, ADR numbers and index, the docs stamp and acks, a delivery's edits (`deliver`), a local home's staged docs and their apply at the merge |
| `distill/scripts/tempo_distill.py` | `.tempo/rules.md` (`rules edit N` rewrites one in place), each session's corrections and `## Learned` lines, and which session folders may be archived or deleted |

## Layout

```
.claude-plugin/plugin.json   manifest (listed in the repo root's marketplace.json)
commands/                    one file per /tempo: command (docs/commands.md)
agents/                      one file per agent (above)
modes/                       one file per agent mode (above)
hooks/                       guard_bash.py (the one Bash hook; runs guard_spawn.py and guard_push.py), guard_write.py, check_update.py, reorient.py, prompt_list.py, ask_prompt.py, hooks.json (docs/safety.md)
hooks/panel/                 the TEMPO panel mod: register.tsx, logic.ts and their tests (docs/dashboard.md)
types/index.d.ts             the mod API types, named by plugin.json `types`
skills/                      the skills above, with their scripts, templates and schema; orchestrator/references/ holds its rules
tests/                       one test file per script or hook (test_run.py also covers guard_spawn.py, tempo_base.py and tempo_baseline.py; test_reorient.py covers check_update.py), plus checks on the agent files and these docs
docs/                        these pages; docs/assets/ holds the diagrams
CHANGELOG.md                 what changed in each version
```

## Tests

Run them as [install.md](install.md#run-the-tests) says. Most scripts and hooks have their own test file; `test_run.py` also covers `guard_spawn.py`, `tempo_base.py` and `tempo_baseline.py`, and `test_reorient.py` covers `check_update.py` beside `reorient.py` (`test_state.py`, `test_run.py`, `test_procs.py`, `test_config.py`, `test_dash.py`, `test_ci.py`, `test_branches.py`, `test_evidence.py`, `test_report.py`, `test_ticket.py`, `test_docs.py`, `test_distill.py`, `test_check_doc.py`, `test_os.py`, `test_guard_push.py`, `test_guard_write.py`, `test_inv.py`, `test_brief.py`, `test_fleet.py`, `test_campaign.py`, `test_reorient.py`); `test_campaign.py` and `test_fleet.py` also cover `tempo_usage.py`. The store has `test_db.py`, `test_store.py`, `test_import.py`, `test_python.py`, `test_store_guard.py` and `test_guard_spawn_store.py`; `test_guard_bash.py` covers the one Bash hook and the `GUARDS OFF:` line. A test seeds task state through `state_seed.py`, which calls the access functions, and writes no control file by hand except to test the import or a broken file; `state_fixture.py` builds a scratch store, with old files when asked. `test_panel.py` runs `claude plugin validate plugins/tempo` and `claude plugin test plugins/tempo` (the panel's TypeScript tests) when the claude CLI is installed. `test_agents.py` checks rules every agent file shares. `test_docs_reference.py` checks that every command has a row in [commands.md](commands.md) and every agent, skill and Mode file a row on this page.

## Why the document standard is plain

Up to 0.5.0 every handoff followed an aviation-style standard (numbered paragraphs, definitions, amendment logs, a readback pass). Measured on real runs it cost about a quarter of all handoff text and caught almost nothing, so 0.6.0 kept the parts that worked: fixed sections, tags, concrete paths and commands, PASS/FAIL lines, and the Spec state model. The [CHANGELOG](../CHANGELOG.md) has the numbers.

## Open questions to measure

- Whether MISSING-SOURCE stops for things you would rather TEMPO stand in for, and whether the `decide` text check refuses real decisions; both show in a run's `esc-*.md` files and stderr.
- Whether slugs read well as branch names, and whether outward text still names a local id: `git log --all | grep -E 'T-[0-9]+'` finds leftovers.
- How often a fixup cannot be folded because a later commit touches the same lines.
- How often reviewers tag a finding STATE, and whether one introduced blocking finding is the right point to go back to the plan.
- Stage log minutes for parallel builders: each log starts the next stage clock, so read per-order minutes in `<state> show <dir>` §5 for build time.
- A plan-only run of a task that splits into slices has not run yet.
