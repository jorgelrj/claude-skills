---
name: docs
description: The project's own docs and ADRs, kept true to the code. Layout, writing rules, the ADR lifecycle, how /tempo:docs builds, updates and checks them, and the shared rubric (§7) for what changes a doc or warrants an ADR during TEMPO flows. Use when /tempo:docs runs, when an agent plans, writes, reviews or reports a doc change, or when asked whether the docs are current.
---

# TEMPO project docs

## 0 Paths

0.1 This skill's directory is `<docs-skill>`. `<docs>` is `python3 <docs-skill>/scripts/tempo_docs.py` (the orchestrator writes it `python3 <orch>/../docs/scripts/tempo_docs.py`). Standard library only, plus git. Its docstring lists every subcommand and every line it prints.
0.2 `<cfg>` is the config script (config skill §3.1). `<cfg> docs --repo <repo> --format json` prints `rules`, `files` (absolute), `home` and `adr` (repo-relative; `adr` is the default ADR folder), `adr_areas` (§3.8), `home_active` (§7.6) and `update`.
0.3 Every `<docs>` call takes `--repo <the tree you work in> --home <home> --adr <adr>`, home and adr repo-relative as 0.2 prints them. With areas (§3.8), `status` and `links` take `--adr <adr>` and then `--adr <folder>` per area; `adr next`, `adr list`, `adr index` and `adr merge` take the one folder they work on. In a worktree `--repo` is the worktree, never the main checkout. The doc and ADR paths the script prints (`adr next`, `adr list`, NEW, STALE, GONE, ADR-DUP, BROKEN) are repo-relative; only the HOME, INDEX, ADR and ADR-INDEX lines are absolute. docs.txt holds the main checkout's absolute paths: in a worktree, map each to your own tree by its repo-relative part.
0.4 Templates: `<docs-skill>/templates/`, one per doc of §1.2, plus `adr.md`, `adr-index.md` and `product/`. A writer fills every `{{...}}` and drops the lines that do not apply.

## 1 Layout

1.1 The docs home is config `docs.home` (default `docs`). The ADR folder is `docs.adr` (default `<home>/adr`), or one per code area (§3.8).
1.2 What the home holds. A doc marked "only if" is written only when the project has that thing.

| File | Holds |
|---|---|
| `index.md` | profile (type, stack, 3-5 lines), one row per doc: when to read it and its status (`complete`, `partial`, `TO BE COMPLETED`), the stamp line |
| `charter.md` | vision, scope IN and OUT, success criteria, constraints |
| `architecture.md` | annotated tree, key files, data flow, integrations, deployment |
| `conventions.md` | code style, recommended vs legacy pattern table, errors, tests, comment policy, gotchas |
| `domain.md` | only if domain rules exist: concepts, business rules, validation, states, edge cases |
| `api.md` | only if the project exposes an API: auth, endpoints, models, errors, limits |
| `design-system.md` | only if the project has a UI: critical rules, components, tokens, screen patterns, anti-patterns |
| `workflow.md` | branches, review, tests and CI, release, environment setup |
| `troubleshooting.md` | known failures and their fixes |
| `challenges.md` | pain points, tech debt, areas to handle with care |
| `<adr>/index.md`, `<adr>/NNNN-title.md` | the decisions (§3) |
| `product/` | only with `--product`: `index.md`, `personas.md`, `journeys.md`, `features.md`, `strategy.md` |

1.3 Existing docs win. A project doc that already covers a planned doc (README, CONTRIBUTING.md, an architecture doc, an ADR folder) is adopted: index.md links to it, and no parallel file is written. An adopted file keeps its name and format; new files are lowercase-kebab.
1.4 The stamp. index.md ends with `<!-- tempo-docs: refreshed <sha12> <YYYY-MM-DD> -->`. Only `<docs> stamp` writes it. `<docs> status` reads it as INDEX MARKED. Build writes index.md with the line `<!-- tempo-docs: building -->` (§4.2.4), which `stamp` replaces: INDEX BUILDING, a build that has not finished; the home is not ACTIVE, and only build resumes in it (§4.0). An index.md with neither line (UNMARKED) is foreign: TEMPO never overwrites it. A home whose index.md holds the stamp is ACTIVE (`home_active`); only build (§4) makes one.
1.5 No QA harness doc and no run-command doc. workflow.md names where the repo's own commands live (package scripts, Makefile, CI workflow) and when each is required, or writes a command out. It never points at `.tempo/`, which is not in the repo.

## 2 Writing rules

2.1 Evidence. Every claim rests on code, config or git history, and cites it as a backticked, repo-relative `path` or `path:line`. `<docs> status` finds stale docs through these citations. Link another doc with a relative markdown link.
2.2 Never invent. A fact that neither the code nor Jorge's answer gives is written `TO BE COMPLETED: <what is missing and who can answer>`.
2.3 No secret, token, password or real customer data. Name an env var, never its value.
2.4 Outward text (orchestrator 1.6.1): no `T-NNN`, `WO-NN`, `ESC-N`, `TASK-n`, `D-n`, `AC-n` or `F-n` tag and no `.tempo/` path. Name the ticket key or the PR link. The `Records:` and `TASK:` parts of a Spec §10 or DOCS line are routing, never written into the doc.
2.5 Language: the language of the docs already in the repo, else config `language`.
2.6 Index first. An agent reads index.md, then only the docs that bear on its work. Never the whole set.
2.7 Short and specific. One concern per doc, facts an agent acts on, no generic advice, no line-by-line retelling of the code.
2.8 Edit, never rewrite. Change only what is wrong, in the voice and format of the doc. Never delete the doc of a feature that still exists.
2.9 Docs are tracked files. TEMPO writes them in the working tree (`/tempo:docs`, distill) or in a task branch (flows). It never commits them on the base branch and never pushes them.

## 3 ADRs

3.1 One decision per file, `<adr>/NNNN-kebab-title.md` (or `YYYY-MM-DD-kebab-title.md` in a date-named folder), from `templates/adr.md`:
```
# ADR-NNNN: <Title>
Status: Accepted | Superseded by ADR-NNNN | Deprecated · Date: YYYY-MM-DD · Source: <PR link, ticket key, or "docs build">

## Context
## Decision
## Rationale
## Consequences
## Alternatives considered
```
3.2 Numbers come only from `<docs> adr next --title <T> [--title <T> ...]`: one `ADR: <repo-relative path> NUMBER <NNNN>` line per title, consecutive, 4 digits, or the existing folder's width. A date-named folder gets today's date as its NUMBER. Never pick a number by hand.
3.3 An Accepted ADR is not edited, except a typo fix or its Status line. A change of mind is a new ADR whose header line adds `· Supersedes: ADR-NNNN`; the old ADR's Status becomes `Superseded by ADR-MMMM`. A decision dropped with no replacement becomes `Deprecated`.
3.4 Source names where the decision was made: the PR link or ticket key (a builder writes the ticket key, or `this PR` when there is none), or `docs build` for a decision found in the code.
3.5 After any ADR is added or changes status, `<docs> adr index` rewrites the table in `<adr>/index.md` between its markers. Never edit that table by hand. `adr index --check` writes nothing and prints `CURRENT`, `OUTDATED` or `FOREIGN` (an index.md without the markers, or a `README.md` and no index.md: kept by hand). Who runs it: in a flow the integrator (7.5.6), never a builder; outside flows `/tempo:docs` and distill. With FOREIGN `adr index` writes nothing (`--adopt` converts the index, only when Jorge chose it in build): the index's one owner (in a flow, the one order whose IN holds it) adds the row by hand in the index's own format.
3.6 An existing ADR folder in another format keeps its format and width for new ADRs. `adr list` and `adr index` read `Status:`, `**Status:**` and a `## Status` heading.
3.7 `ADR-DUP`: two branches took the same number in one folder. Renumber the ADR the base branch does not hold (both new: keep the one added first, renumber the other): `<docs> adr next`, `git mv`, its `# ADR-NNNN` header, every `ADR-NNNN` reference to it, then `<docs> adr index` (§3.5). In a flow the integrator does it (7.5.6), with a narrower reference rule when both are new. A date-named folder has no ADR-DUP.
3.8 Areas. Config `docs.adr` may map code path prefixes to ADR folders, `"*"` the default (config skill 2.6.7). `<cfg> docs` prints `adr` (the default folder) and `adr_areas` (`area`, `adr`; longest prefix first, `[]` without areas). An ADR goes to the folder of the longest area prefix matching the code the decision is about (the files of the TASK it records), else the default. Numbers are per folder: two folders may both hold 0003, which is not ADR-DUP. Each folder has its own `index.md` (§3.5), and the docs index links each.

## 4 Build (`/tempo:docs build`)

4.0 Where.
  - 4.0.1 IF INDEX is MARKED (the home is ACTIVE), THEN refuse, point Jorge to `/tempo:docs update`, and stop, unless he confirms in words that he wants build over the existing docs (`--yes` does not cover it). Then §4.2 marks every existing doc `adopt`.
  - 4.0.2 IF INDEX is BUILDING, THEN an earlier build stopped in this home: it is this run's home, never foreign. Resume: the docs already written are kept (`adopt` in §4.2) and only the missing ones are written.
  - 4.0.3 IF the home is foreign: INDEX is UNMARKED (a foreign index.md), or INDEX is MISSING and the home holds `.md` files outside the ADR folder that are not ADR files (a docs site, a wiki; ADR files directly in the home are merged per 4.2.1), THEN ask Jorge where the docs go (4.2.5), recommending `docs/project/`, and use that as the home for this run.
  - 4.0.4 The run's ADR folder: `docs.adr` when `.tempo/config.yaml` sets it, else an existing ADR folder adopted in §4.2, else `<run home>/adr`. Every `<docs>` call from here takes the run's home and ADR folder.
  - 4.0.5 Config save. The §4.2 message asks Jorge's yes to save in `.tempo/config.yaml`: `docs.home` when the run's home differs from the config's; `docs.adr` when the run's ADR folder is not `<run home>/adr` or areas were chosen (4.2.1); each kept group and kept ADR folder (4.2.1) that `docs.paths` does not cover yet, added to `docs.paths`. `--yes` does not cover it. With his yes, before anything is written: IF the file is missing, THEN create it with `version: 1` and make sure `.tempo/` is listed in `.git/info/exclude`; write the keys, `<cfg> record --source answered <key> ...`, then `<cfg> check`. IF he declines the home or ADR save, THEN stop before writing anything: a home the config does not name is never ACTIVE. A declined `docs.paths` addition leaves that group out of docs.txt; the report says so.
4.1 Discovery. Spawn up to 5 read-only explorer subagents in parallel (Explore type, or general-purpose told to write nothing), one per area:
  - 4.1.1 structure, architecture, data flow, integrations, deployment;
  - 4.1.2 conventions: recommended vs legacy patterns, errors, tests, comment policy, gotchas;
  - 4.1.3 domain rules, data model, API surface;
  - 4.1.4 workflow (CI, branches, review, release), troubleshooting, and decision history (git log, commit messages, code comments, existing docs) as ADR candidates;
  - 4.1.5 the design system, only when the repo has a UI.
  Each gets the repo, its area, the existing docs (`files`, 0.2) and these rules: read the code and its tests, never infer from a file name; every fact carries `path:line`; an existing doc is a claim to check against the code, and a disagreement is a fact to report; write nothing. Each returns `FACTS` (one per line with `path:line`), `ADR CANDIDATES` (title, the choice, the alternative, evidence), `ADOPT` (existing docs that cover a §1.2 doc) and `NOT FOUND` (what it could not establish).
  - 4.1.6 Doc groups outside the home (the main session, from `git ls-files '*.md' '*.mdx'`): each folder or file holding project docs, a package's README excepted (it stays), and every ADR folder (a folder of `NNNN-*.md`, `ADR-NNN-*.md` or `YYYY-MM-DD-*.md` decision files, or a `decisions/`, `adr/` or `adrs/` folder).
4.2 Plan. First one message to Jorge: the doc list (each `new`, `adopt <path>` or `skip: <reason>`), the ADR folder (and the save of 4.0.5), the ADR candidates with their evidence, and the groups of "Where the docs live" (4.2.1). Check each ADR candidate against `<docs> adr list` of every ADR folder: a decision already recorded gets no new ADR. Then ask, as 4.2.5 says, never as a list at the end of a message: every question the code cannot answer (why a decision was made, scope IN and OUT, known challenges, what a `NOT FOUND` leaves open), each 4.2.1 group, and the config save (4.0.5). There is no cap on the count: ask as many as the docs need to be complete, and nothing the code already answers. IF the answers leave gaps that change what gets written, THEN ask follow-up rounds for those gaps until none is left. Last, one question: approve the plan as answered (Recommended), or change it; with Jorge's changes it is the plan he approves before anything is written. Once approved: the config save (4.0.5), then 4.2.4.
  - 4.2.1 Where the docs live: one line per group of 4.1.6, with a recommended choice. Each group is one question (4.2.5), its choices below, the recommended one first. `--yes` does not cover them: a line without an answer is `keep`. A kept group or ADR folder goes into `docs.paths` (4.0.5).
    - `keep <path>`: it stays, index.md links to it. The default: a move breaks links from code comments, wikis, bookmarks and PRs.
    - `move <path> -> <home>/<target>`: recommended only when the group is small, `<docs> move --from <path> --to <home>/<target> --dry-run` prints no `REF` line (no reference outside Markdown), and it sits next to code it is not about.
    - each extra ADR folder (ADR files directly in the home count as one: `merge <home> into <home>/adr`): `merge <folder> into <adr>` (`<docs> adr merge`), `keep <folder>` (read-only history; new ADRs go to `<adr>` or its area folder), or `area <code path> -> <folder>` (§3.8; saved in `docs.adr` as 4.0.5 says).
  - 4.2.2 `--product`: after those answers, separate rounds of product questions (users, journeys, strategy), as many as the product docs need, then follow-up rounds for what is still missing. Asked as 4.2.5 says.
  - 4.2.3 `--yes` takes the plan as shown and asks nothing, except what 4.0.1, 4.0.5 and 4.2.1 say `--yes` does not cover; an unanswered question becomes a `TO BE COMPLETED` line, never a guess.
  - 4.2.4 IF the run's home has no index.md, THEN write one holding only a title and the line `<!-- tempo-docs: building -->`, before 4.6 and 4.3: a build cut off from here resumes (4.0.2). 4.4 fills it in.
  - 4.2.5 How to ask. With the AskUserQuestion tool: rounds by topic (decisions and ADRs, scope, challenges, where the docs live, config, product), each one call of at most 4 questions, as many rounds as there are questions. Each question stands on its own (it names the doc or ADR it feeds and the evidence, `path:line` or the commit), has 2 to 4 options found in the code and git history with the recommended one first marked `(Recommended)` and what it rests on in its description, and the tool's free-text field takes any other answer. A question about a reason the code cannot show (why a choice was made) still offers the likely reasons the evidence supports, and one option `Unknown: write TO BE COMPLETED`. IF the tool is not available or is refused, THEN send the questions in one message, numbered, each with lettered options and the recommendation, and wait for the reply.
4.3 Write, after 4.6. One writer subagent per doc (the main session for a small repo), given its template, the facts for that doc, Jorge's answers and §2. A writer writes only its own file. ADRs: one `<docs> adr next --adr <folder>` call per ADR folder (§3.8) with every title for it, a file per path it prints, then each folder's index (§3.5). Each ADR's Date is the date of the commit that introduced the decision; its Rationale is Jorge's answer or `TO BE COMPLETED`.
4.4 index.md last, over 4.2.4's: the profile, one row per written or adopted doc, each status counted from its `TO BE COMPLETED` lines, a link to each kept group (4.2.1) and each ADR folder, and the last line `<!-- tempo-docs: building -->`.
4.5 Verify. Run `<docs> links` and `<docs> status` and fix every BROKEN and GONE line. ADRs are never stale-fixed (§3.3): `status` does not judge the `--adr` folders for STALE or GONE, and a STALE or GONE line on an ADR of a kept ADR folder (4.2.1, listed through `docs.paths`) is skipped. Then run `<docs> stamp`, which replaces the building line and makes the home ACTIVE.
4.6 Move and merge, before 4.3, only what Jorge accepted in 4.2.1. Each move: `<docs> move --from <path> --to <home>/<target> --dry-run`, then the same without `--dry-run`. Each merge: `<docs> adr merge --from <folder> --adr <adr> --dry-run`, then for real. An `ERROR:` (target exists, uncommitted changes): skip that one and tell Jorge. A `LEFT <from>/index.md` line: the old index stays for Jorge to decide. Keep every `REF` line (a reference the script could not rewrite) for the final report; never edit a code comment. Moved docs count as adopted. Everything stays uncommitted.

## 5 Update (`/tempo:docs update`)

5.1 Run `<docs> status --docs-file <list>`, `<list>` being `files` (0.2) one per line in a file outside the repo. The work: STALE, GONE, BROKEN, ADR-DUP and UNCOVERED lines, plus ADR candidates from the merges since the stamp (`git log --merges --format='%h %s' <stamp>..HEAD`, and `gh pr list --state merged --search "merged:>=<stamp date>"` when gh works), judged by §7.2, less STALE and GONE lines on an ADR of a kept ADR folder (4.5). `<stamp>` is the STAMP line's sha, or its `using <sha12>` when the sha is UNKNOWN (no longer in history); `using ROOT` means every merge in HEAD's history (`git log --merges HEAD`). ADRs are never stale-fixed (§3.3).
5.2 Propose. One read-only agent per STALE or GONE doc, given the doc, its STALE paths with the commits each counts (`git log -p -<n> -- <path>`), §2 and §7. One more for the UNCOVERED folders and the ADR candidates: which doc should cover each, or which ADR to add. Each returns at most 8 proposals, highest impact first, each checked against the code, and `MORE: <n>` when it left n out at the cap:
```
FILE: <path, or "new ADR: <title>">
ANCHOR: <the exact existing line or heading to edit, or "append to <section>">
REPLACE-WITH:
<the finished text, in the doc's voice, no placeholders>
WHY: <one clause tying it to the commit or the code>
```
   or `DOCS: no updates required` and why.
5.3 Show every proposal in one message and ask once. `--yes` applies them without asking. Jorge MAY drop or reword one.
5.4 Apply. IF an ANCHOR no longer matches exactly, or the doc had uncommitted changes when the run started, THEN skip that proposal and say so. Fix ADR-DUP as §3.7 says, then the index (§3.5) and `<docs> links`. Run `<docs> stamp` only when every proposal (UNCOVERED and merge ADR candidates too) was applied or declined by Jorge as not needed, no proposer printed `MORE:`, and no STALE or GONE doc was left out (`product/` without `--product`). IF not, THEN keep the old stamp and list what remains (skipped, deferred, `MORE:` docs, left-out docs): the next update finds it again.
5.5 Baseline. For each path a doc cites, `status` counts the commits touching it after the latest of: the stamp commit (when it is an ancestor of HEAD, else the UNKNOWN fallback base), the last commit that touched both the doc and the path, and the doc's first commit. So a doc edit acknowledges only the paths changed in the same commit, and the stamp acknowledges every doc, hence 5.4's conditions: a `no updates required` doc is cleared by the stamp. An edit clears STALE only once Jorge commits it. `SHALLOW` (a shallow clone): docs whose last commit is the boundary read as NEW; `git fetch --unshallow` gives full STALE.
5.6 Update never moves a doc. A doc group outside the home (4.1.6) that index.md does not link goes in the report as `not linked from the index: <path>`.

## 6 Check (`/tempo:docs check`)

6.1 Report only: it writes nothing, not even the stamp.
6.2 Run `<docs> status --docs-file <list>` (5.1). Then one read-only agent per doc group (architecture and workflow; conventions and design system; domain and API; ADRs; product), each comparing the docs' claims with the code. Each returns at most 15 lines, worst first:
```
DRIFT | <doc:line> | <claim> | <code path:line> | <fix>
UNCOVERED | <what the code does> | <why no doc settles it>
```
6.3 Print the status lines and the DRIFT and UNCOVERED lines, then one line: `/tempo:docs update` fixes the drift.

## 7 Keeping docs current in flows

7.1 Triggers. A change to any of these, where a doc describes it or lists its kind, updates that doc in the same change: a public API, an endpoint, a config key, a CLI flag, an env var, a data model or schema, a business rule, user-facing behaviour, a dependency (added, removed, replaced, major upgrade), a build, deploy or run step, a breaking change, a UI component or theme token.
7.2 ADR-worthy. A choice between real alternatives that constrains later work: a new dependency, framework or service; the shape of storage or the data model; a pattern across modules; the auth or security model; API style or versioning; reversing or contradicting an Accepted ADR (that one needs a superseding ADR, §3.3). NOT a local implementation choice (an algorithm inside one function, a name, a file split inside a module).
7.3 The grep rule. For each identifier, path, endpoint, config key, env var, CLI flag or user-facing text a change renames, removes or changes, grep the docs in docs.txt for the old form. Each doc that now describes the old behaviour is updated in the same change, or reported when the writer may not edit it (7.5.2).
7.4 Never a doc change: an internal refactor with identical behaviour, a test-only change, formatting.
7.5 Who writes what, when.
  - 7.5.1 Architect: plans each 7.1 update and 7.2 ADR in Spec §10 Docs impact, with repo-relative paths and numbers from `<docs> adr next --adr <the area's folder>` (§3.8), each owned by the TASK whose code it describes. A doc several TASKs touch goes to one TASK (all its items, one order); the other orders touching it depend `(start)` on that order. An ADR folder's `index.md` is in no order's IN, except a FOREIGN index (§3.5): exactly one order owns it, the one adding that folder's last ADR, and the other orders adding an ADR there depend on it.
  - 7.5.2 Builder: writes the doc updates and ADR files its Work Order's DOCS line lists, in the same commit as the code, from the templates and §2-§3. It never runs `<docs> adr index`. Then 7.3: a stale doc outside its IN scope goes in the Work Report §5 Deviations as `MECHANICAL: doc <path> now stale: <what>`.
  - 7.5.3 Reviewer: reports a doc the diff left wrong as a DOCS finding (review-rules §3.3); writes nothing.
  - 7.5.4 QA: reports a doc it followed that was wrong in the QA report's Docs section.
  - 7.5.5 Orchestrator: writes no doc. It routes each stale-doc line and DOCS finding to a builder FIX, all fixes for one doc to one order. After every review that passes or hits the hard stop (main loop, CI rounds, post-PR rounds), before the QA that follows, it sends every DOCS finding still open to the owning builder's FIX as one doc-only sweep (a finding no order owns: the lowest-numbered order); QA Docs notes join the next fix round, else one doc-only FIX after QA. A change is doc-only when `<cfg> bars --paths <changed paths>` prints `BARS: NONE`. It passes `<docs>`, the docs line and this skill to the integrator on every MERGE, REBASE and UPDATE. At SHIP it runs `<docs> status` and `<docs> adr index --check` as a safety net: a duplicate number or an `OUTDATED` index goes to the integrator, a BROKEN link to the owning builder. It lists the doc changes in the PR Summary's Docs section.
  - 7.5.6 Integrator: after a MERGE, REBASE or UPDATE, with UPDATE on and the home ACTIVE, runs `<docs> status` with every ADR folder (§0.3). For each ADR-DUP (within one folder) where one file is this task's (not on the base), it renumbers this task's ADR (§3.7), fixing references only in the files this task changed. Both this task's: it renumbers the one added later and fixes references only in the files of the order that added it, plus links naming its old file name; a bare `ADR-NNNN` elsewhere goes in the Integration Report. Then, per folder where this task added or changed an ADR and `adr index --check` prints OUTDATED, `<docs> adr index`. Both go in one mechanical commit `docs: renumber ADR / refresh ADR index`. A merge conflict in a TEMPO-marked `index.md` of an ADR folder is trivial: take either side and regenerate. The Integration Report notes it.
  - 7.5.7 Distill: proposes doc changes from finished sessions, and writes them only with Jorge's yes.
  - 7.5.8 `/tempo:docs`: build, update and check, outside any task.
7.6 The docs line reads `DOCS HOME: <home> (ACTIVE|INACTIVE) · ADR: <adr> · UPDATE: on|off`; with areas (§3.8) `ADR: <adr> (<area> → <folder>; ...)`.
  - 7.6.1 UPDATE off: TEMPO's own doc upkeep is off (Spec §10 items, 7.3, DOCS findings, the sweep, QA Docs routing). A doc edit the request or a criterion asks for is a normal IN file.
  - 7.6.2 UPDATE on, home INACTIVE: flows keep the docs already in docs.txt current (Spec §10 `- Update:` lines, 7.3, DOCS checks (a) and (b)) but create no new doc and no ADR. No `- ADR:` lines; DOCS check (c) and the ADR parts of SPEC-PRECHECK 4.0.5 do not apply (its `- Update:` check does). A 7.2 decision is at most a PR Summary §10 line `- ADR not written (no docs home): <decision>`.
  - 7.6.3 UPDATE on, home ACTIVE: all of §7 applies.
