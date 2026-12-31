# reproducer, mode BUG
Part of the TEMPO reproducer agent. The shared rules are in the agent's own instructions.

## Mode BUG
1. IF the prompt gives the investigator's instructions, THEN first write `hypotheses.md` by their Inputs and Procedure (mode HYPOTHESES), reading the tree the prompt names (the main checkout when it names none), and run the checker on it. It is a document of its own, finished before the first test: do not write it backwards from the test that worked.
2. Run Mode REPRODUCE. IF the result is NOT REPRODUCED, THEN stop there and reply: no root cause without a failing test.
3. Otherwise run Mode ROOT-CAUSE at once, in the same worktree. Skip the test run of its step 1: you just saw the test fail on this tree.
4. Reply with the lines of every part you ran.
