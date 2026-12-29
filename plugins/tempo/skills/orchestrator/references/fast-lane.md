# The fast lane

Part of the TEMPO orchestrator skill, read only when its case comes up. The numbers are those of the skill: a number that is not here is in `../SKILL.md` or in the file its line names. `<orch>` and every other `<name>` mean what SKILL.md section 0 says.

1.0.10 Fast lane (`--fast`, `--no-fast`). Remove the flag from the request text.
  - ON: the request carries `--fast`, or `gates.fast_lane` is true (1.3) and it does not carry `--no-fast`. A fleet or campaign worker reads the flag from its own request.
  - It is for one feature or bug in one repo. `--lane M`, `--lane L`, PLAN-ONLY, a workspace and `--onto` turn it OFF.
  - ON: pass `--fast` to `init` (1.9). `<state> show <dir>` then says `Fast`, and a resume or a compaction reads it there. Tell Jorge in the route-chosen line: "Fast lane: ON".
  - `--quick` and `--lane S` set the lane as 1.0.1 says and, with the fast lane ON, take this path. IF Jorge wrote one himself, THEN also pass `--keep-lane`: no limit raises the lane (3.1.1 step 4). In a fleet or campaign worker (`printenv TEMPO_FLEET` prints a name) the lane is the batch's guess, not his word: do not pass it.

### 3.1.1 The fast lane
The same document rules, stops, worktrees and scripts as any S lane. What changes is who does the work: the orchestrator writes the Task Card and the Work Order, and a script checks the criteria.

| Type | Agents, in order | One more |
|---|---|---|
| Feature | `builder`, `reviewer` | `qa`, for a criterion the script leaves (a screen: WEB, ANDROID, IOS) |
| Bug | `reproducer`, `builder`, `reviewer` | the same |

1. Fit. You decide it, from the request, the ticket and one search. Call no agent for it.
   1. Write `task.md` from its template, `Issued by: orchestrator`, as the rubric says: the Done-when lines word for word (rubric 2.10), Size S, the route of this lane. Run the checker. Feature: run `<search> <dir> --repo <repo> --ref <base commit>` and read the files it names first.
   2. It fits when ALL hold: Target and Outcome are clear; at most 3 production files and about 150 production lines are expected; nothing sensitive (review-rules 2.2) and not Critical (rubric 3.10); no new dependency, no new screen, no concurrency, no CI file; no COSTLY question (rubric 2.11) and no missing source (1.3.3); one repo.
   3. IF it fits, THEN run `<state> set <dir> --lane S` and `<state> log <dir> TRIAGE task.md PASS --to HANDOFF` (bug: `--to REPRODUCE`).
   4. IF one does not hold, or you doubt one, THEN run `<state> set <dir> --fast off` and call `triage` as 3.1 says; it writes `task.md` anew. A lane Jorge set himself skips the size and risk conditions, never an unclear Target or Outcome, a COSTLY question or a missing source.
2. Brief. EXPLAIN (3.6.1) comes before 2.1 while it is pending: right after the fit, for a bug after 3.5. Bug first: 3.4 and 3.5 with one `reproducer` in mode BUG, always a failing test. IF §2 Result is NOT REPRODUCED or §6 Behaviour change is not NIL, THEN step 7, and the stop those steps name.
   1. Write `wo-01.md` from its template, `Lane: S`. Call no `architect`. Feature: the criteria come from the Task Card. Bug: they are `repro.md` §5 word for word but for the `Live:` part, which takes the form of 2.2, the steps are its §8, and the order forbids edits to the reproduction test.
   2. Each criterion has its `Test:` command, whose output counts the passed tests (Go: `go test -v`), and its `Live:` part (rubric 3.11). A `Live: CLI` or `Live: API` one also gives the one command that shows it: `Check: <command> · Expect: <what it shows>`. Expect is a list of an exit code (exit 0), an HTTP status (201) and texts the output holds, and nothing else, with only the texts in backticks: the script leaves any other word, a `not` too, to `qa`. An API one always gives the status, its command calls the surface's `url` from `<cfg> qa` and prints the response head (`curl -sS -i`). A criterion with a `Setup:` goes to `qa`, so write none a test can do: IF its `Test:` runs the command itself, as a process, and asserts what it prints or leaves behind, THEN that one test is the `Check:` (`<the test command> · Expect: exit 0`), with no `Setup:` or `Do:`, and the order tells the builder that the test runs the real command. §2 has the Done-when map: each step names its AC tags, or starts with the later stage that does it (`Ship`, `PR`, `CI` or `Docs`).
   3. §3 IN lists every file, §3 DOCS what docs skill §7.1 asks, §5 the exact commands. Take the commands from `<cfg> cmd` and `<cfg> bars`, as 3.7 does.
   4. Run the checker, then `<state> log <dir> HANDOFF wo-01.md PASS --to BUILD`.
3. Build with one `builder` (3.8), then the scripted integrate with `--kind LAST` (3.9). Start the review after the integrate, not beside it.
4. Limits. Run `<lane> <dir> --repo <repo> --base <base commit> --head <head>` after the integrate of the build and of each fix, before the review. The audit runs it again before SHIP.
   - `LANE: S`: go on. With `kept (set by Jorge)`, write `Lane S kept (set by Jorge): <the reasons>` to `<dir>/lane.md`; review-rules 2.2 still holds, so a sensitive change gets its security reviewer too.
   - `LANE: M | <reasons>`: step 7.
5. Review (3.10) with one `reviewer`, lens CORRECTNESS, depth QUICK, which also runs the criteria, READING and DOCS checks. UPDATE on: give it the TASK docs of `<docs> status --since <base commit>`. There is no docs delivery (3.11): a doc finding goes to the builder, and a TASK doc still stale before SHIP goes to `pr.md` §10. A HIGH candidate gets its check (3.10.4). IF a finding blocks, THEN one fix by the same builder, integrate, step 4, and one NARROW re-review. IF a HIGH finding is confirmed, or one still blocks after that fix, THEN step 7.
6. Criteria. After the review passes, run `<run> --task <dir> --in <git.worktree_root>/<task-id>-int --label criteria -- <crit> <dir> --repo <repo> --worktree <git.worktree_root>/<task-id>-int --head <head> --out qa-r<N>.md`, N one more than `counters.qa`.
   - Exit 0: IF `<sens>` on the task's diff prints a `SENSITIVE: DELETE` or `SENSITIVE: MIGRATION` line, THEN call `qa` with the report and those lines first: it runs that path twice, on copies (qa 2.6.2). Otherwise, or on its PASS, log QA PASS. Then the audit after QA, and SHIP (3.11, 3.12).
   - Exit 1: the failing criteria are a QA FAIL (3.11): the fix, step 4, a NARROW review, this step again. A Done-when step that fails with no failing criterion is a gap in the order's map: correct `wo-01.md` §2 and run it again.
   - Exit 3: `LEFT:` names criteria it could not run. Call `qa` (3.11) with the report and those tags. It writes over their lines. The other lines stay.
   - Exit 2: correct what it names. Never write a result into the report yourself.
7. Move to lane M, with the work kept. WHEN: step 4 says M, the bug cannot be reproduced, the root cause changes behaviour, a HIGH finding is confirmed, or a finding blocks after one fix. Not for a lane Jorge set himself: that one goes on by the rules of an S lane.
   1. `<state> set <dir> --lane M --fast off`. Tell Jorge in one line `Lane S → M: <the reasons>`, and write it to `<dir>/lane.md`.
   2. Commits, order, reports and reviews stay. Nothing is planned or built again.
   3. The task now owes M's lenses: the next review round is FULL on the current head, with correctness and spec (criteria source `wo-01.md` §2 or `repro.md` §5), and security when review-rules 2.2 applies. `<state>` refuses QA without it.
   4. Then QA, docs and SHIP as any lane M (3.11).
   5. A plan problem stays 3.10.5.1's: call `architect` to amend `wo-01.md`.
