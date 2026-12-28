---
description: Drop one TEMPO task you gave up on or finished elsewhere, with a reason. Its folder stays until /tempo:stale or /tempo:distill archives it, and /tempo:resume <task> revive brings it back.
argument-hint: <task> <reason>
---

Drop TEMPO task: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<stale>` is its stale script (0.25).
2. The first word is the task: an ID, `<project>/<id>` or a task folder. Turn it into the task folder as `/tempo:resume` steps 2 and 2.0 do (a task in another folder than this session's is named, not dropped from here). The rest of the words is the reason. IF there is no reason, THEN ask me for it and stop.
3. Run `<stale> drop --task <dir> --why "<reason>"`. With a reason, the task needs no evidence; a guard still refuses it.
4. IF it prints a `REFUSED <project>/<id>: guard: ...` line, THEN show me the guards (a running session, an open or unreadable PR, unpushed or uncommitted work, or a child with one) and ask whether to drop anyway. Only on my yes, run `<stale> drop --guarded <dir> --why "<reason>"`. IF it prints any other `REFUSED` line, THEN show it and stop.
5. On `DROPPED`, tell me in one line: the folder stays where it is until `/tempo:stale` or `/tempo:distill` archives it, and `/tempo:resume <task> revive` brings it back. Worktrees and branches stay until `/tempo:cleanup` or `/tempo:stale` finishes them.
6. Never change the task state, remove a worktree or branch, or move a folder by hand. The drop goes only through `<stale> drop`.
