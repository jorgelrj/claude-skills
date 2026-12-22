# QA Report: {{task-id}} / R{{round}}
Inputs: {{spec.md | repro.md}}, integration.md{{; STANDALONE mode: criteria.md}} · Issued by: qa

## 1 Scope
- Branch: {{branch}} at {{commit hash}} (tree {{tree hash}}){{; JOINT mode: one such line per repo, prefixed `<repo>:`}}
- Criteria source: {{spec.md §3 | repro.md §5 | plan slice | wo-01.md §2 | criteria.md §3 (STANDALONE)}}

## 2 Environment
- Stack started: {{each `<procs>` label, its command and its ready line}}
- Devices and browsers: {{emulator or simulator id and OS, browser and version, viewport}}
- Data: {{seed and accounts used}}
- Design reference: {{design/ files and prototype commit, or NIL}}
- Mocked: {{each stand-in as `<service>: <what stands in>`, or NIL}}

## 3 Criteria results
- {{AC tag}}: {{PASS | FAIL | BLOCKED}}. Method: {{LIVE-API | LIVE-WEB | LIVE-MOBILE | LIVE-CLI | TEST (<class>)}}{{ + DESIGN | + DESIGN-FLOW}}. Steps: {{exact curl or UI steps}}. Observed: {{status and body excerpt, or what the screen showed}}. Evidence: {{qa/... paths}}. Supporting: {{test name, or NIL}}{{; a LIVE FAIL adds `. Reproduced: 2/2` or `. Reproduced: 1/2 INTERMITTENT`; a BLOCKED one names `FLAKY: <what varies>`, `MOCKED: <service>` or `KNOWN-LIMIT <name>` when that is why}}
- DW-{{n}}: {{PASS | FAIL | BLOCKED | STAGE | NOT BUILT}}. By: {{AC tags that prove it | the later stage that does it | Jorge's answer Q-n, only for a Task Card line marked NOT BUILT}}. Observed: {{what shows the step was done, or what is missing}}

## 4 Regression check
- Integrate at {{head}}, bars {{FULL | NARROW | LOCAL}}: {{result, or `still running; it gates the ship`}}. {{Commands run for commits after that head, or NIL}}{{; STANDALONE mode: the test-one runs on the packages the PR changes, or `NOT RUN: <why>`}}

## 5 Failures returned to build
- {{AC tag}} to {{WO-nn | PR author (STANDALONE)}}: {{evidence}}. NIL if none.

## 6 Result
{{PASS | FAIL}}. PASS only when every criterion is PASS with its saved evidence file and every Done-when step is PASS, STAGE or NOT BUILT (a step Jorge chose not to build, rubric 2.10.3).

## 7 Docs
- `{{doc path}}`: {{what was wrong in a doc QA followed (command fails, step missing) and what worked}}, or NIL

## Learned
- {{optional: at most 3 one-line lessons a later task in this repo would want (a command that works where the documented one fails, a trap in the code or the tools); leave the section out when there is none}}
