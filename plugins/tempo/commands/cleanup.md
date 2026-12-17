---
description: Finish TEMPO tasks that are DONE. Remove their worktrees, delete their local work-order, repro and task branches once the work is in the task branch or the base, and delete their remote task branches once their PR merged or closed with the content in the base.
argument-hint: [--yes]
---

Clean up finished TEMPO tasks: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<br>` is its branch script (0.10), `<cfg>` its config script (0.7).
2. Run `<cfg> resolve --repo <repo>` and read `git.work_order_branch`, `git.repro_branch`, `git.worktree_root` and `git.delete_merged_local_branches`. Turn the branch names into patterns: `{nn}` becomes `*`, `{branch}` and `{name}` stay.
3. List the tasks: each `<repo>/.tempo/<task-id>/state.json` whose `stage` is DONE. Leave out a slice whose parent folder is in the same `.tempo/`: it goes with its parent. For each task left, run `<br> finish --repo <repo> --task <repo>/.tempo/<task-id> --worktree-root "<git.worktree_root>" --cfg "<cfg>" --wo-pattern "<pattern>" --wo-pattern "{branch}-wo-*" --repro-pattern "<pattern>" --repro-pattern "{branch}-repro" --dry-run` (the second pair catches branches from before 0.14.0), adding `--worktrees-only` when `git.delete_merged_local_branches` is false. It fetches, then looks only at that task and its slices: their worktrees, their local branches, and their task branches on origin.
4. Show me the WOULD-REMOVE, WOULD-DELETE and KEPT lines grouped by task, in a short table. A KEPT line that says commits are not in the task branch or the base, or that a worktree has uncommitted paths, is work that never shipped: name it plainly. A remote line names the PR it can be restored from. An IGNORED line names the git-ignored files (a build folder, an `.env`) that go with a worktree: show it under that worktree, so I can save one first.
4.1 Run `<br> pushed --repo <repo>` and list its PUSHED lines: `tempo/` branches on a remote, pushed by older TEMPO runs. They are not a task's own task branches, so `finish` leaves them. Say which have an open PR (`gh pr list --head <branch>`). Do not delete or rename them: deleting one is HARD-TO-UNDO (orchestrator 4.1) and Jorge's to run, and the push hook denies it in a TEMPO session. Give the exact `git push origin --delete <branch>` lines instead.
5. IF the words above include `--yes`, THEN run the same commands without `--dry-run`. Otherwise ask me once whether to go ahead, and run them without `--dry-run` only after I say yes.
6. Never remove a worktree or delete a branch by hand, never pass a branch or worktree the script kept to `git branch -D` or `git worktree remove`, and never delete a remote branch except through `finish`.
