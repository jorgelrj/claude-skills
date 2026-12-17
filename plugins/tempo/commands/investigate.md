---
description: Answer questions about the code before planning, with evidence, and change nothing. Writes .tempo/<id>/investigation.md; a later /tempo:feature, /tempo:bug or /tempo:plan uses it with --from <id>.
argument-hint: [--offline] <your questions, or a ticket key and what you need to know>
---

Investigate, read only:

<request>
$ARGUMENTS
</request>

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) and follow its section 13. It runs one stage, INVESTIGATE, and ends DONE: no branch, no code, no PR.
2. IF the request above is empty, THEN ask me what to find out and stop.
3. Before anything reads code, the orchestrator fetches the base branch and fast-forwards it (orchestrator 1.3.0). IF it cannot, THEN it stops and tells me why. `--offline` reads the local base as it is.
4. At most six closed questions, each answered as a fact with the file and line or the command that shows it, an inference from named facts, or not found with what was searched. What only a person can answer is listed with who can.
5. Tell me the answers in a few lines, the questions left for people, and how to build on it: `/tempo:feature --from <id> ...` (or `/tempo:bug`, `/tempo:plan`). Nothing feeds a later task without `--from`.
