---
name: docs
description: The project's own docs and ADRs, kept true to the code. Layout, writing rules, the ADR lifecycle, how /tempo:docs builds, updates and checks them, and the shared rubric (§7) for what changes a doc or warrants an ADR during TEMPO flows. Use when /tempo:docs runs, when an agent plans, writes, reviews or reports a doc change, or when asked whether the docs are current.
---

# TEMPO project docs

## 0 Paths

0.1 This skill's directory is `<docs-skill>`. `<docs>` is `python3 <docs-skill>/scripts/tempo_docs.py` (the orchestrator writes it `python3 <orch>/../docs/scripts/tempo_docs.py`). Standard library only, plus git. Its docstring lists every subcommand and every line it prints.
0.2 `<cfg>` is the config script (config skill §3.1). `<cfg> docs --repo <repo> --format json` prints `rules`, `files` (absolute), `home` and `adr` (repo-relative), `home_active` (§7.6) and `update`.
0.3 Every `<docs>` call takes `--repo <the tree you work in> --home <home> --adr <adr>`, home and adr repo-relative as 0.2 prints them. In a worktree `--repo` is the worktree, never the main checkout. The doc and ADR paths the script prints (`adr next`, `adr list`, NEW, STALE, GONE, ADR-DUP, BROKEN) are repo-relative; only the HOME, INDEX, ADR and ADR-INDEX lines are absolute. docs.txt holds the main checkout's absolute paths: in a worktree, map each to your own tree by its repo-relative part.
0.4 Templates: `<docs-skill>/templates/`, one per doc of §1.2, plus `adr.md`, `adr-index.md` and `product/`. A writer fills every `{{...}}` and drops the lines that do not apply.

## 1 Layout

1.1 The docs home is config `docs.home` (default `docs`). The ADR folder is `docs.adr` (default `<home>/adr`).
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
1.4 The stamp. index.md ends with `<!-- tempo-docs: refreshed <sha12> <YYYY-MM-DD> -->`. Only `<docs> stamp` writes it. `<docs> status` reads it as INDEX MARKED. An index.md without it (UNMARKED) is foreign: TEMPO never overwrites it. A home whose index.md holds the stamp is ACTIVE (`home_active`); only build (§4) makes one.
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
3.5 After any ADR is added or changes status, `<docs> adr index` rewrites the table in `<adr>/index.md` between its markers. Never edit that table by hand. `adr index --check` writes nothing and prints `CURRENT`, `OUTDATED` or `FOREIGN` (an index.md without the markers, kept by hand). Who runs it: in a flow the integrator (7.5.6), never a builder; outside flows `/tempo:docs` and distill. With FOREIGN nobody runs `adr index`: the index's one owner (in a flow, the one order whose IN holds it) adds the row by hand in the index's own format.
3.6 An existing ADR folder in another format keeps its format and width for new ADRs. `adr list` and `adr index` read `Status:`, `**Status:**` and a `## Status` heading.
3.7 `ADR-DUP`: two branches took the same number. Renumber the ADR the base branch does not hold: `<docs> adr next`, `git mv`, its `# ADR-NNNN` header, every `ADR-NNNN` reference to it, then `<docs> adr index` (§3.5). In a flow the integrator does it (7.5.6). A date-named folder has no ADR-DUP.

## 4 Build (`/tempo:docs build`)

4.0 Where. IF the home is foreign: INDEX is UNMARKED (a foreign index.md), or INDEX is MISSING and the home holds `.md` files outside the ADR folder (a docs site, a wiki), THEN ask Jorge where the docs go, recommending `docs/project/`, and use that as the home for this run (`/tempo:docs` offers to save it as `docs.home`).
4.1 Discovery. Spawn up to 5 read-only explorer subagents in parallel (Explore type, or general-purpose told to write nothing), one per area:
  - 4.1.1 structure, architecture, data flow, integrations, deployment;
  - 4.1.2 conventions: recommended vs legacy patterns, errors, tests, comment policy, gotchas;
  - 4.1.3 domain rules, data model, API surface;
  - 4.1.4 workflow (CI, branches, review, release), troubleshooting, and decision history (git log, commit messages, code comments, existing docs) as ADR candidates;
  - 4.1.5 the design system, only when the repo has a UI.
  Each gets the repo, its area, the existing docs (`files`, 0.2) and these rules: read the code and its tests, never infer from a file name; every fact carries `path:line`; an existing doc is a claim to check against the code, and a disagreement is a fact to report; write nothing. Each returns `FACTS` (one per line with `path:line`), `ADR CANDIDATES` (title, the choice, the alternative, evidence), `ADOPT` (existing docs that cover a §1.2 doc) and `NOT FOUND` (what it could not establish).
4.2 Plan. One message to Jorge: the doc list (each `new`, `adopt <path>` or `skip: <reason>`), the ADR folder, the ADR candidates with their evidence, and only the questions the code cannot answer (why a decision was made, scope IN and OUT, known challenges). At most 10 questions, each with a recommended option. Wait for the answer. IF ADOPT names an existing ADR folder other than `<adr>`, THEN it is `--adr` for the rest of the run (`/tempo:docs` offers to save it as `docs.adr`).
  - 4.2.1 `--product`: after that answer, a separate round of at most 10 product questions (users, journeys, strategy), then one follow-up round for what is still missing.
  - 4.2.2 `--yes` takes the plan as shown and asks nothing; an unanswered question becomes a `TO BE COMPLETED` line, never a guess.
4.3 Write. One writer subagent per doc (the main session for a small repo), given its template, the facts for that doc, Jorge's answers and §2. A writer writes only its own file. ADRs: one `<docs> adr next` call with every title, a file per path it prints, then the index (§3.5). Each ADR's Date is the date of the commit that introduced the decision; its Rationale is Jorge's answer or `TO BE COMPLETED`.
4.4 index.md last: the profile, one row per written or adopted doc, each status counted from its `TO BE COMPLETED` lines.
4.5 Verify. Run `<docs> links` and `<docs> status` and fix every BROKEN and GONE line. ADRs are never stale-fixed (§3.3): `status` does not judge them for STALE or GONE. Then run `<docs> stamp`, which makes the home ACTIVE.

## 5 Update (`/tempo:docs update`)

5.1 Run `<docs> status --docs-file <list>`, `<list>` being `files` (0.2) one per line in a file outside the repo. The work: STALE, GONE, BROKEN, ADR-DUP and UNCOVERED lines, plus ADR candidates from the merges since the stamp (`git log --merges --format='%h %s' <stamp>..HEAD`, and `gh pr list --state merged --search "merged:>=<stamp date>"` when gh works), judged by §7.2. `<stamp>` is the STAMP line's sha, or its `using <sha12>` when the sha is UNKNOWN (no longer in history); `using ROOT` means every merge in HEAD's history (`git log --merges HEAD`). ADRs are never stale-fixed (§3.3).
5.2 Propose. One read-only agent per STALE or GONE doc, given the doc, its cited paths, `git log -p <doc's last commit>..HEAD -- <paths>`, §2 and §7. One more for the UNCOVERED folders and the ADR candidates: which doc should cover each, or which ADR to add. Each returns at most 8 proposals, highest impact first, each checked against the code:
```
FILE: <path, or "new ADR: <title>">
ANCHOR: <the exact existing line or heading to edit, or "append to <section>">
REPLACE-WITH:
<the finished text, in the doc's voice, no placeholders>
WHY: <one clause tying it to the commit or the code>
```
   or `DOCS: no updates required` and why.
5.3 Show every proposal in one message and ask once. `--yes` applies them without asking. Jorge MAY drop or reword one.
5.4 Apply. IF an ANCHOR no longer matches exactly, or the doc has uncommitted changes, THEN skip that proposal and say so. Fix ADR-DUP as §3.7 says, then the index (§3.5) and `<docs> links`. Run `<docs> stamp` only when every proposal (UNCOVERED and merge ADR candidates too) was applied or declined by Jorge as not needed. IF any was skipped or deferred, THEN keep the old stamp and list what remains: the next update finds it again.
5.5 `status` judges a doc by its last commit: STALE lines clear once Jorge commits the edits.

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
  - 7.5.1 Architect: plans each 7.1 update and 7.2 ADR in Spec §10 Docs impact, with repo-relative paths and numbers from `<docs> adr next`, each owned by the TASK whose code it describes. `<adr>/index.md` is in no order's IN, except a FOREIGN index (§3.5): exactly one order owns it, the one adding the last ADR, and the other ADR orders depend on it.
  - 7.5.2 Builder: writes the doc updates and ADR files its Work Order's DOCS line lists, in the same commit as the code, from the templates and §2-§3. It never runs `<docs> adr index`. Then 7.3: a stale doc outside its IN scope goes in the Work Report §5 Deviations as `MECHANICAL: doc <path> now stale: <what>`.
  - 7.5.3 Reviewer: reports a doc the diff left wrong as a DOCS finding (review-rules §3.3); writes nothing.
  - 7.5.4 QA: reports a doc it followed that was wrong in the QA report's Docs section.
  - 7.5.5 Orchestrator: writes no doc. It routes each stale-doc line and DOCS finding to a builder FIX, all fixes for one doc to one order. When review passes (or at the hard stop), before QA, it sends every DOCS finding still open to the owning builder's FIX as one doc-only sweep; QA Docs notes join the next fix round, else one doc-only FIX after QA. It passes `<docs>`, the docs line and this skill to the integrator on every MERGE, REBASE and UPDATE. At SHIP it runs `<docs> status` and `<docs> adr index --check` as a safety net: a duplicate number or an `OUTDATED` index goes to the integrator, a BROKEN link to the owning builder. It lists the doc changes in the PR Summary's Docs section.
  - 7.5.6 Integrator: after a MERGE, REBASE or UPDATE, with UPDATE on and the home ACTIVE, runs `<docs> status`. For each ADR-DUP where one file is this task's (not on the base), it renumbers this task's ADR (§3.7), fixing references only in the files this task changed. Then, when this task added or changed an ADR and `adr index --check` prints OUTDATED, `<docs> adr index`. Both go in one mechanical commit `docs: renumber ADR / refresh ADR index`. A merge conflict in a TEMPO-marked `<adr>/index.md` is trivial: take either side and regenerate. The Integration Report notes it.
  - 7.5.7 Distill: proposes doc changes from finished sessions, and writes them only with Jorge's yes.
  - 7.5.8 `/tempo:docs`: build, update and check, outside any task.
7.6 The docs line reads `DOCS HOME: <home> (ACTIVE|INACTIVE) · ADR: <adr> · UPDATE: on|off`.
  - 7.6.1 UPDATE off: flows read the docs and never write them, and the DOCS review check is off.
  - 7.6.2 UPDATE on, home INACTIVE: flows keep the docs already in docs.txt current (Spec §10 `- Update:` lines, 7.3, DOCS checks (a) and (b)) but create no new doc and no ADR. No `- ADR:` lines; DOCS check (c) and SPEC-PRECHECK 4.0.5 do not apply. A 7.2 decision is at most a PR Summary §10 line `- ADR not written (no docs home): <decision>`.
  - 7.6.3 UPDATE on, home ACTIVE: all of §7 applies.
