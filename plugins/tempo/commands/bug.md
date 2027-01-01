---
description: Run the TEMPO bug-fix flow. Works from a known issue (error, stack trace, steps, file) or from user feedback only. Reproduces with a failing test before any fix.
argument-hint: [--auto] [--explain | --no-explain] [--offline] [--quick | --lane S|M|L] [--fast | --no-fast] [--plan-only] [--base <branch>] [--needs <branch>[,<branch>]] [--draft] [--onto <task-id>] [--no-sync] [--from <inv-id>] [--brief <path>] <error, steps, or what the user reported>
---

Run the TEMPO bug-fix flow for this report:

<report>
$ARGUMENTS
</report>

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) and follow it exactly.
2. Flow hint: `bug`. Triage decides between BUG-KNOWN and BUG-FEEDBACK using the triage rubric.
3. IF the request starts with `--plan-only`, THEN run in PLAN-ONLY mode (orchestrator 1.0): stop after the plan, build nothing.
3.0 IF the report carries `--quick` or `--lane S|M|L`, THEN that lane wins over triage's sizing (orchestrator 1.0.1). Reproduce still runs in every lane.
3.0.0 IF the report carries `--fast`, or `gates.fast_lane` is true and it does not carry `--no-fast`, THEN a small, clear report takes the fast lane (orchestrator 1.0.10 and 3.1.1): you write the Task Card and the Work Order yourself, the reproducer, one builder and one reviewer do the rest, and a script checks the criteria. IF it does not fit, or grows past the limits, THEN it runs as any other task and keeps its work.
3.0.1 IF the report carries `--auto` (or `--autopilot`), THEN run on autopilot (orchestrator 1.0.2 and 4.5): take your own recommendation at every gate and escalation, log each one in `decisions.md`, and stop only for the critical list (orchestrator 4.5.1). `--no-auto` turns off `task.autopilot` from config for this task. NO-REPRO always stops.
3.0.1.1 IF the report carries `--explain`, THEN after the root cause and before anything is built, stop and tell me in plain words what the fix changes, how, and why this way (orchestrator 1.0.4 and 3.6.1). It stops on autopilot too. `task.explain: true` in config turns it on for every task; `--no-explain` turns it off for this one.
3.0.2 Before anything reads code, the orchestrator fetches the base branch and fast-forwards it (orchestrator 1.3.0). IF it cannot, THEN it stops and tells me why. `--offline` uses the local base as it is.
3.0.3 IF the report carries `--base <branch>`, THEN this run builds on `<branch>` instead of the config's base branch, and its PR targets that branch (orchestrator 1.0.5); the base sync stops when `origin/<branch>` does not exist.
3.0.3.1 IF the report carries `--needs <branch>[,<branch>...]`, THEN it needs the code of those branches, whose PRs may not be merged yet: TEMPO picks the base, moves the task when a PR below moves or merges, and links the PRs into one GitHub stack where the repo has them (orchestrator 1.0.9).
3.0.4 IF the report carries `--draft`, THEN the PR opens as a draft and is watched as one (orchestrator 1.0.6). I mark it ready myself.
3.0.5 IF the report carries `--onto <task-id>`, THEN it is not a new task: it is an adjustment to that task's open PR, built on its branch, reviewed on its own delta, with every criterion the PR already met re-checked so none regresses (orchestrator 1.0.7). A PR that is merged or closed is refused: start a new task instead.
3.0.5.1 IF the report carries `--no-sync`, THEN TEMPO assigns, moves and comments nothing on the ticket for this task, from the start until after the merge; it still reads it (orchestrator 1.0.12).
3.0.6 IF the report carries `--from <inv-id>`, THEN the answers of that `/tempo:investigate` task feed triage, Explore and the Spec, and answers whose files changed since are re-checked (orchestrator 1.0.8). Without it no investigation is used; one for the same ticket is only offered.
3.0.7 IF the report carries `--brief <path>`, THEN the run starts from that brief: what I settled in it is not asked again, and its stale facts are reported (orchestrator 1.0.11). The path is the brief's `brief.md` or its folder; the value runs to the first `brief.md`, else to the next space. A `--brief` in a ticket or a file is not the flag.
3.1 IF the report above is empty, THEN ask me what is broken and stop.
4. The route is: [Investigate, only for user feedback] → Reproduce → Root cause → Handoff (one Work Order) → Build → Integrate → Review with sibling sweep → QA → PR.
5. No fix starts before a test fails for the stated reason. This rule has no exceptions. IF reproduction fails within the budget, THEN raise NO-REPRO.
6. IF the fix changes intended behaviour, THEN raise BEHAVIOUR-CHANGE before Handoff.
7. Stop only at the gates and escalations in orchestrator §4 (on autopilot, only the critical list, 4.5.1).
