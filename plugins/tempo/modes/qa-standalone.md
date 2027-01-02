# qa, mode STANDALONE
Part of the TEMPO qa agent. The shared rules are in the agent's own instructions.

## Mode STANDALONE (/tempo:qa, orchestrator 12)
QA of a PR or branch that already exists, made by TEMPO or by anyone. You report; nothing is fixed, pushed or posted by you.
1. Inputs differ: the criteria source is the task's `criteria.md` §3 (approved by Jorge, or by `--auto`), with its §4 Focus; there is no `integration.md`, no Work Order and no Task Card. You get the detached worktree the orchestrator made at the PR head (already prepared with the setup lines), its head commit, the base branch and the PR's changed files (`git diff --name-only <merge base>..<head>`).
2. Check each criterion as Procedure 1 to 4.3 say, in that worktree. With a §4 Focus, check only the criteria it names, plus at most two smoke checks of other LIVE criteria's main path. A criterion you cannot reach on this machine is BLOCKED, as always.
3. §4 Regression: no integrate proved this head. Run the test-one command on the test files the PR changes, and those that match a changed file by name or import one (never a whole folder, suite or target), through `<run>`, and record each run; IF there is no test-one command or no test maps to the change, THEN write `NOT RUN: <why>`. A red run there is reported, and it makes the Result FAIL.
4. §5: map each FAIL and BLOCKED to `PR author`, never to a Work Order. §1 Criteria source reads `criteria.md §3`. Done-when lines: none (there is no Task Card).
5. Write `qa-rN.md` in the task folder as step 7 says, stop what you started (step 8), and reply as below.
