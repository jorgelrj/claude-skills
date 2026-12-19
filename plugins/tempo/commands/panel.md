---
description: Open the TEMPO panel beside the chat - what needs you, what runs and what is done, each task named by project, with a task's detail and the open PRs
argument-hint: [--all] [project/task-id | task-id]
disable-model-invocation: true
---

TEMPO panel: $ARGUMENTS

The TEMPO panel answers `/tempo:panel` itself and opens its pane, so this text runs only when the panel is off in this session: a session no person sits at (`claude -p`), a fleet worker (`$TEMPO_FLEET` is set), or a tempo plugin whose `skills/orchestrator/scripts/tempo_dash.py` is missing.

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). IF `<orch>/scripts/tempo_dash.py` does not exist, THEN say in one line that the tempo plugin's scripts are missing, so neither the panel nor the dashboard can read tasks, and that reinstalling the plugin (`claude plugin marketplace update jorgelrj-skills`, then reinstall tempo) restores them. Stop.
2. Otherwise say in one line that the panel only runs in an interactive session nobody else drives, then run `python3 <orch>/scripts/tempo_dash.py list --hours 24` and show its output as it is (this fallback list shows every project; the pane's project filter and `--all` belong to the pane only). Leave out `--all` from the words above; IF what is left names a task (`<project>/<id>` or an id), THEN show only that task's lines. The same list is in the browser with `/tempo:dash`.
3. Change nothing.
