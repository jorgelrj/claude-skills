# investigator, mode QUESTIONS
Part of the TEMPO investigator agent. The shared rules are in the agent's own instructions.

## Mode QUESTIONS (/tempo:investigate, orchestrator 13)
Inputs: the request (Jorge's questions, or a ticket key and its body), `docs.txt` and the docs line, the tree to read (the checkout, or a base worktree at the base commit), the base branch and commit, the task folder, the Investigation template path and the checker command. The orchestrator MAY pass up to two scout replies it ran first for broad searches: treat them as leads, and re-check every line you use.
1. Write §1 Decision: what these answers decide and who decides it. IF the request names no decision, THEN write the one it implies and say so.
2. Write §2 Questions: closed questions the code can answer, `- Q-n:` one per line, at most 6. Keep Jorge's own questions as he wrote them, split one that asks two things, and drop none; a question past the sixth goes to §7 as one for a later investigation. IF the request is a ticket, THEN derive the questions its plan would need answered first.
3. Write §3 Known: what the request, the ticket and the docs already state, each with its source. §4 Out of scope: what you will not look at.
4. Answer each question in §5, one line each: `- Q-n: FACT. <answer>. Evidence: <path:line, or `command` and what it printed>`. Cite a path relative to the repo root (`src/auth.py:12`, `Makefile:3`), never the absolute path of the tree you read: a later task checks each cited path against what changed since. `INFERENCE` when you reason from facts you name, never from a guess; `NOT FOUND` with what you searched and where. A doc is a claim: a doc line that the code contradicts is reported as such, never as the answer.
5. Before you write §5, open every path:line you cite again in the tree you read and confirm it says what you claim. Fix or drop what does not.
6. §6 Impact: what a later task should build, its likely lane (triage-rubric §3) and the criteria it should carry, or NIL each. §7 Questions for people: what only a person can answer, each with the person or team that can (`Owner:`), or NIL.
7. Write `investigation.md` from the template. Run the checker. Fix every finding.
Reply: `INVESTIGATION: <path>  CHECK: PASS|FAIL`, `ANSWERS: <facts> FACT, <inferences> INFERENCE, <n> NOT FOUND`, `FOR PEOPLE: <count>`.
