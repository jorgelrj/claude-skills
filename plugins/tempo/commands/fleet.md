---
description: Run several TEMPO tasks at once, one Claude Code session each (herdr, else tmux, else headless), from one batch you approve once. Also shows, answers, resumes and stops them.
argument-hint: <tickets or requests, one per line> [--repo DIR] [--backend hc|tmux|headless] | status [KEY] | answer KEY <text> | resume KEY [words] | stop KEY|--all | repair
---

TEMPO fleet: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<fleet>` is `python3 <orch>/scripts/tempo_fleet.py` (0.22). Load `<orch>/../triage-rubric/SKILL.md` too.
2. Control words. IF the words above start with one of these, THEN run it, show me what it printed, and stop here:
   - `status [KEY]`: `<fleet> status [KEY]`. With a KEY that waits on a question, also show me the question, options and recommendation from the file its `TEMPO WAITING:` line names.
   - `answer KEY <text>`: `<fleet> answer KEY -- <text>`. It types `/tempo:resume <task> <text>` into the worker's session, or starts a new run with it.
   - `resume KEY [words]`: `<fleet> resume KEY -- [words]`. Without words it never resumes a task that waits on me bare: it resends the answer I already gave, else it refuses and prints the question.
   - `stop KEY` or `stop --all`: `<fleet> stop KEY` (or `--all`). It ends only sessions the fleet started and marks each task ABORTED.
   - `repair`: `<fleet> repair`.
3. Otherwise the words are a batch: one ticket key or request per line (or separated by `;`). IF it is empty, THEN ask me for the batch and stop. The repo is `--repo` when given, else the current checkout (a workspace root, a folder with `.tempo/workspace.yaml` that is no git repo, works too: `<fleet> start` accepts it and the workers run workspace tasks there).
4. Refuse `--explain`. IF an item carries `--explain`, THEN leave it out of the batch and tell me to run it by hand with `/tempo:feature --explain`: a fleet worker runs on autopilot and never stops to explain. `--no-auto` is refused the same way.
5. Triage the batch, reading only, in this session. For each item: read the ticket when it names one (`<cfg> ticket <KEY> --repo <repo>`; on `TICKET-READ: FAILED`, tell me and leave the item out), then apply the rubric: flow (`feature`, `bug`, or `plan` when the item asks only for a plan), lane guess (S, M, L), the four clarity checks, and the questions only I can answer (NEEDS-JORGE). Never invent a path, endpoint or field the ticket and the code do not show. Order the batch: an item that needs another item's change, or touches the same files, goes `--after` it (`--stack-on` when it builds on that branch before it merges).
6. Show me one table: key, title, flow, lane, after, clarity, and the open questions. Under it, in one line each: the backend `<fleet> backend` picks, the permission mode (`fleet.permission_mode`, default `bypassPermissions`: workers run every tool without asking; TEMPO's guard hooks still apply), the cap (`limits.max_parallel_tasks`, default 3), and that every worker runs `--auto`.
7. Ask every NEEDS-JORGE question of the whole batch at once, in one message, each with your recommendation, and ask for one yes to launch. Never launch before that yes. An item whose question I leave unanswered stays out. Each answer goes into that item's request as `Decided: <answer>.`, so its worker does not ask again.
8. Launch in order: `<fleet> start <KEY> --repo <repo> --flow <flow> --lane <lane> [--after K1,K2] [--stack-on K] -- <request>`. KEY is the ticket key, else a short kebab-case name. A `start` that exits 1 prints why: tell me and go on with the rest (an item `--after` it is left out too).
9. Show `<fleet> status`. Then arm one notifier per worker: `<fleet> status --wait <KEY>` as a background command (run_in_background). When one returns, show me its line. IF it is WAITING, THEN show me the question, options and recommendation from the file its `TEMPO WAITING:` line names, and relay my answer with `<fleet> answer <KEY> -- <answer>`, then arm its notifier again. IF it is STALLED or BLOCKED, THEN show me the reason and how to attach (`<fleet> status <KEY>`). A DONE line carries the PR.
10. Never type into, interrupt or end a terminal or session the fleet did not start: `<fleet>` checks its labels before it touches one; do not go around it with `hc` or `tmux` yourself.
