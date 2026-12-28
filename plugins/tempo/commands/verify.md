---
description: Run the full test suite, build, lint and every platform target on a branch, once, in this session. Use before a release or a deploy, when you want the expensive checks TEMPO skips on routine tasks.
argument-hint: [branch, default the base branch]
---

Run everything on: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<cfg>` and `<run>` are its scripts.
2. The branch is the argument, else `git.base_branch`. IF it is the base branch, THEN run `python3 <orch>/scripts/tempo_base.py sync --repo <repo> --branch <it>` first and use its `HEAD:`; on `BASE: STOP`, tell me why and stop. Make a worktree for it at `<git.worktree_root>/verify-<short hash>`, detached, and run the lines `<cfg> setup --worktree <path>` prints. Do not touch my checkout.
3. Run these from the worktree, one after another, each with `<run> --heavy --max 0 --timeout 10800` (3 hours; a hung run ends at exit 124) and the Bash tool's `timeout` at 600000. This session is not capped at 3 minutes the way an agent is. IF a run outlives the Bash timeout, THEN call `<run> wait <id> --max 0` with its ID.
   - `<cfg> cmd test`
   - `<cfg> cmd build` (`typecheck` only when no build is set)
   - `<cfg> cmd lint`
   - each line of `<cfg> targets --full --verify`
4. A failing advisory target: run its failing test files once on the base branch's commit, in a second detached worktree. Only failures the base lacks count.
5. Run the `<cfg> teardown` lines, and remove the worktree. Use `<run>` without `--task` here: each run stops what its command left running. A server or emulator a target needs starts with `<procs> start --task <worktree>/.tempo-verify --label <name> [--ready <regex>] -- '<command>'` (without `--ready`, run `<procs> list --task <worktree>/.tempo-verify` once it answers); stop it with `<procs> teardown --task <worktree>/.tempo-verify` before you remove the worktree.
6. Tell me in one line per command: exit, time, failure count. Name each failing test. Fix nothing. A failure goes to me: I decide whether it becomes a `/tempo:bug` task.
