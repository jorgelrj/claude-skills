# Findings: {{task-id}} / R{{round}}
Inputs: {{raw findings file list}} · Issued by: {{tempo_findings.py | orchestrator}}
Severity: as in the Raw Findings template. Confirmed = its reviewer walked the failure scenario at the head, and a second reviewer checked it when it is HIGH. Each field: review-rules §4.7. Blocking = the finding must be fixed before the task ships: HIGH always, LOW never, a MEDIUM as its line says.

## 1 Scope
- Round: {{n}} of {{limit}}. Kind: {{FULL | NARROW}}
- Lenses: {{CORRECTNESS, SECURITY, SPEC}}
- Diff: {{base hash}}..{{head hash}}
- Fix diff: {{previous round head}}..{{head hash}}, or NIL in round 1

## 2 Confirmed findings
### F-1: {{HIGH | MEDIUM | LOW}} · `{{path:line}}` · Lens: {{lens, lens}} · Owner: WO-{{nn}}
- Problem: {{one line}}. {{REPEAT, or INTRODUCED BY r<n> F-<n>, or NIL}}
- Area: {{Spec §8 entity, or the files of the finding}}
- Fix kind: {{LOCAL | STATE}}
- Failure scenario: {{concrete input or state, and the wrong output}}
- Blocking: {{yes | no}}. Breaks: {{AC-n or the Done-when line, Spec §10 <item> for a DOCS (b) item, CODE for a correctness or security defect in a changed line, or NIL}}. Can't wait: {{why it cannot be a follow-up, or NIL}}
- Evidence: {{code quote or command output}}
- Fix direction: {{one line}}
- Also ({{lens}} C-{{n}}, `{{path:line}}`): {{the problem, scenario and fix of a duplicate merged into this one; leave the line out when there is none}}

## 3 Dropped findings
- {{lens}} C-{{n}}: {{FALSE POSITIVE | DUPLICATE OF F-n | OUT OF SCOPE}}. Reason: {{one line}}

## 4 Sibling sweep
- `{{path:line}}`: {{same pattern; IN SCOPE or LISTED ONLY}}. NIL outside the bug lane.

## 5 Left open
- F-{{n}}: {{severity, not blocking: the problem. It starts no round, and goes into the PR text}}
- SET ASIDE ({{lens}}): {{each raw findings §4 line, unchanged, for the orchestrator to rule on; then its ruling appended: "Ruling: KEEP" or "Ruling: UNDO, <the fix>"}}

## 6 Result
- {{PASS | FAIL}}. FAIL only when a finding is `Blocking: yes` (a DOCS one left open in §5 goes to the docs sweep).
- Introduced findings: {{count}}. Areas: {{list or NIL}}
- Checked and clean ({{lens}}): {{each raw findings §3 line}}
