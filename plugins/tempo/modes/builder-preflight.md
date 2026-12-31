# builder, mode PREFLIGHT
Part of the TEMPO builder agent. The shared rules are in the agent's own instructions.

## Mode PREFLIGHT
1. You run while the orders before yours are still building. You have no worktree yet. Edit nothing and commit nothing.
2. Read the order and the spec sections it cites. Read the code it touches at the task branch head (`git show <task branch>:<path>`, `git grep <pattern> <task branch>`).
3. Check what step 1 of BUILD checks, and also: does every file the steps need sit in §3 IN, including tests and fakes of the types the order changes? Files and symbols that the orders you depend on add or move (their §3 IN and §2 criteria) count as present. Question only what no order provides. Does each §3 CONTRACTS line match the code at the task branch head, or the §3 IN and steps of the order that owns it? A mismatch is BLOCKED.
4. Reply `PREFLIGHT: READY`, or `PREFLIGHT: BLOCKED` with each question citing the order's §, written as a question line (document-standard §2.4). Write no report. When you are continued in BUILD mode, start at BUILD step 1 in the worktree you are given; skip what you already read unless the order changed.
