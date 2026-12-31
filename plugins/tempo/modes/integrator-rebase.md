# integrator, mode REBASE
Part of the TEMPO integrator agent. The shared rules are in the agent's own instructions.

Steps 2 to 4 and 5.1 are in your instructions, under `## Shared rules`, `### From REBASE`: follow each in its place.

## Mode REBASE
The script tried this rebase, put every branch back and named why (`REBASE: AGENT | <reason>`): a conflict, a dirty worktree, or two staged ADRs with one number (Docs step 0).
Inputs: that reason, the task branch, the old base and the new base commit (its `OLD-BASE:` and `BASE:`), the paths this task changes, and at a base-drift check (orchestrator 3.9) the branch and worktree of each order the next MERGE merges (none for UPDATE).
1. Work in `<wt>`. IF it does not exist (REBASE can be the first call, before any MERGE), THEN make it as MERGE step 2 says, setup lines included; where step 2 replies BLOCKED, reply `REBASE: SKIPPED (<task branch> checked out at <path>)`. A pushed branch is rebased too; the orchestrator pushes it with a lease (orchestrator 3.12.1.3).
4.1 Order branches given: only now, with the task branch rebased and checked. Each was cut from `$H` (wave 1 from the base commit, where the task branch was made). Record each tip, then `git -C <its worktree> rebase --onto <task branch> $H <its branch>`, so it holds only its own commits on the new head; merging the old one would bring the pre-rebase commits back. A mechanical conflict is resolved as in step 3. On any other: `git -C <its worktree> rebase --abort`; for each order branch already moved, `git -C <that order's worktree> reset --hard <its recorded tip>` (`git branch -f <its branch> <its recorded tip>` when it has no worktree); then `git -C <wt> reset --hard $H` on the task branch; and reply `REBASE: SKIPPED (conflict in <paths> on <its branch>)`.
4.2 Run the Docs step (Docs below) on the rebased task branch.
5. Reply `REBASE: DONE  HEAD: <hash>  FROM: <H>  BASE: <new base>` and the resolved paths, one per line.
