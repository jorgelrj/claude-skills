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

Tasks read the docs as the base commit holds them; uncommitted docs get a one-line warning. See `skills/config/SKILL.md` §2.6 for every key.

## Write them: `/tempo:docs build`

1. Read-only explorers go over the code: architecture, conventions, domain and API, workflow and decision history, the UI design system.
2. You get one plan: the docs it will write, the ADR candidates, and where each doc group already lives.
3. It asks what the code cannot answer, in rounds of up to 4 questions by topic, with options from the code and the recommendation first. A question about why something was chosen also offers "Unknown: write TO BE COMPLETED". There is no cap; follow-up rounds run until no gap is left, and approving the plan is the last question.
4. It writes the docs and ADRs into the docs home (`docs.home`, default `docs/`) and the ADR folder (`docs.adr`, default `docs/adr/`): an index, charter, architecture, conventions, domain, API, design system, workflow, troubleshooting and challenges, as the code calls for. `--product` adds personas, journeys, features and strategy.

Every claim cites the path it comes from. What nobody could answer is written `TO BE COMPLETED`, never guessed. It never commits. It refuses to rebuild an active home unless you confirm in words, and resumes a build that was cut short.

Docs kept elsewhere stay supported through `docs.paths`. For each such group the plan offers to keep it in place (linked from the index), `move` it into the home (`git mv`, with every Markdown link and citation rewritten), or `merge` an extra ADR folder into the main one (renumbered after the last ADR, each with a `Formerly:` line). What the script cannot rewrite safely, such as a code comment, is listed for you.

## Keep them current: `update` and `check`

`/tempo:docs update` asks `tempo_docs.py status` which docs went stale, proposes anchored edits, and applies them on one yes. Status reports:

- `STALE`: a path the doc cites changed after the doc was stamped;
- `GONE`: a cited path no longer exists;
- broken links;
- changed folders no doc covers.

`/tempo:docs check` reports the same drift and writes nothing.

## In every task

With `docs.update: true` (the default) and an active home (one that `/tempo:docs build` stamped):

- The Spec plans doc updates and ADRs in its §10 Docs impact, and each Work Order's `DOCS` line carries its share.
- Builders write them in the same commit as the code, and grep the docs for anything they renamed or removed.
- Every review checks for stale docs and missing ADRs. A stale rule doc, a missing ADR, or code that contradicts an Accepted ADR is a MEDIUM finding.
- After every review that passes, a doc-only sweep fixes the DOCS findings still open, with no tests and no new review round.
- QA reports run docs that were wrong.
- The PR lists the doc changes.
- `/tempo:distill` proposes doc and ADR changes from finished sessions, only on your own yes.

Until the home is active, tasks keep the listed docs current but write no new doc and no ADR. `docs.update: false` turns off TEMPO's own upkeep; a doc change the request asks for is still built. A fix after QA that touches only docs keeps the QA pass.

## ADRs

- A file is `NNNN-title.md` with Status, Date and Source. Once Accepted it is never rewritten: a new ADR supersedes it.
- An existing folder keeps its own naming, width and hand-kept index. An index without TEMPO's markers is left alone, and the order that adds the ADR adds its row by hand.
- `docs.adr` may map code areas to ADR folders (`{"*": docs/adr, services/api: services/api/adr}`): an ADR goes to the folder of the area its code is in.
- The integrator owns ADR numbers: after each merge it renumbers a clash and regenerates the index.

The rubric for what needs a doc update and what needs an ADR is `skills/docs/SKILL.md` §7.
