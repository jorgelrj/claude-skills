# TEMPO engine design

The design of the TEMPO engine (the plan's part 4: N22, N23, N24, N25, and #397, called `brief-source` here), and what a main session costs before it. N22, N23, N24, N25 and `brief-source` are built. `docs/tempo-v2-plan.md` is older input on the same idea and is not followed.

## 1 Goal and limits

- Goal: `tempo_next.py <task-dir>` reads the stored state of a task and prints the one next action, so the main session no longer has to remember and follow the orchestrator skill (214,026 characters in `plugins/tempo/skills/orchestrator/SKILL.md`). The rules it applies are in a second new module, `tempo_flow.py`. Both go in `plugins/tempo/skills/orchestrator/scripts/`.
- The model keeps the judgement: rulings on findings, wording, scope and talking to the user.
- Target: the skill that is always loaded is under 20,000 characters, so it survives a compaction.
- Expected gains: fewer skipped or misordered steps, the same next step after a resume or a compaction, and a smaller prompt. None of them is measured. No gain in time, money or tokens is claimed.
- The measurement in section 2 is a baseline. It does not gate the later pieces.
- Not in scope of this document's task: any script, any change to the plugin, a version bump or a release.

## 2 What a main session costs today

The main session's share is the main session's tokens over the main session's plus its subagents' tokens, for one task. Tokens are input, output, cache read and cache write summed. "Today" is what the records on one machine show before 2026-12-30 00:00 UTC.

"Median (middle half)" is the median of the per-task shares, with the first and third quartile. "Pooled" is the sum over all tasks of the set.

| Lane | Set | Tasks | Main share, median (middle half) | Pooled, all tokens | Pooled, input | Pooled, output | Pooled, cache read | Pooled, cache write |
|---|---|---|---|---|---|---|---|---|
| S | reached SHIP | 171 | 73.8% (64.5% to 77.8%) | 67.5% | 41.0% | 31.8% | 69.3% | 26.6% |
| S | all | 177 | 73.9% (64.6% to 79.5%) | 67.6% | 41.2% | 31.9% | 69.4% | 27.1% |
| S | reached SHIP on 0.55.0 or later | 0 | no data | no data | no data | no data | no data | no data |
| M | reached SHIP | 140 | 58.4% (51.8% to 68.0%) | 53.9% | 32.7% | 20.8% | 55.8% | 15.4% |
| M | all | 145 | 58.2% (51.0% to 67.8%) | 52.9% | 32.6% | 20.4% | 54.8% | 15.1% |
| M | reached SHIP on 0.55.0 or later | 0 | no data | no data | no data | no data | no data | no data |
| L | reached SHIP | 183 | 51.9% (45.1% to 59.4%) | 48.4% | 27.7% | 17.0% | 50.0% | 12.4% |
| L | all | 191 | 52.0% (45.0% to 59.5%) | 48.4% | 27.7% | 17.0% | 49.9% | 12.4% |
| L | reached SHIP on 0.55.0 or later | 0 | no data | no data | no data | no data | no data | no data |
| no lane | reached SHIP | 56 | 62.9% (51.6% to 78.4%) | 58.6% | 38.6% | 22.5% | 60.7% | 16.1% |
| no lane | all | 83 | 72.3% (53.2% to 95.4%) | 57.8% | 37.5% | 22.9% | 59.7% | 18.2% |
| no lane | reached SHIP on 0.55.0 or later | 0 | no data | no data | no data | no data | no data | no data |

| Records | Value |
|---|---|
| Sessions found | 1150 |
| Sessions counted for a task | 644 |
| Sessions left out: more than one task | 6 |
| Sessions left out: no state script command | 405 |
| Sessions left out: nothing before the cut-off | 13 |
| Sessions left out: state script commands, but no task folder read from them | 82 |
| State calls read | 40595 |
| State calls not read: the folder was in a variable | 134 |
| Tasks counted | 596 |
| Tasks left out: named only in sessions that are left out | 11 |
| Tasks left out: no tokens of their own | 0 |
| Counted tasks with no lane | 83 |
| Counted tasks with no TEMPO version read | 29 |
| Counted tasks wholly on 0.55.0 or later | 0 |
| Date range of counted messages | 2026-11-26 to 2026-12-29 |
| TEMPO versions seen | 0.28.0, 0.30.0, 0.32.0, 0.36.0, 0.36.15, 0.36.18, 0.36.19, 0.36.20, 0.37.0, 0.38.0, 0.39.0, 0.39.1, 0.40.0, 0.41.0, 0.42.0, 0.42.1, 0.42.2, 0.43.1, 0.44.0, 0.45.0, 0.46.1, 0.46.3, 0.47.0, 0.48.0, 0.49.0, 0.50.0, 0.51.0, 0.52.0, 0.53.0, 0.53.1 |

### Method

- Records: the session transcripts in an archive of 2026-12-23 and under the Claude Code config folders, the longer copy where one relative path is in both, and a copy of the TEMPO store.
- Each message id counts once over all files, the earliest session first, because a resumed session repeats its history. Where one message has several lines, the largest value of each token field counts.
- Subagent tokens are the lines of `subagents/**/agent-*.jsonl` (workflow and compaction agents too) and the sidechain lines of a main transcript.
- A session's task is the task folder given to a `tempo_state.py` `init`, `set`, `log`, `bump`, `agent`, `wait` or `wo` call in its own shell commands, with a slice suffix removed. The folder, and the script, may be given through a variable or a shell function that the same command defines. A session counts only when it has exactly one task. A task is one folder id in one project folder.
- Lane: the last `--lane` of the task's state calls, else the lane of its agent runs in the store, else `no lane`.
- Reached SHIP: a state call records a PR, logs SHIP, or moves the task to SHIP, CI-WAIT or DONE. A work order marked DONE does not count.
- TEMPO version: read from the plugin paths of the scripts and skill files the main session ran. "On 0.55.0 or later" means that every version read for the task is at least 0.55.0.

### Limits

- A session that only read a task is missed.
- A folder in a variable is read only when the same command assigns it. One set by an earlier command, a loop, a function argument or a command's output is missed (the two "State calls" rows).
- Without reading variables (a second run with `--no-fill`, not part of the tables), about half of the state calls are missed. The pooled share of all tokens for the tasks that reached SHIP is then 66.2% (S), 54.5% (M) and 49.0% (L), against 67.5%, 53.9% and 48.4% above; those sets hold 68, 64 and 75 tasks against 171, 140 and 183; and 284 tasks have no lane against 83.
- Talk before the first state call counts as main session.
- Subagents of a left-out session are left out with it.
- Most of the summed tokens are cache reads, so the share of all tokens is close to the share of cache reads. The main session's share of output and cache write tokens is much smaller. A token share is not a cost share.
- No counted task ran wholly on TEMPO 0.55.0 or later, so these figures say nothing about that flow.
- One machine's records. A store lane exists only for a task the store still holds.

## 3 What tempo_next.py prints

`tempo_next.py <task-dir> [--json]` is read-only: it changes no state and writes no event. It does not register the session, import old files or refresh anything. So a second run, or a run after a killed session, prints the same, as long as nothing else changed.

Output, one line each:

- `TASK:` the task id and folder.
- `STAGE:` the stored stage.
- `ACTION:` the kind, then a short code. Exactly one per run.
- `DO:` the full command, or the section of the skill to read. One `AGENT` action may list a whole parallel wave, one `DO:` line per agent.
- `THEN:` the state command that records the result.
- `WHY:` the rule and the facts that led here.

`--json` prints the same fields as keys. In the examples `<orch>` is the orchestrator skill's folder and `<dir>` the task folder; the script prints absolute paths.

| Kind | The main session does |
|---|---|
| RUN | runs the command in `DO:`, or writes the document it names (a document the session writes itself) |
| AGENT | starts the agent or agents in `DO:` |
| ASK | puts the stored question to the user and ends the turn |
| WAIT | starts nothing; waits for what `DO:` names |
| JUDGE | picks one of the named choices and records it |
| READ | reads what it names and follows it: a stage not yet moved, or `READ unplaced`, a moved stage with a fact it cannot read, which names the fact and quotes the stored Next action |
| DONE | says how the task ended and stops |

| Exit | Meaning |
|---|---|
| 0 | an action was printed |
| 1 | no task in the folder |
| 2 | the state cannot be read (the store is busy or broken, or old files wait for import); the line says which |

One example per kind. `AGENT` and `JUDGE` are what a stage with a rule prints; a stage with none answers `READ`. A stop answers `ASK`, or on autopilot `RUN stop-file` (write the question, then ask again), `RUN accept-stop` or `RUN accept-gate` (the `decide` commands). Before the gate of `plan.md`, `RUN explain` or `RUN plan-done` can answer.

```
TASK: <id>  <dir>
STAGE: NIL
ACTION: RUN init
DO: python3 <orch>/scripts/tempo_state.py init <dir> --task <id> --flow <FEATURE|BUG> --mode <FULL|PLAN-ONLY> --title '<request, one line>' --base-branch <base branch> --base-commit <the HEAD line of the base sync> --task-branch <task branch> --review-limit <limits.review_rounds> --review-extensions <limits.review_extensions> --qa-limit <limits.qa_rounds>
THEN: the command records itself; then do 1.9.1 and 1.9.2 of references/start.md
WHY: the folder is claimed and holds no state. Take the flags from the request.
```

```
TASK: <id>  <dir>
STAGE: REVIEW
ACTION: AGENT review-round
DO: python3 <orch>/scripts/tempo_prompt.py make <dir> --role reviewer ... then start it (correctness)
DO: python3 <orch>/scripts/tempo_prompt.py make <dir> --role reviewer ... then start it (spec)
THEN: python3 <orch>/scripts/tempo_state.py agent <dir> start <label>=<agent id> <label>=<agent id>
WHY: round 1 is counted and no reviewer has started; lane M owes correctness and spec.
```

```
TASK: <id>  <dir>
STAGE: SPEC
ACTION: ASK waiting
DO: python3 <orch>/scripts/tempo_state.py wait <dir>
DO: the question is in <dir>/esc-1.md: send Jorge one message of its own: the TEMPO WAITING: line that wait printed, then the question, the options and the recommendation
THEN: record the answer in <dir>/esc-1.md §6 Answer, then python3 <orch>/scripts/tempo_state.py wait <dir> --clear
WHY: the task waits on the user.
```

```
TASK: <id>  <dir>
STAGE: BUILD
ACTION: WAIT agents
DO: wait for the replies of the agents listed. After a session restart, message each by its id, or start it again from its prompt file.
THEN: python3 <orch>/scripts/tempo_state.py wo <dir> <order> --status DONE, for each report
WHY: two agents are in flight.
```

```
TASK: <id>  <dir>
STAGE: REVIEW
ACTION: JUDGE set-aside
DO: rule on the SET ASIDE line quoted below. Choices: keep, undo
THEN: python3 <orch>/scripts/tempo_state.py judge <dir> set-aside:<finding> <keep|undo> --why "<reason>"
WHY: every SET ASIDE line is ruled before QA starts.
```

```
TASK: <id>  <dir>
STAGE: JOINT-QA
ACTION: READ section
DO: read <orch>/SKILL.md §6.7 and §4, <orch>/references/after-stage.md, <orch>/references/workspaces.md, then go on from the stored Next action: "JOINT-QA round 1"
THEN: as the section says (python3 <orch>/scripts/tempo_state.py log ... --to <next stage> --next "<step>")
WHY: the engine has no rule for stage JOINT-QA yet.
```

```
TASK: <id>  <dir>
STAGE: DONE
ACTION: DONE done
DO: nothing. A later change is a new session: /tempo:feature --onto <id> <change>
THEN: NIL
WHY: the status is DONE.
```

## 4 How tempo_flow.py decides

- `tempo_flow.py` holds `next_action(state, facts)`. It does no input or output, so each rule has a unit test with a made-up state. The rules of TRIAGE to HANDOFF and of the fast lane are in `tempo_flow_plan.py`, those of BUILD and INTEGRATE in `tempo_flow_build.py`, those of REVIEW and QA in `tempo_flow_review.py`, those of SHIP, CI-WAIT and the end of a task in `tempo_flow_ship.py`, and the stops in `tempo_flow_gates.py`, pure too; `tempo_facts.py` gathers what they read, the events and the config among it.
- `tempo_next.py` gathers the facts, all read-only: the state (`tempo_state.read_stored`, and `read_by_marker` for a moved folder), whether the folder is claimed, the artifacts in the task folder, and git refs (`rev-parse`, `diff-tree`, `merge-base`, with optional locks off). It writes nothing.

Order of precedence. The first that holds answers:

1. The status is ended (DONE, FAILED, ABORTED, DROPPED): `DONE`, with the status in lower case as the code. A FAILED or ABORTED task names `/tempo:resume` as the way back. One exception: a DONE task with a ready follow-up answers `READ followup`.
2. Paused: `WAIT paused`.
3. Waiting on the user (status WAITING-ON-JORGE): `ASK`, with the stored file. One exception, as `commands/resume.md` step 4.2 makes it: a CI-WAIT task that TEMPO 0.54.0 or older left waiting on `pr.md` has no question open. The engine clears nothing itself; it answers `RUN wait-clear`, with `tempo_state.py wait <dir> --clear` as the command and watching the PR as the next step. For a question the answer also gives the form of the message, and on autopilot the `tempo_asks.py critical <file>` command and what `CRITICAL: NO` allows, unless only the user may answer it (a pending explanation, a flow QA or INV, a PLAN-ONLY plan).
4. An Open stop: the `esc-N.md` with the highest N that no `wait` and no `decide --from` names and whose §6 Answer is empty, cannot be read or starts with `Autopilot: accepted`. Off autopilot: `ASK stop`. On autopilot: `RUN accept-stop`, with one `decide` per open question of the file, when the critical script finds nothing, else `ASK stop` naming the code. A kind that is always asked, and one whose kind or verdict cannot be read, is `ASK stop`; a fact that could not be read is `READ unplaced`. It comes before the agents, because agents in flight may finish while a question is open.
5. Agents in flight: the stage rule is asked first for any step the skill allows beside a running agent, whatever its kind, and that step is the answer. `WAIT agents` is the answer only when there is none. An unmoved stage has no rule to ask: it answers `WAIT agents` with its sections. Known cases: the next order of a serial chain beside an order check (3.8 step 8); the preflights of later waves as places free up, and a blocked preflight while a wave builds (3.8 steps 4, 4.1 and 7); the integrator on `INTEGRATE: AGENT` while the reviewers run (3.9.1 step 3); QA while an integrator still runs (3.9.1 step 4); the set-aside rulings and the stop of a void QA (3.9.1 step 5).
6. With no agent in flight, the gate of `plan.md`: a task at PLANNED, or a workspace task at PLAN with a plan. It is answered like the gate of `spec.md`, which the stage rule of SPEC raises: `RUN accept-gate` on autopilot with one `decide` per open D-n (one for the document when none is open), else `ASK gate-spec` or `ASK gate-plan`. A user's answer settles a gate; autopilot's accept settles it once no open D-n is left uncovered. While the gate of `plan.md` is due, two answers can come before its question: `RUN explain` when the explanation is on and `explain.md` is not written, then `RUN plan-done`, which moves a PLAN-ONLY workspace task from PLAN to PLANNED. A pending explanation is carried by the gate of `spec.md` and of `plan.md` in every mode.
7. A pending explanation that is due: the stored `explain` is on and the task is about to leave the last stage before anything is built.
8. The stage rule.

A judgement. Where the rules need the model, the answer is `JUDGE` with named choices and the state command that records each. The command is an existing one where it records the result (`set --critical on`, `set --lane M --fast off`). Where today the ruling lives only in the conversation or in an artifact line, `tempo_state.py judge <dir> <code> <choice>` is added, stored in a new optional field. Either way no decision lives only in memory.

An unmoved stage answers `READ`. Its sections are the map `SECTIONS` (and `FLOW_SECTIONS` for the report-only flows) in `tempo_flow.py`, with the additions the task's state calls for (review and QA beside an integrate, a pending explanation, plan-only, autopilot) and the `references/` files that go with them. `hooks/reorient.py` imports the map from there and holds no copy, so the two cannot differ. The answer quotes the stored Next action on one line.

A moved stage never parses that free text. It rebuilds the step from the stage, the counters, the orders, the agents, the stored fields and the artifacts. Where `commands/resume.md` reads a prefix of the Next action today, the engine reads facts:

| Resume reads today | A moved stage reads |
|---|---|
| `CI round <N>:` | the CI counter, `ci/round-<N>.md`, `findings-ci-<N>.md` and their state |
| `AUDIT answered ->` | the AUDIT escalation with its answer, and the stored review audit |
| `CI-WAIT: post QA` | the newest QA report and the recorded QA comment (a new optional field) |
| `Integrate <H> running` | the stored `overlap` |
| `Workspace 6.8` | the task's parent, and whether the parent's 6.8 ran (a new optional field on the parent) |

A task started on the released version resumes:

- Every stored field the engine adds is optional, and a missing one reads as unknown, never as a default that skips a check.
- A task started on 0.56.0 has no judgements recorded. A moved stage then asks the `JUDGE` again; it does not assume an answer.
- A task keeps the checks it started with (the stored `flow_rules`).
- Where the facts do not place the step, the answer is `READ` with the stored Next action, not a guess.

- A moved stage tells whether an agent ran after a judgement, and whether a report is of the newest integrate, by three facts: the position of each judgement's newest event (`judged`), the file time of the integration report and the start time of the integrate run. An unknown one is `READ unplaced`.
- `init` only guesses the flow; the Task Card's Type decides it. `tempo_state.py set --flow FEATURE|BUG` corrects it, at TRIAGE only and between those two.
- Every step of a moved stage ends its `DO:` with `references/after-stage.md`, to be read once in a session. `WAIT agents` and `READ` answers do not.

A claimed folder with no state answers `RUN init`. This closes the gap where a compaction between the claim and `init` leaves no trace of the task. The request's flags live only in the conversation until `init`, so `DO:` says to take them from the request. The start steps before the claim have no task folder to ask about; they stay in the skill as a short block.

### The stages after the integrate (N24)

REVIEW, QA, SHIP and CI-WAIT are moved. A workspace parent at one of them is still answered `READ`, with `references/workspaces.md`. No rule of the four reads the Next action: what resume read in its prefix is now a fact or a judgement, and the commands still write the same `--next` strings for the scripts that read them.

| Prefix or memory | What the engine reads |
|---|---|
| `CI round <N>:` | the open CI round: a `bump ci` that was not refused and no `ci-round:<N>` |
| `AUDIT answered ->` | the answered AUDIT escalation with the newest `audit` or `ship-audit` judgement |
| `CI-WAIT: post QA` | a passing QA with no `qa-comment:r<M>@<head>` |
| `Workspace 6.8` | the parent's `children-watch` |

The judgement codes of these stages are `round-kind`, `card-news`, `loop-limit`, `fix-chain`, `reading`, `gate-pr`, `known-risks`, `docs-status`, `docs-fix`, `docs-deliver`, `audit`, `ship-audit`, `fold`, `pushed`, `qa-comment`, `after-pr`, `ci-verdict`, `ci-round` and `children-watch`. A new task stores `flow_rules` 3, which the SHIP refusal needs.

## 5 How each moved rule is kept

Each rule of a section that a piece removes gets exactly one kind:

| Kind | The rule becomes |
|---|---|
| CHECK | a condition in `tempo_flow.py`, with a test |
| REFUSE | a refusal of `tempo_state.py` |
| PRINT | text in a `DO:` or `WHY:` line |
| JUDGE | a short rule that stays in the skill |
| AGENT | text moved to an agent file or a `references/` file |
| DROP | gone, with the reason written down |

- Many sentences mix a condition a script can check with a judgement. Such a sentence is split into two rules first.
- A moved rule keeps its number as its id, in a `RULES` registry in `tempo_flow.py`: number, kind, where it now is, and the rule's words in short. A bullet with no number gets its section and its first words (`3.4 Repro guard`). The place is a function of an engine module (`tempo_flow`, `tempo_flow_plan`, `tempo_flow_build`, `tempo_say`; `tempo_state` for a REFUSE), a file under `references/`, `agents/` or `hooks/`, or `NIL` for a DROP. The registry is so the ledger. `plugins/tempo/tests/test_skill_refs.py` accepts a cited number that it finds there, so existing citations stay valid. Its floor on the number of citations in the skill and `references/` is more than 895.
- The rows of N25 are not in `tempo_flow.py`: they are `RULES` in `tempo_ledger.py`, which no run imports. The test joins the two ledgers and refuses a number that both hold. N25 dropped no rule, so its ledger holds no DROP row; its CHECK and PRINT rows name the functions of `tempo_flow_gates`.
- A piece deletes a section only with a ledger row for every rule in it: the rule's number, its words, its kind and the test or place that holds it. The inventory below lists the main rules per section; it is not that ledger.
- N24 added a `tempo_state.py` refusal of the move to SHIP without a passing QA, after a test showed that nothing refused it. Before it, the move to QA and SHIP was checked for the fast lane's limits, and only the move to QA for missing reviews (`tempo_state.py`, `_prepare`, near line 4990).

Inventory per skill section:

| Section | Main rules | Kinds |
|---|---|---|
| preamble | the main session calls agents; files are the only channel | JUDGE |
| 0 | script paths and what each script does; no variables for scripts | PRINT, JUDGE, DROP (the engine prints full commands) |
| 1 | flags; config; base sync; claim; branch names; `init`; ticket sync; docs line; sources; duplicates | CHECK, REFUSE, PRINT, JUDGE (sources, stand-ins) |
| 2 | check the artifact; one return; `log` with `--to` and `--next`; progress lines; prompts and agents in flight; stall watcher; pause | CHECK, PRINT, JUDGE (what to tell the user) |
| 3 | stages run in the route's order | CHECK |
| 3.1 | call triage; clarify gate; a set-aside Done-when line; critical flag | CHECK, AGENT, JUDGE |
| 3.1.1 | the fast lane and its fit | CHECK, JUDGE, AGENT |
| 3.2 | search; scouts by lane; merge of their files | CHECK, PRINT, AGENT, JUDGE (external service) |
| 3.3 | reproducer for reported bugs; reporter answers | CHECK, PRINT, AGENT |
| 3.4 | repro test, repro guard, local ids, NO-REPRO | CHECK, REFUSE, JUDGE, AGENT |
| 3.5 | root cause; behaviour change stop | CHECK |
| 3.6 | one plan call; re-size; pre-check; gate | CHECK, PRINT, AGENT, JUDGE |
| 3.6.1 | the explanation stop | CHECK, AGENT |
| 3.7 | handoff; re-size; split; criteria and scopes; waves | CHECK, REFUSE, PRINT, AGENT |
| 3.8 | worktrees; builders and preflight; scope check; deviations; order check; serial chain; late findings | CHECK, PRINT, AGENT, JUDGE (deviations, leaked ids) |
| 3.9 | integrate kinds; base drift; repro after a rebase; failures and loop limit; docs; review and QA beside the integrate, on one head (the `####` part 3.9.1) | CHECK, REFUSE, PRINT, AGENT |
| 3.10 | round count, kind, lenses; findings merge; set-aside rulings; fix routing; hard stop | CHECK, REFUSE, PRINT, JUDGE |
| 3.10.7 | findings after the PR is open | AGENT |
| 3.11 | reviewed head; QA and docs checks together; stop a void QA; not-PASS kinds; audit | CHECK, REFUSE, PRINT, AGENT, JUDGE |
| 3.12 | card check; docs check; `pr.md`; outward text; fold; push; audit; PR; finish | CHECK, REFUSE, PRINT, JUDGE (card news, PR wording) |
| 3.12.1 | watch; verdicts; CI rounds; lease push | CHECK, PRINT, AGENT, JUDGE |
| 3.12.3 | several PRs | AGENT |
| 3.12.2 | the QA comment and the card line | CHECK, PRINT |
| 3.13 | plan-only stop | CHECK, AGENT |
| 3.14 | resume from PLANNED | CHECK, AGENT |
| 4 | gate and escalation kinds; how to raise, wait and record an answer | CHECK, PRINT, JUDGE (the options and the recommendation) |
| 4.5 | autopilot: the critical list, accept and record | CHECK, REFUSE, JUDGE (a wrong NO) |
| 5 | agent prompts carry facts; no code by the main session; never merge; saved rules and project decisions | JUDGE, REFUSE, DROP (what the prompt script and hooks already enforce) |
| 6 | pointer: workspace tasks | DROP (the engine names `references/workspaces.md`) |
| 7 | restart agents; after a compaction | CHECK, PRINT |
| 8 | how agents use project docs | AGENT, JUDGE |
| 9 | pointer: split tasks | DROP (the engine names `references/split-tasks.md`) |
| 10 | teardown, abort, detached processes | REFUSE, CHECK, JUDGE |
| 11 | end of a task: distill and docs lines | PRINT |
| 12 | pointer: standalone QA | AGENT |
| 13 | pointer: standalone investigation | AGENT |

## 6 Replaying old task logs

A replay tool, committed to the repo and built by N23, checks the engine against what past tasks did before a stage's text is deleted.

- Input: a copy of a store, never the real one. For each task it reads the events in order. At each prefix it rebuilds the state, calls `next_action`, and compares the action's kind and the stage with what the next event shows was done.
- Events, as `tempo_state.py` writes them (`ev`): `init`, `set` (`revive` when it reopens a dropped task), `log`, `bump`, `wo`, `agent` (with `action` `start` or `done`), `wait`, `overlap`, `decide`, `reviews`, `child`, `pause`, `pr`, `followup`, `synced`, `drop`. Each carries the command's arguments and `state` as `STAGE/STATUS` after it. `run` and `run-end` (from `tempo_run.py`), `land` and `notified` move nothing and are skipped as next steps.
- How an event answers a kind: `AGENT` by `agent start`, `ASK` by `wait`, `WAIT` by `agent done`, `wo` or `log`, `RUN` by the command named in `THEN:`, `JUDGE` by `judge` or the `set` it names, `DONE` by no further state change.
- Inputs that no event holds: the git state at that moment, artifacts since changed or deleted, what an escalation's answer said, the config, and judgements (never recorded by the released version). A fact like this reads as unknown, and a step that depends on it counts NOT-COMPARABLE.
- Each mismatch is classed:
  - REGRESSION: the engine would do a wrong or weaker thing than the rules say.
  - OLD-FLOW: the task ran under rules that have changed since.
  - MISSING-INPUT: the log lacks a fact the decision needs.
  - DEPARTED: the run did not follow the rules at that step.
- AGREES-ASSUMED is counted apart from AGREES: the step agrees once a judgement that no old log recorded is taken as one of its choices.
- A mismatch is NOT-COMPARABLE only when the engine answered `READ unplaced` or a row of `tempo_replay_explained.py` covers its shape (stage, step code, event). A row is added only after each mismatch of the shape was read in its log; a shape that holds one fault of a rule gets none and stays a REGRESSION.
- Output: totals only, by stage and class. No task name, path or text of a task. Committed test cases are synthetic. Replay data and logs stay outside the repo.

What a piece must show before it deletes text:

1. Zero REGRESSION on the replay of the stages it moves (from N23, which builds the tool). N22 comes before the tool and shows its own tests instead: the same answer after a kill at any stage, and the same answer twice.
2. A ledger row for every rule of each section it deletes (section 5).
3. A test for each CHECK and each REFUSE.
4. The refusals that exist today still work, and the skill reference test passes.

The NOT-COMPARABLE count is reported beside the result. A stage where most steps are NOT-COMPARABLE has not been shown by replay, and the piece says so.

### Result for N23

On a copy of one machine's store (69 tasks), by stage, after the rows of `tempo_replay_explained.py`:

| Stage | AGREES | AGREES-ASSUMED | REGRESSION before rows | REGRESSION after rows | NOT-COMPARABLE |
|---|---|---|---|---|---|
| TRIAGE | 145 | 0 | 45 | 0 | 115 |
| EXPLORE (NOT SHOWN) | 43 | 0 | 43 | 0 | 49 |
| REPRODUCE | 45 | 0 | 4 | 0 | 23 |
| ROOT-CAUSE (NOT SHOWN) | 23 | 0 | 0 | 0 | 66 |
| SPEC (NOT SHOWN) | 89 | 0 | 22 | 0 | 125 |
| HANDOFF | 76 | 0 | 4 | 0 | 71 |
| BUILD (NOT SHOWN) | 588 | 0 | 241 | 0 | 1010 |
| INTEGRATE (NOT SHOWN) | 265 | 0 | 109 | 0 | 506 |

- The replay did not check the stages marked NOT SHOWN. A log holds no git state and no document, so their rules answer `READ unplaced` or the log cannot show what they read.
- In BUILD and INTEGRATE every step that agrees is `WAIT agents` beside a running agent, which shows only that the engine waits. No rule that reads git was tried. The rows turned 241 REGRESSION steps of BUILD and 109 of INTEGRATE into NOT-COMPARABLE: they are not checked either.
- What checks BUILD and INTEGRATE is `plugins/tempo/tests/test_flow_build.py`, the seeded walk of `plugins/tempo/tests/test_next.py` and one real task per lane, S, M and L, that reached a passing integrate. EXPLORE, ROOT-CAUSE and SPEC are checked by `test_flow_plan.py` and, where the walk and the real runs pass through them, by those.
- No real run held a split task or a workspace child, so their TRIAGE steps rest on `test_flow_plan.py`.

### Result for N24

On a copy of one machine's store, by stage, after the rows of `tempo_replay_explained.py` (INVESTIGATE has no step in this store, so it has no row):

| Stage | AGREES | AGREES-ASSUMED | REGRESSION before rows | REGRESSION after rows | NOT-COMPARABLE |
|---|---|---|---|---|---|
| TRIAGE | 147 | 0 | 0 | 0 | 115 |
| EXPLORE (NOT SHOWN) | 44 | 0 | 0 | 0 | 51 |
| REPRODUCE | 45 | 0 | 0 | 0 | 23 |
| ROOT-CAUSE (NOT SHOWN) | 23 | 0 | 0 | 0 | 66 |
| SPEC (NOT SHOWN) | 93 | 0 | 0 | 0 | 129 |
| HANDOFF | 76 | 0 | 0 | 0 | 72 |
| BUILD (NOT SHOWN) | 623 | 0 | 0 | 0 | 1044 |
| INTEGRATE (NOT SHOWN) | 270 | 0 | 0 | 0 | 523 |
| REVIEW (NOT SHOWN) | 396 | 0 | 94 | 0 | 671 |
| QA (NOT SHOWN) | 86 | 0 | 22 | 0 | 159 |
| SHIP (NOT SHOWN) | 105 | 0 | 62 | 0 | 328 |
| CI-WAIT (NOT SHOWN) | 34 | 0 | 5 | 0 | 95 |

- The replay did not check REVIEW, QA, SHIP or CI-WAIT. Their rules read git, the config and the contents of documents, which no log holds, so a step that agrees is mostly `WAIT agents` beside a running agent. The rows turned their 183 REGRESSION steps, all `WAIT agents` answers, into NOT-COMPARABLE: they are not checked either.
- What checks them is `plugins/tempo/tests/test_flow_review.py`, `test_flow_ship.py` and the seeded walk from REVIEW to DONE in `test_next.py`. A real PR, the CI watch and its rounds, the QA comment, a split task and a workspace child were run by no real task.

### Result for N25

On a copy of one machine's store, by stage. N25 changed how a stop is raised, not the stage rules, and added no row to `tempo_replay_explained.py`:

| Stage | AGREES | AGREES-ASSUMED | REGRESSION | NOT-COMPARABLE |
|---|---|---|---|---|
| TRIAGE | 149 | 0 | 0 | 116 |
| EXPLORE (NOT SHOWN) | 45 | 0 | 0 | 52 |
| REPRODUCE | 45 | 0 | 0 | 23 |
| ROOT-CAUSE (NOT SHOWN) | 23 | 0 | 0 | 66 |
| SPEC (NOT SHOWN) | 98 | 0 | 0 | 135 |
| HANDOFF | 76 | 0 | 0 | 74 |
| BUILD (NOT SHOWN) | 640 | 0 | 0 | 1061 |
| INTEGRATE (NOT SHOWN) | 273 | 0 | 0 | 536 |
| REVIEW (NOT SHOWN) | 399 | 0 | 0 | 675 |
| QA (NOT SHOWN) | 87 | 0 | 0 | 163 |
| SHIP (NOT SHOWN) | 105 | 0 | 0 | 333 |
| CI-WAIT (NOT SHOWN) | 34 | 0 | 0 | 97 |

- The totals are 1974 AGREES, 0 AGREES-ASSUMED, 0 REGRESSION and 3331 NOT-COMPARABLE.
- The replay checks no Open stop and no gate on autopilot: a log holds no escalation file and no document, so the fact of an open stop is absent. `test_flow_gates.py` and the walks of `test_next.py` check them.

## 7 Which piece removes each section

Every section of the orchestrator skill has one owner. Characters are counted at the base of this design; text under a `####` heading belongs to the section above it.

| Section | Piece | Characters today | Rule kinds |
|---|---|---|---|
| preamble | N25 | 879 | JUDGE |
| 0 | N25 | 21792 | PRINT, JUDGE, DROP |
| 1 | N22 | 30736 | CHECK, REFUSE, PRINT, JUDGE |
| 2 | N23 | 9075 | CHECK, PRINT, JUDGE |
| 3 | N23 | 73 | CHECK |
| 3.1 | N23 | 2296 | CHECK, AGENT, JUDGE |
| 3.1.1 | N23 | 313 | CHECK, JUDGE, AGENT |
| 3.2 | N23 | 1685 | CHECK, PRINT, AGENT, JUDGE |
| 3.3 | N23 | 2030 | CHECK, PRINT, AGENT |
| 3.4 | N23 | 4147 | CHECK, REFUSE, JUDGE, AGENT |
| 3.5 | N23 | 262 | CHECK |
| 3.6 | N23 | 3515 | CHECK, PRINT, AGENT, JUDGE |
| 3.6.1 | N23 | 252 | CHECK, AGENT |
| 3.7 | N23 | 6101 | CHECK, REFUSE, PRINT, AGENT |
| 3.8 | N23 | 9451 | CHECK, PRINT, AGENT, JUDGE |
| 3.9 | N23 | 14468 | CHECK, REFUSE, PRINT, AGENT |
| 3.10 | N24 | 13497 | CHECK, REFUSE, PRINT, JUDGE |
| 3.10.7 | N24 | 354 | AGENT |
| 3.11 | N24 | 15416 | CHECK, REFUSE, PRINT, AGENT, JUDGE |
| 3.12 | N24 | 21039 | CHECK, REFUSE, PRINT, JUDGE |
| 3.12.1 | N24 | 6671 | CHECK, PRINT, AGENT, JUDGE |
| 3.12.3 | N24 | 222 | AGENT |
| 3.12.2 | N24 | 7614 | CHECK, PRINT |
| 3.13 | N23 | 146 | CHECK, AGENT |
| 3.14 | N23 | 128 | CHECK, AGENT |
| 4 | N25 | 17894 | CHECK, PRINT, JUDGE |
| 4.5 | N25 | 6978 | CHECK, REFUSE, JUDGE |
| 5 | N25 | 5850 | JUDGE, REFUSE, DROP |
| 6 | N25 | 242 | DROP |
| 7 | N22 | 1503 | CHECK, PRINT |
| 8 | N25 | 2820 | AGENT, JUDGE |
| 9 | N23 | 210 | DROP |
| 10 | N24 | 4802 | REFUSE, CHECK, JUDGE |
| 11 | N24 | 1219 | PRINT |
| 12 | N25 | 159 | AGENT |
| 13 | N25 | 187 | AGENT |

Sections 1 and 7, which N22 owns, hold 32,239 characters today, before the start block is written. The rules after the claim went to `references/start.md`, but 1.6.1 and 1.6.4, which stay. About 18,400 characters of section 1 come before the claim: N22 keeps them as the start block, and N25 cuts that block to its cap.

N25's budget for what stays, to keep the skill under 20,000 characters:

| Part | Characters at most | Characters now |
|---|---|---|
| the preamble | 800 | 879 |
| section 0: the engine, state, run and process scripts only | 2,000 | 1,889 |
| the start block: the steps before the claim (section 1, about 18,400 characters at the base) | 4,000 | 3,771 |
| how to run the loop (ask `tempo_next.py`, do the action, record it) | 1,000 | 292 |
| the judgement rules left by N22 to N24 (no part of their own: the loop says to judge from the files) | 3,500 | 0 |
| section 4: how to raise a question and record its answer | 3,500 | 3,045 |
| section 4.5 | 1,200 | 667 |
| section 5 | 2,300 | 926 |
| section 8 | 500 | 374 |
| sections 6, 12 and 13, pointers | 600 | 589 |
| Total | 19,400 | 12,432 |

The skill is now 12,432 characters (12,437 bytes). The preamble is over its budget by 79 characters; it is unchanged from the base. Section 6 is a pointer that stays.

Files under `references/` are loaded on demand and are not counted in the 20,000. Text moved there is not saved for a task that needs it.

## 8 A run from a brief

A run starts from a brief with `--brief <path>` (`brief.md` or its folder), on `/tempo:feature`, `/tempo:bug` and `/tempo:plan`. `init --brief` stores the absolute path under the state key `brief`. It needed N22: `tempo_next.py` names `references/brief.md` for a task with the key. The rules are orchestrator 1.0.11 and triage rubric 2.13.

Why not a wider `--from`: `--from` takes a task id of an investigation and checks its answers against the base commit. A brief is a file, written outside any task, that holds the user's decisions beside facts. Widening `--from` would mix two inputs with different checks and different authority under one name.

Precedence, highest first:

1. The user's words in this run.
2. The brief's `[USER]` decisions.
3. Saved rules and standing decisions.
4. Project docs.
5. The brief's `[ASSUMED]` choices.

A settled point is a `[USER]` bullet of `## Decisions` or `## Conflicts`, and a run does not ask it. It silences only a question about that point. A conflict bullet marked `[OPEN]`, or not marked, is not settled and is asked as before. `tempo_brief.py check` refuses an unmarked conflict, and a `## Conflicts` line outside a bullet; the brief check accepts both and lists them as not settled, so that older briefs still work.

The brief check is `tempo_brief.py read <path> --repo <repo> --head <commit>`. It writes nothing. It runs before the claim, and again on a resume while the task is not at BUILD; its output is saved as `brief-check.txt`. It stops the run on a brief without the fixed shape.

Staleness, by that check:

- The recorded commits are the `base` commit of the brief's `## Code` line for the run's repo, and the commit of each `read in` line of that repo, which ends `with uncommitted changes` when its checkout was dirty. The run's base is the `--head` commit.
- A cited path is a file or folder of the repo named in a `## Facts` bullet. The repo's own paths are searched for in the bullet's text, so a path counts whatever it holds (a space, `[ ]`, `( )`, `$`). It may be written as the full path; as a suffix from a `/` boundary, of a file or a folder; or as a file name alone (a name with no `.` counts only with a capital letter or in backticks). A folder counts only when written with a `/`. A name counts only where the text around it does not continue the path, and where two names overlap the longer one counts. `evidence/...` and URLs are none.
- A fact that cites a path that changed, moved or was deleted between a recorded commit and the run's base is listed `STALE:`.
- A fact that cites no file of the repo is listed `UNCHECKED:` once anything changed.
- A recorded commit that cannot be found, no repo line for the run's repo, or a `read in` line of the repo that ends `with uncommitted changes` (also when nothing was committed since) has every fact listed `UNCHECKED:`.

A listed fact is not false; it is one to read again, and the plan records whether it holds.

## 9 Pieces and what each must show

Order: N22, then `brief-source` and N23 (both need N22), then N24 (needs N23), then N25 (needs N24 and `brief-source`). Each piece adds a line under `## Unreleased` in `plugins/tempo/CHANGELOG.md` and updates the docs that describe what it changes.

| Piece | Scope | Files | Done when |
|---|---|---|---|
| N22 | start, resume and compaction: `tempo_next.py`; stages not yet moved answer with the skill section to follow; used by `/tempo:resume` and after a compaction | new `tempo_next.py` and `tempo_flow.py`, `tempo_state.py`, `hooks/reorient.py`, `commands/resume.md` | after a session is killed at any stage, `tempo_next.py` gives the same next action; running it twice changes nothing; a task started on the released version resumes |
| `brief-source` | #397: a run starts from a brief | `tempo_state.py`, the commands that start a run, `agents/triage.md`, `skills/triage-rubric/SKILL.md` | a run started from a brief asks nothing the brief marks as settled by the user, and a code fact that changed since the brief's base commit is reported before the Spec uses it |
| N23 | stages 3.1 to 3.9 and the fast lane move into the engine, and their text is deleted in the same PR; the replay tool | `tempo_flow.py`, the orchestrator skill, the replay tool and its tests | the plan, build and integrate stages have no text left in the skill, and one real task per lane passes through them |
| N24 | stages 3.10 to 3.12 move into the engine, and their text is deleted in the same PR | `tempo_flow.py`, `tempo_state.py`, the orchestrator skill | the review, QA and ship stages have no text left in the skill, every refusal added by N2 (#342) and N19 (#361, #364) still works, and one real task per lane passes through them |
| N25 | gates and autopilot move into the engine, final rewrite of the skill, agents load only the part for their mode, docs match | the orchestrator skill, `agents/`, `plugins/tempo/docs/`, the plugin README | the skill is under 20,000 characters; agents load only the part for their mode; one task per lane, one workspace task and one campaign finish on it; all docs match |

### What N25 uses from N24 and from `brief-source`

- From N24: the stage rules of REVIEW to CI-WAIT in `tempo_flow_review.py` and `tempo_flow_ship.py`, which raise six kinds of stop; the judgement codes that read an answer (`loop-limit`, `fix-chain`, `gate-pr`, `audit`); the facts `decided` and `judged`; the refusal of SHIP and `flow_rules` 3; and the ledger tests of `test_skill_refs.py`. Without them the rules of 3.10 to 3.12 would still be in the skill, and the limit could not be met.
- From `brief-source`: rule 1.0.11 and `references/brief.md`, the state key `brief` and the `RUN` steps that name them. The start block keeps the 1.0.11 line with its flag, file and `Brief:` words, because a run with `--brief` begins before the claim, where the engine has no task to read.

A done-when line that needs a real task or PR which a worker cannot run in a scratch clone is named in that piece's PR as not verified, for the user to run.
