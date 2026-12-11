---
name: review-rules
description: How TEMPO finds and applies a project's rules files (CLAUDE.md, REVIEW.md) and the three review lenses (correctness, security, spec and conventions, with its check that project docs keep up with the code). Use when the architect runs the spec rules check or a reviewer reviews a diff.
---

# Rules files and review lenses

## 1 Which rules files apply

1.1 Read these files from the base branch, not from the task branch, so a change cannot rewrite its own rules (a rule doc the task's reviewed plan changes: 1.6.0):
  - 1.1.1 `CLAUDE.md` at the repo root, and any `CLAUDE.md` in a directory the diff touches.
  - 1.1.2 `REVIEW.md` and `AGENTS.md` at the repo root.
1.2 Read a file from the base branch with `git show <base>:<path>`.
1.3 IF a file is absent, THEN record it as NIL. Do not invent rules.
1.4 A starter `REVIEW.md` is in `templates/` next to this file. `/tempo:init` offers to copy it when absent. Copying it needs Jorge's yes.
1.5 TEMPO settings (commands, branches, limits) are not rules. They live in the config files; see the `config` skill.
1.6 Project docs. The config's `docs:` lists the project's own documentation (`tempo_config.py docs` prints the files). IF `docs.rules` is true (the default), THEN docs that state conventions, architecture decisions (ADRs), contributing rules or a design system count as rules files for the SPEC lens and SPEC-PRECHECK. Cite the doc's path and line. Descriptive docs (guides, business context, architecture overviews) are context, not rules: use them to understand the code, never as the basis of a CONVENTION finding. Any doc in `docs.txt` MAY be the basis of a DOCS finding (3.3).
1.6.0 Rules the task changes. A rule doc that the task's Spec §10 or an order's DOCS line changes (a `conventions.md` update, a superseding ADR, a decision Jorge stated in the task, orchestrator 5.9.1) is read as that item states the rule, or at the head once it is done, not from the base (1.1). The base rule it replaces is never the basis of a CONVENTION finding.
1.6.1 SPEC-PRECHECK, when the docs line says UPDATE on, also checks Spec §10 Docs impact against §3 and §4 (reviewer 4.0.5): a behaviour a doc in `docs.txt` describes that the Spec changes with no §10 `- Update:` line is MEDIUM, whatever the home. Home ACTIVE only, the ADR parts: a §4 decision that docs skill §7.2 says warrants an ADR with no §10 `- ADR:` line, or a §4 choice that contradicts an Accepted ADR with no §10 ADR superseding it, is MEDIUM. Home INACTIVE: no ADR is written (docs skill §7.6.2), so only the ADR parts are off.

1.7 Saved rules. The orchestrator passes `.tempo/rules.md` (or NIL): the rules Jorge gave in earlier TEMPO sessions for every later task (distill skill §1). It is not in git, so read it from disk, not from the base branch. It counts as a rules file for the SPEC lens and SPEC-PRECHECK; cite it as `.tempo/rules.md` and the rule's text.

## 2 Review depth

| Depth | Lane | Lenses | Reviewer budget |
|---|---|---|---|
| QUICK | S, pattern task | correctness, with the DOCS check (2.3); security when 2.2 applies | read the diff and the files it touches |
| STANDARD | M | correctness, spec; security when 2.2 applies | diff, touched files, direct callers |
| DEEP | L | correctness, security, spec | diff, touched files, callers, tests, data flow from input to storage |
| SLICE | a slice of a split task | correctness | diff, touched files, direct callers |
| ORDER | M, L (each order) | order (3.4) | the order's diff and touched files |

2.2 Security lens at QUICK and STANDARD (pattern tasks included). Add it when the task is Critical (Task Card §3, orchestrator 3.1), or when the diff touches an entry point's authentication or authorization, parses external input into a query, command, path or template, handles secrets or tokens, moves money, or adds a dependency. SLICE depth never adds it: the parent's review runs it (orchestrator 9.6).

2.1 Round kind. Round 1 and every round after a FIX-CHAIN re-spec are FULL: the lenses above review `<base>...<head>`. A fix round is NARROW when the orchestrator says so (orchestrator 3.10). In a NARROW round:
  - 2.1.1 The lenses are CORRECTNESS plus each lens that raised a confirmed finding in the last round.
  - 2.1.2 Each reviews only the fix diff `<previous head>..<head>`, at STANDARD depth, plus the interaction-check criteria in the Spec.
  - 2.1.3 A problem outside the fix diff that the fix did not cause is out of scope for the round. Earlier full rounds covered that code.

2.3 DOCS check (3.3). It runs at every depth when the docs line (orchestrator 1.3.1.1, `DOCS HOME: <home> (ACTIVE|INACTIVE) · ADR: <adr>[ (<area> → <folder>; ...)] · UPDATE: on|off`) says UPDATE on, lane S QUICK included: it is cheap. Home INACTIVE: (c) does not apply. The SPEC reviewer runs it. Where no SPEC reviewer runs (QUICK, a NARROW round without the spec lens), the CORRECTNESS reviewer runs it on its own diff. SLICE leaves it to the parent's review (orchestrator 9.6). ORDER checks the order's DOCS line (3.4).

## 3 Lenses

### 3.1 CORRECTNESS
- Logic errors, wrong conditions, off-by-one, null and empty cases.
- Error paths: what happens when the call fails, times out or returns empty.
- Concurrency and state: races, stale state, missing awaits.
- Tests: does a test exist for each changed branch, and does it assert the right thing.
- Tests that never run. For each test file the diff adds or changes, check that a configured command runs it: the test command, a platform target whose paths cover it, or, under `gates.full_bars: ci`, a CI check of the repo (`.github/workflows/`, or the CI config the repo uses) whose run covers it. A test that only CI runs is not a test that never runs. A test the test command skips (`@TestOn('browser')`, a tag the command excludes, a folder outside its globs, an e2e suite) with no target or script that runs it proves nothing: MEDIUM, naming the missing run.

### 3.2 SECURITY
Use the `/security-review` lens:
- Injection: SQL, shell, path, template, HTML.
- Authentication and authorization on every new or changed entry point.
- Secrets in code, logs or test fixtures.
- Unsafe deserialization, SSRF, open redirects.
- Data exposure: personal data in logs, responses or analytics.
- Dependency changes: new packages and their versions.
Report only issues with a concrete exploit path. Skip theoretical issues.

### 3.3 SPEC AND CONVENTIONS
- Each acceptance criterion in the Spec (or Repro report) maps to code and a test.
- Nothing outside the Spec's scope changed. Check Spec §7 Out of scope.
- The diff follows `CLAUDE.md`, `REVIEW.md` and the rule-stating project docs (1.6). Cite the rule's file and line for each finding.
- The Work Reports' DEVIATIONS sections are justified.
- DOCS (2.3 says who runs it). Tag each finding DOCS and cite the doc's path:line and the code's path:line:
  - (a) The diff changes what a doc in `docs.txt` describes (docs skill §7.1), and the doc still describes the old behaviour: LOW; MEDIUM when the doc states a rule agents follow (conventions, design system). Never an ADR: an Accepted ADR is not edited (docs skill §3.3), so code that contradicts one is (c) only.
  - (b) A Spec §10 item or a Work Order DOCS line not done: MEDIUM.
  - (c) Home ACTIVE only. A decision in the diff that docs skill §7.2 says warrants an ADR, with none; or code that contradicts an Accepted ADR with no ADR superseding it: MEDIUM, fixed by a superseding ADR. Home INACTIVE: no finding; such a decision or contradiction is at most a `pr.md` §10 line.
  - (d) An Accepted ADR edited beyond its Status line and typo fixes, or a doc link the diff broke: LOW.
  - (e) A changed doc names a local id, a `WO-`/`ESC-` reference, a task-local tag (`TASK-n`, `D-n`, `AC-n`, `F-n`) or a `.tempo/` path (orchestrator 1.6.1): MEDIUM.

### 3.4 ORDER (one Work Order, before it integrates)
- Depth STANDARD on the order's own diff `<start>..<branch>`. Run it on `sonnet`.
- Correctness: the §3.1 list, with the edge inputs builder step 4.1 names.
- Criteria: each criterion in the order's §2 is met as worded, in every view or path it names.
- Rules: the order's §3 RULES lines, and the rules files for the touched directories.
- Deviations: each line of the report's §5 that is not MECHANICAL or SCOPE is a finding.
- Contracts: the order's side of each §3 CONTRACTS line has exactly the shape the line gives.
- Docs (UPDATE on): the order's §3 DOCS line is done as worded, and DOCS (a) on its diff (3.3).
- Out of scope: other cross-order effects. The full review covers them.

## 4 Rules for every reviewer

4.1 A reviewer SHALL NOT edit code, approve, or merge. In a TEMPO session `hooks/guard_write.py` refuses its Write outside `.tempo/<task-id>/review/`.
4.2 Every candidate finding SHALL have a file and line, and a concrete failure scenario.
4.3 A reviewer SHALL NOT report style preferences that no rules file states.
4.4 A reviewer SHOULD report 0 findings when the diff is sound. An empty list is a valid result.
