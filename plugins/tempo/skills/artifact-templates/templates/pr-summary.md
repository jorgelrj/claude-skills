# PR Summary: {{task-id}}
Issued by: orchestrator

## 1 Summary
- {{What this PR does, one line}}
- Type: {{FEATURE | BUG-KNOWN | BUG-FEEDBACK}}
- Not built: {{each Task Card DW-n marked NOT BUILT, one line each, as `DW-n "<the ticket's words>", because <why> (Jorge's answer)` (orchestrator 3.12), or NIL}}

## 2 Assumptions
- {{Every assumption from the Task Card §5 and Spec §1, and each Set aside line the orchestrator kept (orchestrator 3.10.4), as "<the reading chosen> — instead of <the other reading> — if wrong: <what changes>", or NIL}}

## 3 Acceptance criteria and QA
- {{AC tag}}: {{criterion}}{{ (derived), when the architect drafted it}}. QA: PASS on {{API | WEB | ANDROID | IOS | CLI}}. Observed: {{one line}}. Evidence: the QA comment on the PR (orchestrator 3.12.2: screenshots, responses, logs)

## 4 Changes
- `{{path}}`: {{what changed}}

## 5 Findings left open
- {{F-n, severity, reason; known risks after the review hard stop with their follow-up}}, or NIL
- Review rounds: {{the `Review rounds:` line of `<state> show <dir>` §4, copied whole, its `(<n> failed only on fix-introduced findings)` part included (orchestrator 3.10.1)}}

## 6 How to verify
- {{exact command or manual step}}
- {{"Full suite not run; run `/tempo:verify` before release.", or for a diff with no code: "No code changed: no build, lint or test ran."}}
- {{One line per `NO-TEST:`, `SKIPPED:`, `MISSING:`, `REFUSED:`, `NOT RUN:`, `CI:` and `FAILS ON BASE:` line of `integration.md` §4, in plain words: what did not run, or fails on the base too; drop the line when there is none}}
- Verified live: {{API | WEB | ANDROID | IOS | CLI, each with device or browser}} on {{head}}.

## 7 Artifacts
- .tempo/{{task-id}}/ (internal record only: never copied into the PR body)

## 8 Autopilot decisions
- {{D-n | kind | question | choice | why, copied from decisions.md, with its SUPERSEDED note when it has one}}, or NIL
- {{A-n | check 6 | head | Autopilot accepted (D-n): the files and their classes, copied from decisions.md §2; only for an autopilot check-6 accept (orchestrator 4.5.2), drop the line otherwise}}

## 9 Questions for the reporter
- {{Each question from hypotheses.md §6 not yet answered, for Jorge to relay}}, or NIL

## 10 Docs
- `{{doc path}}`: {{updated | ADR added | ADR superseded | stale, not fixed: <what> | doc not updated: <why>}}, or NIL: {{reason}}. TRACKED home only: a LOCAL home's docs are private, so this section names none of them: `NIL: local docs home, {{n}} docs update on merge`, and the closing report lists them.
- ADR not written (no docs home): {{the §7.2 decision, only when DOCS HOME is INACTIVE; drop the line otherwise}}
