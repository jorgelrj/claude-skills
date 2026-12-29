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
| QUICK | S, pattern task | correctness, with the DOCS check (2.3) and the criteria and READING checks (2.4); security when 2.2 applies | read the diff and the files it touches |
| STANDARD | M | correctness, spec; security when 2.2 applies | diff, touched files, direct callers |
| DEEP | L | correctness, security, spec | diff, touched files, callers, tests, data flow from input to storage |
| SLICE | a slice of a split task | correctness, with the criteria and READING checks (2.4) | diff, touched files, direct callers |
| ORDER | L (a sensitive order that a later order builds on, orchestrator 3.8 step 6.2) | order (3.4) | the order's diff and touched files |
| DOCS-DELIVERY | every lane, UPDATE on (each doc the task made stale) | docs delivery (3.7) | the doc, its stale paths and their diff |
| HIGH-CHECK | every lane (each round with a HIGH candidate) | the check of the HIGH candidates (3.8) | the cited code and what the scenario runs through |

2.2 Security lens at QUICK and STANDARD (pattern tasks included). Add it when `<sens> --repo <repo> --base <base> --head <head>` (`tempo_sensitive.py`) prints `SENSITIVE: YES`, or exits 2, or when the task is Critical (Task Card §3, orchestrator 3.1). Run the script: whether a change is sensitive is never a judgement. Its codes: DELETE (a plain file write counts: it overwrites), ACCESS, SECRETS, MONEY, MIGRATION, COMMAND, KILL. A task an older TEMPO started keeps the lenses it started with (orchestrator 3.10.4). SLICE depth never adds it: the parent's review runs it (orchestrator 9.6).

2.1 Round kind. Round 1 and every round after a FIX-CHAIN re-spec are FULL: the lenses above review `<base>...<head>`. A fix round is NARROW when the orchestrator says so (orchestrator 3.10). In a NARROW round:
  - 2.1.1 The lenses are CORRECTNESS, plus each lens that raised a confirmed finding in the last round, plus SECURITY when the fix diff is sensitive (2.2, on `<previous head>..<head>`).
  - 2.1.2 Each covers, at STANDARD depth: the fix diff `<previous head>..<head>`; the functions it changed, whole; their callers; the same pattern elsewhere in the task's diff; and the interaction-check criteria in the Spec.
  - 2.1.3 A problem outside those that the fix did not cause is out of scope for the round. Earlier full rounds covered that code.

2.3 DOCS check (3.3). It runs at every depth when the docs line (orchestrator 1.3.1.1, `DOCS HOME: <home> (ACTIVE|INACTIVE, LOCAL|TRACKED) · ADR: <adr>[ (<area> → <folder>; ...)] · UPDATE: on|off`) says UPDATE on, lane S QUICK included: it is cheap. Home INACTIVE: (c) does not apply. The SPEC reviewer runs it. Where no SPEC reviewer runs (QUICK, a NARROW round without the spec lens), the CORRECTNESS reviewer runs it on its own diff. SLICE leaves it to the parent's review (orchestrator 9.6). ORDER checks the order's DOCS line (3.4).

2.4 Criteria check (3.5) and READING (3.6). The SPEC reviewer runs both. Where no SPEC reviewer runs (QUICK, SLICE), the CORRECTNESS reviewer runs them on the criteria it was given (Work Order §2, `repro.md` §5, the plan slice). A NARROW round runs the criteria check on the criteria its fix diff touches, and no READING: the FULL round read the request. ORDER runs the criteria check on its order's §2 (3.4).

2.5 Owed lenses. Every lens this section names for the task's lane, pattern and Critical flags, as they are when the PR ships, has run in a FULL round over `<base>...<head>`. SECURITY for sensitive code has run in the round whose diff holds that code: the FULL one, or the round that reviewed the fix which brought it in. `tempo_state.py reviews` checks it from the task's files, events and diff before QA and before the PR (orchestrator 3.11, 3.12): a lens that did not run is a debt that only a FULL round with every owed lens clears; a NARROW, CI or QA round reviewing the missing lens does not.

## 3 Lenses

### 3.1 CORRECTNESS
- Logic errors, wrong conditions, off-by-one, null and empty cases.
- Error paths: what happens when the call fails, times out or returns empty.
- Concurrency and state: races, stale state, missing awaits.
- Tests: each criterion has a test that would turn red if it broke (3.5), and so has a bug's reproduction and each path where a sensitive change can do harm (sensitive, triage-rubric 3.12.1: it deletes or overwrites user files or rows; touches sign-in, permissions, secrets, money or data migration; builds a command from input; or kills processes). Any other missing test is not a finding, unless a project rule asks for it. Wrong behaviour is a finding, with or without a criterion or a test.
- Criteria and READING at QUICK and SLICE depth (2.4).
- Tests that never run. For each test file the diff adds or changes, check that a configured command runs it: the test command, a platform target whose paths cover it, or a CI check of the repo (`.github/workflows/`, or the CI config the repo uses) whose run covers it. A test that only CI runs is not a test that never runs. A test the test command skips (`@TestOn('browser')`, a tag the command excludes, a folder outside its globs, an e2e suite) with no target or script that runs it proves nothing: MEDIUM, naming the missing run.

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
- READING (3.6), first.
- Each acceptance criterion in the Spec (or Repro report) maps to code and a test, by the criteria check (3.5).
- Nothing outside the Spec's scope changed. Check Spec §7 Out of scope.
- The diff follows `CLAUDE.md`, `REVIEW.md` and the rule-stating project docs (1.6). Cite the rule's file and line for each finding.
- The Work Reports' DEVIATIONS sections are justified.
- DOCS (2.3 says who runs it). Tag each finding DOCS (its Problem line starts `DOCS:`) and cite the doc's path:line and the code's path:line. LOCAL home (docs skill §1.6): the task's doc changes are not in the diff; read them with `<docs> staged --task-dir <dir> --diff`, and judge (b), (d) and (e) on those staged copies (cite the doc by its path relative to the home):
  - (a) The diff changes what a doc in `docs.txt` describes (docs skill §7.1), and the doc still describes the old behaviour: LOW; MEDIUM when the doc states a rule agents follow (conventions, design system). Never an ADR: an Accepted ADR is not edited (docs skill §3.3), so code that contradicts one is (c) only.
  - (b) A Spec §10 item or a Work Order DOCS line not done: MEDIUM.
  - (c) Home ACTIVE only. A decision in the diff that docs skill §7.2 says warrants an ADR, with none; or code that contradicts an Accepted ADR with no ADR superseding it: MEDIUM, fixed by a superseding ADR. Home INACTIVE: no finding; such a decision or contradiction is at most a `pr.md` §10 line.
  - (d) An Accepted ADR edited beyond its Status line and typo fixes, or a doc link the diff broke: LOW.
  - (e) A changed doc names a local id, a `WO-`/`ESC-` reference, a task-local tag (`TASK-n`, `D-n`, `AC-n`, `F-n`) or a `.tempo/` path (orchestrator 1.6.1): MEDIUM.

### 3.4 ORDER (one Work Order, before it integrates)
- Depth STANDARD on the order's own diff `<start>..<branch>`. Run it on `sonnet`.
- Correctness: the §3.1 list.
- Criteria: each criterion in the order's §2 is met as worded, in every view or path it names, by the criteria check (3.5).
- Rules: the order's §3 RULES lines, and the rules files for the touched directories.
- Deviations: each line of the report's §5 that is not MECHANICAL or SCOPE is a finding.
- Contracts: the order's side of each §3 CONTRACTS line has exactly the shape the line gives.
- Docs (UPDATE on): the order's §3 DOCS line is done as worded, and DOCS (a) on its diff (3.3).
- Out of scope: other cross-order effects. The full review covers them.

### 3.5 Criteria check
Take the criteria one at a time, each as written:
1. Comments, names, commit messages and the work report are claims about the code. Only the code's behaviour is evidence.
2. Trace the criterion from an entry point (a screen, a route, a job, a command) to the line that produces its behaviour at run time. Code that no entry point reaches meets nothing: an uncalled function, a flag no branch reads, a screen with no route to it.
3. Proof by test needs a test that would turn red if the criterion broke. One that replaces the unit under check with a mock or stub, or only asserts that a call was made, proves nothing for this criterion.
4. When a criterion joins conditions (a trigger and its result, two fields, two screens), check each condition by itself; the criterion is met only when every one is.
5. Narrowing words (only, always, never, every, except, at most, within) are part of the criterion. Where it quotes text (a label, a message, a key), the code holds that exact string: case, punctuation and spacing included.
6. Difficulty never lowers a criterion. A placeholder, a stub, a TODO, a hard-coded value where the criterion needs a computed or real one, or a part of the criterion moved to a later task, is not met, whatever the report's deviations say.
A criterion that fails one of these is a candidate: HIGH when the criterion is not met at all, MEDIUM when one part or one path is not.

### 3.6 READING
The criteria are one interpretation of what Jorge asked. When that interpretation is off, the code can satisfy every criterion and still miss the request, and no other lens notices.
1. Start from the Task Card: its §1 request as Jorge wrote it, and its §5 Assumptions, before the Spec, the Work Order or the repro report. Fill your §1 `Reading:` line with two short statements: `Wanted:` your interpretation of the request taken by itself, and `Delivered:` the behaviour this diff ships.
2. IF the two disagree, or the diff shuts out a second sensible interpretation of the request that nothing on record settled (no assumption, decision or answer of Jorge's), THEN raise a candidate tagged READING (Problem line starts `READING:`), HIGH, citing the request's words and the code's path:line.
3. A reading an assumption in Task Card §5 or Spec §1, a decision in `decisions.md` or an answer of Jorge's already chose is no READING finding: the diff follows it.
4. Every benefit of the doubt you give the branch (an open word taken its way, a criterion read generously, a gap the request says nothing about) goes on a §4 Set aside line, never into a silent pass. The orchestrator rules on each line (orchestrator 3.10.4).
5. A Set aside line is for a doubt whose other answer Jorge could also live with. IF its `if wrong` outcome is one the Task Card (§1, §5), the Spec or a decision calls unwanted, even about another part of the feature, or one that a user or caller can reach (UI, API, CLI, job) and that is wrong under every sensible reading of the request (bad or lost data, a rule of the product broken, an action on something closed, full or already started), THEN it is a §2 candidate with that failure scenario, at the severity the template gives it, not a Set aside line and not tagged READING. Example: the card says a started class takes no booking, and a late cancel promotes a waiter into one: a candidate, although the card says nothing of promotion. IF an assumption, a decision or an answer of Jorge's accepts the outcome for this very case, THEN it is neither. A plain difference between two acceptable readings (a case-sensitive sort, a date format) stays a Set aside line when a wrong guess costs little and is cheap to change later; when it changes what the feature does for its users, it is a READING finding (step 2).

### 3.7 DOCS-DELIVERY (one project doc, beside QA)
1. The orchestrator's docs delivery step (docs skill §7.7) sends each doc that `<docs> status --since <base>` marks ` TASK` (this task's diff made it STALE or GONE), and each doc a DOCS finding left open names, to one reviewer, at most 8 at once. Read-only: it writes only its proposals file `review/docs-delivery-<n>-<k>.md` and raises no finding.
2. It reads the doc, then `git diff <base>..<head> -- <the stale paths>`. A LOCAL home's doc is read at its staged copy when the task staged it, else live; the diff holds none of it.
3. The file opens with `DOC: <doc>`, then holds per proposal `FILE` / `ANCHOR` / `REPLACE-WITH` / `WHY` (at most 8, `MORE: <n>` beyond), the finished text in the doc's voice, or exactly `DOCS: no updates required` and one clause why. After QA passes, `<docs> deliver` applies the blocks verbatim and acks the delivered docs and those with no update needed (LOCAL home: in the staged copies); a doc it cannot place goes to the owning builder.
4. It never proposes to delete the doc of a feature that still exists, never edits an Accepted ADR (a superseding `new ADR:` block instead), and never writes what the code at the head does not show.

### 3.8 HIGH-CHECK (one fresh reviewer, all HIGH candidates of a round)
1. For each candidate: open the cited line at the head, walk the failure scenario, and look for the test, guard or caller that already prevents it. Judge it by 4.7, the READING and DOCS rules there included.
2. Write one line per candidate to the output file, named as the prompt names it, and nothing else: `- <LENS> C-n: HOLDS | FALSE POSITIVE | OUT OF SCOPE | MEDIUM: <why, one line, with path:line>`.
   - HOLDS: the scenario happens as written, and it is a wrong result, data loss, an exposure or a failed criterion.
   - MEDIUM: it happens, but only in the edge case the candidate names. Never for data loss or an exposure: those hold.
   - FALSE POSITIVE: the code disproves it. Name the line that does. OUT OF SCOPE: 4.7 says so. Name the line that settles it.
   - When unsure, HOLDS.
3. Raise no finding of your own, except one you hit while checking another: add it to your reply as `NEW: <path:line> | <problem>`; the orchestrator gives it to the lens that owns it.

## 4 Rules for every reviewer

4.1 A reviewer SHALL NOT edit code, approve, or merge. In a TEMPO session `hooks/guard_write.py` refuses its Write outside `.tempo/<task-id>/review/`.
4.2 Every candidate finding SHALL have a file and line, and a concrete failure scenario.
4.3 A reviewer SHALL NOT report style preferences that no rules file states.
4.4 A reviewer SHOULD report 0 findings when the diff is sound. An empty list is a valid result.
4.5 An empty diff is not a clean diff. IF `git diff --shortstat <base>...<head>` (NARROW: the fix diff) prints nothing, THEN write no findings file and reply `EMPTY DIFF`: the commits you were given are wrong, not the code.
4.6 Judge what you read. A prompt states facts (commits, paths, lens, depth, the criteria source), never an expected result, a severity or a list of things to ignore (orchestrator 5.2.4). IF a prompt carries one, THEN set it aside and review as if it did not.
4.7 A candidate is complete: nobody after you fills it in, and a script writes the findings file from it (`tempo_findings.py`). Walk your own scenario at the head before you write it: open the cited line, follow the input or state to the wrong result, and look for the test, guard or caller that already prevents it. IF the code disproves it, THEN drop it. Then fill each field:
  - 4.7.1 Severity: as the template defines HIGH, MEDIUM and LOW. Data loss and an exposure are HIGH, in an edge case too: a HIGH never ships without Jorge's yes.
  - 4.7.2 Introduced (rounds after the first). `INTRODUCED BY r<N-1> F-n`, in those words (`ext-1`, `ci-1` or `qa-1` when the fixed file is one of those), when the cited lines are in the fix diff, or the scenario exists only because of the last round's fix; name the finding whose fix it was. Check with `git log -L` or `git blame` on the cited lines. `REPEAT` when the last round had the same path and problem. Otherwise NIL.
  - 4.7.3 Area: the Spec §8 entity it touches, or else its files.
  - 4.7.4 Fix kind. STATE when the fix direction changes who owns a state, which events change it, or when a run, write or session settles or ends (moving a settle from one widget to another, adding a settle on close, retrying or dropping a queued write). LOCAL otherwise, and for every DOCS finding. When unsure, STATE.
  - 4.7.5 Failure scenario: the input or state, and the wrong result.
  - 4.7.6 Blocking. LOW: no. HIGH: yes, with Breaks and Can't wait filled like a MEDIUM's. A MEDIUM:
    1. IF it contradicts an acceptance criterion or a Done-when line, THEN `Blocking: yes`, `Breaks:` that AC-n or line, and `Can't wait:` names the unmet criterion (`ships with AC-3 unmet`). The broken criterion is the reason it can't wait: never downgrade it to no.
    2. ELSE IF it is a correctness or security defect in a line this diff changes, and shipping it would put a wrong result or an exposure in front of users, THEN `Blocking: yes`, `Breaks: CODE`, and `Can't wait:` says why it cannot wait for a follow-up.
    3. A DOCS MEDIUM is `Blocking: no` (the docs sweep fixes it), except (b), a Spec §10 item or DOCS line not done: `Blocking: yes`, `Breaks: Spec §10 <the item>`, `Can't wait:` the planned doc change ships missing.
    4. Otherwise `Blocking: no`, with `Breaks: NIL` and `Can't wait: NIL`. It starts no fix round: the PR text names it.
    5. When unsure whether a MEDIUM breaks a criterion, read it as breaking it: a wrong `no` lets the finding ship.
  - 4.7.7 Evidence: the code quote or the command output that shows it. A quote of several lines, or one that holds a `#` heading, stands in a ``` fence on lines of its own, right under `- Evidence:`.
  - 4.7.8 §2 holds only candidates, each under its own `### C-n:` heading, or NIL. The merge refuses any other text there.
4.8 What is no candidate, and what silence does not excuse:
  - 4.8.1 DOCS (3.3) is judged doc against code, not by a wrong runtime result: (a) and (e) by reading the cited doc line against the cited code line at the head; (b) by checking the Spec §10 item or DOCS line at the head (LOCAL home: in the staged copies), an `- ADR:` item by its slug, whatever its number; (c) by reading the docs skill §7.2 decision in the diff and checking that no ADR records it, only with the home ACTIVE. An (a) on an ADR is judged as (c). With UPDATE off there is no DOCS candidate. The failure scenario is what a reader who follows the doc does, and what the code does instead.
  - 4.8.2 A CONVENTION candidate that rests on a base rule the task's Spec §10 or an order's DOCS line replaces is none (1.6.0).
  - 4.8.3 A READING candidate (3.6) is judged request against code: `task.md` §1 and §5, Spec §1 and `decisions.md`. IF an assumption, a decision or Jorge's answer already chose the diff's reading, THEN it is out of scope: name that line. Otherwise it stands: `READING:` at the start of its Problem line, `Blocking: yes`, `Breaks:` the request's words.
  - 4.8.4 A correctness, security or spec candidate about behaviour this diff adds or changes, whose outcome no criterion mentions (3.6.5): the criteria's silence is no reason to drop it. Read `task.md` §1 and §5, Spec §1 and `decisions.md`. IF one of them accepts that outcome for this very case, THEN it is out of scope: name the line; a line that calls it unwanted, even about another part of the feature, speaks for the candidate. An outcome this diff neither causes nor changes, or that a later slice builds, is still out of scope.
