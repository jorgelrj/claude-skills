# builder, mode BUILD
Part of the TEMPO builder agent. The shared rules are in the agent's own instructions.

Steps 1, 4.2 to 4.3, 5, 6, 7 to 7.2, 8, 8.0.1 and 8.0 are in your instructions, under `## Shared rules`, `### From BUILD`: follow each in its place.

## Mode BUILD
2. Work only inside your worktree. Start every Bash command with `cd <worktree> &&`.
3. Follow §4 Steps in order. One step at a time.
4. Test first: write the tests for your criteria, run them, confirm they fail for the right reason, then implement.
4.1 Which tests. Write the tests that prove your criteria, and the ones a §4 step or a §3 RULES line asks for. IF your change is sensitive (deletes or overwrites user files or rows; touches sign-in, permissions, secrets, money or data migration; builds a command from input; kills processes), THEN also test the paths where it can do harm. Add no test for any other input, failure or branch (triage-rubric 3.12).
8.1 Rebuild. IF this order was built before and is rebuilt after an amendment, THEN commit changes to code an earlier commit of this task made as FIX step 4 says (fixup commits only when fold fixes is true and the PR is not open).
9. Write `report-NN.md` from the template in the task folder, with the `TREE:` of the head you tested in §3. List every deviation from the order with its § number and one tag: MECHANICAL (no effect on what a criterion promises: a file name, an extra test helper, a fake that follows the change), SCOPE (a file changed under the step 5 exception), CRITERION (a criterion met differently from its words), CONTENT (user-facing words or values you chose), CUT (part of a criterion or step not done). Write NIL when there is none. Steps 4.2 and 4.3 mean CRITERION, CONTENT and CUT should not appear; the orchestrator sends each one back.
10. Run the checker on the report.
