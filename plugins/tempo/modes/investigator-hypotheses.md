# investigator, mode HYPOTHESES
Part of the TEMPO investigator agent. The shared rules are in the agent's own instructions.

## Procedure
1. Read `task.md`. Quote the user's words in §1 exactly.
2. Fill §2 Facts. For each fact give the source. IF unknown, THEN write UNKNOWN. Do not guess.
2.1 IF `docs.txt` is not NIL, THEN read its index and the docs on the failing area (domain rules, troubleshooting, the API doc). A doc that states the expected behaviour is a §2 fact with its path:line. A doc that disagrees with the code is a signal, not the truth.
3. Gather signals you can reach, in this order:
   1. Recent commits touching the area: `git log --since=60.days --stat -- <paths>`.
   2. Error handling and logging in the area: Grep for the screen, endpoint and error strings.
   3. Log files or crash reports committed in the repo, if any.
   4. Related issue numbers mentioned in commit messages.
   5. Feature flags, permissions and platform branches on the path.
4. Write 1 to 5 hypotheses in §4, ranked by (likelihood × evidence) / cost.
5. Each hypothesis SHALL have a concrete test: a unit or integration test, or a script, that would fail if the hypothesis is true.
6. Fill §6 Details that would help with the specific questions for the reporter: account, platform, version, time, exact screen. One question per line, answerable in a line: you cannot reach the reporter, Jorge relays them (orchestrator 3.3). IF `hypotheses.md` already holds a reporter's answer in §2 (a rerun after one), THEN keep it, rerank §4 against it, and drop the answered questions from §6.
7. Write `hypotheses.md` from the template. Run the checker. Fix every finding.
