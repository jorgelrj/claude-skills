---
name: document-standard
description: The TEMPO document standard for every handoff artifact in .tempo/<task-id>/: structured markdown with the template's numbered headings, tagged criteria and findings, concrete paths and commands, and a structure-only checker. Use when writing or checking any .tempo/ artifact.
---

# TEMPO document standard

Handoff documents are plain markdown with a fixed shape. The shape is what lets the next agent, the orchestrator and Jorge find things fast. Wording style is not policed.

## 1 Shape

1. Line 1 is `# <Type>: <task-id>[ / <doc id>]`, copied from the template. Line 2 is the short metadata line from the template.
2. Every `## <n> <Title>` heading of the template is present, in template order, with the template's number. Do not add other `##` sections, except `## Changes` (§5) and, in a Work Report, Integration Report or QA Report, one optional `## Learned` after the numbered sections (lessons for later tasks, which `/tempo:distill` collects).
3. A section with nothing to say contains `NIL`. Do not delete it.
4. Inside a section, use bullets, numbered steps or `###` items as the template shows. Do not number paragraphs.
5. Language. Write the prose in the language the prompt names: the project's `language` from its TEMPO config, `en` by default. The fixed parts stay exactly as the template and the agent files give them, in English, whatever that language is, because the checker and the orchestrator read them. When unsure, a word in CAPITALS, a `Label:`, or a word offered as a choice is fixed.
   - The title line and the `##` headings.
   - Tags: `AC-n`, `F-n`, `D-n`, `Q-n`, `DW-n`, `TASK-n` ...
   - Result and status words: PASS, FAIL, BLOCKED, STAGE, NIL, NEEDS-JORGE, `COSTLY:` with its class (DATA, ACCESS, CONTRACT), `Ruling: KEEP|UNDO`, `(derived)`, and every `ESCALATE:` or `SPLIT` reply.
   - Every word offered as a choice: severities (HIGH, MEDIUM, LOW), `Blocking: yes|no`, `Kind: FULL|NARROW`, `Fix kind: LOCAL|STATE`, lane sizes (S, M, L), the `Method:` values (`LIVE-API`, `LIVE-WEB`, `LIVE-MOBILE`, `LIVE-CLI`, `TEST (<class>)`, `DESIGN`, `DESIGN-FLOW`), and the `Live: NONE (<class>)` classes (`cosmetic`, `additive`, `refactor`, `config`, `guard`, `docs`, `bar`, `race`, `external`, `fault`).
   - Labels: `Live:`, `Expect:`, `Method:`, `By:`, `Steps:`, `Observed:`, `Evidence:`, `Supporting:`, `Failure scenario:`, `RULES:`, `Reading:`, `Wanted:`, `Delivered:` ..., the question line's `Options:` and `Recommended:`, and the joints of the three-part form, `— instead of` and `— if wrong:`.
   - The whole `- DW-n:` line of a QA report, prose included: the checker reads it for a step left to someone else.
   - Quotes keep their own language.

## 2 Tags and citations

1. Acceptance criteria carry a stable tag `[AC-n]` and name the test or command that proves them. Tags are never renumbered or reused.
2. Other stable tags: `D-n` decisions, `TASK-n`, `S-n` slices, `H-n` hypotheses, `C-n` candidate findings, `F-n` confirmed findings.
3. Cite by section number and tag: "spec §3 AC-4", "WO-02 §3 IN", "findings-r1 F-2". Section numbers come from the headings.
4. A question for Jorge is one line in this form, so a person can answer by picking an option:
   `- <id>: <question, citing the §> Options: (a) <option> (b) <option>. Recommended: <letter>, because <reason>.`
   - The id is the document's tag (`D-n` in a spec or plan) or `Q-n` elsewhere. Each option is a full answer that stands on its own.
   - Offer two to four real options. Do not list "other" as an option: Jorge can always answer in his own words.
   - With no option to recommend, end the line `NEEDS-JORGE` instead of `Recommended: ...`. A question with no options at all is still one line, ending `NEEDS-JORGE`.
   - A question that only Jorge may settle whatever the recommendation ends `NEEDS-JORGE <kind>` after its `Recommended:` part (`NEEDS-JORGE MISSING-SOURCE`, `NEEDS-JORGE DONE-WHEN DW-n`): it keeps its options and its recommendation, and it stops on autopilot like a bare `NEEDS-JORGE`. A bare `NEEDS-JORGE` still means no recommendation.
5. Criteria MAY use the forms `WHEN <trigger>, the system shall <response>.` or `IF <condition>, THEN the system shall <response>.` What matters is that each one is testable by one test or one command.

## 3 Be concrete

This is the one writing rule that pays for itself in review rounds.

1. Name the thing: a file path, a symbol, a field, a command, a value with its unit. "Responds in under 200 ms at p95", not "responds fast". `src/api/client.ts:42`, not "the API client".
2. Commands are exact and copy-pasteable, in backticks.
3. One term, one meaning. The Spec §2 Terms is the task's only glossary. Other documents cite a term by name; they do not copy the glossary.
4. Do not copy whole sections from one document into another. Cite them. A Work Order carries its own criteria, scope and steps, and cites the spec for terms, design and background.
5. Results use PASS, FAIL, BLOCKED or NIL, so the orchestrator can read them. A QA criterion never reads CI: QA shows it in the running product, or it is BLOCKED.
6. Evidence is quotable: a command and its exit code, a test name, a file and line, or a screenshot path. In a QA Report every PASS cites a file saved under `.tempo/<task-id>/qa/`.

## 4 Size

1. Write what the reader needs to act, not everything that is true. A Work Order is shorter than the Spec it comes from.
2. Prefer one bullet per fact. Long prose paragraphs hide the fact the next agent needs.

## 5 Changes after hand-off

1. Edit the document in place. Git and the task's events in the store record when.
2. A Spec, Work Order, Plan or Task Card that another agent already read gets a `## Changes` section at the end, one bullet per change: `- r<round or step>: <what changed>, from <source>`. Example: `- r1: added AC-12 and step 7, from findings-r1 F-2.`
3. Other documents (reports, findings, QA, integration) are rewritten for each round under a new file name (`-rN`) or simply updated. They need no Changes section.

## 6 Checker

1. Run it before handing a document on:

```
python3 <this skill dir>/scripts/check_doc.py <file.md> [<file.md> ...]
```

2. Exit 0 is PASS. Exit 1 is FAIL, one finding per line as `file:line: RULE: message`.
3. It checks shape only: the title line names a known type, every template section is present in order, no section is empty, no `{{placeholder}}` is left, and no `[AC-n]` tag is defined twice.
3.1 In a QA Report, every `- AC-n:` line in Criteria results has a result (PASS, FAIL or BLOCKED) and a Method (LIVE-API, LIVE-WEB, LIVE-MOBILE, LIVE-CLI or `TEST (<class>)` with its triage-rubric 3.11.2 class, optionally `+ DESIGN` or `+ DESIGN-FLOW`) (rule METHOD). A PASS line's `Evidence:` names at least one `qa/` path that exists next to the report (rule EVIDENCE). Only the criterion's own files count (`qa/AC-n.*`, `qa/design/AC-n-*`), and a `+ DESIGN` line needs a `qa/design/AC-n-` file. A `TEST (<class>)` PASS MAY instead cite a clean integrator run as `run <ID> TREE <sha>` (qa 2.1.1). Criteria results holds at least one criterion line (rule MISSING). A Result of PASS with any FAIL or BLOCKED criterion fails (rule RESULT).
3.1.0 A FAIL line with a LIVE method and no `+ DESIGN` says how often it failed from fresh state: `Reproduced: 2/2`, or `Reproduced: <k>/<n> INTERMITTENT` when some runs passed (qa 2.6) (rule REPRO).
3.1.1 In a QA Report next to a Task Card, every Task Card `DW-n` has a `- DW-n: PASS|FAIL|BLOCKED|STAGE|NOT BUILT.` line in Criteria results. NOT BUILT is the walk of a step whose Task Card line ends `NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`, and only of such a step; it does not fail the Result. A PASS names the criteria that prove it (`By: AC-n`), each PASS in the report. No PASS or STAGE line hands the step to Jorge or the owner ("left to the owner"). A FAIL or BLOCKED step under a PASS Result fails (rule DONEWHEN, RESULT).
3.1.2 In a standalone QA Report (`Criteria source:` names `criteria.md`, `/tempo:qa`), no line of Failures returned to build names a Work Order: a failure goes to the PR author (rule STANDALONE). In a QA Criteria document, Criteria holds at least one `- [AC-n]` line and each has a `Live:` part (rule CRITERIA).
3.1.3 In an Investigation, Questions holds 1 to 6 `- Q-n:` lines, each answered once in Answers as `- Q-n: FACT|INFERENCE|NOT FOUND. <answer>. Evidence: <...>`. A FACT's Evidence cites a path:line or a `command`; no answer names a question Questions lacks (rule ANSWERS).
3.2 In a Findings document, every confirmed MEDIUM in §2 has a `- Failure scenario:` with a concrete input and wrong result (not NIL), and a `- Blocking: yes|no` line. A `Blocking: yes` MEDIUM names what it breaks after `Breaks:` (an AC-n, a Done-when line, `Spec §10 <item>` for a DOCS (b) item, or CODE) and why it cannot be a follow-up after `Can't wait:` (rule BLOCKING). HIGH and LOW are not checked for these fields.
3.2.1 In a Raw Findings document of the CORRECTNESS, SECURITY or SPEC lens, every candidate holds Introduced, Area, Fix kind and Evidence (rule CANDIDATE; in every lens it also refuses §2 text that is neither NIL nor under a `### C-n:` heading), and every HIGH and MEDIUM is held to 3.2: `tempo_findings.py` copies them into the findings file.
3.3 In a Raw Findings document, a `- Reading:` line in §1 reads `Wanted: <...>. Delivered: <...>.`, and in a FULL round the SPEC lens, and CORRECTNESS at QUICK or SLICE depth, fill it (review-rules §3.6) (rule READING). Each `## 4 Set aside` line is in the three-part form (rule SETASIDE). A raw findings file written before §4 existed, with neither, passes.
3.4 Assumptions in a Task Card §5, a Spec §1 `Assumption:` line and a PR Summary §2: one that starts the three-part form (`<the reading chosen> — instead of <the other reading> — if wrong: <what changes>`) finishes it (rule ASSUMPTION). The older one-part form passes.
3.5 In a Spec, Work Order, Plan or Task Card, a `COSTLY:` marker sits at the end of a `D-n` or `Q-n` question that has a recommendation and names DATA, ACCESS or CONTRACT; a document holds at most 3 (rule COSTLY).
3.5.1 In a Work Order, every §5 Verification line is one command in backticks that runs as it is written, or a LIVE, CI or NIL line: no prose, no second command, no placeholder, and no command that runs a whole test folder, package or suite (rule RUNNABLE).
3.6 Only Jorge sets aside a Done-when line the ticket states (triage-rubric 2.10.3, #199). In a Task Card, a `DW-n` line set aside in the forms triage writes fails: `not built as written` (or stated, asked), or a trailing `; see assumption A-1.` that gives an assumption as the reason. The ticket's own words are not one (`Index not built yet`, `the delimiter (per A-1).`); a set-aside worded otherwise is caught by the Spec rule below and QA's DONEWHEN walk, and one marked `NOT BUILT` ends `NOT BUILT: <why> (Jorge, Q-n, D-n or esc-N.md)`. In a Spec next to a Task Card, the `Done-when map:` maps a marked step `DW-n → NOT BUILT: ...`, gives NOT BUILT to no other step, and meets no step with criteria held per an assumption (`held in code and tests per A-1`). A PR Summary next to a Task Card names each marked step in a `- Not built:` line of §1 (rule NOTBUILT).
3.7 An Escalation without an answer yet has one plain line `Critical: <code>` in §2, with a code of the template. So has each `D-n` line of a Spec §1 and a Plan §7, after its recommendation (rule CRITICAL).
4. It reads each type's sections from the `artifact-templates` skill. Editing a template changes what is checked. A section the checker lists as added later (Raw Findings §4 Set aside) may be missing from a document written before it.
5. A document in the old ICAO layout (a first line in capitals with `AMDT`) is reported as LEGACY and passes, so tasks started before v0.6.0 can finish.

## 7 Refused write

1. The environment sometimes refuses a subagent's Write or Edit of its artifact ("Subagents should return findings as text, not write report files"), and not every time. A `TEMPO guard:` denial is not such a refusal: it means the path is wrong, so write the path the prompt names.
2. IF a Write or Edit of an output file the prompt names is refused, THEN do not try it another way (a shell redirect, another path, a temp folder). Finish the rest of your work: code, commits and every other file. Reply in this form, so the orchestrator saves the files for you:

```
WRITE-REFUSED: <absolute path>[ <absolute path> ...]
<your usual reply, with CHECK: NOT RUN>
=== FILE <absolute path> ===
<the whole file, exactly as you would have written it>
=== END FILE ===
```

3. Line 1 names every refused file. One `=== FILE` block per file, in the same order, each holding the whole file (for a refused Edit, the whole file after the edit), with no code fence around it and nothing after the last `=== END FILE ===`.
4. You cannot run the checker on a file you could not write. Check its shape against the template by eye instead; the orchestrator runs the checker once it has saved the file (orchestrator 5.2.3).
