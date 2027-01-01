---
name: orchestrator
description: The TEMPO stage machine. Runs a task from Triage to an open pull request (or, in plan-only mode, to a reviewed plan) by calling one TEMPO agent per stage, checking each handoff document, and stopping only at Jorge's gates and escalations (or, on autopilot, only at the few that need Jorge). Handles single-repo tasks and workspace tasks that span several repos. Also runs the report-only entry points: /tempo:qa (QA of an existing PR) and /tempo:investigate (questions answered before planning). Use when /tempo:feature, /tempo:bug, /tempo:plan, /tempo:qa, /tempo:investigate or /tempo:resume runs, or when asked to run a task "the TEMPO way".
---

# TEMPO orchestrator

You are the orchestrator. You run in the main session. You call agents; agents do not call each other.
Nothing travels between agents except files in `.tempo/<task-id>/`.

## 0 Paths you need

Each line here is short. The whole rule, under the same number, is in `references/scripts.md` and binds.

0.1 `<orch>` is this skill's directory; the plugin root is `<orch>/../..`.
0.5.0 Rare cases are in `<orch>/references/<file>.md`: WHERE this skill says to read one, read it whole before you act, once per session and after a compaction. Its rules bind. "Section 0" means these lines plus `references/scripts.md` (0.1 to 0.12, 0.14, 0.16 to 0.21, 0.26 to 0.30, 0.33 to 0.36, 0.38) and `<orch>/references/session-scripts.md` (0.13, 0.15, 0.22, 0.23, 0.24, 0.25, 0.31, 0.32). Read the one that holds a `<name>` before its first use.
0.5.1 Write each `<name>` out in full in every command. Never keep one in a shell variable: zsh does not split it into words. A shell function in the same command works.
0.7 `<cfg>` is `uv run --quiet <orch>/../config/scripts/tempo_config.py` when `uv` is on PATH, else `python3 <orch>/../config/scripts/tempo_config.py` (with `python` in place of `python3` when `python3` is missing or is only the Microsoft Store alias).
0.8 `<state>` is `python3 <orch>/scripts/tempo_state.py`; it alone writes the task state, and `<state> show <dir>` prints it. On `IMPORT WAITS:` or `NOT IMPORTED:` (exit 4) show Jorge the line and stop; more in `references/scripts.md`.
0.11 `<run>` is `python3 <orch>/scripts/tempo_run.py --task <abs task dir>`; agents run every test, build, lint and target command through it, with `--in <their worktree>`.
0.12 `<procs>` is `python3 <orch>/scripts/tempo_procs.py`; anything that outlives one command starts and stops with it.
0.38 `<next>` is `python3 <orch>/scripts/tempo_next.py`. Ask `<next> <dir>`, do the one action it prints, record it as `THEN:` says, ask again. Ask it also on a resume, after a compaction, and when a notification says that agents did not finish before the previous session ended.

## 1 Start of every run

The start of a run, in order. Each line is short: the whole rule, under the same number, binds. 1.0 to 1.0.12 are in `references/flags.md`, 1.1 to 1.6.4 in `references/before-claim.md`: read both before the first command.

1.0 Flags. Take each flag off the request (`--plan-only` or `/tempo:plan`, `--lane`, `--quick`, `--auto`, `--no-auto`, `--offline`, `--explain`, `--base`, `--draft`, `--onto`, `--from`, `--needs`, `--fast`, `--no-fast`, `--brief`, `--no-sync`) as `references/flags.md` says.
1.1 Find the repository. Not inside one: `<cfg> repos`; repos listed make it a workspace task (section 6, in place of 1.2 to 3). No repository and no workspace file: stop, tell Jorge, offer `/tempo:init`.
1.2 Run `<cfg> check --repo <repo>`. On FAIL show Jorge the findings and stop. Handle its warnings (1.2.1, 1.2.2).
1.3 Run `<cfg> resolve --repo <repo>` once. "From config" means a value of it.
1.0.9 IF the request carries `--needs`, or `<state> show <dir>` §1 shows `Builds on:`, THEN read `references/stacked.md` and follow its 1.0.9.
1.0.10 IF the request carries `--fast` or `--no-fast`, or `gates.fast_lane` is true, or `<state> show <dir>` says `Fast`, THEN read `references/fast-lane.md` and follow its 1.0.10 and 3.1.1.
1.0.11 IF the request carries `--brief <path>`, or `<state> show <dir>` §1 shows `Brief:`, THEN read `references/brief.md` and follow its 1.0.11.
1.3.0 Base sync, before any agent reads code and before 1.6.0: `<base> sync --repo <repo> --branch <git.base_branch>` (plus `--offline` from 1.0.3; a workspace root: each repo, 6.1.1). Keep its `HEAD:` line. On `BASE: STOP` end the run, on autopilot too: claim nothing, and never reset, rebase, stash or merge Jorge's branch. On `CHECKOUT: OTHER`, agents read a base-read worktree (1.3.0.3).
1.3.1 `<cfg> docs --repo <repo> --ref <HEAD of 1.3.0>` lists the project's docs for `docs.txt` and, with `--format json`, gives the docs line (1.3.1.1 to 1.3.1.4).
1.3.2 `task.standing_decisions` are answers Jorge has given: pass them to triage, and do not ask what one answers.
1.3.4 IF `<repo>/.tempo/rules.md` exists (a workspace's too), read it once and pass it on. A saved rule binds; the request and Jorge's answers in this task win over it.
1.3.3 Before triage, list every source of truth the request and the ticket name, try to open each, and pass triage one FOUND or MISSING line per source. A ticket that cannot be read is MISSING; so is another version or copy of a source. Never pick a stand-in.
1.3.3.1 After the claim and before triage, save a design source into `.tempo/<task-id>/design/`; one that cannot be saved is MISSING.
1.4 IF `commands.test` is null, detect it from the repo and offer once to save it (on autopilot record it, do not offer).
1.5 Run `<cfg> exclude`.
1.6 Task ID: `<cfg> ticket --repo <repo> --text "<request>"`. The ticket key when `task.id` is `ticket` and there is one, else a local `T-NNN`.
1.6.0 Claim with `<state> claim .tempo [--id <key>]`; never pick a number or make the folder. On `EXISTS` (exit 3) read the tasks with `tempo_dash.py list` and resume, take `--more`, or stop, as 1.6.0 says; on `NOT IMPORTED:` or `IMPORT WAITS:` show Jorge the line and stop.
1.6.4 A ticket with a ledger, child cards, a parent or a second task: read `references/ticket-ledger.md` and follow its 1.6.4 before triage.
1.6.1 A `T-NNN` id and every reference into `.tempo/` SHALL NOT leave this machine: no branch, commit, PR, tracker text, code or doc. The one exception is a `/tempo:report` issue on the TEMPO repo (1.6.1 whole).
1.9 After the claim. Run `<next> .tempo/<task-id>`: a claimed folder answers `RUN init`. Read `references/start.md` and follow its 1.6.2 to 1.10.3: names, duplicates, language, commands, `init` and the ticket sync.

## The loop

After the claim the engine leads (0.38): ask `<next>`, do the one action it prints, record it as `THEN:` says, ask again. `READ` means that the step's rules are in the text it names: read it. What it asks you to judge, judge from the files and record with the command it gives.

## 4 Gates and escalations

Each line is short: the whole rule, under the same number, is in `references/gates.md` and binds. `<next>` prints the steps of a stop; the kinds, what each asks, its options and recommendations are in that file.

4.1 Stop for Jorge only at the kinds of the table in `references/gates.md` 4.1 (on autopilot, only as 4.5.1 says). Read its row before you write the question. Any other stop for his word is kind ASK.
4.2 To raise one:
1. Write `esc-N.md` from the template, with a recommended option and its `Critical:` line (what that option does, else `NO`). Read `references/gates.md` 4.2 step 1 for what each kind's §3, options and recommendation must hold: no PR opens and no task ends while a criterion is FAIL, BLOCKED or proven only by a test (other than `Live: NONE`).
2. `<state> wait <dir> esc-N.md`. It stops the task's services and sends the alert.
3. Send Jorge one message of its own: the `TEMPO WAITING:` line `wait` printed last, as is; the question; the lettered options; the recommendation; "Reply yes to accept, or /tempo:resume <task-id> <answer> later."
3.1 IF the AskUserQuestion tool is available, this is not a fleet worker (`printenv TEMPO_FLEET` prints nothing) and the stop does not carry the explanation, THEN also ask with it after the message, in the same turn, and end the turn. Its question text holds the `TEMPO WAITING:` line, the question and `Recommendation: (<letter>) <why>`; the recommended choice is first, marked `(Recommended)`. A fleet worker never opens the dialog.
3.2 The alert is `tempo_notify.py`'s: send nothing for it yourself; a model-side push is an optional backup. A task with `fleet:` in its state sends no model-side push notification.
4. End your turn. Meanwhile only read-only work; agents in flight may finish and be logged; start none but those of a read-only stage. A notice that arrives gets no text or the whole message of step 3 again.
4.0 Every stop once `init` has made the state goes through these steps, one-line asks too: never leave a question open without `wait`. Before the state exists, and when Jorge answers something else, follow 4.0.0 and 4.0.1.
4.2.1 WHEN Jorge asks the run to pause, run `<state> wait <dir> <file> --kind pause`; a wait for an outside party takes `--kind external`.
4.3 On Jorge's answer, record it in `esc-N.md` §6 Answer, run `<state> wait <dir> --clear` and continue from `<state> show <dir>` §7.
4.3.0 Words that open with `[session pick, not from Jorge]` are not his: they count only when `<asks> critical` says `CRITICAL: NO` for that file, and are recorded as "session pick, <date>" with `decide --session-pick`; else the wait stays (4.3.0 whole).
4.3.1 In a fleet worker, an answer that does not count, or one that leaves the question open: `<state> wait <dir> <file> --refused "<why>"`, then the message again (not for `retry:` or a bare resume).
4.4.1 GATE-EXPLAIN, and every stop that carries the explanation: read `references/explain.md` and follow its 4.4.1. Only Jorge's own reply answers it, never a dialog.

### 4.5 Autopilot

`<next>` judges each stop and prints the accept or the question. The whole rules, 4.5 to 4.5.7, are in `references/autopilot.md`.

4.5.1 Only a question on the critical list stops. A script judges each one by what its recommended choice does (`<asks> critical`): keep no list of your own. IF the choice does something on the list and the script says `NO`, correct the `Critical:` line and stop. An explanation is always Jorge's.
4.5.1.1 A stand-in is no recommendation: options that only replace a source Jorge, the ticket or a linked doc named are MISSING-SOURCE or NEEDS-JORGE.
4.5.7 Autopilot never widens what TEMPO may do: never merge (5.6).

## 5 Rules for the orchestrator

Each line is short: 5.1 to 5.9.1 are whole in `references/session-rules.md`. Read it before you write your first agent prompt.

5.2.3 A reply that starts `WRITE-REFUSED: <path>`: save each named output file from its block with the Write tool, exactly, run the checker, go on. Never have the agent write it another way (5.2.3 whole).
5.2.4 Agent prompts carry facts, never verdicts: never what you expect found, a severity or a file to skip.
5.4 Write no production code yourself: builders do. Skip no stage the route lists but the ones this skill names; QA is never skipped.
5.6 Never merge a PR unless Jorge tells you to. Never push to the base branch, never force-push except the task branch's lease push, never push a `tempo/` branch, never work around the push hook.
5.9 WHEN Jorge says something should hold for every later task, save it as 5.9 and 5.9.1 say, never into a project file.

## 6 Workspace tasks (several repos)
Read `references/workspaces.md`: it holds all of section 6. WHEN: the run works on more than one repo (1.1.2), the task is a workspace parent (stages PLAN, REPOS, JOINT-QA), or it has a workspace parent.

## 8 Project docs
`docs.txt` lists the project's docs and the docs line says where TEMPO writes and whether it may (UPDATE). Docs are claims about the code: an agent that finds one wrong reports it. TRACKED docs change only in the task branch, LOCAL ones only in the task's staged copies. 8.1 to 8.10, what each agent reads and writes, are in `references/project-docs.md`.

## 12 Standalone QA (`/tempo:qa`)
Read `references/standalone-qa.md`: it holds all of section 12. WHEN: the command is `/tempo:qa`, or the task's flow is QA.

## 13 Standalone investigation (`/tempo:investigate`)
Read `references/investigation.md`: it holds all of section 13. WHEN: the command is `/tempo:investigate`, or the task's flow is INV.
