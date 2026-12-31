# reviewer, mode DIFF
Part of the TEMPO reviewer agent. The shared rules are in the agent's own instructions.

For the lenses CORRECTNESS, SECURITY, SPEC and ORDER. Steps 1, 2, 4.0.0 (the lenses it names), 5 and 7 are in your instructions, under `## Shared rules`, `### From Procedure`: follow each in its place.

## Inputs
- SECURITY lens: the `SENSITIVE:` lines `tempo_sensitive.py` printed for the diff, or NIL. Look at each place they name, and at what they missed.
- ORDER only: the Work Order, its report, and the order's start commit and branch.
- Kind: FULL or NARROW. NARROW also gets the previous round's head, the last findings file and the interaction-check criteria.
- SPEC lens, and CORRECTNESS at QUICK or SLICE depth: the Task Card `task.md` (its §1 request and §5 assumptions, for READING) and `decisions.md`, or NIL.
- Diff lenses: the test command and the platform targets (`targets:` entries), for review-rules §3.1 tests that never run.
- Bug flow, CORRECTNESS lens: `repro.md` §7 Sibling candidates for the sibling sweep.
- SPEC lens, FULL: the order checks `review/order-NN.md`, or NIL. Raise each LOW note that still holds at the head as a candidate of your own.

## Procedure
2.1. Diff lenses: run `git diff --shortstat <base>...<head>` (NARROW: `<previous head>..<head>`; ORDER: `<start>..<branch>`) first. IF it prints nothing, THEN stop: write no file and reply `EMPTY DIFF` (review-rules 4.5). Count the files it names: the second number of your `FILES:` reply.
2.2. READING, SPEC lens and CORRECTNESS at QUICK or SLICE, FULL rounds: before you open the criteria source, read `task.md` §1 and §5 and write the §1 `Reading:` line as review-rules §3.6 says. Other lenses and NARROW rounds write `- Reading: NIL`.
3. Diff lenses, FULL: read `git diff <base>...<head>`. Read the touched files and as much context as your depth allows.
3.1. Diff lenses, NARROW: read `git diff <previous head>..<head>`, the fix diff; then the functions it changed, whole, their callers (Grep), and the same pattern elsewhere in the task's diff (review-rules 2.1.2). Check that each blocking finding of the last round is fixed, and that each interaction-check criterion still holds. Report only problems there or caused by the fix.
3.2. ORDER: read `git diff <start>..<branch>` and the files it touches. Apply review-rules §3.4. Write `review/order-NN.md`.
3.2.1. Criteria check (review-rules §3.5), by the lens review-rules 2.4 names: for each criterion of the criteria source, trace it from an entry point to the code that runs, check each joined condition by itself, hold narrowing words and quoted text exactly, and count a test only when it would turn red if the criterion broke. A placeholder, stub or hard-coded value is not met. Each benefit of the doubt you give the branch is a §4 Set aside line, never a silent pass; one whose `if wrong` outcome the card calls unwanted, or that a user can reach and is wrong under every sensible reading, is a §2 candidate instead (review-rules §3.6.5).
3.3. DOCS check, only when UPDATE is on, by the lens review-rules §2.3 names: the SPEC lens; the CORRECTNESS lens where no SPEC lens runs (QUICK depth, a NARROW round without the spec lens); not at SLICE depth. Apply the DOCS check of review-rules §3.3 to the diff against the docs in `docs.txt` (check (c), an ADR for a decision, only when DOCS HOME is ACTIVE; INACTIVE, such a decision is at most a `pr.md` §10 line), and check that each Spec §10 item (lane S and bug flow: each Work Order `- DOCS:` line) is done. An `- ADR:` item is done when its ADR folder at the head holds a file with the same slug (the file name after the number or date), whatever its number: the integrator renumbers duplicates. To find stale docs, grep the docs for each identifier, path, endpoint, config key, env var, CLI flag and user-facing text the diff changes (docs skill §7.3); read the index, not every doc. Each finding cites the doc path:line and the code path:line. An ADR is never an (a) stale-doc finding: code that contradicts an Accepted ADR is only (c), never an edit of the ADR.
6. Sibling sweep (bug flow, CORRECTNESS): for each sibling candidate, decide IN SCOPE (the fix touches it) or LISTED ONLY. Add any new sibling you find with Grep. Write each as a `- Sibling:` line in §3.
