# Raw Findings: {{task-id}} / {{lens}} / R{{round}}
Inputs: integration.md, {{spec.md | repro.md}} · Issued by: reviewer
Severity: HIGH = wrong result, data loss, security exposure or a failed criterion. MEDIUM = wrong result in an edge case named in the finding. LOW = convention or maintainability issue named in REVIEW.md or CLAUDE.md.
DOCS (review-rules §3.3, only when docs.update is on; LOCAL home: judged on `<docs> staged --diff`, a staged doc cited by its path relative to the home): MEDIUM = a Spec §10 item not done (an ADR item by slug, whatever its number), a docs skill §7.2 decision with no ADR (DOCS HOME ACTIVE only), code that contradicts an Accepted ADR with no superseding one (DOCS HOME ACTIVE only; never raised as a stale ADR), a rule-stating doc (conventions, design system; never an ADR) that still describes the old behaviour, or a changed doc that names a local task id, a `WO-`/`ESC-` reference, a `TASK-n`, `D-n`, `AC-n` or `F-n` tag, or a `.tempo/` path. LOW = a descriptive doc that still describes the old behaviour, an ADR edited beyond its status line, or a broken doc link the diff added.
Candidate fields: review-rules §4.7 says how to fill each. SPEC-PRECHECK and ORDER leave out Introduced to Evidence, except the Failure scenario.

## 1 Scope
- Lens: {{CORRECTNESS | SECURITY | SPEC | SPEC-PRECHECK | ORDER}}
- Diff: {{base hash}}..{{head hash}}
- Depth: {{QUICK | STANDARD | DEEP}}. Kind: {{FULL | NARROW}}
- Reading: {{SPEC lens, and CORRECTNESS at QUICK or SLICE depth: "Wanted: <your interpretation of the Task Card §1 request, taken by itself>. Delivered: <the behaviour this diff ships>." Other lenses: NIL}}

## 2 Candidate findings
### C-1: {{HIGH | MEDIUM | LOW}} · `{{path:line}}`
- Problem: {{one line}}
- Introduced: {{INTRODUCED BY r<n> F-<n> | REPEAT | NIL}}
- Area: {{the Spec §8 entity it touches, or its files}}
- Fix kind: {{LOCAL | STATE}}
- Failure scenario: {{concrete input or state, and the wrong output}}
- Blocking: {{yes | no}}. Breaks: {{AC-n or the Done-when line, Spec §10 <item> for a DOCS (b) item, CODE for a correctness or security defect in a changed line, or NIL}}. Can't wait: {{why it cannot be a follow-up, or NIL}}
- Evidence: {{code quote or command output}}
- Fix direction: {{one line}}

## 3 Checked and clean
- {{What this lens checked and found no issue in}}
- Sibling: {{bug flow, CORRECTNESS: `path:line`: same pattern; IN SCOPE or LISTED ONLY. One line each; leave the line out when there is none}}

## 4 Set aside
- {{Each place you judged in the branch's favour, for the orchestrator to rule on: "<AC-n or the request's words>: read as <the reading taken> — instead of <the stricter reading> — if wrong: <what changes>". An "if wrong" outcome that the Task Card calls unwanted, or that a user can reach and is wrong under every sensible reading, is a §2 candidate, not a line here (review-rules §3.6.5). Or NIL}}
