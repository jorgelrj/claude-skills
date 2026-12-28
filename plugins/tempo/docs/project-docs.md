[Back to the README](../README.md)

# Project docs and ADRs

Read this before your first task on a repo. TEMPO's agents work from the project's own docs; good docs make every later task faster and keep agents from following stale ones. Set them up first, then start tasks.

## Tell TEMPO where the docs are

`docs:` in the config lists the project's documentation: folders, files, globs or `re:` regexes, at the workspace level and per repo. `tempo_config.py docs` lists the files it matches.

- Scouts read the index and the docs for their lens before searching the code.
- The architect follows the ADRs and the conventions.
- Reviewers treat rule-stating docs as rules (with `docs.rules: true`).
- QA reads the QA harness or runbook before choosing how to check a criterion.
- Triage, the investigator, the reproducer, builders and the verifier read them too.

Tracked docs are read as the base commit holds them; uncommitted ones get a one-line warning. See `skills/config/SKILL.md` §2.6 for every key.

## Where TEMPO keeps its own docs: the docs home

The docs TEMPO writes (an index, architecture, conventions, ADRs ...) live in one folder, the docs home. There are two kinds.

- **Local (the default): `.tempo/docs` at the git toplevel.** It stays on your machine: `.tempo/` is kept out of git through `.git/info/exclude`, so no commit, branch or PR ever carries it. Use it when TEMPO is your own tool and the project cannot hold its docs or config.
- **Tracked: any folder git tracks**, set with `docs.home: docs` (or any other path). A `.tempo/docs` is tracked too when `.gitignore` re-includes it (`!.tempo/`, `.tempo/*`, `!.tempo/config.yaml`, `!.tempo/docs/`). The docs ride in each task's branch and PR, reviewed like code, as before 0.46.0.

A repo with a `docs/` home that an older TEMPO built keeps working: with no `docs.home` set, TEMPO sees the stamp in `docs/index.md` and uses `docs/` as a tracked home. `/tempo:docs` then offers, once per run, three choices: move it into a local `.tempo/docs`, move it into a tracked `.tempo/docs`, or keep `docs/`. The local move copies the files, leaves the `git rm --cached` of `docs/` staged for you to commit, and lists every tracked file that still names the old path (it never rewrites those). Commit that staged deletion before you start tasks: until then TEMPO still sees the tracked `docs/index.md`, and tasks read the tracked docs. The tracked move needs four `.gitignore` lines first, `!.tempo/`, `.tempo/*`, `!.tempo/config.yaml` and `!.tempo/docs/`, which you add (TEMPO never edits `.gitignore`): `git mv` moves every file, leaves the move staged for you to commit, rewrites the links and citations it can, and lists the mentions it cannot rewrite (code, config) for you to fix. Keep `docs/` and set `docs.home: docs` to stop the offer.

### Monorepos and workspaces

- **One home per git repo.** In a monorepo the home sits at the toplevel and every package shares it. Package docs mirror the code folders: `packages/api` keeps its docs under `.tempo/docs/packages/api/`, with its own index linked from the root one. Agents read the root index, then the index of the package they work in.
- **A package with its own `.tempo/`** is read on top of the root's. Its `.tempo/config.yaml` layers over the root config, key by key, and its `.tempo/docs` is a package home: agents read the root index, then the package home's index, then the package's subtree of the root home. Build it with `/tempo:docs build --repo <package>`.
- **Workspaces** (a folder of repos that is not itself a repo) add a layer: `<workspace>/.tempo/docs` holds the cross-repo docs (how the repos fit, shared contracts, shared conventions), and each repo keeps its own home. Agents read the workspace index first, then the repo's. Once `/tempo:docs` has built and stamped it, the workspace docs are listed with every repo's docs.

## Write them: `/tempo:docs build`

1. Read-only explorers go over the code: architecture, conventions, domain and API, workflow and decision history, the UI design system.
2. You get one plan: the docs it will write, the ADR candidates, and where each doc group already lives.
3. It asks what the code cannot answer, in rounds of up to 4 questions by topic, with options from the code and the recommendation first. A question about why something was chosen also offers "Unknown: write TO BE COMPLETED". There is no cap; follow-up rounds run until no gap is left, and approving the plan is the last question.
4. It writes the docs and ADRs into the docs home (`docs.home`, default `.tempo/docs/`) and the ADR folder (`docs.adr`, default `<home>/adr/`): an index, charter, architecture, conventions, domain, API, design system, workflow, troubleshooting and challenges, as the code calls for. `--product` adds personas, journeys, features and strategy.

Every claim cites the path it comes from. What nobody could answer is written `TO BE COMPLETED`, never guessed. It never commits. It refuses to rebuild an active home unless you confirm in words, and resumes a build that was cut short.

At the toplevel of a monorepo it writes the root docs and one subtree per package it finds (workspaces in `package.json`, `pnpm-workspace.yaml`, `melos.yaml`, a Cargo workspace, `go.work`, `settings.gradle`, or folders with their own manifest). `--repo <package>` builds or updates only that package's subtree. At a workspace root it also offers the workspace docs.

Docs kept elsewhere stay supported through `docs.paths`. For each such group the plan offers to keep it in place (linked from the index), `move` it into the home (`git mv` for a tracked home (a re-included `.tempo/docs` too), a `--local` copy for a local one, with every Markdown link and citation rewritten), or `merge` an extra ADR folder into the main one (renumbered after the last ADR, each with a `Formerly:` line). What the script cannot rewrite safely, such as a code comment, is listed for you.

## Keep them current: `update` and `check`

`/tempo:docs update` asks `tempo_docs.py status` which docs went stale, proposes anchored edits, and applies them on one yes. Status reports:

- `STALE`: a path the doc cites changed after the doc was last confirmed current;
- `GONE`: a cited path no longer exists;
- broken links;
- changed folders no doc covers.

A doc is confirmed current by the stamp, or by an ack: `.acks.json` in the home records, per doc, the git object of every path it cites (in a tracked home, a cited folder file by file, with no commit sha or date, so pull requests that change different files rarely conflict there; a conflict only on that file is resolved by taking the base's and acking again, with no QA retest). A doc checked and found right is acked instead of edited, so it stops reading STALE. Acks match content, not commits, so they survive a squash merge.

`/tempo:docs check` reports the same drift and writes nothing.

## In every task

With `docs.update: true` (the default):

- The Spec plans doc updates and ADRs in its §10 Docs impact, and each Work Order's `DOCS` line carries its share.
- Builders write them and grep the docs for anything they renamed or removed. With a tracked home they commit them with the code. With a local home they never touch the live docs: each change is staged in the task folder (`.tempo/<task-id>/docs/`, or `docs-package/` for a package home), and staged again after the code commit so the doc's baseline is that commit.
- Every review checks for stale docs and missing ADRs. A stale rule doc, a missing ADR, or code that contradicts an Accepted ADR is a MEDIUM finding.
- **Docs ship with the task.** While QA runs, TEMPO asks `status --since <the task's base>` which docs this task's own diff made stale (in a workspace task, the workspace docs too). Each one, and each doc the review found wrong, gets a read-only doc check that writes ready-to-paste edits (or "no updates required"). Once QA passed, `tempo_docs.py deliver` applies them verbatim, only when nothing but docs changes, and acks the delivered docs and the ones that needed nothing; an edit it cannot place goes to a builder. The task does not end by telling you to run `/tempo:docs update` for docs it made stale. A doc it still could not fix is named as `doc not updated: <doc>: <why>`.
- Docs that were already stale before the task are not touched. The closing message says once how many there are, and `/tempo:docs update` refreshes them.
- QA reports run docs that were wrong.
- The PR lists the doc changes of a tracked home. A local home is private: the PR names none of its docs, and the closing message says how many update on merge.
- **At the merge (local home).** When the task's main PR is in the final base branch (never before it, even if a library PR merged first), and again on each later merge of a follow-up, TEMPO applies the staged docs to `.tempo/docs` with a 3-way merge, renumbers a new ADR whose number was taken meanwhile, regenerates the ADR index and acks every applied doc at the merge commit. A live doc you changed since the task copied it is skipped and listed, never merged over (`tempo_docs.py apply` without `--keep-changed` merges the two). A conflict leaves the live doc alone and puts the merged text with conflict markers in the task folder, named in the end-of-run report: merge the live doc by hand, then run `tempo_docs.py apply --task-dir <task folder> --resolved <doc>`. A task whose PR never merges drops its staged docs. Applying again is safe: it picks up copies staged after an earlier apply and changes nothing else. A task that ended before its PR merged, or a workspace task whose child PRs merged later, gets them applied by the scheduled job or `/tempo:cleanup`.
- `/tempo:distill` proposes doc and ADR changes from finished sessions, only on your own yes; with a local home it writes the live docs directly.

Until the home is active, tasks keep the listed docs current but write no new doc and no ADR. `docs.update: false` turns off TEMPO's own upkeep; a doc change the request asks for is still built. A fix after QA that touches only docs keeps the QA pass.

## ADRs

- A file is `NNNN-title.md` with Status, Date and Source. Once Accepted it is never rewritten: a new ADR supersedes it.
- An existing folder keeps its own naming, width and hand-kept index. An index without TEMPO's markers is left alone, and the order that adds the ADR adds its row by hand.
- `docs.adr` may map code areas to ADR folders (`{"*": docs/adr, services/api: services/api/adr}`): an ADR goes to the folder of the area its code is in.
- The integrator owns ADR numbers in a tracked home: after each merge it renumbers a clash and regenerates the index. In a local home the merge does it, when the staged ADRs are applied.

The rubric for what needs a doc update and what needs an ADR is `skills/docs/SKILL.md` §7; the delivery step is §7.7, the merge §7.8.
