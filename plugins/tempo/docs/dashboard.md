[Back to the README](../README.md)

# Dashboard

Read this when you run several tasks at once, or want to see what a task is doing without asking it.

`/tempo:dash` serves one local page for every TEMPO task on this machine that is running, waits on you, or changed in the last 24 hours. For each task it shows:

- the stage and status, and the stage log with times;
- the agents, in flight and finished, with their model;
- the test and build runs, and the long-lived processes;
- the question the task waits on;
- QA progress, the verdict of each document, and the documents themselves;
- a chip for each PR the task recorded.

## Start and stop

| Do | How |
|---|---|
| Start | `/tempo:dash`, or `python3 skills/orchestrator/scripts/tempo_dash.py start [--port N] [--root DIR ...]`. It prints `DASH: http://127.0.0.1:4310/`. A server that already runs prints the same line. |
| Stop | `/tempo:dash stop`. The server outlives the session until then. |
| Check | `/tempo:dash status`. |
| Add tasks from elsewhere | `--root DIR` (or a folder after `/tempo:dash`) adds a checkout, or a folder of checkouts, whose `.tempo/` tasks are not in the registry (`~/.cache/tempo/tasks`), such as tasks copied from another machine. |
| Reach it from another device | `--allow-host NAME` (or a host after `/tempo:dash`) accepts one more Host header, such as your `*.ts.net` name behind `tailscale serve`. The page has no login: anyone who can reach that name can read it. |

When the port is taken by something else it exits 1 and says so; it never picks another port or stops another process on its own.

## What it reads, and what it never does

- It changes nothing. It reads each task's `state.json`, `events.jsonl`, `procs.json` and documents. `tempo_state.py` appends one line to `events.jsonl` for every state change and `tempo_run.py` one per run, so the orchestrator and the agents do nothing extra for the page.
- It listens on `127.0.0.1` only, answers GET only, and refuses a request whose Host is not `127.0.0.1`, `localhost` or a name you allowed.
- It serves only document types inside a listed task folder. A process row never carries its command line, which can hold passwords, and the files that repeat it (`procs.json`, `procs.log`, the service logs under `procs/`) are never listed or served. A run shows its label, which is its command unless the run was given a `--label`.
- A task started before 0.22.0 has no `events.jsonl`: it shows its state, documents and the agents still in flight, and no finished agents or runs.

## For scripts

| Endpoint | Returns |
|---|---|
| `/api/tasks[?hours=N]` | the listed tasks as JSON: RUNNING or WAITING-ON-JORGE, or changed in the last N hours (default 24; 0 for all) |
| `/api/file?tag=T&path=P` | one document of a listed task, as text (the last 512 KB) |

A watcher can poll `/api/tasks` for `WAITING-ON-JORGE`, or match the `TEMPO WAITING:` line a stop prints in the session.
