---
name: distill
description: Carries the rules Jorge gave in past TEMPO sessions into .tempo/rules.md, which every later run loads, offers the project decisions those sessions made for the project's docs with Jorge's approval, deletes or archives the finished session folders under .tempo/, offers long-abandoned sessions and old archive folders for clearing with Jorge's approval. Use when /tempo:distill runs, when the orchestrator saves a rule Jorge gives for every later task, or when asked which TEMPO rules are saved.
---

# TEMPO distill

## 0 Paths

0.1 This skill's directory is `<distill-skill>`. `<distill>` is `python3 <distill-skill>/scripts/tempo_distill.py`. Standard library only, plus `gh` to read a PR's state. Its docstring lists every subcommand and line it prints.
0.2 Every subcommand takes `--repo <path>`: the repo, or the workspace root for a workspace's own `.tempo/`.

## 1 Saved rules: `.tempo/rules.md`

1.1 `.tempo/rules.md` holds the rules Jorge gave for every later task: a way to test, a tool to use or avoid, a scoping habit, a wording rule. It is TEMPO's file, kept out of git with the rest of `.tempo/`. TEMPO never writes these rules into `CLAUDE.md`, `REVIEW.md` or any other project file. A decision about the project's code reaches the project as a doc when it has a DOC path (4.3): a reviewed Spec §10 item in a task (orchestrator 5.9.1), or here a DOC candidate Jorge approves (section 4). Without one, a code decision that holds for every later task is a rule.
1.2 Only `<distill> rules add`, `rules edit`, `rules drop` and `rules show` touch it. Never edit it by hand or with `sed`.
1.3 One rule is one line of at most 200 characters, in plain words, said as an instruction ("Run the API tests with `make test-api`, never `npm test`."). `add` refuses a rule past 200 characters (TOO-LONG), a rule that says the same words as a saved one (DUPLICATE), and a 41st rule (FULL).
1.4 Keep the list short. Before `add`, read `rules show`. IF a saved rule already covers the new one, THEN do not add it. IF the new one sharpens, widens or corrects a saved rule, THEN `rules edit <n>` that rule into the merged wording: one line in its place, never a second line beside it. IF it merges two saved rules, THEN edit one and drop the other. IF two saved rules contradict, THEN the newer wins: edit the older into it.
1.5 `--from <ticket or task id>` records where a rule came from. It stays local, like the file.
1.5.1 Corrections and lessons. Besides what Jorge said (SOURCES), `list` names what the work got wrong: the CORRECTIONS files (external and CI findings, CI rounds and reviews, QA rounds that failed) and the LEARNED lines agents wrote in their reports' `## Learned` sections. A correction is a rule candidate only when it would have been avoided by a standing instruction and the same kind came up in more than one session, or Jorge stated it; a LEARNED line is one when it holds for every later task (1.6). Each still needs Jorge's yes, like any rule.
1.5.2 Propose every candidate of one distill in one list, with the saved rule each one edits when it corrects one (1.4). Never ask rule by rule.
1.6 What is not a rule: a choice that only fit one task (this screen's copy, this ticket's scope), a TEMPO setting (commands, branches, limits belong in `.tempo/config.yaml`), a fact the code or docs already state, `task.standing_decisions` already in config, and a decision about the project's code that has a DOC path (4.3).

## 2 Which sessions it may clear

2.1 A session is a folder under `.tempo/` that holds a task. To read the states, use `python3 <distill-skill>/../orchestrator/scripts/tempo_dash.py list --json --hours 0 --only-roots --root <repo>` (each of its `tasks` has `state`): it registers this session on none. Run `tempo_state.py show <dir>` (`<state> show <dir>`) only on a task you picked, since it registers the session on that task. `worktrees/`, `baselines/`, `archive/` and `rules.md` are not sessions.
2.2 `<distill> list` prints ELIGIBLE or KEPT for each, with the reason. Only an ELIGIBLE session may be deleted or archived:
  - 2.2.1 its stage or status is DONE;
  - 2.2.2 its PR is merged (`gh pr view`) and landed: the ticket, the staged docs and the branches are done (KEPT `not landed yet`: `/tempo:cleanup` or the scheduled job does it), or it has no PR and is a delivered plan, a slice of a split task (it ships in its parent's PR), or a workspace task whose every repo task is ELIGIBLE;
  - 2.2.3 git lists no worktree of it;
  - 2.2.4 a parent and its slices go together: one KEPT keeps them all.
2.3 Kept by default: a FAILED or ABORTED task (it never shipped and can be resumed), a DROPPED task (reason `dropped: <why>`; its folder stays until archived), a task whose PR was closed without merge, and a DONE task with no PR. 2.5 offers them once they are old.
2.4 Never touched at any age: a running task, a task with an open PR, any task whose PR state gh cannot tell, and any task with a worktree left.
2.5 Abandoned. `list --abandoned-after <distill.abandoned_after_days>` prints a 2.3 session as ABANDONED, with its SOURCES, once nothing in its folder has been written for that many days. 0 never offers them. A parent and its slices still go together: KEPT beats ABANDONED beats ELIGIBLE.
  - 2.5.1 Their rules count: read their SOURCES like an ELIGIBLE session's. A rule Jorge gave at a gate holds even when the PR died.
  - 2.5.2 They are a separate list, and only Jorge's explicit yes to that list clears them. `--yes` never covers them.
  - 2.5.3 `apply` takes them as `--abandoned <id>` with `--abandoned-after <days>`, never as `--task`, and always with `--archive`: one that can still be resumed is never deleted. A task written to since `list` (resumed) is refused.
2.5.4 A session with a `SAVED:` line holds the only copy of git-ignored files that a removed worktree had, such as an edited `.env`. `apply --delete` archives it instead and says so; name the files to Jorge.
2.6 `<distill> apply` checks every task again and refuses the whole call when one is not allowed. Never delete or move a session folder any other way.

## 2A The archive

2A.1 `apply --archive` moves a folder to `.tempo/archive/<id>` and stamps it with `.archived` (the time it moved). A folder archived before 0.33.0 has no stamp; its last write counts instead. Before it moves a DROPPED folder, it first settles the fleet worker that names the folder (`tempo_fleet.py status <K> --json`), and leaves the folder in place (`NOT-ARCHIVED <id>: fleet worker <K> <STATUS>`, exit 1) while that worker has not ended.
2A.2 `<distill> archive --days <distill.archive_days> --repo <repo>` prints `OLD <name> <age>d` for each folder archived that many days ago or more, with `SAVED: <files>` when it holds the only copy of some (name them to Jorge before he decides), then `TOTAL:`. 0 prints `ARCHIVE: PRUNING-OFF` and never deletes.
2A.3 `archive --days <n> --delete <name> ...` deletes the named OLD folders, and refuses the whole call when one is not OLD. Only with Jorge's explicit yes to that list; `--yes` never covers it. Never delete an archive folder any other way.

## 3 The suggestion

3.1 `<distill> due --repo <repo> --threshold <distill.suggest_after>` prints `DISTILL: DUE <n> finished sessions` once the ELIGIBLE sessions reach the threshold, else `DISTILL: NOT-DUE`. A threshold of 0 never prints DUE.
3.2 `due --mark` records that Jorge was told. DUE does not print again until `apply` clears the mark, so the suggestion comes once per pile.
3.3 Distill never runs by itself. Only `/tempo:distill` runs `apply`.

## 4 Project docs

4.1 `<docs>` is `python3 <distill-skill>/../docs/scripts/tempo_docs.py`; the docs skill is `<distill-skill>/../docs/SKILL.md`. `<cfg> docs --repo <repo> --format json` gives `home` and `adr` (repo-relative), `home_abs`, `adr_abs`, `home_local`, `adr_areas`, `home_active` and `update`. Every `<docs>` call takes `--repo <repo> --home <home>` (a LOCAL home: `--home <home_abs>` and `--adr <adr_abs>`) and the ADR folders as docs skill §0.3 says: `links` takes `--adr <adr>` and `--adr <folder>` per area; `adr next` and `adr index` take the one folder they work on. In a workspace, run it with `--repo <repo path>` for the repo each candidate targets (4.6); the workspace root has no home.
4.1.1 The checkout, with a DOC path (4.3) and before any DOC candidate is picked (per repo, 4.6): run `git fetch`, then it must be on its base branch (`git.base_branch`, else origin's default; `git status -sb`) and not behind its remote (`git rev-list --count HEAD..@{u}` is 0). IF not, THEN offer no DOC candidates, tell Jorge why, and keep each session holding a code decision that would be one out of `apply` (4.7).
4.2 A DOC candidate is a decision about the project's code that a session made or Jorge approved: an architecture choice, a convention, a domain rule. A rule about how TEMPO works is never one.
  - 4.2.0 Only from an ELIGIBLE session whose code merged: `list` reason `done, PR merged`, a slice whose parent's is, or a workspace parent (`done, every child shipped`) whose every child not dropped has a merged PR. Never from an ABANDONED session, a delivered plan, or any session with no merged PR.
  - 4.2.1 It holds beyond its task (1.6), the code at HEAD shows it (docs skill §2.1), and neither the session's `pr.md` `## 10 Docs` nor the target doc already states it: read the docs index and the target doc.
  - 4.2.2 The target follows docs skill §7.1 (which doc) and §7.2 (when a new ADR).
  - 4.2.3 One line: `DOC <target doc path | new ADR> | <one-line content> | from <session file>`.
4.3 DOC candidates need an ACTIVE home (`home_active` true, docs skill §1.4) and `update` true: that is the DOC path. IF either is missing, THEN a code decision that holds for every later task is offered as a rule (1.3, 1.4), and one that does not gives nothing; IF the home is not ACTIVE, THEN the tally suggests `/tempo:docs build` in one line.
4.4 Only Jorge's explicit yes to the DOCS list writes them: docs are project files (tracked, or the LOCAL home every later task reads). `--yes` never covers them.
4.5 Writing. First check the checkout again (4.1.1). IF it fails now, THEN write no doc, tell Jorge why, and keep the candidates in the tally. Then, for each approved candidate:
  - 4.5.1 TRACKED home: IF the target doc has uncommitted changes (`git status --porcelain -- <file>`), THEN skip it and tell Jorge.
  - 4.5.2 Write in the repo's working tree as docs skill §2 and §3 say (a LOCAL home: in the live home directly, with no staging, since distill runs outside tasks; docs skill §7.5.7). Edit only the section the decision changes; never rewrite a doc. A new ADR takes its number from `<docs> adr next --adr <folder> --title "<title>"`, the folder of its area (docs skill §3.8); its Source is the session's ticket key or PR link, never a task id.
  - 4.5.3 Then the index of each ADR folder where an ADR was added or superseded (docs skill §3.5: by hand when `adr index --check` prints FOREIGN), and `<docs> links`. Never `<docs> stamp`: an edit is not a refresh.
  - 4.5.4 Never commit, push or switch branches. Tell Jorge the files changed, so he commits them on a branch (a LOCAL home: nothing to commit; then `<docs> ack --doc <each doc written>` so the edit counts, docs skill §5.5.1).
4.6 In a workspace, a decision belongs to the repo it was made in: use that repo's docs config, home and checkout (4.1, 4.5).
4.7 Not written, not cleared. A session with an approved DOC candidate that was not written (4.5 refused the checkout, 4.5.1 skipped the doc), or with a code decision 4.1.1 kept from being offered, stays out of the `apply` that archives or deletes: its sources are what the next distill reads. The tally names it.
4.8 Staged docs. A session whose `docs/` folder holds staged docs not yet applied (no `applied.json`, or copies staged after it; a LOCAL docs home, docs skill §7.8) stays out of `apply` while its main PR is open; once it merged, the scheduled job or `/tempo:cleanup` applies them: the tally tells Jorge to run `/tempo:cleanup` first, and keeps the session until then. A doc skipped because Jorge changed it counts as not applied. A workspace task folder waits for every child PR the same way. A session whose PR closed unmerged drops them with its folder.
