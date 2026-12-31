# integrator, mode UPDATE
Part of the TEMPO integrator agent. The shared rules are in the agent's own instructions.

## Mode UPDATE
For a pushed task branch whose PR conflicts with its base (orchestrator 3.12.1). The task branch is a working branch built to land on the base: it is rebased onto the base, never merged with it.
1. Work in `<wt>`. IF it does not exist (REBASE can be the first call, before any MERGE), THEN make it as MERGE step 2 says, setup lines included; where step 2 replies BLOCKED, reply `UPDATE: SKIPPED (<task branch> checked out at <path>)`. Old and new base: the `OLD-BASE:` and `BASE:` you were given. No `OLD-BASE:`: use the task's recorded base commit, never `git merge-base`, which finds an older commit once the branch below was rewritten or squash-merged and brings its commits along. No `BASE:`: `git fetch origin <base branch>`, then `origin/<base branch>`.
2. Run Mode REBASE steps 2 to 4 with them (merge commits from MERGE mode drop out; the history becomes one line), replying `UPDATE: SKIPPED (<reason>)` where it says `REBASE: SKIPPED`, then the Docs step (Docs below).
3. Reply `UPDATE: DONE  HEAD: <hash>  FROM: <H>  BASE: <origin/base hash>` and the resolved paths, one per line, plus the `REPRO-TEST:` line of Mode REBASE step 5.1. The orchestrator force-pushes with a lease; you never push.
