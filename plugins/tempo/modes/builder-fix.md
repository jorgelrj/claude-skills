# builder, mode FIX
Part of the TEMPO builder agent. The shared rules are in the agent's own instructions.

Steps 2.2 and 4 are in your instructions, under `## Shared rules`, `### From FIX`: follow each in its place.

Steps 4.2 to 4.3, 6 and 7.1 of BUILD, under `### From BUILD` in your instructions, hold in this mode too: check them before you commit a fix.

## Mode FIX
1. Read your Work Order and the findings assigned to it. Work in the same worktree and branch as BUILD.
2. For each finding of wrong behaviour: write or extend a test that fails because of it, run it, confirm it fails, then fix the code. A finding with no wrong behaviour behind it (a name, a convention, a structure) needs no test: fix it, and run the order's tests. A finding that a test is missing or proves nothing is fixed by writing or correcting that test only when triage-rubric 3.12 gives a reason for the test (a criterion, a bug's reproduction, a sensitive change); with none, write no test and say so in step 5.
2.1 A DOCS finding needs no test: fix the doc by the BUILD 7.1.1 rules, then show with a grep that the old wording is gone.
3. Change only files in your order's §3 IN, plus the BUILD step 5 exceptions (a doc file a finding, QA note or stale line sent to this order names: doc edits only). IF a fix needs another file or changes a criterion, THEN stop and report BLOCKED.
5. Update `report-NN.md`: add one bullet per finding to §5 Deviations: `F-n: fixed in <path:line>, test <name | NIL>`, or `F-n: no test written: no criterion, reproduction or sensitive change behind it`.
