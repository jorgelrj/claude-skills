[Back to the README](../README.md)

# Review, QA and CI

Read this to know what checks a change before you see the PR, and how much of it was shown working rather than only tested.

Review and QA answer different questions:

| | Review | QA |
|---|---|---|
| Asks | Is the code right, safe, and what the Spec and the project's rules say? | Does the product do what each criterion says, when you use it? |
| Looks at | the diff, read-only | the running app: the API with curl, the web app in a headless browser, the mobile app on an emulator or simulator |
| Who | one `reviewer` per lens in parallel, then the `verifier` | `qa` |
| Writes | `review/<lens>-rN.md`, `findings-rN.md` | `qa-rN.md` and the evidence in `qa/` |
| On a fail | findings go back to the builders as a fix round | the failing criteria go back to Build |

## Review

### Depth and lenses

| Depth | Lane | Lenses |
|---|---|---|
| QUICK | S, pattern task | correctness, with the docs check; security when it applies |
| STANDARD | M | correctness, spec and conventions; security when it applies |
| DEEP | L | correctness, security, spec and conventions |
| SLICE | each slice of a split task | correctness (the parent's review runs the rest) |
| ORDER | M and L, each Work Order before it integrates | the order's diff against its criteria, rules, contracts and deviations |

Security joins at QUICK and STANDARD when the task is Critical, or the diff touches authentication or authorization, parses external input into a query, command, path or template, handles secrets or tokens, moves money, or adds a dependency.

Rules come from the base branch, never the task branch, so a change cannot rewrite its own rules: `CLAUDE.md` (root and every touched directory), `REVIEW.md`, `AGENTS.md`, rule-stating project docs, and `.tempo/rules.md`. A starter `REVIEW.md` is in `skills/review-rules/templates/`.

### The verifier

Reviewers write candidate findings only. The verifier checks each against the code, drops false positives, merges duplicates, ranks the rest HIGH, MEDIUM or LOW, and assigns each to the Work Order that owns the file. Every confirmed finding has a failure scenario and a `Blocking:` line: HIGH blocks, LOW does not, and a MEDIUM blocks when it breaks a criterion or is a defect in a changed line. The verifier is skipped only when reviewers found nothing.

### How review converges

- Explore reads how called services behave on repeats, timeouts and failures, not just their DTOs.
- For retries, callbacks, scheduled jobs and idempotency keys, the Spec has a §8 state model with every state and event pair; the spec pre-check fails a missing pair.
- Every fix starts with an interaction check: each criterion that reads the same state is re-checked and gets a regression test.
- The verifier tags findings introduced by the last fix. Two such rounds in a row in one area, or 2 or more in one round, raise FIX-CHAIN, which recommends re-specifying that area rather than another patch.
- A small fix (`limits.narrow_fix_lines`) gets a NARROW round: correctness plus the lenses that raised findings, on the fix diff only.
- Before the PR, fixes are `fixup!` commits squashed into the commit they correct (`git.fold_fixes`). After the PR is open, fixes are plain commits.
- Past `limits.review_rounds` you may grant `limits.review_extensions` more rounds. After that, open findings ship as known risks, listed at every gate. Only `/tempo:resume <task-id> review-limit <N>` reopens review. A HIGH known risk opens the PR as draft, skips CI-WAIT and waits on you, on autopilot too. Only a passing integration reaches QA and the PR.

### The audit before the PR

Before GATE-PR the verifier audits the run read-only (mode AUDIT): decisions autopilot took that should have stopped, QA on the pushed head, the reproduction test, docs. A mismatch is the AUDIT escalation.

## QA

- **Every criterion has a `Live:` line**: the surface (API, WEB, ANDROID, IOS, CLI), setup, steps, what to expect and the evidence file. Depth is inferred per criterion: a new feature, changed logic or a new screen is LIVE; a cosmetic change, an added response field, a refactor or a config value reads `Live: NONE (<class>: <why>)` and passes on the test that asserts it. Unsure is LIVE.
- **QA runs the app.** It starts the surfaces in `qa:` through `tempo_procs.py start`, checks each criterion as a user would, and saves the evidence under `qa/`. A PASS cites that file. Tests are supporting evidence only.
- **Designs are compared.** A design the ticket names is saved before triage; a criterion that changes a screen names its frame, and QA compares side by side. A frame it cannot reach is BLOCKED, never replaced with a stand-in.
- **Done-when steps are never dropped.** Each step of the ticket's "done when" (`DW-n`), outside actions included, maps to a criterion or to Ship. A step nobody did is a FAIL; "left to the owner" is never a pass.
- **A BLOCKED criterion stops the PR.** QA failures go back to Build; past `limits.qa_rounds` you decide (another round, or drop the criteria). A QA failure is never shipped as a known risk.
- **Fix rounds** re-check the touched criteria at their depth, plus a smoke pass of the other LIVE ones, before each push.
- QA reuses the integrator's clean run on the same head for regression only, never as proof of a LIVE criterion.

### Evidence on the PR

The QA report a push rests on goes into the PR as one comment (`pr.qa_comment`, on by default): per criterion the steps, what was seen, screenshots inline, and redacted excerpts of responses, logs and test output. Screenshots and short videos are uploaded as comment attachments with `gh pr comment --attach`, never committed. Auth headers, tokens, keys, passwords and your home path are redacted, and `post` refuses a body that still leaks. One comment per round and pushed head; a FAIL round is never posted.

## Bars: what runs at Integrate

`tempo_config.py bars` decides from the changed paths and `gates.full_bars`:

| Bars | Runs |
|---|---|
| NONE | nothing: every path is documentation (Markdown, docs text, images, `LICENSE`, `gates.no_code_paths`) |
| LOCAL | under `full_bars: ci`: the touched tests and their mirrors, the `tests.always` files, one typecheck and lint; CI runs the rest |
| NARROW | the touched packages' tests, typecheck or build, and lint (`build_scoped` and `lint_scoped` per package when set) |
| FULL | the whole suite, build, lint and the platform targets |

Each touched package's whole test folder runs once per task, at the integrate after the last wave. Fix rounds run the targeted set on the fix diff. The whole suite runs inside a task only for a critical change or a change to `gates.full_paths`, depending on `full_bars`; the PR body says when it did not run. `/tempo:verify` runs everything once, on demand.

Every test, build and lint command runs through `tempo_run.py`: in the foreground, one summary with exit, time, failure lines and the tail, a heavy-run slot machine-wide for whole suites, and a wait while the machine is loaded.

## CI-WAIT

With `limits.ci_rounds` above 0, the task does not end at the PR. `tempo_ci.py watch` waits on the PR's checks, reviews and comments. A red check becomes `findings-ci-N.md`: each failing test is reproduced locally first, a test that passes twice locally gets one re-run of the failed jobs, and fixes go out as one push per round. A requested change or new comment is read and routed as a round, a reply, or a stop. A check that is red on the base too is named, not chased. Past the limit, or when the PR cannot move without a person, TEMPO raises CI-STUCK. On merge it cleans up its worktrees and branches and ends DONE. TEMPO never merges; the CI or you do.

At SHIP, `tempo_ci.py approvals` reads the base branch's protection, and the GATE-PR message says when the PR waits on your approval: TEMPO's reviewers never approve on GitHub.

## The document checker

```bash
python3 skills/document-standard/scripts/check_doc.py .tempo/T-001/*.md
```

It checks structure only: a known title line, every template section present and in order, no empty section, no leftover placeholder, no criterion tag defined twice, plus rules for QA reports (evidence, Done-when steps) and findings (severity, blocking lines). It reads each document type's sections from its template, so editing a template changes the check. Exit 0 is PASS; exit 1 lists findings as `file:line: RULE: message`.
