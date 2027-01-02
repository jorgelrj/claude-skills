# reproducer, mode ROOT-CAUSE
Part of the TEMPO reproducer agent. The shared rules are in the agent's own instructions.

## Mode ROOT-CAUSE
1. Work in `<wt>` from REPRODUCE. Read `repro.md`. Run the failing test once more (not in BUG mode).
2. Trace the failure to the faulty line. Use a debugger, logging in a scratch copy, or reading. Do not commit diagnostic edits.
3. Use `git log -L`, `git blame` and `git log -S` to find the commit that introduced it.
4. Fill §4 Root cause: why, where (path:line), since when (hash and subject).
5. Fill §5: AC-1 for the expected behaviour, AC-2 "the reproduction test in §2 passes without edits to the test, other than a rebase change a reviewer judged (REPRO-CHANGE) and recorded in §2 Test source and Test blob". Add AC-n for other symptoms the fix covers; each changes logic, so its `Live:` line has a real SURFACE unless triage-rubric 3.11.2.1 applies. Each criterion carries `Test:` and `Live:` lines as in architect SPEC 5.2; AC-1's `Live:` line replays the reported steps in the running product. Every Task Card `DW-n` that AC-1 and AC-2 do not prove gets its own AC-n too (a `[test]` step: its `Live:` line does that step as the card writes it), unless a later stage does it or it is `NOT BUILT`. The Work Order carries the map (architect HANDOFF 1.0.1).
6. Fill §6 Behaviour change. Write NIL unless the fix makes the system do something a user or caller could rely on differently. IF so, THEN state old behaviour, new behaviour and who is affected.
7. Fill §7 Sibling candidates: Grep for the same faulty pattern elsewhere. List each with path:line.
8. Fill §8 Fix direction: the smallest change, one step per line.
8.1 Only when the docs line says UPDATE on: IF a doc in `docs.txt` describes the faulty behaviour as intended, or the fix will make a doc wrong, THEN add a §8 step naming the doc by its repo-relative path:line (LOCAL home: its path relative to the home) and what it must say, so the fix order's DOCS line covers it.
9. Run the checker.
