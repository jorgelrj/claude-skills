---
description: File a GitHub issue on the TEMPO repo about something TEMPO just did wrong in this session, with the run's context attached, so it can be analysed and fixed later. The task keeps going.
argument-hint: [--task <task-id>] [--dry-run] [--no-review] <what TEMPO did wrong, and what it should have done>
---

Report a TEMPO problem: $ARGUMENTS

This files an issue about TEMPO itself (the plugin), not about the project's code. It does not fix TEMPO, and it does not change, pause or restart the task: when the issue is filed, carry on exactly where the run was.

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<report>` is `python3 <orch>/scripts/tempo_report.py`. Its docstring has the flags.
1.1 The TEMPO repo is public. Anything in the issue is visible to anyone. Describe TEMPO's behaviour, never the project it ran in. Before step 2, hold these two lists for everything you write.
   - Allowed: TEMPO version, OS and python version, flow, lane, stage, status, gate, agent, command, the TEMPO file and section, TEMPO's own error and log lines, and the local task id (`T-NNN`) so the user can find the folder.
   - Not allowed: company, client or product names; repo, org or remote names; absolute paths (write `<repo>`, `<home>`, `<plugin>`); machine names; ticket keys, titles and bodies; branch names and commit subjects; PR URLs on private repos; project code, file names that reveal the domain, data, URLs and hostnames; people's names and emails; and secrets (tokens, keys, passwords, `.env` contents).
2. What went wrong. My words above are the report. Remove `--task <id>`, `--dry-run` and `--no-review` from them first. IF they are empty, THEN take the most recent thing in this session that looks like TEMPO misbehaving (a stage skipped, a gate it should have stopped at, an agent that ignored its instructions, a script error, a wrong branch or file). IF nothing in the session points to one, THEN ask me once, in one line, what TEMPO did wrong.
2.1 Language. Write the issue in English, the TEMPO repo's language, whatever the project's `language` says (orchestrator 1.7.3.5); talk with me stays in my language.
3. Context. Run `<report> context` from the repo (or workspace folder), with `--task <id>` when I named one or the session is clearly working on one task. It reads only, and its default output is safe for a public repo: plugin version, OS, python, the task's local id with its flow, lane, stage and status, an artifact count, other recent tasks' stage and status; paths as `<repo>`, `<home>`, `<plugin>`. It leaves out the machine name, branch, commit subject, `state.md`, artifact names and the transcript path: that evidence stays in the local snapshot (step 7). Only for a private target repo (`--target` or `$TEMPO_REPORT_REPO`) may you add `--full-context`, which prints all of it.
4. Find where TEMPO decides this. Look in the plugin (`<orch>/../..`) for the command, agent, skill section, template, hook or script that governs the behaviour: `grep` for the stage, gate or rule. Name it with the file and section number (`skills/orchestrator/SKILL.md §4.5.1`, `agents/qa.md`). IF you cannot find one, THEN say so: a missing rule is a finding too.
5. Write the body with the Write tool (never a heredoc) to `.tempo/<task-id>/reports/report-<n>.md`, or to a file in the system temp folder when there is no task. Sections, in this order, in plain markdown:
   - `## What happened`: what TEMPO did, with the stage, the agent and the command. Quote the exact lines that show it (a log line, an error, a few lines of an artifact), each at most 15 lines. Redact every quote: replace project identifiers with placeholders (`<TICKET>`, `<branch>`, `<file>`, `<company>`) and keep only TEMPO's part of each line.
   - `## Expected`: what it should have done, in my words where I gave them, with the project's names replaced by placeholders.
   - `## Where in TEMPO`: the file and section from step 4, and the rule text it says or lacks.
   - `## Impact`: what it cost (time, a wrong change, a stop I had to answer) and whether the run recovered.
   - `## Possible fix`: one or two lines, marked as a guess. Write NIL when you have none.
   - then the whole output of step 3 as is.
   Keep to the allowed list of step 1.1: no secrets, and no project code beyond what the redacted quote needs.
6. Title: `<area>: <what went wrong>`, under 80 characters, where area is the stage, agent, script or command (`QA: left emulator running after DONE`, `orchestrator: skipped GATE-SPEC on lane M`).
7. File it: `<report> file --title "<title>" --body-file <file> --snapshot <abs task dir> --repo <repo>` (leave out `--snapshot` when there is no task; add `--dry-run` when I passed it, then show me the body and stop). The snapshot copies the task's documents to `~/.cache/tempo/reports/`, so the evidence survives `/tempo:cleanup`; the project-specific evidence lives there, not in the issue.
   - Visibility check. `file` asks `gh repo view --json visibility` for the target. On a public one (or when it cannot tell) it scrubs the title and body for absolute paths, emails, ticket keys (the project's `ticket_pattern`) and the project's remote org or repo names, and refuses a body that carries the full context. Exit 1 with `SCRUB: <kind>: <text>` lines: rewrite each hit with a placeholder in the body file and run it again. Never pass `--no-review` to get past a scrub hit.
   - Review before filing. On a public target a clean body is not filed yet: exit 3 with `REVIEW:`, the title and the body. Show me that title and body and file only after I confirm, by running the same command with `--no-review`. IF I passed `--no-review` or said to skip the review, THEN add it from the start.
   - `ISSUE: <url>`: filed.
   - `NOT FILED` with `FALLBACK: <url>` and `BODY: <file>` (exit 2): gh is missing, signed out, or failed. Give me the link to open and the file path; the link is prefilled, and says where the full body is when it did not fit.
8. Tell me in one line: the issue link (or the fallback link and file). Then go back to the task: IF an agent or a stage was running or waiting, THEN pick up exactly where the run was. Reporting is not a gate.

The local task id (`T-NNN`) may appear in this issue: the id is how I find the task's folder on this machine. This is the one exception to orchestrator 1.6.1. The machine name does not appear on a public repo.
