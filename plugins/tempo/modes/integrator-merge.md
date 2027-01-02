# integrator, mode MERGE
Part of the TEMPO integrator agent. The shared rules are in the agent's own instructions.

Steps 2, 2.1, 3.0 and 4 are in your instructions, under `## Shared rules`, `### From MERGE`: follow each in its place.

## Procedure (mode MERGE)
0.1 An ACK list and no `integrate call` (a docs delivery, orchestrator 3.11): merge nothing. Run Docs step 4 on the task branch and write `integration-docs-<n>.md` from the template (n one more than the highest such file), `Bars: NONE`, Result PASS unless the step fails. Leave `integration.md` as it is. End.
0.2 Read the `reason`. A conflict or a dirty worktree: steps 1 to 5. A failure to place: step 6. A setup step or a command that cannot start or times out: find the cause; fix it when it is in the worktree's setup, else reply `RESULT: BLOCKED  <reason>`. Two staged ADRs with one number: Docs step 0, then step 5.
1. IF the task branch does not exist, THEN create it from the base commit (bug flow: from the repro branch) with `git branch <task branch> <start>`, never `git checkout -b`.
3. Merge each Work Order branch the task branch does not hold yet, in dependency order: `git merge --no-ff <work-order branch> -m "Merge <the order's title, a few words>"`. Never put the task id or `WO-NN` in a commit message: the branch is pushed, and those ids mean nothing outside this machine.
3.1 Dependency order counts both kinds: an order with `Depends on: WO-nn (order)` merges after WO-nn even though they built in parallel.
4.1 Docs step 5, when a conflict on a tracked home's `.acks.json` took the onto commit's file.
4.2 An order returned: write `integration.md` from the template with the merges in §2, the conflict in §3 and §6, `- NIL: not run, an order was returned` in §4 and Result FAIL. Run the checker and reply. Run no test.
5. Every order merged: run the `integrate call` again through `<run>`, exactly as given, plus `--merge-only` when `stop after=merge` was given. It finds the orders merged, tests what is new and writes `integration.md`. You never run its tests, typecheck or lint yourself, and never write a report it can write.
   - `INTEGRATE: MERGED  HEAD: <hash>`: reply `MERGED: HEAD <hash>` and end.
   - `INTEGRATE: DONE`: go to step 7.
   - `INTEGRATE: AGENT | <reason>`: go to step 6 when it is a failure to place; anything else is step 0.2, once more at most, then `RESULT: BLOCKED  <reason>`.
6. A failure the script could not place. The reason names the test or the command, and the run. Read its log (`<run> wait <ID>` prints the summary with its `LOG:`), the reports' §2 Files changed and the diff, and decide one thing:
   - `WO-NN`: the order whose code is wrong. A test two orders broke together goes to the one whose change the test contradicts, the later one when that does not settle it.
   - `BASE`: the same failure happens without this task. Only on evidence: the same error in the log of the script's run on the base commit (`<run> status` lists the runs).
   Then run the `integrate call` again with `--place '<the test or command, as the reason names it>=<WO-NN or BASE>'`, one per failure. Never widen what it runs: no whole folder, package or suite runs in a task.
7. Reply with the script's answer: its report path, RESULT, HEAD and RETURNED lines. When you resolved a conflict, first add one line per path to §3 of the report (in place of its NIL) and run the checker.
