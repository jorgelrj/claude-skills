# Integration Report: {{task-id}}
Inputs: {{report-nn.md list}} · Issued by: {{tempo_integrate.py | integrator}}

## 1 Branch
- Integration branch: {{task branch}}
- Base: {{base branch}} at {{commit hash}}
- Head: {{the integrated head, full hash}}
- Tested since: {{the last commit that passed, or the base}}

## 2 Merged orders
- WO-{{nn}}: {{branch}} merged at {{commit hash}}

## 3 Conflicts
- `{{path}}`: {{how it was resolved, or RETURNED TO BUILD}}. NIL if none.
- RENUMBERED `{{old ADR path}}` -> `{{new ADR path}}`: {{the base took NNNN | both new in this task, kept the one added first | both staged in this task (LOCAL home)}}. Only when an ADR was renumbered.
- ADR-REF `{{file}}:{{line}}` ADR-{{old}}: left as it is, it may mean either ADR. Only when two new ADRs shared the number.
- ACKED: {{the docs, comma-separated}}: confirmed current (delivered, or no edit needed). Only when the Docs step ran an ACK list (docs delivery, TRACKED home).

## 4 Verification
- Bars: {{AFFECTED (WAVE | LAST | FIX): the packages, or NONE: its WHY}}
- `{{test command}}`: exit {{code}}, run {{id}}, TREE {{sha}} {{clean | dirty}} AT {{tree top}}
- `{{typecheck, build or lint command}}`: exit {{code}}, run {{id}}, TREE {{sha}} {{clean | dirty}} AT {{tree top}}
- FAILED ({{§5 when a Work Order names the command, else run}}: {{its test files}}) `{{command}}`: exit {{code}}, run {{id}}, TREE {{sha}} {{clean | dirty}} AT {{tree top}}. Only for a failure returned in §6; the next integrate runs it again, without the test files the fix removed.
- {{NO-TEST | SKIPPED | MISSING | REFUSED | NOT RUN | CI | FLAKY | FAILS ON BASE}}: {{the file or command, and why}}. The PR names these.

## 5 Result
{{PASS | FAIL}}

## 6 Returned to build
- WO-{{nn}}: {{failing test or conflict, with evidence}}. NIL if none.

## Learned
- {{optional: at most 3 one-line lessons a later task in this repo would want (a command that works where the documented one fails, a trap in the code or the tools); leave the section out when there is none}}
