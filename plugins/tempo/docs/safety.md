[Back to the README](../README.md)

# Safety: what TEMPO will and won't do

Read this before you install TEMPO on a machine or a repo you care about. It lists the hooks it adds, what they stop, what it sends over the network, and how it cleans up.

## What TEMPO never does

- It never merges a PR. You do, or your CI does.
- It never pushes to the base branch, and never pushes a local `tempo/` work branch.
- It force-pushes only its own task branch, with a lease on the PR's head (`--force-with-lease`). A rejected lease stops the task (CI-STUCK).
- It deletes a remote branch only inside `tempo_branches.py finish`: the task's own task and slice branches, once their PR merged or closed with the content in the base, with a lease on the PR's head. Any other remote delete is HARD-TO-UNDO and asks you.
- It never commits its own files: `.tempo/` is in `.git/info/exclude`.
- It never switches your checkout. When your checkout is on another branch, agents read a separate worktree of the base.
- It never puts a local `T-NNN` id, a `.tempo/` path or a work-order name in a branch, commit, PR, issue or tracker.

Protect the base branch on the forge too (no direct pushes, no force pushes, PRs required). The hooks below guard against mistakes; they are not a security boundary.

## The hooks

`hooks/hooks.json` installs these. "In a TEMPO session" means the session's Claude Code process has registered a task that is still open; outside one, only the first rule of `guard_push.py` applies and the other guards do nothing.

| Hook | Event | What it does |
|---|---|---|
| `guard_push.py` | before Bash | Always: denies a push whose destination is under `tempo/`. In a TEMPO session also: a push to a base branch, a force push other than `--force-with-lease`, any remote branch delete, `gh pr merge`, a `tempo/` source pushed under another name, and a push it cannot fully read (`$VAR` or a backtick in a word, `xargs`). TEMPO writes its own pushes out literally. |
| `guard_spawn.py` | before Bash | In a TEMPO session: denies detached starts (`nohup`, `setsid`, `disown`, a trailing `&`, `run_in_background`) and names the `tempo_procs.py start` line instead; denies `pkill`, `killall` and kills fed by `pgrep`, which hit other tasks on the same machine; denies an `rm` through an unguarded shell variable, and says to write `"${F:?}"` or the literal path. |
| `guard_write.py` | before Write and Edit | In a TEMPO session: the reviewer writes only under `review/`, the verifier only `findings*`, QA only `qa*`, and the scout nothing. Builders, the architect, the other agents and the main session are not limited. A file written through Bash is not caught. |
| `check_update.py` | session start | Fetches TEMPO's `plugin.json` from GitHub main (2-second cap) and says when a newer version is out, with the update commands. Offline or on any error it prints nothing. |
| `tempo_procs.py session-end` | session end | Stops what the closed session's tasks started. |

The guards fail open by choice: an error inside a hook lets the command through, so a broken hook never blocks every Bash command. `kill <pid>` stays allowed. When you want one blocked command through, add `TEMPO_ALLOW_KILL=1`, `TEMPO_ALLOW_RM=1` or `TEMPO_ALLOW_DETACH=1` to it.

## Network

- `check_update.py` reads one file from `raw.githubusercontent.com` at every session start.
- `gh` calls the forge for PRs, checks, reviews, comments and issues, as the signed-in account (yours). Tracker sync, when you turn it on, writes to GitHub issues or Jira as your account.
- `/tempo:report` files an issue on the public TEMPO repo only when you run it, and shows you the final text first. Its context is safe by default: plugin version, OS, python, the task's local id, flow, lane, stage and status, with paths written as `<repo>`, `<home>`, `<plugin>`. On a public target it blocks a body that still holds an absolute path, an email, a ticket key or your remote's org, repo or host name. The task's documents are copied to `~/.cache/tempo/reports/` and stay on your machine.
- The QA comment on your PR carries redacted excerpts and screenshots (see [review-and-qa.md](review-and-qa.md#evidence-on-the-pr)).
- The dashboard listens on `127.0.0.1` only ([dashboard.md](dashboard.md)).

## Processes and teardown

A task cleans up after itself. Every process TEMPO starts, through `tempo_run.py` (tests, builds, targets) or `tempo_procs.py start` (dev servers, the app for QA, emulators, watchers, docker stacks), is marked with the task and the session in its environment, so its children are found too. `tempo_state.py` tears the task down by itself: services stop when the task waits on you, and everything stops when the task is DONE, FAILED or ABORTED. When a run's command ends, anything it left running is stopped and named in its summary. Only marked processes and the ones recorded in `procs.json` are ever stopped.

`/tempo:sweep` finds leftovers machine-wide, including unmarked orphans that look like dev tooling, and stops only what you pick.

On native Windows the same scripts use job objects and Git Bash; there, nothing carries the task mark in its environment, so teardown finds processes by their recorded PIDs and `/tempo:sweep` lists only suspect orphans.

## Worktrees and branches

Each builder works in its own git worktree under `git.worktree_root` (default `.tempo/worktrees/`) on a local `tempo/...` branch. At the end, `tempo_branches.py finish` removes the task's clean worktrees and deletes branches whose work landed. It never removes a worktree with uncommitted files or a branch with commits found nowhere else; those print `KEPT` with the reason. `/tempo:cleanup` runs it for every DONE task, after a dry run you approve.

## Before adopting

- **Hooks.** The guards above run on every Bash, Write and Edit call in every session where the plugin is enabled. Outside TEMPO sessions they cost a few milliseconds and stop nothing but a `tempo/` push.
- **gh.** Sign in with `gh auth login` on every machine that runs TEMPO. Without it there is no PR, no CI-WAIT, no QA comment and no duplicate check.
- **Draft PRs.** PRs open as draft by default (`pr.draft: true`). Keep that on a repo that auto-merges a ready PR once its checks pass, or a PR could merge before you read it.
- **Cost.** Each task runs many agents, several on Opus (architect, reviewers, verifier, QA). An L task can take an hour or more of agent time.
- **Local data.** Everything a task writes stays in `.tempo/` in your repo and in `~/.cache/tempo/`.
