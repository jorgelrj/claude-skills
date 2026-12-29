---
description: Drop one TEMPO task you gave up on or finished elsewhere, with a reason. Its folder stays until /tempo:distill archives it, and /tempo:resume <task> revive brings it back.
argument-hint: <task> <reason>
---

Drop TEMPO task: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<stale>` is its stale script (0.25), `<br>` its branch script (0.10), `<cfg>` its config script (0.7), `<state>` its state script (0.8).
2. The first word is the task: an ID, `<project>/<id>` or a task folder. Turn it into the task folder as `/tempo:resume` steps 2 and 2.0 do (a task in another folder than this session's is named, not dropped from here). The rest of the words is the reason. IF there is no reason, THEN ask me for it and stop.
3. Run `<stale> drop --task <dir> --why "<reason>"`. With a reason, the task needs no evidence; a guard still refuses it.
4. IF it prints a `REFUSED <project>/<id>: guard: ...` line, THEN show me the guards (a running session, an open or unreadable PR, unpushed or uncommitted work, or a child with one) and ask whether to drop anyway. Only on my yes, run `<stale> drop --guarded <dir> --why "<reason>"`. IF it prints any other `REFUSED` line, THEN show it and stop.
4.1 On `DROPPED`, finish its worktrees and branches: do step 2 of `<orch>/../../commands/stale.md` (`<orch>` is the orchestrator skill's folder) (without its `<N>`), then its step 7 for this task, child folders included. It removes only what holds nothing unshipped. Nothing does it later: `/tempo:stale` lists no task that is dropped already, and `/tempo:cleanup` takes only finished ones.
5. Then tell me in one line: the folder stays where it is until `/tempo:distill` offers to archive it (once nothing was written to it for `distill.abandoned_after_days` days), and `/tempo:resume <task> revive` brings it back. Name each `KEPT` line (work that never shipped) and each `SAVED` line (where the copies of git-ignored files are).
6. Never change the task state, remove a worktree or branch, or move a folder by hand. The drop goes only through `<stale> drop`.
