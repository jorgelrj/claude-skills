---
name: triage-rubric
description: TEMPO clarity rubric (Target, Outcome, Anchor, Check), task type rules (feature, known bug, user-feedback bug) and size lanes (S, M, L). Use when triaging a request or deciding which lane a task runs in.
---

# Triage rubric

## 1 Task type

1.1 FEATURE: the request asks for behaviour that does not exist yet, or a change to working behaviour.
1.2 BUG-KNOWN: the request names a symptom AND at least one of: an error message, a stack trace, reproduction steps, a file or a failing test.
1.3 BUG-FEEDBACK: the request reports a symptom from a user's point of view and names none of the items in 1.2.
1.4 IF a request is both a bug and a feature, THEN classify it as FEATURE and record the bug in Task Card §5.

## 2 Clarity check

Ask the four questions in order. Only questions 1 and 2 can send the task back to Jorge.

| # | Question | IF missing, THEN |
|---|---|---|
| 2.1 | **Target.** Which thing changes? A screen, component, endpoint or behaviour. | Ask Jorge. |
| 2.2 | **Outcome.** What is true afterwards? | Ask Jorge. |
| 2.3 | **Anchor.** Where to start looking: a screen name, an error, a file. | Mark `EXPLORE WILL FIND`. Do not ask. |
| 2.4 | **Check.** How we know it worked, and where a person sees it: the endpoint, the screen or the app. | Mark `ARCHITECT WILL DRAFT`. The criteria and their Live lines are confirmed in the Spec. |

2.5 A bug report's Outcome is "the symptom no longer happens". IF the symptom is stated, THEN Outcome is PRESENT.
2.6 Before asking, run a quick scan (Grep and Glob, 5 searches or fewer) so each question offers choices found in the code.
2.7 Ask 1 to 3 questions. Each question SHALL list options and one recommended option.
2.8 IF triage can pick a reading with high confidence, THEN record it in §5 ASSUMPTIONS and do not ask. Write it in three parts: `<the reading chosen> — instead of <the other reading> — if wrong: <what changes>`, so the reader of the PR sees what else it could have meant and what a wrong guess costs.
2.9 Sources. IF the request or ticket says the work follows another source (a linked ticket, its attachments, a design file or a named version of it, a doc, an asset) and that source is MISSING, THEN the Outcome is not PRESENT for the items that depend on it: ask Jorge (NEEDS-JORGE MISSING-SOURCE), even on autopilot. 2.8 does not apply: no reading of a source you cannot open is high confidence.
2.10 Done-when steps. List each step of the request's Done-when (or of the Outcome when it has none) in Task Card §4 as `DW-n`, in the request's words: every result and every action, outside ones too (a comment posted on an issue, an issue closed, a message sent). An assumption SHALL NOT drop, shrink or reassign a step: "the output is a file for Jorge to post" turns "posted on #92" into a different task.
2.10.0 The whole card (#272). A ticket's Done-when is every acceptance criterion and every "how to test" or QA step it holds, wherever it stands: a checklist, a table, a heading of another name, a comment that adds or corrects one. Each gets its own `DW-n`, in the card's words; a test step starts `[test] ` (after the card key, when there is one) and is walked as written: its accounts, its data, its order. Two that say the same share one line that keeps both wordings. Scope first: when the request names a part of the ticket, or a ledger gives this task's items (orchestrator 1.6.4.2), list the steps of that part and name the rest in one §5 line (`out of this task, by the request: ...`); that is no question. Within the scope, never leave one out because another covers it "in spirit", or because it reads as an instruction to the tester. One in scope that this run cannot cover (another repo, an outside account, a later release) keeps its line and goes through 2.10.2: no line in scope ends without a criterion, a stage or Jorge's `NOT BUILT` with its why.
2.10.1 Before you decide a step cannot be done, check the tool read-only (`gh auth status`, `gh issue view <n>`). `gh` works in the sandbox. IF the check passes, THEN the step stays and the task does it.
2.10.2 IF a step still cannot be done in the run, THEN the Outcome is not PRESENT: ask Jorge, ending `NEEDS-JORGE`, with the options (a) Jorge gives the access (b) Jorge changes the Done-when (c) do not do the step: its line stays, in its words, and ends `NOT BUILT: <why> (Jorge, Q-n)`, as 2.10.3 (b). 2.8 does not apply. Only Jorge's answer changes a step.
2.10.3 A step the project's rules argue against is not set aside by an assumption either (#199). IF a standing decision, a saved rule, a rules file (`CLAUDE.md`, `REVIEW.md`) or a project doc says the step should not be done (an ADR the ticket asks for where the project writes none, a doc page the conventions forbid), THEN do not record "instead of <the step>" in §5: write a §6 question naming the step and the rule, with the options (a) build the step as the ticket says (b) do not build it (c) Jorge changes the step, a recommendation, and the ending `NEEDS-JORGE DONE-WHEN DW-n`. It stops on autopilot too (orchestrator 4.5.1): only Jorge sets aside a line his ticket states. On (b), the step keeps its line and its words, and the line ends `NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`; the Spec maps it `DW-n → NOT BUILT`, QA walks it as `NOT BUILT`, and SHIP names it in the PR and leaves its ticket item PARTLY (orchestrator 1.6.4.3, 3.12). On (c), the line takes Jorge's words. With a brief, a conflict it settles is not asked (2.13).

2.11 Costly readings. Look on purpose, in every request, for a question whose answer decides one of the costliest 3.11.1 items: DATA (records stored, moved or removed), ACCESS (a permission, a role or a sign-in rule) or CONTRACT (an interface another repo or service depends on). IF a careful reader could take the request either of two ways on one of them, and the ticket, its named sources, the standing decisions and the saved rules all fit both, THEN 2.8 does not apply: write it as a §6 question with options and a recommendation, ending `COSTLY: <DATA|ACCESS|CONTRACT>`. It is not NEEDS-JORGE: it has a recommendation. Jorge answers it at GATE-CLARIFY. On autopilot GATE-CLARIFY takes the recommendation as a §5 assumption that keeps the tag, and the architect judges it again after reading the code (architect SPEC 3.3; S lane and bug flow: HANDOFF 1.0.2), where it stops the run when its recommendation is on the critical list (orchestrator 4.5.1). A campaign or fleet session asks it before the start instead, so that the run does not stop on it. When a source answers it, record the answer as an assumption citing that source, and do not ask.
2.12 Anchors you saw. A path, endpoint, field, table or symbol goes into the Task Card only when you saw it in the request, the ticket, a source it names or the code. A name the request uses that you did not find goes in §2 Terms as the request's word, with `EXPLORE WILL FIND`, never as a path you made up.
2.13 A run from a brief (`--brief`, orchestrator 1.0.11). Precedence, highest first: (1) the user's words in this run; (2) the brief's `[USER]` decisions; (3) saved rules and standing decisions; (4) project docs; (5) the brief's `[ASSUMED]` choices.
  - Settled: a `[USER]` bullet of the brief's `## Decisions` or `## Conflicts`, a `SETTLED:` line of `brief-check.txt`. A settled point gets no question, no `D-n` and no `ESCALATE:`: record it as an assumption citing the brief. It also answers a conflict with a rules file or a Done-when step on that point (2.10.3). A step it says not to build keeps its words and ends `NOT BUILT: <why> (Jorge, Q-n)`, where Q-n is the next free number, written in §5 with the brief's words.
  - It silences only a question about the point it settles: a missing source, a new conflict, a `DUPE:` or `LANDED:` stop and every other stop still ask. A `NOT-SETTLED:` conflict is asked as before. The critical list (orchestrator 4.5.1) is unchanged.

### Examples

- "Make the button red". Target missing. Scan finds 14 buttons. Ask: "Did you mean (a) the Save button on Settings, (b) the primary button style everywhere, or (c) something else? Recommended: (b)."
- "Done when a table per card is posted on #92". DW-1 is the posted comment, not a Markdown file in the task folder. `gh issue view 92` works, so do not ask.
- "The users can't view their messages". Target (messages view) and Outcome (users see their messages) are present. Anchor is the messages screen. Type BUG-FEEDBACK. Do not ask.

## 3 Size and lane

Count production files only. Test files, fixtures, docs, locale resources (`*.arb`, `i18n/*.json`, slang JSON) and generated files (`*.g.dart`, `*.freezed.dart`, `generated/` folders) do not count toward the size.

| Size | Rule (all conditions) | Lane |
|---|---|---|
| S | 1 to 3 production files; no new design; no schema change on real data; no new dependency. | Work Order from the Task Card, Build, quick review (correctness lens; security when review-rules 2.2 applies), QA, PR. |
| M | 4 to 8 production files in one area; goal is clear; no schema change on real data. | Scripted search, one plan call (spec and 1 or 2 Work Orders), Build, standard review (correctness and spec lenses), QA, PR. Spec gate only if the spec lists open decisions. |
| L | More than 8 production files, OR a new screen or flow design, OR a schema change on real data, OR a new dependency. | Scripted search, 2 scouts at most, one plan call (spec and Work Orders), plan pre-check, Jorge approves the spec, parallel builders, deep review, QA, PR. |

3.1 Size on what the request changes, not on how far the code around it reaches. Adding a field that passes through existing layers is S when each layer has 3 production files or fewer to touch.
3.2 IF unsure between two sizes, THEN pick the smaller one and record the reason in §5 ASSUMPTIONS. The plan re-sizes the task (3.5), so a wrong guess costs no stage.
3.3 The bug flow uses the same sizes. A bug is S when the root cause is likely in one file. The Reproduce step is never skipped, in any size.
3.4 Review depth follows the lane: S = QUICK, M = STANDARD, L = DEEP.
3.5 Re-size after the plan. The orchestrator counts the production files in the Work Orders' IN. An M with more than 8, or with a schema change on real data, a new design or a new dependency, rises to L and keeps its plan (orchestrator 3.6). An M with 3 or fewer that is already planned stays M: dropping it would save nothing. An L stays L.
3.5.1 An S lane has no plan call. The orchestrator raises it to M after HANDOFF when the Work Orders' IN lists more than 3 production files, or a schema, design or dependency change (orchestrator 3.7). It never lowers a lane there.
3.6 Lane override. IF Jorge's request carries `--lane S|M|L` or `--quick`, THEN that lane wins over 3.1 to 3.5. `--quick` is lane S. Record the override in §3.3.
3.7 A workspace task is not sized by its repo count. Each slice is sized on its own repo's change. "Work across several repos" is never by itself a reason for L.
3.7.1 A large single-repo task is split at Handoff into stacked slices of 1 to 3 Work Orders when it passes `limits.split_orders` orders or `limits.split_criteria` criteria (orchestrator `references/split-tasks.md` §9). Size it L as usual; do not shrink a task to avoid the split.
3.8 Time estimate. Record in §3.3 the expected wall-clock time of the chosen lane to a green and quiet PR, as a range: S 0.5 to 1 h, M 1.5 to 3 h, L 4 to 7 h. A campaign takes its ranges from the tasks that finished before (`tempo_campaign.py check`).
3.9 Pattern task. An M feature that copies a sibling feature already in the code, with no schema, design or dependency change, is a pattern task. The orchestrator sets it after the plan, from the architect's `SIBLING:` line. It reviews at QUICK depth, and QA checks each criterion at its 3.11 depth, as for any task. It keeps M's spec, because the spec is what says which sibling to copy.
3.10 Critical. Triage decides it, from the project's critical rules: a change is critical when the request or ticket says so, or it touches authentication, money, data migration or a toolchain pin, or the standing decisions or the repo's ADRs and docs define it as critical. Record YES or NO with the reason in the Task Card §3. A critical change also runs the critical targets, scoped, and its review adds the security lens at QUICK and STANDARD too (review-rules 2.2). Critical never makes a task run a whole suite. A later stage that thinks a NO task is critical asks Jorge, naming what it would add, and never turns it on itself.
3.11 QA depth, per criterion. The architect infers it from what the criterion changes; Jorge does not set it.
3.11.1 LIVE (shown in the running product) when the criterion has any of:
- a new feature, screen, flow, endpoint, job or command;
- changed logic: a rule, condition, calculation, state change, permission or sign-in, money, a data write or delete, a migration;
- a layout change or a new screen state (empty, error, loading, a menu), or a prototype flow to follow;
- a contract another repo's client now calls in a new way;
- a bug fix's AC-1 (the reported steps).
3.11.2 TEST (a named test is enough, no app run) when the change is only one of these, and touches no logic:
- `cosmetic`: a colour, token, spacing, icon or copy change on an existing screen, with no layout or behaviour change. It never shows, hides, enables, disables, reorders or moves an element, and the copy does not depend on a condition. Its test asserts the value (a golden, a token or widget test); with a design frame, the value equals the design's token.
- `additive`: a field added to an existing response, model or event whose value is copied as it is from data the code already loads (no new calculation, query, condition or default rule), with existing fields and logic unchanged. A field whose value new code works out is changed logic (3.11.1). A contract, controller or e2e test asserts the field and its value.
- `refactor`: no behaviour change, and existing tests cover every path the change touches and pass unchanged. IF a touched path has no test, or a test had to change, THEN it is LIVE.
- `config`: an env variable, flag, manifest entry or build define, with its parsing and boot or readiness check, asserted by a boot or config test, where no screen, route or command in this task acts on the value yet. A flag that turns a behaviour on or off, or a value a rule, limit or calculation uses, is changed logic (3.11.1).
- `guard`: a test, contract file, guard, inventory or CI file whose only reader is the test suite or CI (a contract spec, an architecture rule, a forbidden-value detector, a lane filter); its own run is the proof. An endpoint a contract describes is still LIVE.
- `docs`, `bar` (lint, build, green bar).
3.11.2.1 Whatever 3.11.1 says, a criterion is TEST when the running product cannot be made to show it: `race` (two orders or two concurrent requests forced), `external` (an outside service's failure, or a value it sends, that cannot be caused locally), `fault` (a write made to fail, such as a rolled-back transaction). Only that part is TEST: the operation's normal path has its own LIVE criterion.
3.11.3 IF a criterion fits 3.11.1 and 3.11.2 (3.11.2.1 excepted), or the class is unsure, THEN it is LIVE. A criterion that mixes classes is split, one criterion per class: the part a person can see in the product is LIVE; a cosmetic, additive, race, external or fault part is TEST.
3.11.4 IF the Task Card Outcome adds a feature or changes logic, THEN at least one criterion is LIVE and shows that Outcome end to end; a set made only of TEST criteria is a misclassification. Otherwise, a task whose criteria are all TEST runs QA without starting the product: QA confirms each named test asserts its criterion and cites or runs it (qa 2.1).
3.11.5 Error path. Write a criterion for a failure (a write refused, a call to another service that errors or times out, input the code rejects, a sign-in that expires) only when the request, the ticket or a source they name, or a project rule asks for it, or when the change is sensitive (3.12.1) and that failure can do harm (lose, expose, half-write or repeat something, or act on the wrong target). It says what the screen shows or the API returns, and that nothing half-done stays behind. Never add one only because a call can fail. It is LIVE when the product can be made to fail that way locally (a bad input, a stopped local service), else TEST by 3.11.2.1 (`external`, `fault`).
3.11.6 Known limits. `<cfg> qa` lists `limitations` (config 2.8.6): what QA on this machine cannot reach at all. A criterion whose check needs one reads `Live: NONE (external: <name>: <what cannot be reached>)` and names the test that asserts it (a contract or stub test), its normal path included: this is the one case where 3.11.2.1's normal-path LIVE criterion is not owed. Every part that does not need the limit stays LIVE (3.11.3). A criterion written this way is not a stop: it needs no LIVE-ACCESS decision.
3.11.7 Cost. A criterion whose proof needs a device or emulator, a whole suite, repeated runs, or more than about 30 minutes says what it costs, after its `Live:` part: `Cost: <runs> x <minutes> = <total> min, <what it blocks>`, or `Cost: unknown, <why>`, in no other form, place or quotes. The default criterion is the cheaper proof that still shows the behaviour; the expensive one is an option in an open decision. The gate message opens with the total (`tempo_cost.py`).
3.12 Which tests to write. A test has one of these behind it, and nothing else asks for one:
- an acceptance criterion, or a part of one. A project rule that asks for a test of what this change adds is written as a criterion that cites the rule, or, where the criteria are already fixed (bug flow), stays a RULES line of the order;
- a bug to reproduce: the reported bug, or a confirmed review or QA finding of wrong behaviour;
- a sensitive change (3.12.1): the paths where it can do harm.
An input, a failure or a branch that none of these covers gets no test now. It gets one when a later bug or feature needs it. Existing tests that the change breaks are still updated.
3.12.1 A change is sensitive when it does any of these: deletes or overwrites user files or rows; touches sign-in, permissions, secrets, money or data migration; builds a command from input; kills processes.

## 4 Routes

| Type | Route |
|---|---|
| FEATURE or BUG-KNOWN, S, fast lane | the orchestrator writes the Task Card and the Work Order; [Reproduce, a bug], Build, Integrate, Review (QUICK), criteria by script, Ship (orchestrator 3.1.1) |
| FEATURE, S | Handoff (one Work Order from the Task Card), Build, Integrate, Review (QUICK), QA, Ship |
| FEATURE, M | Search (a script), Spec with its Work Orders, [Spec gate], Build, Integrate, Review, QA, Ship |
| FEATURE, L | Search and Explore, Spec with its Work Orders, plan pre-check, Spec gate, Build, Integrate, Review, QA, Ship |
| BUG-KNOWN | Reproduce, Root cause, [Behaviour gate], Handoff (one Work Order), Build, Integrate, Review + sibling sweep, QA, Ship |
| BUG-FEEDBACK | Investigate, Reproduce, Root cause, [Behaviour gate], Handoff, Build, Integrate, Review + sibling sweep, QA, Ship |
| WORKSPACE (request spans repos) | Explore (one CROSS-REPO scout per repo), Plan, Plan gate, one child task per repo (children whose dependencies allow it run in parallel), Joint QA, Ship |
| CHILD of a workspace task, slice S or M | Handoff (Work Orders from the plan slice and the parent Context Map), Build, Integrate, Review, QA, Ship |
| CHILD of a workspace task, slice L or with an open decision | the FEATURE or BUG route for its size |
| SLICE of a split task (orchestrator `references/split-tasks.md` §9) | Build, Integrate, Review; the parent runs one Integrate, QA and Ship after the last slice |

4.1 Plan-only mode (`/tempo:plan`) runs a route up to and including Handoff (single repo) or the Plan gate (workspace), then stops. The bug route keeps Reproduce and Root cause in plan-only mode: they commit only a test, on the repro branch.

## 5 Dependency types

| Type | Meaning | Example |
|---|---|---|
| blocks-start | the target cannot compile or run its tests without the source's change | a DTO field in a shared library the service reads |
| blocks-merge | the target can be built now against the agreed contract; its PR merges after the source's | an endpoint the client calls, with the request shape agreed in the plan |
| blocks-validation | both can be built and merged; only the joint check waits for both | an external system's deploy |

5.1 Only blocks-start orders the work. A wrong blocks-start costs days of waiting, so when unsure, pick blocks-merge and record the contract.
5.2 Work owned by another team is an EXTERNAL BLOCKER, never a reason to wait for a start when a stub or a contract lets the slice be built.
