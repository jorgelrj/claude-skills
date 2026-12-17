---
description: QA an existing pull request or branch, made by TEMPO or by anyone, against its acceptance criteria, in the running product, and report. Fixes nothing; posts the report on the PR only with --post.
argument-hint: <PR url or number | branch> [--auto] [--post] [<ticket key> | <criteria file> | "<focus>"]
---

QA this, report only:

<request>
$ARGUMENTS
</request>

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) and follow its section 12. It runs one stage, QA, and ends DONE: no build, no fix, no push, no PR.
2. IF the request above is empty, THEN ask me which PR or branch to check and stop.
3. The first word is the target: a PR URL or number, or a branch name. The rest is where the criteria come from: a ticket key, a file with criteria, or my words as the focus. `--auto` takes the criteria list without asking me; `--post` posts the report on the PR.
4. Criteria, first source that has them: the TEMPO task that owns the PR (its spec, repro or order criteria), the ticket, the PR body, my words. Before anything runs, show me the list with its source and wait for my yes, unless `--auto`.
5. It runs in a detached worktree at the PR head, never in my checkout, and removes it at the end.
6. Report: the result, how many criteria pass, and one line per failing or blocked criterion with its evidence. A failure goes to the PR's author: I decide whether it becomes a `/tempo:bug` task or a PR comment.
7. Nothing is written to the PR unless the request carries `--post`: the PR may be someone else's.
