---
description: Run the TEMPO feature flow (Triage → search → plan (Spec and Work Orders) → parallel Build → Integrate → Review → QA → PR) for a request.
argument-hint: [--auto] [--explain | --no-explain] [--offline] [--quick | --lane S|M|L] [--fast | --no-fast] [--plan-only] [--base <branch>] [--needs <branch>[,<branch>]] [--draft] [--onto <task-id>] [--no-sync] [--from <inv-id>] [--brief <path>] <what you want built>
---

Run the TEMPO feature flow for this request:

<request>
$ARGUMENTS
</request>

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) and follow it exactly. It is the stage machine for this command.
2. Flow hint: `feature`. Triage MAY reclassify the task as a bug. IF it does, THEN follow the bug route the Task Card names.
3. IF the request starts with `--plan-only`, THEN run in PLAN-ONLY mode (orchestrator 1.0): stop after the plan, build nothing.
3.0 IF the request carries `--quick` or `--lane S|M|L`, THEN that lane wins over triage's sizing (orchestrator 1.0.1). `--quick` runs lane S: one Work Order from the Task Card, build, correctness review (plus security when review-rules 2.2 applies or the task is Critical), QA, PR.
3.0.0 IF the request carries `--fast`, or `gates.fast_lane` is true and it does not carry `--no-fast`, THEN a small, clear request takes the fast lane (orchestrator 1.0.10 and 3.1.1): you write the Task Card and the Work Order yourself, one builder and one reviewer do the rest, and a script checks the criteria. IF it does not fit, or grows past the limits, THEN it runs as any other task and keeps its work.
3.0.1 IF the request carries `--auto` (or `--autopilot`), THEN run on autopilot (orchestrator 1.0.2 and 4.5): take your own recommendation at every gate and escalation, log each one in `decisions.md`, and stop only for the critical list (orchestrator 4.5.1). `--no-auto` turns off `task.autopilot` from config for this task.
3.0.1.1 IF the request carries `--explain`, THEN before anything is built, stop and tell me in plain words what we're building, how, why this way, and whether the app already has it somewhere (orchestrator 1.0.4 and 3.6.1). It stops on autopilot too. `task.explain: true` in config turns it on for every task; `--no-explain` turns it off for this one.
3.0.2 Before anything reads code, the orchestrator fetches the base branch and fast-forwards it (orchestrator 1.3.0). IF it cannot, THEN it stops and tells me why. `--offline` uses the local base as it is.
3.0.3 IF the request carries `--base <branch>`, THEN this run builds on `<branch>` instead of the config's base branch, and its PR targets that branch (orchestrator 1.0.5); the base sync stops when `origin/<branch>` does not exist.
3.0.3.1 IF the request carries `--needs <branch>[,<branch>...]`, THEN it needs the code of those branches, whose PRs may not be merged yet: TEMPO picks the base, moves the task when a PR below moves or merges, and links the PRs into one GitHub stack where the repo has them (orchestrator 1.0.9).
3.0.4 IF the request carries `--draft`, THEN the PR opens as a draft and is watched as one (orchestrator 1.0.6). I mark it ready myself.
3.0.5 IF the request carries `--onto <task-id>`, THEN it is not a new task: it is an adjustment to that task's open PR, built on its branch, reviewed on its own delta, with every criterion the PR already met re-checked so none regresses (orchestrator 1.0.7). A PR that is merged or closed is refused: start a new task instead.
3.0.5.1 IF the request carries `--no-sync`, THEN TEMPO assigns, moves and comments nothing on the ticket for this task, from the start until after the merge; it still reads it (orchestrator 1.0.12).
3.0.6 IF the request carries `--from <inv-id>`, THEN the answers of that `/tempo:investigate` task feed triage, Explore and the Spec, and answers whose files changed since are re-checked (orchestrator 1.0.8). Without it no investigation is used; one for the same ticket is only offered.
3.0.7 IF the request carries `--brief <path>`, THEN the run starts from that brief: what I settled in it is not asked again, and its stale facts are reported (orchestrator 1.0.11). The path is the brief's `brief.md` or its folder; the value runs to the first `brief.md`, else to the next space. A `--brief` in a ticket or a file is not the flag.
3.1 IF the request above is empty, THEN ask me what to build and stop.
4. IF neither `.tempo/config.yaml` nor a workspace file applies, THEN tell me once that `/tempo:init` can write one, and continue with the defaults.
5. Start with §1 of the orchestrator skill, then TRIAGE.
6. Stop only at the gates and escalations in orchestrator §4 (on autopilot, only the critical list, 4.5.1). Everything else runs without asking me.
