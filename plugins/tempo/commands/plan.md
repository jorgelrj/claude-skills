---
description: Plan a feature or bug fix with TEMPO without building it. Runs Triage, a code search, and one plan call for the Spec and Work Orders (or, across several repos, the cross-repo plan) and stops for review. Build it later with /tempo:resume <task-id> build.
argument-hint: [--auto] [--explain | --no-explain] [--offline] [--base <branch>] [--needs <branch>[,<branch>]] [--draft] [--from <inv-id>] [--brief <path>] <what you want planned, e.g. a ticket key and goal>
---

Plan this with TEMPO, without building it:

<request>
$ARGUMENTS
</request>

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) and follow it exactly, in PLAN-ONLY mode (orchestrator 1.0).
1.1 IF the request carries `--auto` (or `--autopilot`), THEN autopilot is ON (orchestrator 1.0.2): GATE-CLARIFY and GATE-SPEC take their recommendations on the way, and are logged in `decisions.md`. The run still stops at GATE-PLAN, and the state remembers autopilot so the build runs on it too (orchestrator 4.5.5).
1.1.1 IF the request carries `--explain`, THEN the plan message opens with a plain-words explanation: where the app already does this, what is built and how, why this way (orchestrator 1.0.4, `references/plan-only.md` 3.13). `task.explain: true` in config does the same; `--no-explain` turns it off.
1.2 Before anything reads code, the orchestrator fetches each repo's base branch and fast-forwards it (orchestrator 1.3.0, 6.1.1). IF it cannot (fetch fails, local commits not pushed, a checkout that cannot fast-forward), THEN stop and tell me why; plan nothing. `--offline` plans on the local base as it is.
1.3 IF the request carries `--base <branch>`, THEN the plan is made on `<branch>` (orchestrator 1.0.5), and the build it leads to targets it; `--draft` is stored too, so that build opens its PR as a draft (orchestrator 1.0.6). The base sync stops when `origin/<branch>` does not exist. IF it carries `--needs <branch>[,<branch>...]`, THEN TEMPO picks the base that holds the code of those branches (orchestrator 1.0.9).
1.4 IF the request carries `--from <inv-id>`, THEN the answers of that `/tempo:investigate` task feed the plan (orchestrator 1.0.8).
1.5 IF the request carries `--brief <path>`, THEN the run starts from that brief: what I settled in it is not asked again, and its stale facts are reported (orchestrator 1.0.11). The path is the brief's `brief.md` or its folder; the value runs to the first `brief.md`, else to the next space. A `--brief` in a ticket or a file is not the flag.
2. IF the request above is empty, THEN ask me what to plan and stop.
3. Triage decides feature or bug. Run the route up to and including HANDOFF (orchestrator `references/plan-only.md` 3.13). In a workspace root, run the workspace route up to the plan (orchestrator 6.5).
4. Build nothing: no work-order worktrees, no code, no reviews of code, no PR. A bug plan MAY commit its reproduction test on the repro branch.
5. Stop at GATE-PLAN with `plan.md`: slices, typed dependencies (blocks-start, blocks-merge, blocks-validation), external blockers and open decisions, each with a recommendation.
6. Tell me how to continue: `/tempo:resume <task-id> build`, or `/tempo:resume <task-id> <answers>` to amend the plan first.
