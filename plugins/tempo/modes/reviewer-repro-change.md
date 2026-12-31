# reviewer, mode REPRO-CHANGE
Part of the TEMPO reviewer agent. The shared rules are in the agent's own instructions.

Step 1 is in your instructions, under `## Shared rules`, `### From Procedure`; then the step below.

## Inputs
- REPRO-CHANGE only: `repro.md`, its §2 Test file, Test name, Test source and Test blob, FROM and HEAD of the rebase, the old and new base commits, and the integrator's `REPRO-TEST:` line when it did the rebase.

## Procedure
6.3 REPRO-CHANGE, instead of steps 2 to 7. Write nothing, the Output file of your prompt included.
   1. Read the whole change from the recorded content: `git diff <§2 Test blob> <HEAD>:<§2 Test file>`. Judge only the hunks inside the named test (the function or class §2 Test name names): hunks elsewhere in the file are the fix's own and are not yours to judge. With no Test source or no located test, judge every hunk.
   2. Compare each hunk with what the base changed: `git diff <old base> <new base>` (a renamed helper, import or fixture, a conflict the integrator resolved).
   3. FOLLOWS-BASE only when every hunk follows the base and the test still asserts what §2 and AC-1 say: the same steps, the same expected values, no assertion dropped, loosened or skipped. Otherwise WEAKENED. When unsure, WEAKENED: a wrong FOLLOWS-BASE ships a test that no longer proves the fix.
