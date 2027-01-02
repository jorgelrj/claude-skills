[Back to the README](../README.md)

# Safety: what TEMPO will and won't do

Read this before you install TEMPO on a machine or a repo you care about. It lists the hooks it adds, what they stop, what it sends over the network, and how it cleans up.

## What TEMPO never does

- It never merges a PR. You do, or your CI does.
- It never pushes to the base branch, and never pushes a local `tempo/` work branch.
- It force-pushes only its own task branch, with a lease on the head TEMPO pushed last (`--force-with-lease`). Another commit on the PR, or a rejected lease, stops the task (CI-STUCK).
- It deletes a remote branch only inside `tempo_branches.py finish`: the task's own task and slice branches, once their PR merged or closed with the content in the base, with a lease on the PR's head. Any other remote delete is HARD-TO-UNDO and asks you.
- It never commits its own files: `.tempo/` is in `.git/info/exclude`.
- It never switches your checkout. When your checkout is on another branch, agents read a separate worktree of the base.
- It never marks a `--draft` run's PR ready, and `/tempo:qa` never fixes, pushes or marks a PR ready: it only reports, and posts only with `--post`.
- It never puts a local `T-NNN` id, a `.tempo/` path or a work-order name in a branch, commit, PR, issue or tracker.

Protect the base branch on the forge too (no direct pushes, no force pushes, PRs required). The hooks below guard against mistakes; they are not a security boundary.

## The state refuses a ship without QA

`tempo_state.py` refuses a move to SHIP when the task branch has no passing QA report for its head ([review-and-qa.md](review-and-qa.md#no-ship-without-a-passing-qa)). Like the QA and review refusals, it is a check in the script, not an instruction to the model.

## The hooks

`hooks/hooks.json` installs these. "In a TEMPO session" means the session's Claude Code process has registered a task that is still open; outside one, only the first rule of the push guard applies and the other guards do nothing, except for the one shell-variable case below.

Before Bash and PowerShell there is one hook, `guard_bash.py`: it runs the checks of `guard_push.py` and `guard_spawn.py` in one Python process and gives one answer. The push check runs first, and when it denies that is the answer: the spawn check is not run, so a command it is slow on cannot cost the push deny. Else the spawn check decides.

| Hook | Event | What it does |
|---|---|---|
| `guard_bash.py`: push guard (`guard_push.py`) | before Bash and PowerShell | Always: denies a push whose destination is under `tempo/`. In a TEMPO session also: a push to a base branch, a force push other than `--force-with-lease`, any remote branch delete, a `tempo/` source pushed under another name, and a push it cannot fully read (`$VAR` or a backtick in a word, `xargs`). TEMPO writes its own pushes out literally. The gh-stack extension pushes too. In a TEMPO session `gh stack push`, `gh stack submit` and `gh stack sync` are denied, because they do not name the branches they push; outside one they are denied only while the repo has a local `tempo/` branch, or under `find -execdir` without an absolute `GIT_DIR=`. The branches `gh stack link` names are judged as the refspecs of a `git push`: in a TEMPO session by the session rules, including a `link` the guard cannot fully read; outside one only a `tempo/` destination is denied. PR numbers, PR URLs and the `--base` value are not branches. With `--help` or `-h`, and for every other `gh stack` command, the guard lets the command pass. The names `gh stack alias` makes, `gh extension exec`, and a subcommand held in a variable are not read. |
| `guard_bash.py`: spawn guard (`guard_spawn.py`) | before Bash; before PowerShell only for detached starts | In a TEMPO session: denies detached starts (`nohup`, `setsid`, `disown`, a trailing `&`, `run_in_background`) and names the `tempo_procs.py start` line instead (TEMPO's own watchers, such as `tempo_ci.py watch` and the fleet's `tempo_fleet.py status --wait` or `--watch`, may run in the background when one is the whole command); denies `pkill`, `killall` and kills fed by `pgrep`, which hit other tasks on the same machine; denies an `rm` through an unguarded shell variable, or through one the same command set (`:?` or not), and says to write the literal absolute path (create a scratch folder in one call, remove it in a later one, or leave it; a browser profile is deleted, not left); denies zsh expansion flags (`${(f)VAR}`) and nested expansions (`${${VAR}%/}`), which Claude Code cannot read, and says to split lines with `while read -r`; denies a `sh -c` script that holds one, or a quote inside a quoted `${...}`, in a command that names `rm` anywhere, and says to run the script from a file; all of this from the claim of a task, before it has a state; denies a `cat` or `tee` with nothing feeding it and a bare `read`, which wait on input nobody types; denies `tempo_run.py wait <ID> && ...`, since that `wait` exits 0 while the run still goes on. Denies running a shell variable the same command set to several words (`C="uv run ..."; $C check`), which zsh does not split, and says to write the command out in full: in every session when the value names a TEMPO script (`tempo_*.py`), which covers the first config call before a task registers, otherwise only in a TEMPO session. |
| `guard_write.py` | before Write and Edit | In a TEMPO session: the reviewer writes only under `review/`, QA only `qa*`, the investigator only `hypotheses.md` and `investigation.md` (it has no Edit tool either), and the scout only `explore/*`. Builders, the architect, the other agents and the main session are not limited. A file written through Bash or PowerShell is not caught. |
| `check_update.py` | session start | Fetches TEMPO's `plugin.json` from GitHub main (2-second cap) and says when a newer version is out, with the update commands. Offline or on any error it prints nothing. |
| `reorient.py` | session start, after a compaction (matcher `compact`) | Adds one note per open TEMPO task of this session (else of `.tempo/` in the working folder and the folders above it): its stage and status, what to re-read, the `<state> show <dir>` command that prints its state, the `tempo_next.py <dir>` command that prints its one next action, and its next action (for a task that waits on you, the file of the question). What to re-read is files under the orchestrator's `references/`; for a stage that `tempo_next.py` has no rule for, the skill's sections of that stage and §4 too. A folder this session claimed that has no state yet gets a line with that command too. Also shows you and the model what waits on you (five items at most, and how many more), and names the campaign this session runs with its watch command. Writes nothing. |
| `prompt_list.py` | each prompt you send | Shows the whole waiting list when you come back after 30 minutes without a prompt in any session. Tells the model which of its own stored questions the prompt may answer, and to check GitHub first when you say that PRs are merged while TEMPO knows of an open one. Reads and writes only the store (when you last wrote), asks nothing over the network, never changes or blocks a prompt. Off in fleet workers and headless sessions. |
| `ask_prompt.py` | a permission prompt open for about 6 seconds (`Notification`, matcher `permission_prompt`) | Puts a prompt that is still open after two minutes on the waiting list, with one alert. It runs with `async`, so the prompt does not wait for it, and it prints nothing: it cannot allow, refuse or change a prompt. While it waits it asks Claude Code every 10 seconds (`claude agents --json`) whether the prompt is still open, and ends once it is not. It reads the end of the session's and its subagents' transcripts to name the call, with secrets redacted, and writes only that one row of the store. Off in fleet workers (their BLOCKED status covers it), in headless sessions and in folders without a `.tempo`. |
| `tempo_procs.py session-end` | session end | Stops what the closed session's tasks started. |

**PowerShell.** On Windows, Claude Code can run commands with its PowerShell tool instead of Bash. Every rule of the push guard holds there too. Of the spawn guard only the rule on detached starts does: in a TEMPO session it denies `Start-Process` without `-Wait`, `Start-Job`, `Start-ThreadJob`, `-AsJob`, a trailing `&`, `cmd /c start` without `/wait`, `[Diagnostics.Process]::Start`, a `Win32_Process` `Create` and `run_in_background`; a TEMPO watcher as the whole command and `start https://...` pass. `read_powershell.py` finds these behind `&` and `;`, in script blocks, in backtick-escaped words, in variables that hold a plain string, list or table (splatted ones too), in `iex`, and inside `powershell -Command`, `-EncodedCommand`, `cmd /c` and `bash -c`. Not checked in PowerShell: kills by name (`Stop-Process -Name`, `taskkill /im`), deletes, a script file (`.ps1`), an alias the command itself defines, a command name or text built at run time, a splat whose content cannot be read, and scheduled tasks or services. `powershell` or `cmd` called from Bash is not read either.

`hooks.json` also loads the TEMPO panel (`"modules": ["./panel/register.tsx"]`), in interactive sessions only. It reads tasks through `tempo_dash.py list`, `prs` and `waiting`, or the dashboard's `/api/tasks`; its actions only fill the prompt or copy a path ([dashboard.md](dashboard.md#tempo-panel)). The guard hooks are unchanged by it.

The hooks read the store with a 1 s limit. They never import and never write a task (`prompt_list.py` notes when you last wrote, `ask_prompt.py` writes its row). A guard that cannot read the store (damaged, too new, not imported yet, or a `python3` with an affected SQLite and no fixed Python recorded) lets the call through and says so: `TEMPO guard is off, so this call was not checked: <why>`, with the `db status` command to run. `reorient.py` then adds no note, and `session-end` still stops the session's processes. The rule against pushing a `tempo/` branch needs no store.

The guards fail open by choice: an error inside a hook lets the command through, so a broken hook never blocks every command. `hooks.json` sets `"onFailure": "continue"` for a hook that cannot start at all (no `python3`), which Claude Code on Windows without Git Bash would otherwise take as a block. A command check that crashes, or cannot be loaded, is named with why in a `systemMessage` (`TEMPO guard: the push guard is off for this command, because it crashed: ...`), and the other check still runs. Input the hook cannot parse is passed without a word. `kill <pid>` stays allowed. When you want one blocked command through, add `TEMPO_ALLOW_KILL=1`, `TEMPO_ALLOW_RM=1` or `TEMPO_ALLOW_DETACH=1` to it (in PowerShell: `$env:TEMPO_ALLOW_DETACH=1;` in front).

Claude Code ends a hook after its time limit (15 s for `guard_bash.py` and `guard_write.py`) and runs the call unchecked. `guard_bash.py` stops itself before that and names the check that did not finish. When Claude Code still ends a guard, only the session's transcript says so: at `init`, `set --stage` and `log --to`, `tempo_state.py` reads the transcripts of its session (the main one and the subagents') and prints once per session `GUARDS OFF: <n> commands or edits of this session ran unchecked, ...`, which the orchestrator passes on. A transcript that cannot be read, or whose form changed, says nothing: the lack of that line is no proof that every call was checked.

## Network

- `check_update.py` reads one file from `raw.githubusercontent.com` at every session start.
- `gh` calls the forge for PRs, checks, reviews, comments and issues, as the signed-in account (yours). Tracker sync, when you turn it on, writes to GitHub issues or Jira as your account.
- `/tempo:report` files an issue on the public TEMPO repo only when you run it, and shows you the final text first. Its context is safe by default: plugin version, OS, python, the task's local id, flow, lane, stage and status, with paths written as `<repo>`, `<home>`, `<plugin>`. On a public target it blocks a body that still holds an absolute path, an email, a ticket key or your remote's org, repo or host name. The task's documents are copied to `~/.cache/tempo/reports/` and stay on your machine.
- The QA comment on your PR carries redacted excerpts and screenshots (see [review-and-qa.md](review-and-qa.md#evidence-on-the-pr)).
- The dashboard listens on `127.0.0.1` only ([dashboard.md](dashboard.md)). It and the panel call `gh` only to read open PRs, only when a page or the panel asks, at most once per PR every 120 seconds.

## Processes and teardown

A task cleans up after itself. Every process TEMPO starts, through `tempo_run.py` (tests, builds, targets) or `tempo_procs.py start` (dev servers, the app for QA, emulators, watchers, docker stacks), is marked with the task and the session in its environment, so its children are found too. `tempo_state.py` tears the task down by itself: services stop when the task waits on you, and everything stops when the task is DONE, FAILED, ABORTED or DROPPED. When a run's command ends, anything it left running is stopped and named in its summary. Only marked processes and the ones recorded in the task's process ledger, in the store, are ever stopped.

An agent's browser check uses no profile of its own or one throwaway profile, deleted when the check ends. As a safety net, `tempo_procs.py profile --task <dir>` makes such a folder under `~/.cache/tempo/profiles/`, and the teardown that stops everything deletes the task's folders there. It keeps one that a live process names or has its working folder in, or that is a symlink, deletes nothing when the processes cannot be listed, and never looks for profiles anywhere else. Worktrees and build outputs are not touched by it.

Before a campaign or fleet launches, the preflight prints one warning line when less than 20 GB of disk is free. It stops no start and deletes nothing.

`/tempo:stale` drops a task only on evidence that nobody will resume it (its work shipped, its PR closed, or it sat idle). It never drops a task with a guard (a running session, an open or unreadable PR, unpushed or uncommitted work) unless you name that task, and a parent counts as guarded while a live session works on one of its children. A yes past a running session covers only the task or child it was given for: a session that starts on another one after the list still stops the drop. `--yes` never covers a guarded task. A dropped task's folder is archived, never deleted, and its worktrees and branches go only through `finish`, which keeps anything unshipped.

`/tempo:sweep` finds leftovers machine-wide, including unmarked orphans that look like dev tooling, and stops only what you pick.

On native Windows the same scripts use job objects and Git Bash; there, nothing carries the task mark in its environment, so teardown finds processes by their recorded PIDs and `/tempo:sweep` lists only suspect orphans.

## Worktrees and branches

Each builder works in its own git worktree under `git.worktree_root` (default `.tempo/worktrees/`) on a local `tempo/...` branch. At the end, `tempo_branches.py finish` removes the task's clean worktrees and deletes branches whose work landed. It never removes a worktree with uncommitted files or a branch with commits found nowhere else; those print `KEPT` with the reason. Git-ignored files that no build made, such as an `.env` you edited there, are copied to `worktree-files/` in the task folder before their worktree goes. It also keeps a branch that an open PR or a waiting task builds on. After a merge the scheduled job (`/tempo:notify install`) and `/tempo:cleanup` run it without a question; `/tempo:cleanup --dry-run` only shows what would go, and `TEMPO_LAND=0`, set when you run `/tempo:notify install`, turns the scheduled run off.

## Before adopting

- **Hooks.** The guards above run on every Bash, Write and Edit call in every session where the plugin is enabled. Outside TEMPO sessions they cost a few milliseconds and stop nothing but a `tempo/` push.
- **gh.** Sign in with `gh auth login` on every machine that runs TEMPO. Without it there is no PR, no CI-WAIT, no QA comment and no duplicate check.
- **Draft PRs.** PRs open as draft by default (`pr.draft: true`). Keep that on a repo that auto-merges a ready PR once its checks pass, or a PR could merge before you read it.
- **Cost.** Each task runs many agents, several on Opus (architect, reviewers, QA). An L task can take an hour or more of agent time.
- **Local data.** A task's documents stay in `.tempo/` in your repo. Its state is in the store, one SQLite file for the whole machine: `~/.tempo/tempo.db` (on Windows `%USERPROFILE%\.tempo\tempo.db`), for your user alone, with a `.gitignore` beside it. The records of the fleet, its ledger, the usage readings, the records of campaigns those of alerts and the ticket claims are in the store too. Records of test runs are still files in `~/.cache/tempo/`.
- **The store's place.** Keep it on a local disk, never on a network share or a cloud-synced folder: SQLite's write-ahead log is not safe there.
- **Other tools.** Do not open the live store with another SQLite tool: one with an affected SQLite can damage it. Write a copy with `db export` ([commands.md](commands.md#script-commands-you-may-run-by-hand)) and read that.
- **Fleet workers skip permission prompts.** `/tempo:fleet` starts each worker with `--permission-mode bypassPermissions` by default, so a worker can run any tool and command a session could, in its checkout and outside it, with nobody watching. The guard hooks above still apply, and the task still never merges, pushes only its task branch and opens a draft PR by default. Set `fleet.permission_mode: acceptEdits` or `default` to keep the prompts ([fleet.md](fleet.md#permission-mode)).

### Switching from 0.53.1 or earlier

Older TEMPO kept each task's state, and the records of the fleet, of campaigns and of alerts, in files. The first task, fleet or campaign command of this version imports them into the store. Then it **deletes** them:

- imported from each task folder, archived ones too: `state.json`, `state.md`, `events.jsonl`, `procs.json`, `.claim`, `.state.lock` and `.procs.lock`;
- `.tempo/.claim.lock`;
- under `~/.cache/tempo/`: the records in `tasks/` and `sessions/`;
- under `~/.cache/tempo/`, the fleet's: `fleet/*.json`, `fleet/*.lock`, `fleet/ledger.tsv`, `fleet/usd/`, `fleet/watcher*.state`, `usage.json` and `usage.lock`. The fleet's logs stay.
- under `~/.cache/tempo/`, the campaigns': `campaigns/<ID>/campaign.json`, `campaigns/<ID>/*.lock`, `campaigns/watch*.lock` and `campaigns/watcher*.state`. The supervisor logs and summaries stay.
- under `~/.cache/tempo/`, the notifier's: `notify/waits/` (what was sent for each wait, and its hold timers' locks), `notify/held.json`, `notify/digest.json` and `notify/digest.lock`. So an alert, reminder or digest that went out is not sent again. `notify/runner.json` and `notify/tick.log` stay.
- under `~/.cache/tempo/`, the claims and locks: `fleet/claims/`, `campaigns/<ID>/claims.*` and `locks/*.lock`, so a ticket claimed before the update can still be handed back.

A task's parent and child links bring another folder into the import only when, links resolved, it lies directly in a `.tempo/` or its archive and its `state.json` is a task's of TEMPO. Any other link is named with `SKIPPED:` and nothing there is touched. A link brings in only the folder it names: no run, first or later, imports or deletes anything else in that checkout, unless it is a checkout the run scans anyway (the current one, or one this machine's records or sessions name). An entry of `.tempo/` or of its archive that is itself a link leading out of that `.tempo/` is also named with `SKIPPED:` and left, unless a registry record or session of this machine names it; to import such a task, put the folder itself in `.tempo/`. A `.tempo/` that is a link works as before. However a folder is found, nothing in it is imported, written to or deleted unless its `state.json` has TEMPO's `task` and `flow` (with no `state.json`, its `.claim` or `state.md` is TEMPO's); where `.tempo/` or its archive is a link that leads outside the checkout, the folder must also be called after the task in its `state.json`, or in its `state.md` when there is no `state.json` (in the archive, with the number a second folder of a name gets), and a folder that holds only a `.claim` is left, since a claim names no task. Each refused folder is named with `SKIPPED:`. The `WARN: OLD FILES:` line names the folder to run `db import-files` in when the command would not reach a checkout from elsewhere. Each folder imported from outside the checkout you run the command in is named with `IMPORTED OUTSIDE:`, also when the command names a folder of that other checkout: its whole `.tempo/` comes in.

When only a link brought a task in from a checkout, the first command that runs there imports the old files that were there at that time. Old files that an older TEMPO wrote there later are left, and `WARN: OLD FILES:` names them, as in any checkout that was imported.

The import waits while an older fleet or campaign supervisor or watcher, an older hold timer of a held question, or an older run that holds a heavy slot or a named lock, runs, and names each one with how to end it. Until the notifier's files are imported, the scheduled check keeps running the older notifier; a `tick` of this version writes `NOT IMPORTED:` to `notify/tick.log` and sends nothing.

Your documents stay. Each task folder gets a `.task` file that names it in the store.

**The Backup.** Before it deletes anything, the import saves those files, and `notify/runner.json` as it was, in `tempo.db.import-tasks-<YYYYMMDD>-<digest>.tar.gz` in the store's folder (the fleet's files in one of their own, `tempo.db.import-fleet-<YYYYMMDD>-<digest>.tar.gz`, the campaigns' in `tempo.db.import-campaign-<YYYYMMDD>-<digest>.tar.gz`, the notifier's in `tempo.db.import-notify-<YYYYMMDD>-<digest>.tar.gz`, and the claims' in `tempo.db.import-run-<YYYYMMDD>-<digest>.tar.gz`), and checks it. When the Backup cannot be written and checked, nothing is imported or deleted. A Backup holds your requests, decisions and command lines: it is private data. TEMPO never deletes, moves or changes one; deleting it is yours to do. `db status` names each one.

A `state.json`, `events.jsonl` or `procs.json` that cannot be read or parsed is not deleted: nothing of its folder is imported, the import names it with `SKIPPED:` and `db status` lists it. A line of `events.jsonl` that is not an event is different: the import names it with `SKIPPED:` and imports the rest, the file is deleted, and the line stays in the Backup.

A record of a task folder that is gone from a checkout that is there is not imported; the Backup holds it. The import prints one line for all of them: `SKIPPED: <n> records of task folders that are gone: db import-files --dry-run and the Backup name them`. A checkout or disk that is not there is named, and its tasks are imported by the first TEMPO command run in it once it is back.

**Do this in order.** The first two steps are done with the old version, before you update.

1. Finish or stop campaigns and fleets, from a session still on the old version (`/tempo:campaign stop <ID>`, `/tempo:fleet stop --all`; a stopped fleet task is marked ABORTED, and `/tempo:resume` continues it). A finished campaign needs nothing: its record stays as it is.
2. Close every session of the older TEMPO.
3. Update: `claude plugin marketplace update jorgelrj-skills && claude plugin update tempo@jorgelrj-skills`. Run no other TEMPO command before step 6.
4. `<state> db import-files --dry-run` on your real records. It changes nothing and lists what would be deleted (`DELETE:`), what would be skipped (`SKIPPED:`, each record of a folder that is gone by its name) and what waits (`IMPORT WAITS:`).
5. Check that a fixed Python is there ([install.md](install.md#the-fixed-python)): `uv python install 3.12` gets one. With none, step 4 exits 5 and names the command to run; run it, then step 4 again.
6. `<state> db import-files`.
7. Compare `<state> db status` with the dry run: the Backup holds the files listed as `DELETE:`, and `runner.json` when the import changed it.
8. Keep the Backups.

`<state>` is `python3 <plugin>/skills/orchestrator/scripts/tempo_state.py`, run in a terminal. `<plugin>` is the folder of the version you updated to: `~/.claude/plugins/cache/jorgelrj-skills/tempo/<version>` (under `$CLAUDE_CONFIG_DIR` in place of `~/.claude` when you set it). `claude plugin list --json` prints it as `installPath`.

**If the update came first.** The new version changes nothing while an older session runs: every task, fleet and campaign command exits 4 with `IMPORT WAITS: session pid <pid> (<task folders>): close it`. End the campaign or fleet from a session that still runs the old version, or close its sessions. Then go on from step 4.

**There is no command to go back.** An older TEMPO cannot read the store. To return to 0.53.1:

1. Close all sessions.
2. Copy aside what is newer than the Backups. Extracting overwrites the files with what the Backups hold. That is right the first time you go back. If you went back before, worked with 0.53.1 and updated again, the state files written then are newer and are in no Backup. `<state> db import-files --dry-run` names with `CONFLICT: <folder>` each task folder that still holds state files of a task the store has, changed or not (`db status` warns with `WARN: OLD FILES:` and names the first file). Copy every folder it names somewhere else first.
3. Extract every Backup, the oldest first: `tar -xzpf <Backup> -C /` (Windows: extract to an empty folder, then copy the files back to their paths). `<state> db status` names them.
4. Install 0.53.1 from its release tag, `tempo-v0.53.1`, and keep that folder: TEMPO runs from it. Removing the marketplace also removes the other plugins you installed from it; install them again.

   ```bash
   git clone --branch tempo-v0.53.1 https://github.com/jorgelrj/claude-skills <folder>
   claude plugin marketplace remove jorgelrj-skills
   claude plugin marketplace add <folder>
   claude plugin install tempo@jorgelrj-skills
   ```

To update again later, the update commands above are not enough, since the marketplace is now your folder. Close every session, then run `claude plugin marketplace remove jorgelrj-skills`, `claude plugin marketplace add jorgelrj/claude-skills` and `claude plugin install tempo@jorgelrj-skills`.

The files show each task as it was at the import. Nothing done since is in them, and 0.53.1 does not see the store. If you update again, the store is still the source: TEMPO warns about the files (`WARN: OLD FILES:`), and `db import-files` answers `CONFLICT:` for a task the store already has.
