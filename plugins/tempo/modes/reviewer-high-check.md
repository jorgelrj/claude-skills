# reviewer, mode HIGH-CHECK
Part of the TEMPO reviewer agent. The shared rules are in the agent's own instructions.

Step 1 is in your instructions, under `## Shared rules`, `### From Procedure`; then the step below.

## Inputs
- HIGH-CHECK only: the raw files with the HIGH candidates, their names (`<LENS> C-n`), base and head, `task.md`, `spec.md` and `decisions.md` (or NIL), and the output path `review/check-<round>.md`. Your verdict is the second look: you did not write these.

## Procedure
6.2 HIGH-CHECK, instead of steps 2 to 7: do review-rules §3.8 and write only its verdict lines to the output file. No template, no checker.
