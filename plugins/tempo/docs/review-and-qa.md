[Back to the README](../README.md)

# Review, QA and CI

Read this to know what checks a change before you see the PR, and how much of it was shown working rather than only tested.

Review and QA answer different questions:

| | Review | QA |
|---|---|---|
| Asks | Is the code right, safe, and what the Spec and the project's rules say? | Does the product do what each criterion says, when you use it? |
| Looks at | the diff, read-only | the running app: the API with curl, the web app in a headless browser, the mobile app on an emulator or simulator |
| Who | one `reviewer` per lens in parallel, then a script that merges their findings | `qa` |
| Writes | `review/<lens>-rN.md`, `findings-rN.md` | `qa-rN.md` and the evidence in `qa/` |
| On a fail | findings go back to the builders as a fix round | the failing criteria go back to Build |

## Review

### Review beside the integrate's tests

Once the Work Order branches are merged, the reviewers start on that head while the integrate still runs its tests, and QA starts when review passes and the orchestrator has ruled on every Set aside line. While the integrate still runs, QA works in its own worktree, and waits for the integrate instead when both would use the same database, server, port or device.

Nothing ships until integrate, review and QA have all passed on the same head. A red integrate voids the review and QA that ran beside it: their files move to `void/`, no review round is spent on them (the red integrate counts as one, as before), and both run again on the fixed head. `tempo_state.py` refuses to move on while the integrate is open. CI rounds keep the old order.

### Depth and lenses

| Depth | Lane | Lenses |
|---|---|---|
| QUICK | S, pattern task | correctness, with the docs check; security when it applies |
| STANDARD | M | correctness, spec and conventions; security when it applies |
| DEEP | L | correctness, security, spec and conventions |
| SLICE | each slice of a split task | correctness (the parent's review runs the rest) |
| ORDER | M and L, each Work Order before it integrates | the order's diff against its criteria, rules, contracts and deviations |
| DOCS-DELIVERY | every lane, each project doc the task's diff made stale | read-only: ready-to-paste edits for that doc, or "no updates required" ([project-docs.md](project-docs.md#in-every-task)) |

Security joins at QUICK and STANDARD when the task is Critical, or when `tempo_sensitive.py` finds sensitive code in the diff. The script decides, not a judgement: it reads the changed lines, removed ones too, of Python, JavaScript and TypeScript, Dart, Java, Kotlin, Go, Ruby, PHP, shell and SQL, tests and docs aside, and names each place by a code.

| Code | What it finds |
|---|---|
| DELETE | files, rows, branches or data deleted, overwritten or moved; a plain file write or copy counts |
| ACCESS | sign-in, roles, permissions, file modes, security rules files and row policies, a TLS check turned off |
| SECRETS | passwords, tokens, keys |
| MONEY | prices, payments, refunds |
| MIGRATION | schema and data migrations |
| COMMAND | started programs, evaluated code, queries and paths built from input, unpacked archives |
| KILL | stopped processes |

It flags too much rather than too little. A task cannot move to QA, and its PR cannot open, while a sensitive change has no security review. A task that started before this rule finishes with the lenses it started with.

Rules come from the base branch, never the task branch, so a change cannot rewrite its own rules: `CLAUDE.md` (root and every touched directory), `REVIEW.md`, `AGENTS.md`, rule-stating project docs, and `.tempo/rules.md`. A starter `REVIEW.md` is in `skills/review-rules/templates/`.

### What each reviewer reads first

- **Reading the request.** The SPEC reviewer, and the CORRECTNESS reviewer at QUICK or SLICE depth, read the Task Card's request (`task.md` §1) and its assumptions before the criteria, and write one line: `- Reading: Wanted: <their interpretation of the request>. Delivered: <the behaviour this diff ships>.` When the two differ, that is a READING finding. It goes to the architect (AMEND), or to OUT-OF-ORDER-DECISION or BEHAVIOUR-CHANGE when only you can say which reading you meant. It never takes the small-fix path.
- **The criteria check** (review-rules §3.5). Follow each criterion to where its behaviour happens, not to where it is named. Read limiting words and quoted text literally. Split a criterion with several conditions and judge it by its weakest part. A test that mocks the piece being judged proves nothing. A placeholder or a hard-coded value does not meet a criterion: difficulty never lowers a criterion, a rule the architect and the builder follow too.
- **Set aside.** Where a reviewer judged in the branch's favour on a reading that could go either way, it writes the line in raw-findings §4, in the three-part form. The findings script copies these into the findings as `SET ASIDE` lines, and the orchestrator rules on each: `KEEP` ships it as an assumption in the PR body; `UNDO` makes it a fix in the same round. It rules before QA starts, so QA never runs on code an `UNDO` is about to change. It judges by the request's words and the Task Card's assumptions, not by the cost of the fix. A doubt whose wrong side is an outcome the card calls unwanted, or one a user can reach that is wrong under every sensible reading, is a finding, not a Set aside line; one that arrives as a line anyway is ruled `UNDO`.
- **No empty review.** Before the reviewers start, the orchestrator checks that the diff is not empty (`git diff --shortstat`). A reviewer that replies `EMPTY DIFF`, or `FILES: 0/<n>` (it read none of the diff's files), is started again once; a second such reply stops the round.
- **Facts, not verdicts.** Reviewer and QA prompts carry facts only: never a verdict, an expected result, or a list of things to ignore (orchestrator 5.2.4).

### From candidates to findings

A reviewer opens the cited line, walks its own scenario and drops what the code disproves. What it writes is complete: severity, area, scenario, evidence, whether the last fix introduced it, and whether it blocks. `tempo_findings.py merge` then writes the round's findings file: it merges duplicates, keeps the highest severity, and gives each finding to the Work Order that owns the file. No agent sits between the reviewers and the fix.

- Every HIGH finding gets a second look first: one fresh reviewer checks all of them against the code and answers holds, false positive, out of scope or MEDIUM. A dropped one is listed with its reason.
- Only a blocking finding starts a fix round. HIGH blocks, LOW does not, and a MEDIUM blocks when it breaks a criterion or is a defect in a changed line that cannot wait. The rest is left open and named in the PR text.
- The script ends with what comes next: `NEXT: PASS`, `NEXT: FIX` or `NEXT: PLAN`.

### How review converges

- Before the plan, a scout reads how called services behave on repeats, timeouts and failures, not just their DTOs.
- For retries, callbacks, scheduled jobs and idempotency keys, the Spec has a §8 state model with every state and event pair; the spec pre-check fails a missing pair.
- Every fix starts with an interaction check: each criterion that reads the same state is re-checked, and one whose result the fix changes gets a regression test.
- One fix round and one re-review are normal. When the re-review finds a blocking problem that the last fix introduced, there is no second patch: FIX-CHAIN goes back to the plan for that area, or cuts that scope.
- A small fix (`limits.narrow_fix_lines`) gets a NARROW round: correctness, the lenses that raised findings, and security when the fix is sensitive. It covers the fix, the functions it changed, their callers and the same pattern elsewhere.
- Before the PR, fixes are `fixup!` commits squashed into the commit they correct (`git.fold_fixes`). After the PR is open, fixes are plain commits.
- Past `limits.review_rounds` you may grant `limits.review_extensions` more rounds. After that, open findings ship as known risks, listed at every gate. Only `/tempo:resume <task-id> review-limit <N>`, or the accepted option of a loop-limit stop that asks for one more round, reopens review. A HIGH known risk needs your yes before the PR opens, on autopilot too, and the PR names it. Only a passing integration reaches QA and the PR.

### No QA without a review

`tempo_state.py` refuses to move a task to QA (`set --stage QA`, `log --to QA`) while a review lens it owes never ran in a full round, or code changed after the newest reviewed head. It is the review audit below, run on the task branch, without the order checks. The refusal names each missing lens (`MISSING:`), the files no review saw (`UNREVIEWED:`) and their commits. A review round clears it. Past the review limit, a last fix that no review saw gets one small round outside the limit; what it finds ships as a known risk and opens no new fix. Only a missing lens past the limit asks you (AUDIT), on autopilot too: (a) one more full round, or (b) accept that head, which counts for the audit before the PR as well. `/tempo:qa` and a workspace parent owe no review.

### No ship without a passing QA

`tempo_state.py` refuses to move a task to SHIP (`set --stage SHIP`, `log --to SHIP`) unless the newest QA report passes the head of the task branch, as the audit reads it: every owed criterion PASS, on that tree or with only docs changed since, or through a base update that touched no criterion, or with your accept of audit check 3. The refusal names what is missing. A task started by an older TEMPO, a `/tempo:qa` or `/tempo:investigate` task, a workspace parent and a plan-only task are not checked.

### The audit

`tempo_audit.py` audits the run read-only, with no agent: right after QA passes, before the PR opens, and before each later push. It checks the decisions autopilot took (none that should have stopped, by the [critical list](flows.md#autopilot)), that every escalation has its answer, QA on that head (a doc-only move keeps the pass, and so does an update onto the base whose only conflict was the docs home's `.acks.json`, which is not retested; a QA comment rendered for that head says so), the reproduction test, the planned docs, the review audit, that a HIGH finding still open has your answer, and in the [fast lane](flows.md#the-fast-lane) its limits. A workspace is audited per child repo.

- Right after QA, TEMPO corrects what it names (a criterion with no result, a planned doc) without asking.
- A document whose form alone is wrong is a `FORM:` line: TEMPO corrects the form and runs the audit again.
- Any other mismatch before the PR or a push is the AUDIT escalation, on autopilot too.

### The review audit (check 6)

`tempo_state.py reviews <dir> --head H` checks that every review lens the task owes actually ran, and on a head that covers the PR's head:

- The owed lenses come from the lane, the pattern flag, Critical and the slice flag as they are now: turning Critical on mid-task adds security.
- Only the newest FULL round with every owed lens clears a missing lens. A NARROW, CI or QA round must have its own lenses, but never clears one a FULL round missed.
- A lens counts as run only when its `review/<lens>-<round>.md` exists and an `agent start` with a known subagent id wrote it.
- The newest reviewed head must cover H. After a rebase no reviewed head is H's ancestor, so the newest round counts, compared from where it left the base. A rebase, a doc-only change, or a CI round that changed only tests, test helpers, fixtures or CI configuration still passes, with a `NOTE:` line. Production code changed since is `UNREVIEWED`.

Each `UNREVIEWED` file gets a `RESOLUTION:` line, from its change against the newest reviewed head:

- `BOOKKEEPING`: on its own the file runs no bars (`bars` prints NONE): docs text and images, LICENSE, the docs home's `.acks.json`, `gates.no_code_paths`.
- `ADDS-ONLY`: every line of the reviewed file is still there, byte for byte and in the same order, and in each conflict the base only inserted lines and the resolution is the task's lines first, then the base's lines whole. A merge that adds the base's new tests after the task's is ADDS-ONLY; the base's lines put first (a `return` above the task's guard) or inside the task's own function are not, nor is any conflict where the base changed lines.
- `REWRITES`: anything else. A dropped, edited, re-indented or moved line, a line the resolution wrote itself, a base line first, split from its hunk or put inside a reviewed one, a conflict where the base changed or removed lines, a file without a final newline, a deleted or binary file. A file resolved base first is never taken as reviewed just because its diff lines match the task's: it must be the reviewed change applied cleanly to the new base.

A FAIL is `MISMATCH: 6`. You choose: (a) a FULL review round, or (b) accept it for this head only (`decide --accept-audit 6 --hash <head>`); a later head with the same code, after the fold or a docs commit, needs no new accept. On autopilot TEMPO does not ask when every mismatch is a check-6 file that is ADDS-ONLY or BOOKKEEPING, no lens is missing, and QA and the integrate passed on that head: the audit prints `AUTOPILOT: ACCEPT-6`, and TEMPO records the accept as a `SMALL-ASK` decision (`--from "3.12 check 6"`), which the PR body lists. `decide` runs the review audit again (with the order check when `limits.order_check` is on, whatever the call says) and refuses it for any REWRITES file or missing lens, and in a workspace task, parent or child. After a CI-WAIT update that resolved a conflict, TEMPO first tests the files both sides changed on that head and has the resolved code reviewed. The audit names who accepted (`NOTE: accepted by Jorge` or `by autopilot`). In a workspace task your accept is recorded on the workspace task, and the audit of each child counts it. The orchestrator records the result with `--record` into the state's `review_audit`, which `<state> show <dir>` §4 ([commands.md](commands.md#script-commands-you-may-run-by-hand)) and the dashboard's "review not run" chip show. A lens that did not run blocks the PR until a full review round runs it.


## QA

- **Every criterion has a `Live:` line**: the surface (API, WEB, ANDROID, IOS, CLI), setup, steps, what to expect and the evidence file. Depth is inferred per criterion: a new feature, changed logic or a new screen is LIVE; a cosmetic change, an added response field, a refactor or a config value reads `Live: NONE (<class>: <why>)` and passes on the test that asserts it. Unsure is LIVE.
- **QA runs the app.** It starts the surfaces in `qa:` through `tempo_procs.py start`, checks each criterion as a user would, and saves the evidence under `qa/`. A PASS cites that file. Tests are supporting evidence only.
- **A script does what a command can prove.** `tempo_criteria.py` runs the test of each `Live: NONE` criterion, saves the output and writes the report; the QA agent does the rest and is not called when nothing is left. In the [fast lane](flows.md#the-fast-lane) it also runs the CLI and API criteria, from the command the Work Order gives. What it cannot run is BLOCKED until the agent has checked it, never PASS.
- **Designs are compared.** A design the ticket names is saved before triage; a criterion that changes a screen names its frame, and QA compares side by side. A frame it cannot reach is BLOCKED, never replaced with a stand-in.
- **Done-when steps are never dropped.** Each step of the ticket's "done when" (`DW-n`), outside actions included, maps to a criterion or to Ship. A step nobody did is a FAIL; "left to the owner" is never a pass. An assumption never meets or drops a step: when a project rule argues against one (an ADR the ticket asks for where the project writes none), triage asks you, on autopilot too. A step you choose not to build is marked `NOT BUILT` in the Task Card, the Spec and the QA report, named at the top of the PR body and in the end-of-run message ("Ticket line not built: ..., because ..."), and leaves its ticket ledger item `PARTLY`, never `DONE`.
- **A BLOCKED criterion stops the PR.** QA failures go back to Build; past `limits.qa_rounds` you decide (another round, or drop the criteria). A QA failure is never shipped as a known risk.
- **Fix rounds** re-check the touched criteria at their depth, plus a smoke pass of the other LIVE ones, before each push.
- **A base update** (the PR conflicts with its base, or is behind it) re-checks only the criteria carried by files that the task and the base both changed. With no such file there is no QA: the last pass stands, and its comment on the PR says so.
- QA reuses the integrator's clean run on the same head for regression only, never as proof of a LIVE criterion.
- **A failure is reproduced before it counts.** A live FAIL is run again from fresh state: `Reproduced: 2/2`. A product failure seen in only some runs is `FAIL ... INTERMITTENT` and still goes to Build. A test harness that cannot give a stable run is `BLOCKED FLAKY`, handled like a local-environment block, not a product bug.
- **Clean data.** QA resets the data between criteria that need a clean state.
- **Mocks are named.** Mocked services are listed in the report's §2. A criterion whose outcome is the mocked exchange itself is `BLOCKED MOCKED`: a mock cannot prove it.
- **Known limits.** `qa.limitations` in config lists what QA on this machine cannot reach (a payment provider, a device). The architect writes a criterion that needs one as `Live: NONE (external: <limit>)`. A LIVE criterion that hits one is `BLOCKED KNOWN-LIMIT` and goes back to the architect, not to you.
- **Error paths.** A failure gets its own criterion when the request, the ticket or a project rule asks for it, or when the change is sensitive (triage-rubric 3.11.5). TEMPO does not add one for every call that can fail.
- **Only the tests that are needed.** A test has a criterion, a bug's reproduction or a sensitive change behind it (triage-rubric 3.12). Reviewers do not ask for others; they still report wrong behaviour that no criterion covers.

### Standalone QA

`/tempo:qa <PR or branch>` runs the same QA on any PR, TEMPO's or anyone's, and reports. It never fixes, pushes or marks a PR ready.

- **Where.** A detached worktree of the PR's head, prepared with the config's worktree setup. It skips the base sync.
- **Criteria.** From the TEMPO task that owns the PR, else the ticket, else the PR body, else your words or a criteria file. Words you give next to a higher source become the report's focus, not criteria. The list is written to `criteria.md` and shown to you (GATE-CRITERIA) unless `--auto`.
- **Regression.** The tests of the packages the PR changes run once; when no test maps to the change, §4 says `NOT RUN: <why>`.
- **Failures** go to the PR author, never to a Work Order.
- **Posting.** Only with `--post`: its own comment, redacted like every QA comment, and it may be a FAIL report, headed "report only". A comment that would name a local `T-NNN`, `QA-<KEY>` or `INV-<KEY>` id is refused before posting.

### Evidence on the PR

The QA report a push rests on goes into the PR as one comment (`pr.qa_comment`, on by default): per criterion the steps, what was seen, screenshots inline, and redacted excerpts of responses, logs and test output. Screenshots and short videos are uploaded as comment attachments with `gh pr comment --attach`, never committed. Auth headers, tokens, keys, passwords and your home path are redacted, and `post` refuses a body that still leaks. One comment per round and pushed head; a FAIL round is never posted. When a new one is posted, the task's earlier ones on that PR are hidden as outdated: the timeline shows the current report, and each earlier one stays one click away. The joint report of a workspace task hides only earlier joint reports, and a `/tempo:qa --post` report is left as it is.

## What runs at Integrate

A script, `tempo_integrate.py`, merges the work orders, runs the checks and writes the report. The integrator agent starts only for a merge conflict or a failure the script cannot place.

A change that is only documentation (Markdown, docs text, images, `LICENSE`, `gates.no_code_paths`) runs nothing. Any other change runs the tests it affects, the typecheck and the lint. The affected tests are:

- the tests the work orders name, and the bug's reproduction test;
- the changed tests, and the tests that match a changed file by name;
- the tests that directly import a changed file;
- `tests.always`, and the `tests.when` entries whose paths match.

The build runs too when there is no typecheck command, or when a lockfile, toolchain or build file changed.

- **Only what is new.** An integrate tests what changed since the last commit that passed; in a stack, since the pull request below. After a fix, only the failed tests and the tests the fix affects run.
- **A failing test** runs again alone, then on the base commit. It is flaky, already failing on the base (neither stops the task), or a failure that goes back to the work order that owns it.
- **Never a whole folder or suite.** When an order or a saved decision asks for one, TEMPO refuses it. `/tempo:verify` runs everything once, on demand.
- **Never twice on one commit.** A test that passed on a clean commit is not run again there: a test the builder ran is not repeated by the integrate, and a long run whose shell died is joined or its result printed. A run that failed is never reused, nor one from another environment or one whose files changed while it ran.
- **On a newer base.** A script rebases the task and hands only a conflict to the integrator. Then only the files both the task and the base changed are tested again, whether git merged them cleanly or not. Code resolved by hand also gets a short review. A change in the base that breaks the task without touching one of its files is left to the PR's CI.
- **What the pull request names:** a changed file with no known test, a file more than 20 tests import (those tests are skipped and counted), a test that cannot run here, and everything refused.

Every test, build and lint command runs through `tempo_run.py`: in the foreground, one summary with exit, time, failure lines and the tail, machine-wide slots (heavy: suites, platform targets and builds; check: typecheck and lint), and a wait while the machine is loaded. Free memory is only checked when `limits.heavy_min_free_mb` is set (`/tempo:init machine` suggests it). A wrapper the script cannot read (`npm run ci`) needs `--heavy` or a config entry.

## CI-WAIT

A task is done when its PR is **green and quiet**: no check is queued or running, no check is red because of this change, each configured reviewer has answered the last push, and no comment or changes request is left unhandled. The PR may be a draft, and it need not be merged or approved.

While it watches, TEMPO fixes a red check, a conflict with the base or a review comment. Each failing test is reproduced locally first, and one that passes twice locally gets one re-run. Each fix runs the affected tests and a review of the fix, goes out as one push, and the watch starts again: at most `limits.ci_rounds` times (default 3; 0 turns the watch off), a conflict counted like any other fix. A finished task you change with `--onto` starts with no rounds used. With several PRs, one that went green more than 5 minutes before the last is looked at once more before the task ends.

The watch always ends:

| What happens | How the task ends |
|---|---|
| no check and no configured reviewer | after 2 minutes; the final message says that no checks ran |
| a reviewer does not answer | `pr.reviewer_wait_minutes` (30) after the last check ended; the final message says so |
| no check moves for an hour, or the rounds run out | one CI-STUCK item on the waiting list (`/tempo:waiting`), and no open session |

**A check that is red on the base too** is named and not fixed. TEMPO compares the failing tests with the base branch's last run: a check with a failure the base does not have stays yours. A step that names no test (a linter, a build) is compared by its whole output. A check without a log, such as an external CI's status, is compared by its result only, and the final message says so. While the base's own run is still going, the watch waits for it, an hour at most. What one task finds is kept in `.tempo/baselines/base-red.json`, so the next task of the repo does not look again; it counts until the base branch moves or the check passes there. `tempo_ci.py base-red --list` prints it.

After that nothing is watched. A later comment, a red check or a new idea is a new session: the final message gives `/tempo:feature --onto <task-id> <change>` filled in. After you merge, the scheduled job or `/tempo:cleanup` moves the ticket and cleans up. TEMPO never merges.

Some teams have a reviewer, often a bot, whose verdict is the text of a comment, and checks that are red on every branch. Four `pr` keys describe them:

```yaml
pr:
  ignored_checks: ["web tests (chrome)"]   # never waited for, never red, still named in the report
  reviewers:
    - login: my-review-bot
      blocked: ["Changes requested", "Verdict: Blocked"]
      suggestions: ["Approved with suggestions"]
      approved: ["Verdict: Approved"]
  reviewer_wait_minutes: 30   # how long to wait for their answer, from the push or the last check's end
  open_findings: block        # or list: their comments under a verdict that is not blocked are only reported
```

A blocked verdict is a changes request even when every check is green. A verdict from before the last push does not count for the new head: the watch waits, then says who has not answered. The final message names each reviewer's verdict and every review thread still open. Without a text match, only an APPROVED or CHANGES_REQUESTED review counts; a reviewer with no texts at all has answered once they post anything.

A PR in a GitHub stack is held to the rules of the branch the stack merges into. GitHub calls such a PR mergeable even when it lacks the last commits of the PR below it, so TEMPO compares the commits itself and names the branch to update.

At SHIP, `tempo_ci.py approvals` reads the base branch's protection, and the final message says when the merge needs an approving review. TEMPO never approves, and GitHub takes no approval from the PR's own author. A merge request, for one PR or a stack, names each PR that still lacks one.

## The ticket's criteria

Every acceptance criterion and "how to test" step of the ticket, its comments included, becomes a `DW-n` line of the Task Card. The Spec maps each to a criterion, QA reports on each, and one that is not built carries your answer and its reason. Before the PR opens, TEMPO reads the ticket again: something added since that changes the scope stops the run and asks you. With `qa_comment: true` in the tracker's `sync:`, a short QA summary goes on the ticket when the PR opens; without it, the closing message says it was not posted and where the evidence is.

## The document checker

```bash
python3 skills/document-standard/scripts/check_doc.py .tempo/T-001/*.md
```

It checks structure only: a known title line, every template section present and in order, no empty section, no leftover placeholder, no criterion tag defined twice, plus rules for QA reports (evidence, Done-when steps), Done-when steps not built (only on your answer, and named in the Spec map and the PR Summary) and findings (severity, blocking lines). It reads each document type's sections from its template, so editing a template changes the check. Exit 0 is PASS; exit 1 lists findings as `file:line: RULE: message`.
