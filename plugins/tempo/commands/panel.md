---
description: Open the TEMPO panel beside the chat - what needs you, what runs and what is done, each task named by project, with a task's detail and the open PRs
argument-hint: [task-id]
---

TEMPO panel: $ARGUMENTS

The TEMPO panel answers this command itself and opens its pane without reaching you. If you are reading this, the panel is not running in this session: it runs only in an interactive Claude Code session, never under `claude -p` or in a fleet worker, and it stays off when the tempo plugin's `skills/orchestrator/scripts/tempo_dash.py` is missing.

1. Say so in one line, with the likely reason: a non-interactive session, a fleet worker (`$TEMPO_FLEET` is set), or the missing script.
2. Instead, load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0) and run `python3 <orch>/scripts/tempo_dash.py list --hours 24`. Show its output as it is. IF the words above name a task id, THEN show only that task's lines. The same list is in the browser with `/tempo:dash`.
3. Change nothing.
