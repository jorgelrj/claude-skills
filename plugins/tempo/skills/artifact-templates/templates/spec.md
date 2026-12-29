# Spec: {{task-id}}
Lane: {{M|L}} · Inputs: task.md, context.md · Issued by: architect

## 1 Assumptions and open decisions
- Assumption: {{copied from the Task Card, plus any the architect added: "<the reading chosen> — instead of <the other reading> — if wrong: <what changes>"}}
- Derived: {{the criteria the architect drafted (Task Card Check: ARCHITECT WILL DRAFT), each tag marked (derived) for Jorge to confirm, or NIL}}
- Done-when map: {{each Task Card DW-n and the criteria that prove it (DW-1 → AC-2, AC-3), or the later stage that does it (DW-2 → Ship: PR body `Closes #93`), or, only for a step Jorge chose not to build, `DW-3 → NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`; never criteria held per an assumption (architect SPEC 5.4)}}
- D-1: {{question}} Options: (a) {{option}} (b) {{option}}. Recommended: {{a}}, because {{reason}}. Critical: {{NO | DATA | SECRETS | ACCESS | HIGH | SCOPE | SOURCE | NO-RECOMMENDATION, as architect SPEC 3.4 says}}. {{COSTLY: DATA | ACCESS | CONTRACT: <why all three conditions hold>, only as architect SPEC 3.3 allows}}

## 2 Terms
The task's only glossary. Work Orders and reviewers cite it by term name.
- {{Term}}: {{bound to a file, symbol, field, screen or value}}

## 3 Acceptance criteria
- [AC-1] WHEN {{trigger}}, the system shall {{response}}. Test: {{test name or command}}. Live: {{API | WEB | ANDROID | IOS | CLI}} {{url | screen/route}} · Setup: {{seed, account, flag}} · Do: {{request or steps}} · Expect: {{status and body keys | on-screen state}} · Evidence: qa/AC-{{n}}.{{http.txt | png | txt}}, or Live: NONE ({{cosmetic | additive | refactor | config | guard | docs | bar | race | external | fault}}: {{why}}). {{Cost: <runs> x <minutes> = <total> min, <what it blocks>, or Cost: unknown, <why>; only when the proof needs a device or emulator, a whole suite, repeated runs or more than about 30 minutes}} {{Design: F-n[ → F-m ...] (flow <name>), only when the criterion changes what a screen shows}}

## 4 Design
- {{One design decision per bullet, with the file it lands in}}

## 5 Tasks
- TASK-1: {{what}}. Order: WO-{{nn}}. Files: {{paths; no file in two tasks}}. Criteria: {{AC tags}}. Contracts: {{what it shares with another task, or NIL}}. Depends on: {{NIL | TASK-n}}. Commands: {{the runnable lines that prove it}}

## 6 Rules check
- Rules files read: {{CLAUDE.md, REVIEW.md, other paths, or NIL}}
- Result: {{PASS | FAIL}}
- {{Each conflict between the spec and a rule, with the rule's file and line}}

## 7 Out of scope
- {{What this task does not change}}

## 8 State model
NIL when no criterion covers retries, repeated requests, callbacks, scheduled jobs or idempotency keys, no rows gain a second concurrent writer, and no client state outlives a request (write queue, optimistic update, draft). Otherwise, server rows and client units alike, with the events Context Map §8 or a criterion names:
- Entity: {{entity}} in `{{path}}`. States: {{list}}. Events: {{list, from Context Map §8}}.
- {{state}} + {{event}} -> {{resulting state and reply}}. {{AC-n | OUT OF SCOPE: reason}}

## 9 Live setup
- Surfaces: {{each surface from `<cfg> qa`, with its start command and ready line, or the run commands found in the docs}}
- Seed and accounts: {{seed command, test accounts, token source}}
- Base URLs and screens: {{http://localhost:PORT, app routes, devices}}
- Design frames: {{F-n used by the criteria, or NIL}}

## 10 Docs impact
NIL when no change meets docs skill §7.1 or §7.2: write `NIL: {{no §7.1 trigger | docs.update off | no docs home}}`. Otherwise, one line per doc change:
- Update: `{{repo-relative doc path; LOCAL home: the path relative to the home}}` {{section}}: {{what changes}}. Because: {{docs §7.1 trigger}}. TASK: TASK-{{n}}
- ADR (DOCS HOME ACTIVE only): `{{repo-relative ADR path from <docs> adr next, in the ADR folder of the TASK's area; LOCAL home: relative to the home, from adr next --task-dir}}` {{title}}. Records: {{D-n | §4 bullet}}. Supersedes: {{ADR-NNNN | NIL}}. TASK: TASK-{{n}}
