# Task State: {{task-id}}
Flow: {{FEATURE | BUG | WORKSPACE}} · Lane: {{S|M|L|TBD}} · Mode: {{FULL | PLAN-ONLY}}{{ · Autopilot: ON · Critical · Pattern · Explain: PENDING, each only when set}} · Owner: orchestrator
Rendered by tempo_state.py. Do not edit.
The state is in the store; `<state> show <dir>` prints it in this shape, and `--json` prints its keys. No file is written from this template.

## 1 Task
- {{One-line title}}
- Started: {{YYYY-MM-DD HH:MM}}
- Base branch: {{branch}} at {{commit hash}}
- Task branch: {{branch name from config}}
- Parent: {{workspace task folder, or NIL}}
- PR base: {{branch; only with `--base`}}
- Draft PR: {{yes; only with `--draft`}}
- From: {{investigation id; only with `--from`}}
- Pull request: {{main PR link; only once opened}}
- Pull request (also): {{link | repo | base | state [| depends on <links>]; one line per further PR}}
- Follow-up F-{{n}} [{{OPEN | DONE | DROPPED}}] after {{PR links}} merge: {{what waits on the merge}}
- Ticket sync: {{event}} at {{YYYY-MM-DD HH:MM}}{{, one per sync that ran}}

## 2 Stage
- Current: {{TRIAGE | EXPLORE | INVESTIGATE | REPRODUCE | ROOT-CAUSE | SPEC | HANDOFF | PLAN | PLANNED | BUILD | INTEGRATE | REVIEW | QA | SHIP | CI-WAIT | REPOS | JOINT-QA | DONE}}
- Status: {{RUNNING | WAITING-ON-JORGE | FAILED | ABORTED | DONE | DROPPED}}
- Integrate running on {{head}}: {{only while one runs beside review and QA}}
- Dropped: {{why; only when DROPPED}}
- Paused: {{when and who asked; only while paused}}

## 3 Stage log
- {{start YYYY-MM-DD HH:MM}} → {{end HH:MM}} ({{minutes}} min) | {{stage}} | {{artifact}} | {{PASS | FAIL | BLOCKED}}
- {{YYYY-MM-DD HH:MM}} | {{stage}} | GATE {{gate}} | Jorge: {{answer}}
- {{stage}} running since {{YYYY-MM-DD HH:MM}}{{, only while RUNNING}}

## 4 Loop counters
- Review rounds: {{0}} of {{3}}{{ (<n> failed only on fix-introduced findings), only when a round did}}. Extensions: {{1}}
- QA rounds: {{0}} of {{3}}
- Document re-issues: {{0}}
- CI rounds: {{0}} of {{n}}{{, only with a CI limit}}
- Review audit: {{OK | FAIL | ACCEPTED}} at {{head}} ({{when}}){{, only once recorded}}

## 5 Work orders
- WO-{{nn}} | {{worktree path}} | {{branch}} | {{ISSUED | BUILDING | DONE | BLOCKED}} | {{started HH:MM, minutes}}

## 6 Waiting on Jorge
- {{ESC-n file, or NIL}}

## 7 Next action
- {{The exact next step the orchestrator takes on resume}}

## 8 Agents in flight
- {{agent id}} | {{label}} | {{output path}} | {{prompt file}} | {{started YYYY-MM-DD HH:MM}}

## 9 Child tasks
- {{repo}} | {{task folder}} | {{stage}} | {{status}} | {{PR link or NIL}}
