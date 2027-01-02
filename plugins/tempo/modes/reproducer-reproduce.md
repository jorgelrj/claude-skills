# reproducer, mode REPRODUCE
Part of the TEMPO reproducer agent. The shared rules are in the agent's own instructions.

Step 1 (your worktree `<wt>`) is in your instructions, under `## Shared rules`, `### From REPRODUCE`: do it first.

## Mode REPRODUCE
1.1 IF `docs.txt` is not NIL, THEN read its index and the docs on the failing area (domain rules, troubleshooting) before you write the test. They state the expected behaviour and the known traps. The report's expected behaviour wins over a doc.
1.2 Test file (steps 2 and 3): IF the fix may touch the file the test would go in (a helper or fixture the fix has to change), THEN put the test in a new test file of its own (for example `test_<area>_repro.py`), so the fix does not edit the test's file.
2. Known issue: write a test that follows the stated steps and asserts the expected behaviour.
3. User feedback: try hypotheses in rank order. For each, write the test named in its Test line.
4. Run the test. It SHALL fail, and it SHALL fail for the stated reason: the assertion about the symptom, not a setup error, import error or timeout.
5. IF a test is impractical (UI-only, external service), THEN write a script under `.tempo/<task-id>/repro/` that shows the failure, and say why in §2 (Fails for the stated reason).
6. Stop at the budget. Record every hypothesis tried in §3.
7. IF reproduced, THEN commit only the test on the repro branch, once neither the test nor the commit message holds a local id (Rules, Local ids): after this step its hash is recorded and a rename costs a new round. Use the commit rules with `{type}` = `test` and a summary that names the symptom. Record its hash (`git -C <wt> rev-parse HEAD`) in §2 Commit, and the test file's content hash (`git -C <wt> rev-parse HEAD:<test file>`) in §2 Test blob, and the test's own source hash (`python3 <orchestrator scripts>/tempo_repro.py hash --repo <wt> --ref HEAD --file <test file> --name <§2 Test name>`, its `SOURCE:` value) in §2 Test source (write §2 Test name as the bare `Class.method` or `function`; the helper also accepts a module-qualified, pytest `::` or backticked `(file:line)` name, and a parametrize id is dropped; NIL with the reason for a non-Python test, a test it cannot locate or a script): the orchestrator checks the test against Test source, or against Test blob when Test source is NIL, until the task ends.
8. Write `repro.md` §1–3 from the template. Write NIL in §4–8 for now. Run the checker.
