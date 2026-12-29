# Work Order: {{task-id}} / WO-{{nn}}
Lane: {{S|M|L}} · Depends on: {{NIL | WO-nn (start) | WO-nn (order)}} · Worktree: {{absolute path or TBD}} · Branch: {{work-order branch or TBD}}
Spec: {{absolute path of spec.md, repro.md or the plan slice}}. Read its Terms section and every section this order cites.

## 1 Objective
{{One sentence.}}
{{Only when the Spec is larger than limits.spec_slice_kb: a Terms: list and a Design: list copying the Spec lines this order uses, each citing its section.}}

## 2 Acceptance criteria
- Done-when map: {{S lane, and the first order of the bug flow: each Task Card DW-n and the criteria or later stage that do it, or `NOT BUILT` as the spec's; otherwise the DW-n this order's criteria carry, or NIL}}
- Assumptions: {{S lane: the Task Card §5 assumptions this order's criteria rest on, and any COSTLY D-n question (architect HANDOFF 1.0.2; bug flow: the COSTLY D-n questions only); otherwise the Spec §1 lines it serves, cited, or NIL}}
- [AC-n] WHEN {{trigger}}, the system shall {{response}}. Test: {{test name or command}}. {{Live: and Design: copied unchanged from the spec; fast lane: a Live: CLI or API line also ends `· Check: <one runnable command> · Expect: <exit 0, 201, texts; only the texts in backticks>`, which tempo_criteria.py runs}}

## 3 Scope
- IN: {{every file this order may change, test files included; a file is in one order only}}
- OUT: {{files owned by other orders, with the owner}}
- CONTRACTS: {{each signature, type, schema, route or event this order shares with another order: its exact shape and the order that owns it, or NIL}}
- RULES: {{each repo rule that applies to these files, with its file and line, or NIL}}
- DOCS: {{each Spec §10 item this order owns, verbatim (lane S: what docs skill §7.1 asks of this change), or NIL}}. Its doc files are in IN (TRACKED home; LOCAL home: no IN entry, the builder stages them, docs skill §7.5.2); an ADR folder's `index.md` only when that index is hand-kept (FOREIGN).

## 4 Steps
1. {{One instruction per step. Cite the spec (for example "spec §4, bullet 3") instead of copying it.}}

## 5 Verification
- `{{one runnable command that names this order's test files, or filters by test name; never a folder, package or suite}}` passes.
- `{{typecheck with the package filled: this order's packages, plus the dependents of a shared module it touches}}` passes.
- SLOW `{{test-one on a SLOW file with --plain-name '<group>' per group the criteria touch, or the whole file with the reason}}` passes.
- LIVE AC-{{n}}: {{the Live line}}. The builder runs API and CLI lines before the report and saves the output under the task's `qa/build-AC-n.*`; WEB, ANDROID and IOS lines stay reachable (route, seed, flag) for QA.

## 6 Stop conditions
Stop before the first edit, or as soon as one of these holds, and write the report with Result BLOCKED:
- Anything in this order is unclear, or two parts of it disagree.
- A criterion conflicts with current behaviour.
- A file outside §3 IN needs a change. Exception: a test file, test double or fixture in a package that already holds an IN file, when it only follows this order's change; change it and list it in the report's §5 Deviations. A doc outside IN that this change made stale (docs skill §7.3) is no stop: leave it and list it in §5 Deviations. A doc file that a DOCS finding, a QA §7 Docs note or a `doc <path> now stale` line sent to this order names MAY be edited, doc text only.
- A decision is not covered by this order or the spec.
- The code does not match a §3 CONTRACTS line.

## 7 Known risks
- {{Risk and mitigation, or NIL}}
