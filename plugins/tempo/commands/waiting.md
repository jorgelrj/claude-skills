---
description: List everything that waits on you now, over every TEMPO session, fleet and campaign on this machine, with the command that answers each. Read only.
---

TEMPO waiting list

1. Load the TEMPO `triage-rubric` skill (listed as `tempo:triage-rubric` when installed as a plugin). Do not load the `orchestrator` skill: this command only runs one script. `<orch>` is the rubric's skill directory with `/../orchestrator` after it; resolve it to an absolute path once and write it out in full.
2. Run `python3 <orch>/scripts/tempo_dash.py waiting` once and show me its lines as they are, in their order, and add nothing to them: the first one is the one to act on first. Each says where, for how long, from whom, what, and the command that answers it with the folder to run it in.
3. IF it prints `UNREADABLE:`, `NOT IMPORTED:` or `REFUSED:`, THEN show me that line too and say that the list is not complete. Never tell me that nothing waits unless it printed `WAITS: nothing waits on you`.
4. Answer nothing for me and change nothing. A task that ended with something left (a red PR, an unmet criterion) is not in this list: `/tempo:dash list` shows it.
