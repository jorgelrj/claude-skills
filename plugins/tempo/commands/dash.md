---
description: Start the local, read-only TEMPO dashboard and give its URL. It shows every running or recent task with its stage, agents, runs, processes and documents. Also stops it or says whether it runs.
argument-hint: [stop | status | list | prs] [folder] [host]
---

TEMPO dashboard: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<dash>` is `python3 <orch>/scripts/tempo_dash.py` (0.15).
2. IF the words above include `stop`, THEN run `<dash> stop`, tell me in one line what it printed, and stop here.
3. IF the words above include `status`, THEN run `<dash> status`, tell me in one line what it printed, and stop here.
3a. IF the words above include `list`, THEN run `<dash> list` (with `--root <folder>` when they name a folder), show me what it prints, and stop here: it starts no server.
3b. IF the words above include `prs`, THEN run `<dash> prs` (with `--root <folder>` when they name a folder), show me the open PRs it lists in merge order, and stop here: it starts no server.
4. Run `<dash> start`. IF the words above name a folder, THEN pass it as an absolute path: `<dash> start --root <folder>`. The folder is a checkout, or a folder of checkouts, whose `.tempo/` tasks should be listed next to the registered ones.
5. IF it prints `DASH: <url>`, THEN tell me the URL in one line. A server that already runs prints the same line, and nothing new starts. To change its folders, run `/tempo:dash stop` first.
5a. IF the words above name a host (for example a `*.ts.net` name for `tailscale serve`), THEN add `--allow-host <name>` to the start command. A server already running without it must be stopped first (`<dash> stop`).
6. IF it exits 1, THEN show me its message. The port is taken by something else, or the server did not start. Do not pick another port or stop another process without asking.
7. In an interactive session the TEMPO panel shows the session's project's tasks beside the chat (every project's with `--all`): `/tempo:panel [--all] [project/task-id]` opens it, and the status line counts what needs me and what runs. It reads the server's `/api/tasks` while this server runs, else `<dash> list --json --lite`.

Note: the server is read-only and local-only. It listens on `127.0.0.1`, reads each task's state and events from the store and its documents from the task folder, and changes nothing in them. It never imports the files an older TEMPO left: until they are imported it prints `NOT IMPORTED:` with the command to run. It calls `gh` only when the page shows open PRs (and `<dash> prs`, step 3b, when you ask for it), read-only, at most once per PR every 120 s (kept in `~/.cache/tempo/pr-live.json`). It outlives this session and runs until `/tempo:dash stop`.
