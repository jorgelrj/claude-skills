# QA Criteria: {{task-id}}
Inputs: {{PR or branch under test}} · Issued by: orchestrator (/tempo:qa)

## 1 Target
- PR: {{PR link, or NIL for a branch}}
- Branch: {{head branch}} at {{head commit}}, base {{base branch}}
- Author: {{PR author login, or NIL}}

## 2 Source
- {{TEMPO task <id> (spec.md §3 | repro.md §5 | wo-01.md §2) | ticket <KEY> | PR body | the request}}. {{what was read, and what was missing}}

## 3 Criteria
- [AC-{{n}}] {{what must be true, as the source says it}}. Live: {{surface and steps, or NONE (<class>: ...)}}. {{Design: frame, or omit}}

## 4 Focus
- {{the user's focus text, or NIL}}

## 5 Approval
- {{yes from Jorge, <date> | --auto, <date> | WAITING}}
