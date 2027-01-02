# Plan-only runs

Part of the TEMPO orchestrator skill, read only when its case comes up. The numbers are those of the skill: a number that is not here is in `../SKILL.md` or in the file its line names. `<orch>` and every other `<name>` mean what SKILL.md section 0 says.

### 3.13 PLAN-ONLY stop (single repo)
- Route. In PLAN-ONLY mode, run the route up to the finished orders (feature M and L: 3.6 with its pre-check; the others: HANDOFF), then stop. GATE-PLAN takes the place of GATE-SPEC. Do not create work-order worktrees or branches, and do not BUILD.
- Bug. The bug route keeps REPRODUCE and ROOT-CAUSE: they commit only a test, on the repro branch.
- plan.md. Each Work Order's DEPENDS ON becomes a blocks-start edge. Open decisions come from Spec §1 (or Repro §6).
- Split. IF the architect replied `SPLIT` (9.1), THEN keep its `plan.md` (9.2) and do not write one: the orders sit in the slice folders. Register no slice and init none. The next action is "Run slices S-1 to S-<n> (resume with build)".
- Explanation. While `Explain: PENDING` (1.0.4), open the GATE-PLAN message with §1 to §3 of `explain.md` (3.6.1); GATE-PLAN is the one stop, so there is no GATE-EXPLAIN.
- Stop. Raise GATE-PLAN after the log to PLANNED. Its message opens with what QA costs, as GATE-SPEC does, after the same `<cost>` check (3.6). IF the task is at PLANNED and no wait is recorded, THEN raise its GATE-PLAN now.

### 3.14 Resume from PLANNED
- Start. `/tempo:resume <task-id> build` starts here.
- Base. Run the base sync (1.3.0). On `BASE: STOP`, stop and tell Jorge as 1.3.0.2 says; do not build. Otherwise, IF the task waits on `plan.md`, THEN run `<state> wait <dir> --clear` now (`build` answers GATE-PLAN, 4.4), before a step that can raise another stop, and `<state> set <dir> --next "3.14 build approved: run 3.14 again"`. IF its `HEAD:` differs from the base commit in `<state> show <dir>` §1 Base branch, THEN call `reviewer` with lens SPEC-PRECHECK on `spec.md` (or `repro.md`) against the new head. IF it has a HIGH or MEDIUM candidate, THEN call `architect` once in AMEND mode, on the plan and its orders, and check the orders (3.7). Record the new base with `<state> set <dir> --base-commit <hash>`.
- Ticket. With a ticket, run the first merged-already check now (1.7.0.1): the plan skipped it. On `LANDED:` raise ASK (4.2) before anything is built.
- Then the Card check (3.12), so a card that changed since the plan is known before BUILD: its option (a) here is `triage`, then `architect` AMEND on the plan and its orders, and its Next action is `3.14 build: card check answered -> (a) triage, AMEND, ticket-news --ack, then the rest of 3.14 / (b) or (c) ticket-news --ack, then the rest of 3.14`. Nothing is built yet: never go to SHIP from it.
- Not planned. Only from stage PLANNED: IF the stage is not PLANNED (a task waiting on `explain.md` included), THEN `build` is not a plan approval; resume step 5 says what it is.
- Continue. The ticket sync `start` with `--task <dir>` (1.10.1; `<state>` refuses BUILD and SLICES without it when it is due), then `<state> set <dir> --mode FULL --stage BUILD --explain off` (GATE-PLAN carried the explanation), then continue at 3.8. A split plan (3.13) has no orders in the task folder: after the sync, run `<state> set <dir> --mode FULL --stage SLICES --explain off --next "Slices S-1 to S-<n>"` instead, then continue at 9.3.
- Older plan. A plan an older TEMPO made is built as it is: its scouts, Spec and orders are not made again, and it owes no `Cost:` line. One that stopped before its orders goes on as resume step 6.2.1 says.
