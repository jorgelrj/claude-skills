---
description: Finish TEMPO tasks whose PR merged, without a question. Moves the ticket, applies the local docs the PR left staged, removes the worktrees and deletes the branches whose work shipped. Asks only about work that never shipped. The scheduled job does the same by itself when it is installed.
argument-hint: [--dry-run]
---

Clean up finished TEMPO tasks: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<land>` is its landing script (0.30), `<br>` its branch script (0.10), `<docs>` its docs script (0.19).
2. Run `<land> run --repo <repo>`, with `--dry-run` when the words above include it. Do not ask first: it removes and deletes only what it proved to be shipped, and a second run changes nothing. IF it prints `NOT IMPORTED:`, THEN run the command that line names, which imports what an older TEMPO left, and run it again; on an `IMPORT WAITS:` line, show it to me and stop. Its docstring says what each line means.
3. Show me, grouped by task in a short table, the `LANDED:`, `TICKET:`, `DOCS:` and `ENDED:` lines and what the `CLEANUP:` lines removed. A remote branch's line names the PR it can be restored from. An `IGNORED` line names the git-ignored files that went with a worktree. A `SAVED` line names those that no build made (an edited `.env`) and the folder in the task folder that holds the copies: tell me the path. Name each `HOLD:` with its reason (a PR that merged only into the PR below it lands once that one is in the base), and say that `RETRY:` lines need nothing from me: the next run tries them again.
4. For each `LEFT:` line, say what it is and what I can do.
   - 4.1 `local doc: SKIPPED <doc> changed in your checkout <path>`: I changed that doc since the task copied it, so it was left alone. Offer to merge the task's copy in: `<docs> apply --task-dir <dir> --repo <repo> --home <home>` without `--keep-changed`.
   - 4.2 `local doc: CONFLICT <doc> <path>`: merge the live doc by hand from the file with the conflict markers, then run `<docs> apply --task-dir <dir> --resolved <doc> --repo <repo> --home <home>` (`--workspace <ws>` in place of `--repo` for a workspace doc, and `--layer package` for a package's).
   - 4.3 `ticket: ...`: move it by hand.
   - 4.4 `KEPT ...`: work that never shipped (commits in no base, uncommitted paths, submodule commits on no remote, more git-ignored files than it copies). Ask me once, for all of them together, what to do with each: ship it, keep it, or that I delete it myself. This is the only question of this command.
5. Run `<br> pushed --repo <repo>` and list its `PUSHED` lines: `tempo/` branches on a remote, pushed by older TEMPO runs. Say which have an open PR (`gh pr list --head <branch>`). Do not delete or rename them: deleting one is HARD-TO-UNDO (orchestrator 4.1) and Jorge's to run, and the push hook denies it in a TEMPO session. Give the exact `git push origin --delete <branch>` lines instead.
6. Never remove a worktree or delete a branch by hand, and never pass a branch or worktree the script kept to `git branch -D`, `git worktree remove` or `git push --delete`.
