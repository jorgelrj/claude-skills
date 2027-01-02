# Project docs

Part of the TEMPO orchestrator skill, read only when its case comes up. The numbers are those of the skill: a number that is not here is in `../SKILL.md` or in the file its line names. `<orch>` and every other `<name>` mean what SKILL.md section 0 says.

## 8 Project docs

8.1 `docs.txt` lists the project's own documentation as the base commit holds it (config `docs:`, plus the docs home and ADR folders when the home is ACTIVE or set in config; a LOCAL home as the main checkout's disk holds it), one absolute path per line in the main checkout, index files first; an agent in a worktree, the base-read one of 1.3.0.3 included, maps each to its own tree by the repo-relative part (1.3.1.1). It is how agents learn the project before they search the code. The docs line (1.3.1.1) says where TEMPO writes docs and whether it may (UPDATE). The docs skill §7 says when a task updates a doc or adds an ADR; every agent below cites it.
8.2 Triage reads the docs index for the Critical and size calls. The investigator and the reproducer read the docs on the failing area (domain, troubleshooting) before they hypothesise.
8.3 Scouts read the index files and the docs whose names match their lens before they search, and cite a doc line instead of re-deriving a fact. Each claim they check against the code and find wrong goes in Context Map §9 Docs that disagree with the code.
8.4 The architect follows the docs' architecture rules and Accepted ADRs in Spec §4, cites them in §6 RULES CHECK, and plans doc updates and (home ACTIVE) new ADRs in Spec §10 Docs impact (docs skill §7.1, §7.2). A Spec that contradicts an Accepted ADR changes, or §10 adds the ADR that supersedes it. HANDOFF puts each §10 item into the owning order's §3 DOCS line.
8.5 Builders write what their DOCS line lists, in the commit with the code it describes (LOCAL home: in the task's staged copies, docs skill §7.5.2), then grep the docs for what they changed (docs skill §7.3).
8.6 Reviewers treat rule-stating docs as rules files when `docs.rules` is true, and run the DOCS check (review-rules §1.6, §3.3).
8.7 QA reads a doc about running or testing the app (a QA harness, a runbook) before it picks its methods, and records a wrong one in QA report §7 Docs (3.11).
8.8 Docs are claims about the code. An agent that finds one wrong reports it (Context Map §9, Work Report §5, QA report §7) and never follows it over the code.
8.9 An agent reads only the docs that bear on its task. The list is a map, not a reading assignment.
8.10 TRACKED docs change only in the task branch, reviewed like code. LOCAL docs (docs skill §1.6) change only in the task's staged copies, reviewed through `<docs> staged --task-dir <dir> --diff`, and reach the live home only when the PR merges (`<land>`, docs skill §7.8); no agent edits the live local home during a task. UPDATE off: no agent updates one on its own, and the DOCS check is off; a doc edit the request or a criterion asks for is a normal IN file (1.3.1.2). Home INACTIVE: agents keep the docs in `docs.txt` current and add no doc and no ADR (1.3.1.3).
