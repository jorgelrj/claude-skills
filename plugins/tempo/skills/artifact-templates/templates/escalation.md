# Escalation: {{task-id}} / ESC-{{n}}
Raised by: {{agent}} · From: {{artifact that raised it}}

## 1 Question
{{One question Jorge can answer with one word or a letter.}}

## 2 Kind
{{GATE-CLARIFY | GATE-SPEC | GATE-PR | NO-REPRO | BEHAVIOUR-CHANGE | OUT-OF-ORDER-DECISION | LOOP-LIMIT | FIX-CHAIN | HARD-TO-UNDO | MISSING-SOURCE | CI-STUCK | CHILD-STOPPED | REPRO-TEST | AUDIT | COSTLY | ASK}}
Critical: {{NO | DATA | SECRETS | ACCESS | HIGH | SCOPE | SOURCE | NO-RECOMMENDATION: what the recommended option does, by the list `tempo_asks.py critical` prints}}

## 3 Context
- {{What happened, one fact per bullet, with artifact § references. LOOP-LIMIT and FIX-CHAIN: each open finding with its severity}}

## 4 Options
- (a) {{option}}: {{what happens next}}
- (b) {{option}}: {{what happens next}}

## 5 Recommendation
{{a}}, because {{reason}}. Reply "yes" to accept.

## 6 Answer
{{NIL until Jorge answers; then the answer, verbatim, and the date. On autopilot: "Autopilot: accepted (<letter>), <date>"; a pick of the session that runs the campaign or batch: "session pick, <date>"}}
