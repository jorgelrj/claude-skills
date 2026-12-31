[Back to the README](../README.md)

# Several repos: workspace tasks

Read this when one request needs changes in more than one repo (an API and the app that calls it, a library and its users).

![A workspace task: one plan across repos, a child task and PR per repo, joint QA, a PR for each](assets/workspace.svg)

## Set up the workspace

A workspace is a folder that holds several git repos and has `.tempo/workspace.yaml`. Write it with `/tempo:init workspace`, or by hand from `skills/config/templates/workspace.yaml`:

- `defaults:` takes the same keys as a repo's `config.yaml` and applies to every repo.
- `toolchains:` names an env, commands and worktree steps that several repos share.
- `repos:` lists each repo with its `path`, an optional `toolchain`, and `depends_on` for repos whose change builds on another's.
- `docs:` lists docs shared by every repo. TEMPO's own cross-repo docs live in `<workspace>/.tempo/docs` (`/tempo:docs` at the workspace root offers to write them); each repo keeps its own docs home, and agents read the workspace index first ([project-docs.md](project-docs.md#monorepos-and-workspaces)). A workspace task checks the workspace docs its change made stale too, stages their edits in the workspace task folder, and applies them once every child PR merged (the scheduled job or `/tempo:cleanup` does it when the task ended first). In a monorepo repo of the workspace, a package with its own `.tempo/` adds a package layer on top.
- `validation.steps` and `validation.teardown` are what joint QA runs from the workspace folder (a `docker compose up -d`, say).

Each repo can still keep its own `.tempo/config.yaml`, which wins over the workspace file. Set `limits.max_parallel_children` in the workspace root's `.tempo/config.local.yaml`.

## What a workspace task does

Run `/tempo:feature`, `/tempo:bug` or `/tempo:plan` from the workspace folder. TEMPO then:

1. Syncs the base of every repo first and reports every repo it cannot fast-forward at once.
2. Triages the request against the workspace's repo list.
3. Sends one CROSS-REPO scout per candidate repo. Each reports what its repo must change and every contract it shares with the others (shared DTOs, HTTP or message APIs, copied migrations, config keys), with the file on both sides.
4. Has the architect write `plan.md`: one slice per repo, typed dependencies, and external blockers.
5. Stops at GATE-PLAN. On autopilot `tempo_next.py` accepts the plan with `decide`, and asks you when the critical script finds a choice on the [critical list](flows.md#autopilot) or cannot tell, or an explanation is pending. The plan of a plan-only run is always asked.
6. Runs one child task per repo, in `<repo>/.tempo/<task-id>/`, each ending in its own draft PR. An S or M slice goes straight to Work Orders from its plan slice; an L slice, or one with an open decision, runs its own triage, explore and spec. `tracker.md` in the workspace task folder holds the cross-repo status.
7. Runs a joint QA across the task branches with `validation.steps`, then `validation.teardown`.
8. Marks the PRs ready, except one that must merge after another: that one stays a draft, and the final message says after which merge to mark it ready. Each child then watches its own PR, and the task ends when all of them are green and quiet. The ticket moves to merged only once every PR merged.

## Dependencies between slices

| Kind | Meaning |
|---|---|
| blocks-start | the target slice starts only after the source passed Integrate; the source's build runs first so local artifacts (an installed library, a generated client) match it |
| blocks-merge | the target PR stays a draft, so a CI auto-merge cannot merge it first; you mark it ready after the source PR merged. Its body lists the source PR under "Depends on" |
| blocks-validation | both can be built and merged; only the joint check waits for both |

Only blocks-start orders the work. See `skills/triage-rubric/SKILL.md` §5.

## Concurrency

Children start together, up to `limits.max_parallel_children` at once (default 2), unless a blocks-start edge orders them. Each child runs up to `limits.max_parallel_builders` builders, so one machine runs up to children × builders at once; `limits.heavy_slots` and `limits.check_slots` still cap heavy runs and checks machine-wide.

## When a child stops

A child whose base sync stopped, or that ended FAILED, ABORTED or DROPPED, holds back its blocks-start dependents and joint QA. A resume of the parent skips a dropped child; only `/tempo:resume <child> revive` brings it back. Once every other child has a draft PR or waits on its own stop, the parent raises CHILD-STOPPED: fix and resume the child, drop it and its dependents from the plan, or abort the workspace task.

## A second PR without a workspace

A task in one repo that finds it needs a small change in a dependency's repo can record a second PR in its own state instead (see [flows.md](flows.md#one-task-several-prs)). Use a workspace task when the change needs its own plan and QA per repo.
