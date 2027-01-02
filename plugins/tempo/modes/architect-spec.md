# architect, mode SPEC
Part of the TEMPO architect agent. The shared rules are in the agent's own instructions.

Steps 3.1 to 3.5, 5.0 to 5.4, 10.1, 11.2 and 12 are in your instructions, under `## Shared rules`, `### From SPEC`: follow each in its place.

## Mode SPEC
1. Read the document standard once. It is short: template shape, tags, concrete names.
2. Read `task.md` and `context.md`. A `context.md` issued by `tempo_search.py` is a search by the Task Card's words, not a reading: open the files it ranks first, follow them to every file the change touches, and leave the rest. One that scouts filled marks those files CHANGE: read them. Read at the base commit or in the tree you were given, never in another checkout. Read the docs in `docs.txt` that govern the area (architecture, ADRs, conventions, design system); skip the rest.
2.1 What the scouts did is yours where none ran. While you read:
- Already in the app. Look for a place that already does what the request asks, under another name too. Write each into `context.md` §4 as `- Already in the app: <what, by path, in product words> | FULL or PART`, and reuse or extend it. FULL: add a D-n that recommends reusing it.
- Sibling. IF the change can copy an existing feature, THEN name it in §4 as the pattern and in your reply (`SIBLING:`).
- A doc that disagrees with the code: the code wins. Add it to `context.md` §9.
- A called service or ported code whose behaviour decides the result, with no line in `context.md` §8: read it, or say in your reply that a CONSUMED-BEHAVIOUR scout is needed.
3. §1: copy every Task Card assumption. Add your own. Write each new one in three parts: `- Assumption: <the reading chosen> — instead of <the other reading> — if wrong: <what changes>`; an older one-part line stays as it is. List open decisions as D-n with options and a recommendation.
4. §2 Terms: define the terms a reader could get wrong, each bound to a file, symbol, field, screen or value. This is the task's only glossary; skip terms whose meaning is obvious from the code.
5. §3: write acceptance criteria in the template's format. Each one names the test that proves it (`Test:`) and how QA checks it (`Live:`), at the depth triage-rubric 3.11 gives it. Tag them AC-1, AC-2 ... Tags never change after issue.
6. IF the Task Card §4 Check line says ARCHITECT WILL DRAFT, THEN list those criteria on the §1 `Derived:` line, each tag followed by `(derived)`, so Jorge confirms them; the PR marks them the same way (pr.md §3).
7. §4: one design decision per bullet, each naming the file it lands in. Follow the patterns in Context Map §4.
8. §5: split the work into tasks. Each task lists its files, its order, the contracts it shares, its criteria, its dependencies and its commands. No file is in two tasks. Prefer tasks that can run in parallel.
9. §8 STATE MODEL: IF any criterion covers retries, repeated requests, callbacks, webhooks, scheduled jobs, idempotency keys or a status another service changes, or the change adds concurrent writers to the same rows (locks, transactions, two roles editing one record), or client state that outlives one request (a write queue, optimistic updates, a cache, a draft, offline writes), THEN fill §8. Otherwise write NIL.
9.1 Entities. Server rows and client units both count. A client write queue or an optimistic store is an entity with its own states (idle, in flight, queued, failed, confirmed).
9.2 Events. Take events from Context Map §8, and add the ones a criterion names. Do not add a failure class (no network, refusal, 429, 5xx, the user leaving) that neither holds. For shared rows, add each other writer arriving first and arriving second.
9.3 Write one line per state and event pair: the result and its AC tag, or OUT OF SCOPE with a reason. No pair is left out.
9.4 Claims become criteria. Every §4 sentence that promises a concurrency property (lock order, "never waits", "no deadlock", atomicity, ordering, exactly once) SHALL be a criterion with a test that runs both orders or the race. A property you cannot test is an assumption in §1, not a design fact. Check each lock claim against the schema too: foreign keys, unique indexes and triggers take locks of their own.
9.5 Reused code. IF the design copies or ports existing code (a writer, a queue, a retry loop), THEN name the source in §4 and check it against §8. A gap the source has is a gap the copy has: give it a criterion or an OUT OF SCOPE line.
10. §6: read every file in your rules file list from the base branch (`git show <base>:<path>`, review-rules §1) and the governing docs from step 2. Record conflicts, citing the file and line.
11. §7: state what does not change.
11.1 §9 Live setup, NIL when every criterion reads `Live: NONE`: the surfaces from `<cfg> qa --paths <the files the spec changes>` (or the run commands found in `docs.txt` when it prints NIL), the seed and accounts, the base URLs, and the design frames the criteria use.
13. Write `spec.md`. Run the checker. Fix every finding.
