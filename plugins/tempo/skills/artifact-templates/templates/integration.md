# Integration Report: {{task-id}}
Inputs: {{report-nn.md list}} · Issued by: integrator

## 1 Branch
- Integration branch: {{task branch}}
- Base: {{base branch}} at {{commit hash}}

## 2 Merged orders
- WO-{{nn}}: {{branch}} merged at {{commit hash}}

## 3 Conflicts
- `{{path}}`: {{how it was resolved, or RETURNED TO BUILD}}. NIL if none.
- RENUMBERED `{{old ADR path}}` -> `{{new ADR path}}`: {{the base took NNNN | both new in this task, kept the one added first | both staged in this task (LOCAL home)}}. Only when the Docs step renumbered an ADR.
- ADR-REF `{{file}}:{{line}}` ADR-{{old}}: left as it is, it may mean either ADR. Only when two new ADRs shared the number.
- ACKED: {{the docs, comma-separated}}: confirmed current (delivered, or no edit needed). Only when the Docs step ran an ACK list (docs delivery, TRACKED home).

## 4 Verification
- Bars: {{FULL | NARROW | LOCAL | NONE}}: {{the packages, or the WHY of NONE}}
- `{{test command}}`: exit {{code}}, run {{id}}, TREE {{sha}} {{clean | dirty}} AT {{tree top}}
- `{{typecheck or build command}}`: exit {{code}}, run {{id}}, TREE {{sha}} {{clean | dirty}} AT {{tree top}}

## 5 Result
{{PASS | FAIL}}

## 6 Returned to build
- WO-{{nn}}: {{failing test or conflict, with evidence}}. NIL if none.

## Learned
- {{optional: at most 3 one-line lessons a later task in this repo would want (a command that works where the documented one fails, a trap in the code or the tools); leave the section out when there is none}}
