# TEMPO

Task Execution & Multi-agent Pipeline Orchestrator. A Claude Code plugin that takes a feature request or a bug report to an open pull request through a fixed set of stages, each run by an agent with a fresh context. Agents hand work to each other only through structured markdown documents: fixed numbered sections per document type, tagged criteria and findings, and exact paths and commands.

Architecture (draft 2): https://claude.ai/artifact/AuXx9nGXWqDxLeG72K1abT

## Install

TEMPO ships in the `jorgelrj-skills` marketplace (this repo):

```bash
claude plugin marketplace add jorgelrj/claude-skills
claude plugin install tempo@jorgelrj-skills
```

## Install for testing

From inside the project you want to test on, with `<claude-skills>` being your checkout of this repo:

```bash
# Option A: load straight from the working tree for one session
claude --plugin-dir <claude-skills>/plugins/tempo

# Option B: register the checkout as a local marketplace (persists)
/plugin marketplace add <claude-skills>
/plugin install tempo@jorgelrj-skills
```

After editing files here, restart Claude Code (Option A) or run `/plugin marketplace update jorgelrj-skills` and reinstall (Option B).

## Use

| Command | What it does |
|---|---|
| `/tempo:feature <request>` | Feature flow: Triage → Explore → Spec → Work Orders → parallel Build → Integrate → Review → QA → PR. The lane (S, M, L) decides which stages run; QA runs in every lane |
| `/tempo:feature --quick <request>` | Lane S: one Work Order from the Task Card → Build → correctness review (plus security for auth, input, secrets, money, a dependency, or a Critical task) → QA (at inferred depth) → draft PR. `--lane S\|M\|L` sets any lane; `/tempo:bug` takes the same flags |
| `/tempo:bug <report>` | Bug flow: [Investigate] → Reproduce (failing test) → Root cause → Fix → Integrate → Review + sibling sweep → QA → PR |
| `/tempo:plan <request>` | Plan only: Triage → Explore → Spec → Work Orders (or the cross-repo plan), then stop at GATE-PLAN. Also `/tempo:feature --plan-only ...` |
| `/tempo:feature --auto <request>` | Autopilot: TEMPO takes its own recommendation at every gate and escalation and stops only where Jorge is truly needed (see below). Works on `/tempo:bug`, `/tempo:plan` and `/tempo:resume` too; `--no-auto` turns it off |
| `/tempo:feature --explain <request>` | Before anything is built, TEMPO stops once and tells you in plain words what it will build, how, why this way, and where the app already does something like it. Reply yes to build, or say what to change. Stops on autopilot too; on `/tempo:plan` it opens the plan message instead |
| `/tempo:plan --offline <request>` | Skip the base fetch and use the local base branch as it is. Without it every command first fetches the base and fast-forwards it, or stops (0.20.0). Works on `/tempo:feature` and `/tempo:bug` too |
| `/tempo:resume <task-id> [build \| answer]` | Continue a task from its last artifact, answer the question it is waiting on, or `build` a planned task |
| `/tempo:sweep [--yes] [task-id]` | List processes TEMPO or a coding session left running (emulators, servers, watchers, Java stacks), with memory and age, and stop the ones you pick (0.17.0) |
| `/tempo:distill [--yes] [--delete]` | Save the rules Jorge gave in finished sessions into `.tempo/rules.md`, which every later run loads, then archive (or delete) those session folders. Shows the rules and sessions first and waits for a yes. Offers long-abandoned sessions and old `.tempo/archive/` folders in their own lists, only with an explicit yes (0.33.0). Never touches running tasks or tasks whose PR is still open (0.32.0) |
| `/tempo:report [--task <id>] [--dry-run] [--no-review] <what went wrong>` | File a GitHub issue on the TEMPO repo about something TEMPO just did wrong, with the run's state, artifacts and transcript path attached; the task keeps going (0.19.0) |
| `/tempo:ticket <KEY> [refresh]` | Show what is done and what is left of a ticket across every TEMPO task that worked on it, from its ledger; offers to build the ledger when there is none (#162) |
| `/tempo:dash [stop \| status] [folder]` | Start the local, read-only dashboard of running and recent tasks and print its URL; `stop` ends it (0.22.0) |
| `/tempo:docs [build \| update \| check] [--product] [--repo <path>] [--yes]` | Write the project's docs and ADRs (`build`: read the code, ask only what it cannot answer, write `docs/`), refresh the docs whose code moved (`update`), or report where docs and code disagree (`check`, writes nothing). With no word: `build` when there are no TEMPO docs yet, else `update`. Never commits (0.42.0) |
| `/tempo:init [repo\|workspace] [area] [notes]` | Write or update the TEMPO config for a repo or a multi-repo workspace and this machine: every key inferred from the code and the machine, asked, or kept at its default on purpose. `area` (`ci`, `pr`, `task`, `machine` ...) redoes one area |

Everything for a task lives in `.tempo/<task-id>/` in the target repo. The task ID is the ticket key when the request names one (`AV-5696`), else `T-NNN`. A `T-NNN` id is local: each machine numbers its own tasks, so it never appears in a branch, commit, PR, issue or tracker (0.11.0). `tempo_state.py claim` hands out the id with an atomic mkdir, so tasks started in parallel never share one (0.17.1). TEMPO adds `.tempo/` to `.git/info/exclude`, so artifacts and config never show up in the diff.

## Several repos (workspace tasks)

Run a command from a folder that holds several repos and has `.tempo/workspace.yaml`. TEMPO then:

1. Triages the request against the workspace's repo list.
2. Sends one CROSS-REPO scout per candidate repo, then the architect writes `plan.md`: one slice per repo, typed dependencies (blocks-start, blocks-merge, blocks-validation) and external blockers.
3. Stops at GATE-PLAN.
4. Runs one child task per repo (`<repo>/.tempo/<task-id>/`), each ending in its own PR, and keeps `tracker.md` in the workspace task folder up to date. Children start together, up to `limits.max_parallel_children` at once (default 2), unless a blocks-start edge orders them. Each child runs up to `limits.max_parallel_builders` builders, so one machine runs up to children × builders; `limits.heavy_slots` still caps heavy runs machine-wide. Set `limits.max_parallel_children` in the workspace root's `.tempo/config.local.yaml`. An S or M slice goes straight to Work Orders from the plan slice; only an L slice, or one with an open decision, runs its own triage, explore and spec.
5. Runs a joint QA across the task branches with the workspace's `validation.steps` (and `validation.teardown` when it is done), then hands over every PR link. It marks the PRs ready in blocks-merge order (a target only after its sources merged); with `limits.ci_rounds` above 0 each child then waits on its own CI (CI-WAIT), and the task ends when no child waits; the ticket moves to merged only once every PR merged.

Only blocks-start orders the work; see `skills/triage-rubric/SKILL.md` §5.

## Task state

`skills/orchestrator/scripts/tempo_state.py` is the only writer of `.tempo/<task-id>/state.json` and the `state.md` rendered from it. It stamps the stage log with this machine's clock, keeps loop counters and work orders, and records agents in flight with their saved prompts, so `/tempo:resume` can restart them after a session restart. Each command holds a lock on the task's `.state.lock` from its read to its write, so commands that run in parallel never lose each other's change (0.23.0). Tasks started before 0.3.0 are converted with `tempo_state.py adopt <task-dir>`.

## Teardown (0.17.0)

A task cleans up after itself. Every process TEMPO starts, through `tempo_run.py` (tests, builds, targets) or `tempo_procs.py start` (dev servers, the app for QA, emulators, watchers, docker stacks), is marked with the task and the session in its environment, so its children are found too, even ones a helper starts with nohup. `tempo_state.py` tears the task down by itself: services stop when the task waits on Jorge, and everything stops when the task is DONE, FAILED or ABORTED. A SessionEnd hook stops what a closed session's tasks started. When a run's command ends, anything it left running is stopped and named in its summary (Gradle and Kotlin daemons stay until teardown). In a TEMPO session the `guard_spawn.py` hook denies `nohup`, `setsid`, `disown`, a trailing `&` and `run_in_background`, and names the `tempo_procs.py start` line instead. Only marked processes and the ones recorded in `procs.json` are ever stopped. `/tempo:sweep` finds leftovers machine-wide, including unmarked orphans that look like dev tooling, and stops only what you pick.

## Dashboard (0.22.0)

`/tempo:dash` serves one local page for every TEMPO task on this machine that is running, waits on Jorge or changed in the last 24 hours. For each task it shows the stage and status, the stage log, the agents (in flight and finished, with their model), the test and build runs, the long-lived processes, the question the task waits on, QA progress, the verdict of each document, and the documents themselves.

- Start: `/tempo:dash`, or `python3 skills/orchestrator/scripts/tempo_dash.py start [--port N] [--root DIR ...]`. It prints `DASH: http://127.0.0.1:4310/`. Stop: `/tempo:dash stop`. The server outlives the session until then. `--root` adds a folder of checkouts whose `.tempo/` tasks are not in the registry (`~/.cache/tempo/tasks`), such as tasks copied from another machine.
- It changes nothing. It reads each task's `state.json`, `events.jsonl`, `procs.json` and documents. `tempo_state.py` appends one line to `events.jsonl` for every state change, and `tempo_run.py` one line per run; the orchestrator and the agents do nothing extra. Both state files are now written through a temp file and a rename, so a reader never sees half of one.
- Local only: the server listens on `127.0.0.1`, answers GET only, refuses a request whose Host is not `127.0.0.1` or `localhost` (or a name passed with `--allow-host`, such as your `*.ts.net` name behind `tailscale serve`; the page has no login, so anyone who can reach that name can read it), and serves only document types inside a listed task folder. A process row never carries its command line, which can hold passwords, and the files that repeat it (`procs.json`, `procs.log`, the service logs under `procs/`) are never listed or served. A run's label is its command unless `--label` names it, and the page shows the label.
- A task started before 0.22.0 has no `events.jsonl`. It shows its state, documents and the agents still in flight, and no finished agents or runs.
- Tests: `python3 -m unittest discover -s tests -v`.

## Lanes

| Lane | Production files | Stages | Rough time |
|---|---|---|---|
| S | 1–3 | Work Order from the Task Card → Build → correctness review (+ security when review-rules 2.2 applies) → QA → PR | ~15 min |
| M | 4–8, one area | 2 scouts → spec (+ Work Orders in one architect call) → Build → correctness + spec review (+ security when review-rules 2.2 applies) → QA → PR. A pattern task, one that copies a sibling feature, skips the order check, gets the correctness review (+ security when 2.2 applies); QA still checks every criterion at its inferred depth | ~25 min |
| L | more than 8, new design, schema or dependency | 3 scouts → spec → pre-check → spec gate → parallel Build → 3-lens review → QA → PR | 60+ min |

Triage sizes from the request; Explore re-sizes from the files it actually found. In S and M the architect runs on Sonnet, and so do the correctness and spec reviewers on diffs of 150 lines or fewer. The order check reviewer (M and L) runs on Sonnet, and so does the verifier on 3 candidates or fewer with none HIGH, in any lane; otherwise L keeps Opus. QA runs on Opus in every lane. The spec pre-check runs in L, and in M only when the spec has a state model. The verifier is skipped only when reviewers found nothing; an all-LOW round goes to it on Sonnet. Before GATE-PR, the verifier on Sonnet audits the run read-only (mode AUDIT). A small MEDIUM/LOW fix goes straight back to the builder (mode FIX) without re-amending the spec.

## Project docs

`docs:` in the config tells TEMPO where the project's own documentation lives: folders, files, globs or `re:` regexes, at the workspace level and per repo. `tempo_config.py docs` lists the files. Scouts read the index and the docs for their lens before searching, the architect follows the ADRs and conventions, reviewers treat rule-stating docs as rules (with `docs.rules: true`), and QA reads the QA harness or runbook. See `skills/config/SKILL.md` §2.6.

`/tempo:docs` writes and refreshes those docs (0.42.0): an index, charter, architecture, conventions, domain, API, design system, workflow, troubleshooting and challenges docs, as the code calls for, in `docs.home` (default `docs/`), and ADRs in `docs.adr` (default `docs/adr/`). Existing docs are adopted, not duplicated, or moved into the home on your yes. With `docs.update: true` (the default), tasks keep them current: the Spec plans doc updates and ADRs (§10 Docs impact), builders write them in the same commit as the code, every review checks for stale docs and missing ADRs, QA reports wrong run docs, a doc-only sweep after each review fixes the stale docs left open, and `/tempo:distill` proposes doc and ADR changes from finished sessions, on Jorge's yes. The docs skill §7 (`skills/docs/SKILL.md`) says what needs a doc update and what needs an ADR.

`language:` in the config (a BCP 47 tag such as `pt-BR`, default `en`) is the language TEMPO writes in for the project: the handoff documents in `.tempo/` (the templates' headings, tags and result words stay as they are), PR titles and bodies, the QA comment, review replies, issues, tracker comments and commits. `git.commit.language` (commits) and `pr.language` (PR text and PR comments) override it; a config `/tempo:init` wrote before 0.41.0 may still pin `git.commit.language: en`, so delete that line when commits should follow `language`. Handoff headings, tags and result words stay in English, since TEMPO's checker reads them. TEMPO keeps talking to you in the language you write in. See `skills/config/SKILL.md` §2.10.

## Config

YAML, checked against `skills/config/schema/tempo-config.schema.json`. Later files win:

1. `skills/config/defaults.yaml` (built in)
2. `<workspace>/.tempo/workspace.yaml`: shared defaults, named toolchains, and the repos of a multi-repo workspace with their `depends_on` order
3. `<repo>/.tempo/config.yaml`

```bash
uv run skills/config/scripts/tempo_config.py --repo <repo> check      # validate
uv run skills/config/scripts/tempo_config.py --repo <repo> resolve    # merged result
uv run skills/config/scripts/tempo_config.py migrate <repo>/.tempo/config.md > <repo>/.tempo/config.yaml
```

See `skills/config/SKILL.md` for every key and subcommand. Upgrade note: a config that sets `limits.max_parallel_children` fails `check` on TEMPO older than this release, so update every machine first. A legacy `.tempo/config.md` still works and is converted on the fly with a warning.

## Where Jorge is needed

Three gates: clarify a vague task, approve the spec (L lane, or M with open decisions), review and merge the PR.
Seven escalations: bug won't reproduce, fix changes intended behaviour, a builder decision that changes the goal, a review or QA loop past 3 rounds, a fix chain (two review rounds in a row whose findings were caused by the last fix), anything hard to undo, a missing source (the ticket says to follow a linked ticket, attachment, design or asset TEMPO cannot open).
Every stop comes with a recommended answer, so "yes" is always enough.
TEMPO has one approver by design: Jorge answers every gate and escalation, merges, and runs distill, sweep and config. There is no deputy and no approvers setting; autopilot (below) is the only way to answer fewer stops.
Bug reporters: TEMPO cannot reach them. The investigator's questions for the reporter go into the NO-REPRO stop and the PR body (under "Questions for the reporter"), and the GATE-PR message counts them; Jorge relays them and feeds the answer back with `/tempo:resume <task-id> reporter: <their words>`.
Out of scope by design: deploys and operations after merge, design and user-facing copy have no TEMPO agent. Jorge or the named sources own them; the architect still writes copy into the orders, from those sources.

The push hook (`hooks/guard_push.py`) enforces "TEMPO never merges, never pushes to the base branch, force-pushes only with a lease and never deletes a remote branch" inside a TEMPO session. The one remote delete TEMPO runs is inside `tempo_branches.py finish`, which checks first: the task's own task and slice branches, once their PR merged or closed with the content in the base. A raw delete in Bash is still denied. In a TEMPO session it also denies a `tempo/` source pushed under another name and fails closed on a push it cannot fully read (`$VAR` or a backtick in a word or the directory it runs in, or `xargs`); TEMPO writes its pushes out literally and passes PR, issue and comment bodies with `--body-file`. It reads the Bash command line, so it is a guard against mistakes, not a security boundary, and it fails open by choice: an error inside the hook lets the command through, so a broken hook never blocks every Bash command. Protect the base branch on the forge too (no direct pushes, no force pushes, PRs required).

### Autopilot (`--auto`, 0.9.0)

With `--auto` on a command (or `task.autopilot: true` in config), TEMPO says "yes" for Jorge wherever its recommendation is grounded, and keeps going. It still stops for:

- a clarify question triage marks NEEDS-JORGE (the outcome is missing, or nothing in the code gives an option to recommend);
- a bug that won't reproduce, a fix that changes intended behaviour, a builder decision that changes the goal;
- anything hard to undo (new dependency, data migration, secrets, deploys, force-push, deleting a remote branch, `tempo/` ones included, other than the task's own branches `finish` deletes at the end);
- a missing source (0.13.0): the request or ticket says to follow something TEMPO cannot open (a linked ticket, its attachments, a design or prototype version, a doc, an asset). A stand-in it could pick (an older version, another brand's file, a drawing of its own) is not a recommendation;
- a second fix chain in the same task, and any open decision with no recommended option;
- the PR, which Jorge reviews and merges as always.

Spec approval, the workspace plan, clarify questions with a recommendation, review loop limits and the first fix chain are accepted on their recommendation. Each one is logged with `tempo_state.py decide` into `.tempo/<task-id>/decisions.md`, and SHIP copies the list into the PR body under the assumptions, so Jorge reviews them at the PR. `/tempo:plan --auto` still stops at the plan (the plan is the deliverable) and remembers autopilot for `/tempo:resume <task-id> build`.

## Layout

```
.claude-plugin/
  plugin.json                 plugin manifest (listed in the repo root's marketplace.json)
commands/
  feature.md  bug.md  plan.md  resume.md  init.md  cleanup.md  verify.md  sweep.md  report.md  dash.md  distill.md  docs.md
agents/
  triage.md        classify, clarity check, size, route → task.md
  scout.md         read-only explorer, one lens per instance → merged into context.md
  investigator.md  user feedback → hypotheses.md
  reproducer.md    failing test + root cause → repro.md
  architect.md     spec.md, then wo-NN.md Work Orders (or stacked slices), and amendments
  builder.md       one Work Order: preflight, stop-and-ask check, then test-first build → report-NN.md
  integrator.md    merge WO branches, full suite → integration.md
  reviewer.md      one lens: correctness | security | spec | spec-precheck → review/<lens>-rN.md
  verifier.md      drop, dedupe, rank, assign → findings-rN.md; repro-test change check; audit before GATE-PR
  qa.md            per acceptance criterion, shown in the running API, web or mobile app, evidence in qa/ → qa-rN.md
hooks/
  guard_push.py    refuses pushes of local tempo/ branches; in a TEMPO session also pushes to the base branch, force pushes other than --force-with-lease, remote branch deletes, gh pr merge, and pushes it cannot fully read
  guard_spawn.py   in a TEMPO session, refuses detached starts (nohup, &, setsid, run_in_background) and kills by name (pkill, killall), and rm through an unguarded $VAR
  guard_write.py   in a TEMPO session, refuses Write and Edit by the reviewer, verifier, QA and scout outside their own documents
  check_update.py  at session start, says when a newer TEMPO is on GitHub main and gives the update commands
  hooks.json       the hooks above, plus SessionEnd teardown
skills/
  orchestrator/              the stage machine the commands run (gates, loops, worktrees, PR, workspaces)
    scripts/tempo_state.py   the only writer of state.json / state.md; tracker for workspace tasks
    scripts/tempo_branches.py  deletes local work-order and repro branches the task branch already holds, and merged task branches; finish ends a task's worktrees and branches, remote ones too
    scripts/tempo_run.py       runs one test, build or lint command; prints a summary, waits for a heavy slot, stops what it left
    scripts/tempo_procs.py     starts and tracks long-lived processes, tears a task down, sweeps for leftovers
    scripts/tempo_report.py    collects a run's context and files a TEMPO issue (gh, or a prefilled link)
    scripts/tempo_ticket.py    the ticket ledger (.tempo/tickets/<KEY>/ledger.md): a ticket's scope across tasks, which cards the sync may move
    scripts/tempo_dash.py      the dashboard's local, read-only server; serves scripts/dashboard.html
    scripts/tempo_evidence.py  posts the QA report a push rests on as a PR comment, screenshots attached through gh
  document-standard/         the document shape + scripts/check_doc.py (structure check)
  artifact-templates/        one template per artifact in templates/
  triage-rubric/             clarity questions, task types, S/M/L lanes, routes
  review-rules/              rules files, review depth, the three lenses
  config/                    config schema, defaults, starters, scripts/tempo_config.py
  docs/                      project docs and ADRs: layout, writing rules, when a task updates them; templates/
    scripts/tempo_docs.py    stale, gone and broken docs, ADR numbers and index, the docs stamp
    templates/REVIEW.md      starter REVIEW.md for a target repo
tests/
  test_dash.py     the dashboard server and the event log (unittest, standard library)
  test_run.py      stopping a run, the kill guard, the heavy-slot decision, the KILLED line
  test_procs.py    who owns a process, the config helper, what a session's end marks as stopped
  test_state.py    the state lock, the QA counter, the SHIP entry, a state.json from 0.21.0
  test_config.py   a config from 0.21.0, gates.full_bars: verify (through uv, else python3 with PyYAML and jsonschema)
  test_check_doc.py  the document checker, QA Method and evidence rules
  test_evidence.py   the QA comment: attachments through gh, redaction, local ids, posting once
  test_docs.py       docs status (stale, gone, uncovered, broken, duplicate ADRs), ADR numbering and index, the stamp
  test_agents.py     every agent that writes an artifact states the refused-write fallback (document-standard §7)
```

## Document checker

```bash
python3 skills/document-standard/scripts/check_doc.py .tempo/T-001/*.md
```

It checks structure only: a known title line, every template section present and in order, no empty section, no leftover placeholder, no AC tag defined twice. It reads each document type's sections from its template, so editing a template changes the check. Exit 0 is PASS, exit 1 lists findings as `file:line: RULE: message`. Documents in the pre-0.6.0 ICAO layout are reported as LEGACY and pass, so older tasks can finish.

### Why not ICAO any more (0.6.0)

Up to 0.5.0 every artifact followed an aviation-style (ICAO) standard: numbered paragraphs, a DEFINITIONS section in every document, AMDT headers and amendment logs, SHALL/SHOULD capitals, a vague-word lint and a separate builder readback pass. Measured on the xipp runs of 24 to 26 Oct 2026 (20 task folders), definitions, numbering and amendment logs were about 24% of all handoff text, readbacks found a real issue in 4 of 34 cases (all plain builder questions), and none of the 41 review findings traced back to wording. 0.6.0 keeps the parts that did work (fixed sections, AC/F tags, concrete paths and commands, PASS/FAIL lines, the spec state model) and drops the rest. The builder now stops before its first edit when the order is unclear, and the orchestrator checks scope from the diff. Evaluation: https://claude.ai/artifact/R9rqkre5FagHwuEvCyVGFE

### Large tasks and builder stops (0.7.0)

Measured on pod1um T-007 (27 Oct 2026, 0.6.0): 8 Work Orders chained one after another took about 3 hours of build, and 6 of 7 builders stopped on scope. Every stop was a test, fake or shared file missing from §3 IN, and none was a misreading, so dropping the readback did not hurt. The same two fakes stopped two orders in a row. On xipp the same plugin ran fast because the workspace flow cut features into per-repo tasks of 1 to 2 orders. 0.7.0 brings that cut to a single repo and removes the stops:

- **Split.** Past `limits.split_orders` orders (default 4) or `limits.split_criteria` criteria (default 30), Handoff cuts the task into stacked slices of 1 to 3 orders (orchestrator §9). Each slice builds and gets its own short review; slice n builds while slice n-1 is in review. One QA and one PR at the end.
- **Dependents in scope.** Handoff greps for importers, fakes and tests of every type an order changes and puts them in IN. Builders may also edit a test file, test double or fixture in a package they already own without stopping, listed under Deviations; the scope check accepts it.
- **Scope fixes carry forward.** An amendment after a BLOCKED report is applied to every later order that needs it, in the same architect call.
- **Preflight.** The next wave's builders check their orders against the code while the current wave builds, so questions are answered before their turn.
- **Dependency kinds.** `WO-nn (start)` orders build in sequence; `WO-nn (order)` orders build in parallel and the integrator stacks them. A serial chain is fast-forwarded between waves, with one integration at the end.
- **Spec slices.** When the Spec passes `limits.spec_slice_kb` (default 30), each order carries the terms and design lines it uses.
- **Feasibility pre-check.** The spec pre-check flags a criterion that needs a file the Spec forbids, and plan items silently dropped.
- **State.** The stage log records start, end and minutes; work orders show their build time; logging an artifact clears the agent that wrote it and the Next action.
- **Explore.** Each scout reply is saved to `explore/<LENS>.md` when it arrives; a failed scout is retried once.
- **Standing decisions.** `task.standing_decisions` in config are answers Jorge has already given; triage applies them instead of asking.
- **Safety.** Builders delete only what they made, and the orchestrator writes prompts with the Write tool, never a heredoc.

Known cost: a builder's test-file allowance means two parallel orders may touch the same fake. The integrator resolves the conflict, or returns it to an order.

### Fewer fix commits (0.8.0)

Measured on pod1um PR #203 (T-007, 0.6.0): 7 feature commits, then 12 fix and 2 docs commits. All 14 were real defects: 2 from the screen check, 9 from review round 1, 3 from round 2 (each caused by a round-1 fix). Three of them, two HIGH, were already flagged in the builders' own reports. Six came from lock and retry behaviour the spec stated but never tested, four from tests that ran on the VM only or skipped edge inputs, and four from repo rules the builders never saw. 0.8.0:

- **Fixes fold into their commit.** Before the PR is pushed, fixes are `fixup!` commits of the commit they correct (`git.fold_fixes`, default on). At SHIP the integrator squashes them (mode FOLD), checks the tree is unchanged and that each commit still passes the cheapest check, or ships unfolded with a note. After the PR is open, fixes are plain commits.
- **Deviation gate.** Report deviations carry a tag: MECHANICAL, SCOPE, CRITERION, CONTENT or CUT. The last three go back to the architect before the next wave. Builders stop instead of meeting a criterion partly or inventing user-facing words.
- **Order check.** After each order builds, a sonnet reviewer checks its diff (lens ORDER: correctness with edge inputs, the order's criteria as worded, its rules, its contracts, its deviations). The same builder fixes HIGH and MEDIUM findings before the order integrates (`limits.order_check`, M and L lanes).
- **Specs prove their claims.** The §8 state model covers client state (write queues, optimistic updates, drafts) and concurrent writers, with failure classes (no network, refusal, 429, 5xx, user leaves) as events. Every concurrency promise in §4 is a criterion tested in both orders; the pre-check checks lock claims against foreign keys and indexes. Copied code is checked against §8 too.
- **Platform targets.** `targets:` in config lists extra test runs (e.g. Flutter on Chrome) with the paths they cover. Orders that touch those paths verify on them, and the integrator runs every target the diff touches.
- **Rules reach the builder.** Each order's §3 carries `RULES:` lines from CLAUDE.md, REVIEW.md and rule-stating docs; builders check their diff against them. Spec-wide rules (labels on every control, translated strings) become a test in each order that adds such a thing.
- **Contracts cross orders by name.** A signature, type, schema, route or event one order defines and another uses sits in both orders' §3 `CONTRACTS:` line, with its exact shape and owning order. A builder whose code does not match stops at PREFLIGHT or BUILD (BLOCKED), and the ORDER check verifies the order's side of each line.

Known cost: the order check adds about 5 to 10 minutes per order. On T-007 that is about 1 to 1.5 hours against the 1h45m its two fix rounds took.

### The rm guard stops asking (0.9.1; removed in 0.21.0)

Up to 0.8.0 the guard turned every `rm` outside the session's working directory into a permission prompt. That caught Claude scratchpads (`/private/tmp/claude-501/...`), `/var/folders` temp files that were not `tmp.*`, `.tempo/<task>` files removed from inside a worktree, and every non-TEMPO session with the plugin installed, so Jorge had to step in far more than the risk warranted. Now it never prompts:

- **Allowed silently:** anything in the project (the main checkout and all its worktrees, found through `git rev-parse --git-common-dir`) and anything under `/tmp`, `/private/tmp`, `/var/folders` and `$TMPDIR`.
- **Refused, with a reason the model reads:** the project root itself, its `.git`, the home folder, `/`, a temp root itself, and any other path. The reason tells the agent to leave the path, carry on and name it in its report, not to ask.

Known cost: a stray delete inside a temp folder is no longer caught, and a delete you actually wanted outside the project (another repo, `~/Library/Caches`) is refused; run it yourself.

### Faster integration, fewer fix-of-fix rounds (0.10.0)

Measured on pod1um after 0.8.0 (T-008 to T-014, 28 Oct): seven PRs with no review fix commits, six of seven passing review in one round. The time went elsewhere. The web target ran the whole Chrome suite, which fails on develop (about 90 failures), so integrators reran it on the base and compared names by hand: 40 to 72 minutes on small bugs, against 10 to 23 when they ran only the touched tests. Four of seven worktrees lacked the git-ignored `.fvm/flutter_sdk` link. On T-007, fixing an external review's 4 MEDIUM findings by the small-fix path caused 4 new ones, two in the settling state model. 0.10.0:

- **Scoped platform targets.** A target's `scoped_command` (`cd {package} && flutter test --platform chrome {tests}`) runs only the changed test files and the tests that mirror changed files, one run per package. Changed files no test maps to are listed, not run. The whole suite runs only when a change touches the target's own setup.
- **Advisory targets and baselines.** `advisory: true` marks a target that is red on the base. The integrator records the base's failures once per base commit in `.tempo/baselines/` (`tempo_baseline.py`) and only NEW failures block; a NEW failure that passes alone is a flake.
- **Worktree gaps caught early.** `tempo_config.py check` warns about git-ignored setup files (`.fvm`, `.env`, `local.properties` ...) that `worktree.link`/`copy` do not cover; the orchestrator adds them before the first worktree, and every worktree (order, repro, integration, base check) gets the same setup.
- **State fixes go through the architect.** The verifier tags each finding `Fix kind: LOCAL | STATE`. A STATE fix (who owns a state, what changes it, when it settles) skips the small-fix path: the architect writes the §8 lines first. A round with 2 or more findings introduced by the last fix raises FIX-CHAIN at once.
- **Findings after the PR are a round.** An external review or PR comments go into `findings-ext-N.md` and follow the same routing, count and limits (orchestrator 3.10.7). A task SHIP already ended at DONE is reopened first (`set --status RUNNING --stage BUILD`; `tempo_state.py` refuses a stage change on an ended task without `--status`), its worktrees are made again from the task branch, and the open PR is updated, never created again.
- **Tests that never run.** The correctness lens flags a new test that no configured command or target runs (a `@TestOn('browser')` file with no Chrome target).
- **State tidy-up.** A stage that redoes its artifact keeps one log entry; DONE clears agents left in flight; an order rebuilt after DONE shows its runs separately.

0.10.1: a scoped run picks only files a runner runs (`*_test.*`, `*.test.*`, `*.spec.*` ...); a changed helper or fixture in a test folder is listed as NO-TESTS instead of being passed to the runner.

Known cost: a mirror-name match misses tests named differently from their source; those changes show as `# NO-TESTS` and rely on the order's own verification.


### Local task ids stay local (0.11.0)

A second machine running TEMPO on pod1um numbers its own tasks, so `tempo/T-004`, `fix(T-010): ...`, `T-015: merge WO-03` and issue text naming `T-015` meant nothing there, and a branch could collide with that machine's fourth task. 0.11.0:
- `names` takes `--ticket` and `--slug` and never uses the local id. With no ticket, branches carry a slug of the request (`tempo/fix-safari-export`, with `-2` when that name is already taken locally or on a remote), and the commit and PR templates drop the empty ticket with its brackets (`{type}({ticket}): {summary}` → `{type}: {summary}`). Defaults are `tempo/{ticket}` and `{type}({ticket}): {summary}`; `{task}` in old configs now means the ticket too.
- `check` fails a commit or PR title template that holds a `T-NNN` id. `{scope}` is documented as the code area, never the task id.
- `task.ticket_pattern` may have a capture group: `(?:#|/issues/)(\d+)` makes GitHub issue `#215` the ticket `215`.
- Orchestrator 1.6.1, builder 8.0 and the integrator's merge message keep `T-NNN`, `WO-NN`, `ESC-N` and `.tempo/` paths out of branches, commits, PR text, review replies, issues and trackers. SHIP checks the outward text before it pushes.

### Work branches are deleted after SHIP (0.12.0)

SHIP used `git branch -d` on the work-order and repro branches. `-d` compares with the checked-out branch (the base, e.g. `develop`), which never has those commits until the PR merges, so every run ended with "git refused to delete tempo/...-wo-NN" and the branches piled up. 0.12.0:
- `skills/orchestrator/scripts/tempo_branches.py prune` checks each branch against the task branch itself and deletes it with `-D` only when the task branch holds its work: its tip is merged, every missing commit has an equal patch there (`git cherry`), or it was folded (its tip is in an earlier tip of the task branch, from the reflog or the integrator's new `FOLD ... FROM: <hash>`, whose tree the task branch still has).
- It never deletes the task or base branch, a branch checked out in a worktree, a branch with an upstream or a same-named remote branch, or a branch with commits the task branch lacks; those print `KEPT` with the reason. Remote branches are never touched.
- `/tempo:cleanup` sweeps leftovers from earlier runs for every task at DONE: a dry run first, then deletes after Jorge says yes.

### Autopilot stops for missing sources (0.13.0)

AV-6033 in xipp ran with `--auto`. The ticket said every item follows AV-6018's descriptions, images and assets, and the C6 v25 and +Família v14 prototypes. AV-6018 returned 404 to TEMPO's Jira account and v14 was nowhere on disk. Autopilot logged "use the older local +Família prototype and the C6 extracts" as decision D-3 before triage and carried on, and the architect was told every open decision must name a recommendation. Jorge had to step in. Autopilot stopped only when no option existed, and a stand-in is always an option. 0.13.0:
- Orchestrator 1.3.3: before triage, list every source the request and ticket name and try to open each. Another version or brand's file counts as MISSING. Triage writes them in Task Card §4 Sources and turns each MISSING one the work depends on into a `NEEDS-JORGE MISSING-SOURCE` question (rubric 2.9), so GATE-CLARIFY stops, on autopilot too.
- New escalation MISSING-SOURCE (4.1, 4.5.1) for sources found missing later: scouts report `MISSING SOURCE:` lines, the architect writes `Recommended: NIL. MISSING-SOURCE <source>` instead of choosing a stand-in (orchestrator 2.4). Options: Jorge shares it, names the stand-in per item, or drops those items.
- 4.5.1.1: an option existing is not enough to accept a stop; a stand-in for a named source is never a decision.
- `tempo_state.py decide` refuses the kinds autopilot never accepts and a question that reads like a missing source ("not found", "404", "no access", "only an older version"). `--not-a-source "<why>"` lets through a missing local file that is not a source of truth, such as a git-ignored SDK link. A small ask (a worktree gap, a config warning, a detected test command, a setup fix) is kind `SMALL-ASK` with `--from` its orchestrator section, so the audit before GATE-PR can check it. `decide --supersede D-n --gate "<answer>"` marks a decision the audit found should have stopped, once Jorge has answered that stop; the line stays in `decisions.md` and the PR body with a SUPERSEDED note. When Jorge accepts an audit mismatch as it is, decision lines get the same mark, and a QA or repro mismatch is recorded by its tree or blob with `decide --accept-audit 3|4 --hash`, so later audits (before each CI push) pass it until the head changes.

### Pushed branches follow the repo's convention (0.14.0)

Up to 0.13.0 the task branch defaulted to `tempo/{ticket}`, and it is the branch that gets pushed and opens the PR. pod1um's remote filled with `tempo/5`, `tempo/T-007` ... and a config that fixed `feat/{ticket}` (xipp) put bug fixes on `feat/` too. Jorge's rule: `tempo/` names never reach git; pushed branches use Conventional Commits types or the repo's own convention. 0.14.0:
- Default `git.branch` is `{type}/{ticket}`. The orchestrator picks the type (orchestrator 1.6.3: `feat`, `fix`, `chore`, `docs`, `refactor` ...) and passes `names --type`. New `git.branch_types` maps a type to the repo's word (`{feat: feature, fix: bugfix}`).
- With no branch setting in any config file, `names` reads the type words from the remote branches (`story/`, `bugfix/` ...; `tempo/` ignored) and prints `branch_convention`. A CONTRIBUTING or docs branch rule wins and is written into the repo config (orchestrator 1.7.1).
- `tempo/` now marks local work branches only: work orders are `tempo/{branch}-wo-{nn}`, repro `tempo/{branch}-repro`. `check` fails a `git.branch` under `tempo/`, `names` refuses to make one, and a `feat/{ticket}`-style fixed prefix warns.
- New hook `hooks/guard_push.py` denies any `git push` whose destination is under `tempo/` (named, `HEAD`, a bare push from a `tempo/` branch, `--all`). Deleting a remote branch is allowed.
- A task started before 0.14.0 with a `tempo/` task branch is renamed before its first push (orchestrator 3.12). If already pushed, the push hook denies its next push, so TEMPO raises HARD-TO-UNDO: rename, push the new name, open a new PR and close the old one.
- `tempo_branches.py prune` and `sweep` match the new `tempo/...` names and the pre-0.14 ones; new `pushed` lists `tempo/` branches already on a remote (report only). `/tempo:cleanup` shows them.

### Less waiting on tests (0.15.0)

On 2026-10-29, pod1um #64 ran 10.5 hours in 8 slices. Builders spent 4.5 of their 7 active hours inside tool calls, almost all of it running or waiting on tests; in xipp AV-6033, QA spent 1.8 of 1.9 hours the same way. The builder chain is the critical path, so that is where a task feels slow. Causes: every Work Order listed the whole client suite and the advisory Chrome target; Chrome was re-baselined for every slice (S-7's integrate spent 56 of 66 minutes on it); long commands passed the Bash tool's 2-minute default, went to the background and were polled in 3-minute `sleep` loops; agents waited on each other's suites with `pgrep`; and every fix round re-ran the full bars. Jorge also had to stop scope creep mid-spec, asked "Still going?" during a 97-minute QA, and #64 met a 210-file develop drift only at its last rebase. 0.15.0:
- Builders run scoped tests only. The architect never puts the full test command or an advisory target in an order (architect HANDOFF 7, 7.1), the orchestrator returns an order that has one (3.7), and builders do not get the full test command (5.2.1). The whole suite is the integrator's and QA's.
- New `tempo_run.py`: every test, build and lint command runs through it, in the foreground, with the Bash `timeout` at 10 minutes. It prints exit, time, failure lines and the tail, and keeps the output in a private log. `--heavy` (whole suites, targets, app builds) waits for one of `TEMPO_HEAVY_SLOTS` (default 1) machine-wide slots itself. Agents never background a run and poll it, never wait on `pgrep`, and never write fixed `/tmp` paths.
- Advisory targets run once per task, at the FULL integrate after the last wave or the parent integrate of a split task, against one baseline on the task's base commit (orchestrator 3.9, 9.6). Not in slices, earlier waves, orders, fix rounds or QA.
- Fix rounds integrate with NARROW bars: the fixed packages' tests, build and lint (integrator 5.0.1). A task whose last integrate was NARROW and that has no QA gets one FULL integrate before SHIP.
- Ticket scope by default: a criterion cites the request, ticket or named source it comes from, or what it is needed for; what the code merely suggests goes to Spec §7 as a follow-up (architect 5.1). The spec pre-check raises MEDIUM for anything untraceable (reviewer 4.0.4).
- Before an agent likely to run 20 minutes or more, the orchestrator tells Jorge what it does and roughly how long (2.6.1). QA writes `qa/progress.md` per criterion, which answers status questions (2.6.2).
- Base drift: before the last-wave integrate and each slice's integrate, the orchestrator fetches the base; when it changed files the task changed, the new integrator mode REBASE moves the unpushed task branch onto it then, not at the end (3.9, 9.4.1).
- State: a split parent sits in stage SLICES while the slices run, so HANDOFF no longer absorbs their time; each child line in §9 shows its time; BUILD is logged per wave and per slice; `log` closes every scout at EXPLORE and the round's reviewers at REVIEW, and warns when the logged stage is not the current one; `agent start` refuses a label or output with an unfilled part (`scout-`, `explore/.md`).
- Smaller: reviewers read with `git show`/`diff`/`grep` and run at most one test file, never a suite or a new worktree; QA makes worktrees only under `git.worktree_root`; the integrator reuses its `-int` worktree and skips the bootstrap unless a lockfile changed; work-order and repro branches default to `tempo/{name}-wo-{nn}` (`{name}` = the task branch without its type word), and prune matches both the new and old names. `/tempo:init` offers to raise `BASH_MAX_TIMEOUT_MS` when one command needs more than 10 minutes.

### Unit tests per change, full runs when chosen (0.16.0)

On 2026-10-29, after 0.15.0, five tasks ran at once and Integrate took 45 to 96 minutes against 6 to 70 of Build. Integrate had logged 67 rounds with no failure across both projects, and the Chrome target no real catch in its kept reports, while review failed 28 of 86 rounds. Subagent commands were still moved to the background at 3 minutes, a harness cap that no `timeout` lifts, so agents kept polling. AV-6004 showed the other cost: review rounds, not tests. Report: https://claude.ai/artifact/XEVu3g95UqrL9CwpZGbJCB. 0.16.0:

- Full bars at a chosen point. `gates.full_bars: on_demand` (the default): Integrate runs NARROW bars, the touched packages' tests, build and lint. The full suite runs once, at the final integrate (`bars --final`; a fix round after it when it has not run yet), for a critical change or a change to `gates.full_paths` (lockfiles, toolchain pins), and on the new `/tempo:verify`. The PR body says when it did not run. `<cfg> bars` decides. `full_bars: integrate` restores the old behaviour. `full_bars: verify` (0.23.0) never runs it inside a task: see 0.23.0 below.
- Targets take `run: routine|critical`; an advisory target defaults to critical, so a routine task starts no Chrome and no base comparison.
- `tempo_run.py` runs the command in a detached worker. Each call blocks up to 110 seconds; a longer run returns `RUNNING` with an ID for `tempo_run.py wait`.
- QA no longer runs the full suite: it cites the head Integrate proved. That covers regression only; criteria are proven live (0.29.0).
- Heavy slots default to CPUs / 4. `worktree.setup` and the new `worktree.teardown` take `{worktree}`, for a per-task test database.
- Split tasks: each slice gets the order check and the correctness lens; the other lenses run once on the parent.
- Pattern tasks (triage-rubric §3.9): an M feature that copies a sibling skips the order check, reviews at QUICK depth. QA still checks every criterion at its inferred depth (triage-rubric 3.11).
- State: workspace tasks log the children's time as REPOS, so JOINT-QA holds only QA.

### Teardown (0.17.0)

On 2026-10-30 Jorge's Mac reached 11.4 of 12.3 GB swap and a load of 48. The memory sat in orphans of coding sessions: a headless Android emulator a TEMPO QA agent started with nohup (8.3 GB, 17 h), five Java services (3 GB), two `nest --watch` (1.9 GB, 42 h), and `tail -f /dev/null` keep-alives whose worktree was gone. `qa.md` already said to stop what it started, and nothing enforced it. 0.17.0 adds the teardown described above: marks on every process TEMPO starts, a `procs.json` ledger with stop commands, teardown run by `tempo_state.py` at every wait and every end (DONE, FAILED, the new ABORTED), a SessionEnd hook, per-run leftover cleanup in `tempo_run.py`, the `guard_spawn.py` hook, and `/tempo:sweep`. Orchestrator section 10.

### Parallel task ids (0.17.1)

On 2026-11-02 Jorge started two tasks at once in one project and both took `T-001`: the orchestrator picked "the next free number" by looking at `.tempo/` and made the folder itself, so both runs saw the same number free. `tempo_state.py claim .tempo` now reserves the folder with an atomic mkdir and prints the id, moving on to the next number when another session got there first; numbering continues after the highest `T-NNN` prefix, so slices and worktree folders keep their ids reserved. `claim --id <ticket>` reserves a ticket folder and exits 3 when it exists. Workspace children claim their repo folder the same way. Existing `.tempo/` folders need no change. `tempo_procs.register` writes its files atomically, which kept 30 parallel claims from crashing it.

### Question lines (0.17.2)

On 2026-11-02 a card in the TEMPO app blocked on a decision, and Jorge had to type his choice out by hand even though TEMPO had offered options. Every question for Jorge is now one line in a fixed form (document-standard §2.4): `- <id>: <question> Options: (a) ... (b) .... Recommended: <letter>, because <reason>.`, or `NEEDS-JORGE` instead of a recommendation. The Task Card §6, spec and plan decisions, and the builder's report §6 and PREFLIGHT questions all use it, so the app can show each option as a button. "(c) other" is no longer listed; Jorge can always answer in his own words.

### The TEMPO app over MCP (0.18.0; removed in 0.21.0)

The plugin now brings the TEMPO platform app's MCP server, `tempo-app`, so a Claude Code session can read boards and cards, see what needs Jorge, create cards and answer a blocked card's questions (app 0.7.0 or later). Set two environment variables where Claude Code starts, then restart it:

- `TEMPO_APP_TOKEN`: a token from the app's **Settings, API tokens**.
- `TEMPO_APP_URL` (optional): the app's address without `/mcp`, default `http://127.0.0.1:4310`; use the Tailscale `https://<mac>.<tailnet>.ts.net` address from another machine.

The server is a small bridge (`mcp/tempo_app_bridge.py`, python3) that passes messages to the app. Without a token, or when the app does not answer when Claude Code starts, it starts with no tools, so nothing shows as an error and the rest of the plugin works as before (0.18.1; 0.18.0 errored when the token was missing).

### Report a TEMPO problem from a run (0.19.0)

When TEMPO does something it should not mid-run, `/tempo:report <what went wrong>` files an issue on this repo (the `repository` in `plugin.json`, or `$TEMPO_REPORT_REPO`) labelled `tempo` and `bug`. With no words it takes the latest misstep in the session. The issue holds what happened with quoted lines, what was expected, the command, agent or skill section that governs it, the impact, a guessed fix, and the context `tempo_report.py context` collects. This repo is public, so the report describes TEMPO, never the project: the context is safe by default (plugin version, OS, python, the task's local id, flow, lane, stage and status, an artifact count; paths as `<repo>`, `<home>`, `<plugin>`; no machine name, branch, commit subject, `state.md`, artifact names or transcript path), and `--full-context` is for a private target repo only. Quotes are redacted to placeholders. `file` checks the target's visibility and, on a public one, blocks a body with an absolute path, email, ticket key (the project's `ticket_pattern`) or remote org, repo or host name (checked again after the snapshot line is added; `~/.cache/tempo/reports/` itself, with a configured pattern only TEMPO's tags pass; with the default shape `#N` and names like `UTF-8` pass), and asks for your confirmation of the final title and body before filing (`--no-review` skips it). The task folder's documents are copied to `~/.cache/tempo/reports/<stamp>/` so the evidence, and the project-specific part of it, outlives `/tempo:cleanup` without being published. It files with `gh issue create`; when gh is missing, signed out or fails, it saves the body and prints a prefilled new-issue link. `--dry-run` shows the body without filing. Reporting is not a gate: the task carries on.

### Fresh base before every run (0.20.0)

On 2026-11-03 a `/tempo:plan --auto` in xipp (AV-5703) scouted and planned on the local `develop`, which sat at a commit from 2026-10-29, 51 commits behind `origin/develop`; 18 of the files the plan relied on had changed. Nothing fetched before Explore (the only fetch was the base-drift check at Integrate), so the plan was thrown away. 0.20.0:
- New `skills/orchestrator/scripts/tempo_base.py sync --repo R --branch B`: fetches the base from its remote and fast-forwards the local branch (moves the ref, or `merge --ff-only` in the worktree that has it checked out). It never resets, rebases, stashes, merges or pushes. It stops with the reason when the fetch fails, the local base has unpushed commits (ahead or diverged), or the checkout cannot fast-forward. A repo with no remote uses its local branch.
- Orchestrator 1.3.0: every run syncs the base before triage and before claiming a task folder; a STOP ends the run there, on autopilot too, and Jorge is told what to do. The recorded base commit is the synced head. Workspace tasks sync every repo first (6.1.1), report every STOP at once, and write `bases.txt` for the scouts; each child syncs again when it starts (6.6.4).
- When the repo's checkout is not the base head (another branch checked out), scouts, the investigator and the architect read a detached base worktree instead of the checkout (1.3.0.3). Jorge's checkout is never switched.
- `/tempo:resume` syncs before continuing and records a new base for a task that has not reached BUILD; resume-to-build (3.14) and `/tempo:verify` on the base branch sync too.
- `--offline` on `/tempo:plan`, `/tempo:feature` and `/tempo:bug` skips the fetch on purpose.

### No app MCP, no rm guard (0.21.0)

- The `tempo-app` MCP server (`.mcp.json`, `mcp/tempo_app_bridge.py`) is gone: the TEMPO app's board no longer exists, and TEMPO runs from the plugin's commands and skills only. `TEMPO_APP_TOKEN` and `TEMPO_APP_URL` are no longer read.
- The `guard_rm.py` hook is gone. It refused deletes runs needed far more often than it caught a delete that mattered, and no stray delete was ever unrecoverable. Builders still delete only what they made (`agents/builder.md`). The push and spawn guards stay.

### Dashboard, cancelling a run, no kill by name (0.22.0)

- New `/tempo:dash` and `tempo_dash.py`: the local page described under Dashboard. `tempo_state.py` and `tempo_run.py` append to `<task>/events.jsonl`, which gives the page finished agents and runs with times to the second. `state.json` and `state.md` are written through a temp file and a rename.
- New `tempo_run.py stop <ID>`: ends one run, its worker and the command's process group, and nothing else. Until now a run could not be cancelled.
- `guard_spawn.py` refuses `pkill` and `killall` in a TEMPO session and names `stop` instead. On 2026-11-11, with four tasks running on one Mac, a builder ran `pkill -f flutter_tester` to cancel its own test run; two seconds later the commands of three other tasks' agents ended with exit 137 and their sessions stopped. The link is not proven, but a kill by name on a shared machine is wrong either way. `kill <pid>` stays allowed, and `TEMPO_ALLOW_KILL=1` in the command lets one through when Jorge asks for it.
- `guard_spawn.py` refuses, in a TEMPO session, an `rm` whose path holds a shell variable not written as `${NAME:?}` (`F=...; rm -f $F/*.pdf`, also inside `bash -c '...'`). Claude Code stops such a command with a "possibly-empty variable path" permission prompt that goes to Jorge, and on 2026-11-30 one QA run stopped on it several times (#132). The hook answers first, and its reason tells the agent to write `"${F:?}"` or the literal path, so the agent rewrites the command and carries on. It follows the shapes Claude Code's own check reaches (keywords like `do`/`then`, `VAR=x`, wrappers such as `sudo`, `env`, `xargs`, `/bin/rm`, `rmdir`, `find -exec rm`, `sh -c`) and skips what it skips (heredoc bodies, quoted text, redirects, single-quoted words). `TEMPO_ALLOW_RM=1` in the command lets one through when Jorge asks for it.
- Tests for all of it: `python3 -m unittest discover -s tests -v`.

### Test load and safety (0.23.0)

A read of two story runs (POD-11 and POD-12, many subtasks at once on one Mac) showed test time lost with no stage at fault. The main session had written `--heavy` as the generic run line in 151 of 619 prompts, so one-minute runs queued behind whole suites: 175 to 414 minutes on POD-12. The QA counter was 0 in 62 of 65 tasks that had a QA report, because nothing bumped it. 0.23.0 changes no default and no stage:

- The script decides the heavy slot. With `--task` and a config it can read, `tempo_run.py` gives a slot to the whole test command and to a target's whole command (also when it is one `&&` part of a longer line, or behind `fvm`), and never to test-one with test files, typecheck or lint, whatever the flag says. From #143, test-one or a target's scoped line with no test file (a whole test folder) takes a slot too. For anything else (a target's scoped line, an app build, an unknown command) the caller's `--heavy` decides, as before. A whole suite spelled differently from the config is not recognised.
- `gates.full_bars: verify`, opt-in: the whole suite never runs inside a task, critical or not. `<cfg> bars` prints `BARS: NARROW` and, when the suite was owed, a second line `DEFERRED: critical change` or `DEFERRED: gates.full_paths matches ...`. The orchestrator then calls `<cfg> targets --scoped-only`, which prints scoped runs only, and `name<TAB># DEFERRED whole suite` for a target that has none. The PR body says the full suite was not run. It is meant for a story checkout, where the suite runs once on the story branch; a regression of a critical subtask is then found there, not in the task. The default stays `on_demand`: a lone critical task keeps its one full run at its final integrate. A config that names `verify` fails `check` on an older plugin, so keep it out of a tracked config until every machine is updated.
- A killed run says so. Exit 137 or 143, or a worker that died, puts `KILLED: signal <n>. Stopped from outside, not a test failure. Run it again once.` first in the summary. Builder, integrator and QA run the command again once and report BLOCKED when it is killed again. Every run that ends appends a `run-end` line to `events.jsonl`: exit, seconds, slot wait, load, killed, leftovers.
- Owner. `tempo_procs.py` takes the nearest Claude ancestor as the owning session and reads `TEMPO_OWNER` only when there is none (a detached worker), so a session started under a marked process owns what it starts. A session's end marks as stopped only the ledger rows that session owns.
- State. `tempo_state.py` holds a lock on `<task>/.state.lock` from its read to its write and releases it before a teardown. `log` of `qa-rN.md` raises the QA counter to N, and on a FAIL at or past the limit prints `LIMIT: qa rounds N of L; raise LOOP-LIMIT` (exit 0). `set --pr` logs SHIP when the last log entry is not SHIP. DONE clears the next action unless `--next` comes with it. `state.json` keeps its shape: a task folder from 0.21.0 works as it is.
- Tests: `tests/test_state.py`, `test_config.py`, `test_procs.py`, and more cases in `test_run.py`.

### Native Windows (0.24.0)

The state, run and process scripts imported `fcntl` and called `killpg`, `/proc` and `ps`, so on native Windows a task stopped before Triage. The platform calls now sit in `tempo_os.py`; macOS and Linux keep the same calls as before.

- Locks: `msvcrt` byte locks on Windows, placed past the text so a slot file still says who holds it.
- Processes: commands start in their own process group with no console window, and leave Claude Code's job object where the job allows that. Bash commands go through Git Bash (`CLAUDE_CODE_GIT_BASH_PATH`, or the `bash.exe` next to `git`), not the WSL launcher. The process table comes from PowerShell (`Get-CimInstance Win32_Process`). Each process TEMPO starts gets its own named job object, which its descendants join, so stopping one runs `taskkill /T /F` on its tree and then ends its job: Git Bash's fork and exec leave children whose parent PID is gone, which the tree walk alone misses.
- Limits on Windows: no process exposes its environment, so nothing carries the task mark. Teardown, `stop` and the session's end find a service by its ledger PID and a run by its worker PID, and stop the whole tree and its job. A program started through an app execution alias (a Store or install-manager `python.exe`) leaves the job; it is still stopped while its parent lives, but not once its parent has exited. `/tempo:sweep` lists no LEFTOVER there, only SUSPECT orphans.
- Every text file the scripts read or write is UTF-8, whatever the code page, and so is every script's and hook's stdin and stdout.
- Paths the scripts print for an agent to paste back (run `ID:`, `LOG:`, `DIR:`, `STATE:`, the hook's suggested lines) use forward slashes, which Git Bash keeps.
- Checked on a Windows machine with the handoff in PR #11, and the unit suite runs there (FIFO and `pgrep` tests skip). `tests/test_os.py` checks the lock, the liveness probe, the Git Bash lookup and the Windows table parser on any machine, and the job kill on Windows.

### Update check (0.24.1)

- A SessionStart hook, `hooks/check_update.py`, compares the installed version with `plugin.json` on GitHub main. When main is newer it shows `claude plugin marketplace update jorgelrj-skills && claude plugin update tempo@jorgelrj-skills`. It gives up silently after 2 seconds, offline, or on any error.

### Several trackers and ticket sync (0.25.0)

- `task.trackers` lists every tracker a project takes tickets from (GitHub issues and Jira in one repo, for example), each with its own `ticket_pattern`. The ticket the request names first picks the tracker and becomes the task ID. The older `task.tracker` and `task.ticket_pattern` still work as a list of one; `check` fails a file that sets both forms.
- Opt-in `sync:` per tracker. `assign: true` and `start: <status>` assign the ticket to the signed-in account (`me` / `@me`, which is Jorge's by design: he owns the work, not the agents) and move it when the task starts building (after setup in a full run, or when a planned task is approved for build); `pr: <status>` moves it when the PR opens. Jira goes through atlassian-multi's `atl.py`, found in the plugin cache (a ticket body is read with `tempo_config.py ticket <KEY>`, which needs no `atl` on PATH and prints `TICKET-READ: FAILED` instead of skipping quietly); GitHub uses `gh issue edit` and the Status field of the Projects board in `project: <owner>/<number>` (gh needs the `project` scope). A tracker that refuses prints a `WARN:` and the task goes on. Child and slice tasks never sync; their parent does. Config skill 2.5.2 and 2.5.3, orchestrator 1.6 and 1.10.
- `tempo_config.py ticket` and `sync` do the work. `tests/test_config.py` covers the pick, the lint and the opt-out paths.

### Faster test step (0.26.0)

From the 2026-11-17 audit of pod1um runs (Mac and two Windows machines). Each touched package's whole test folder still runs once at the last integrate; a test-only fix round after it re-runs only the files it touched.

- **Scoped platform target once per task.** A target with `run: final` prints only with `targets --final`, which the orchestrator passes at the integrate after the last wave. Builders never run target lines; QA launches the app itself through `tempo_procs.py start` (0.29.0).
- **`tests.always` and `tests.slow`.**
  - `bars` prints `ALWAYS:` lines: guard tests that every narrow integrate runs, whatever packages the diff touches.
  - `bars` also prints `SLOW:` lines for slow test files the diff hits. Builders, WAVE integrates and QA run those files by `--plain-name` group. They run whole once, in the last integrate's package run.
- **Narrower integrates.**
  - WAVE integrates run the work orders' §5 tests, the mirror tests and the ALWAYS files, never a whole folder.
  - LAST (and a FIX that touches production code) runs each touched package's whole folder and `build`.
  - A test-only FIX runs those files and the package's typecheck.
- **Check roles.** Builders and WAVE integrates run `commands.typecheck` (one package, plus the packages that depend on a touched shared module). LAST, FULL and `/tempo:verify` run `build`.
- **QA reuses clean runs.** `tempo_run.py` prints `TREE: <sha> clean|dirty` and records `head` and `clean` in `run-end`. QA cites an integrator run for §Regression only, never as criterion evidence (0.29.0), and only on the same clean head, and only one that passed. FULL, critical, verify, screenshot, docker-backed and golden runs are always re-run.
- **Critical belongs to the Task Card.** Under `gates.full_bars: verify`, `targets` prints no whole suite except with `--verify`, which only `/tempo:verify` passes. `tempo_state.py set --critical on` or `off` once the task has left TRIAGE needs `--gate '<Jorge's answer>'`, and the orchestrator never turns it off on its own. The architect replies `CRITICAL?:` instead of handing the call on.
- **Stalls and duplicates.**
  - `tempo_state.py watch --file F --agent ID` runs in the background beside each agent. It prints `STALL:` when nothing moves and no test runs, and `DONE:` when the agent finishes. `guard_spawn.py` allows it.
  - `tempo_config.py dupes` lists open PRs and live branches of the same ticket at claim time, before each integrate and before the first push. On a hit it stops and asks.
- **Run safety.**
  - `tempo_run.py` gives every run a default `--timeout` of 3 h.
  - The FAILURES hint prints only on a non-zero exit.
  - `tempo_run.py --task DIR status` lists the task's runs.
  - `check` warns when the repo path has a space, since melos splits it on Windows.
- **Sizing.** Locale and generated files don't count toward size. A lane-M task gets 1 or 2 work orders by default.
- **Not in this version:** the HIGH-only `fix_severity` (it needs the final read), a cache of passed runs, and a cap on concurrent runs (measure first).
- **Upgrade order.** A config that uses `tests:` or `run: final` fails `check` on 0.25 and older, so update every machine before such a config lands.
### Sweep before each run (0.26.1)

From PD-47 in pod1um: Flutter runs in a task worktree leave plugin sources under `build/ios/SourcePackages/` and an untracked `ios/Podfile`. The next run's pub resolution and `dart format` pick them up and fail, and every prompt had to tell agents to clear them by hand.

- **`worktree.before_run`.** `tempo_run.py` runs these commands at the root of a linked worktree before each command it runs, and before it records `TREE`. They never run in the main checkout or outside git. When it cannot resolve the config, it says so in one `CONFIG: not resolved` line and runs the command without them.
- A step that fails prints `BEFORE RUN: exit <n>: <step>` in the summary. The command runs anyway.
- **Upgrade order.** A config that sets `worktree.before_run` fails `check` on 0.26.0 and older, so update every machine first.

### Worktree links stay out of commits (0.30.3)

`worktree.link: [node_modules]` puts a symlink in each worktree, and the common `.gitignore` line `node_modules/` matches only a folder. On tempo-bench (TB-2 and a `/tempo:feature` run) a builder's `git add -A` committed the link, and it had to be removed and the report rewritten. From 0.30.3:

- **Setup.** `<cfg> setup` first adds every `worktree.link` and `worktree.copy` path to the repo's `info/exclude`, anchored and without a slash, so `git add -A` in any worktree skips them whatever `.gitignore` says.
- **Builders and the integrator.** They stage by path, never `git add -A`, `git add .` or `git commit -a`, and check the staged list and the merged diff for keep-out paths. The orchestrator's scope check sends such a path back to the builder to drop, not to the architect.
- **Check.** `tempo_config.py check` warns when a `worktree.link` path is ignored only as a folder (`node_modules/`) or not at all, and suggests the form without the slash. It also warns when the main checkout has no such path, so setup has nothing to link.
- **Links that resolve (#97).** Under Git Bash, `ln -s` copies or leaves a broken or self-pointing link unless Windows allows symlinks, and nothing checked: a worktree's `.fvm` pointed at itself and `melos run analyze` found no SDK. Each link step now checks that the path resolves to the main checkout's. On Windows (`uname` MINGW, MSYS or CYGWIN) it asks for a native symlink, then falls back to a directory junction (`cmd //c mklink //J`: MSYS would turn a bare `/J` into a path), then to a copy with a WARN that carries mklink's reason. A fallback copy is listed in the worktree's git dir (`tempo-copies`), so a rerun replaces it: it tries the link again and copies afresh only if that still fails, so the copy never goes stale. A result that still does not resolve prints `ERROR: worktree.link: ...` and the setup lines exit 1, on any OS. A leftover link from an earlier run (broken, self-pointing, stale) is replaced; any other real folder or file at the path is left alone with a WARN, never linked into.
- **Copies refresh, paths use forward slashes (#106).** Rerunning setup used to nest a `worktree.copy` folder inside its earlier copy (`cp -R src dst` onto an existing folder); it now copies the folder's contents into it and overwrites a file. On native Windows the setup and teardown lines printed `C:\...` paths into a bash script; they now print `C:/...`, which Git Bash reads in every tool.
- **Init.** `/tempo:init` makes link ignores symlink-safe and says to exclude `.tempo/**` from a test runner that walks the repo (vitest, jest, pytest), since worktrees live under `.tempo/worktrees/`.

### A Done-when step is never dropped (0.30.2)

On TP-62 the Done-when said a table is "posted on #92". Triage assumed posting was outside the sandbox and made the output a file for Jorge to post, the work order's OUT said "Nothing is posted to GitHub", and QA passed the card with the step "left to the owner". `gh` worked in the sandbox all along. From 0.30.2:

- **Triage.** The Task Card lists each Done-when step as `DW-n` (§4), outside actions included. No assumption drops, shrinks or reassigns one. A step triage thinks it cannot do is checked read-only first (`gh auth status`, `gh issue view`); if it still cannot, Outcome is not PRESENT and Jorge gets a NEEDS-JORGE question (rubric 2.10).
- **Architect.** Every `DW-n` maps to a criterion or a named later stage (Ship) in a Done-when map; an outside action is a criterion with its own Live line. Out of scope and an order's OUT never remove a step.
- **QA.** The report walks every `DW-n`. A step nobody did is FAIL; "left to the owner" is never a PASS.
- **Checker.** `check_doc.py` rule DONEWHEN fails a QA report that skips a Task Card step, passes one with no passing `By: AC-n`, or hands one to Jorge or the owner.
- The Done gate on the board is app-side (jorgelrj/TEMPO#107).

### Findings say whether a MEDIUM blocks (0.30.1)

The board's review bar (`blocking-medium`, the default) sends a card back for a MEDIUM only when the findings say `Blocking: yes` with a `Failure scenario:`. The verifier never wrote either, so on the board a confirmed MEDIUM that broke a Done-when line passed as "Review passed. Risk low." (tempo-bench TB-2, TB-3), while the terminal flow sent it back. From 0.30.1:

- **Verifier.** Every confirmed finding has a `Failure scenario:` and a `Blocking:` line. HIGH is yes, LOW is no. A MEDIUM is yes when it breaks an acceptance criterion or Done-when line (`Breaks: AC-n`), or is a correctness or security defect in a changed line (`Breaks: CODE`), and says why it can't wait. Any other MEDIUM is no and becomes a follow-up on the board. The terminal flow still sends every MEDIUM back, except a `Blocking: no` DOCS MEDIUM, which the docs sweep fixes (0.42.0).
- **Checker.** `check_doc.py` rule BLOCKING fails a confirmed MEDIUM without a real failure scenario or a `Blocking: yes|no` line, and a `Blocking: yes` without `Breaks:` and `Can't wait:`.

### Pushed task branches are rebased, not merged (0.30.0)

When a PR conflicted with its base, CI-WAIT's integrator UPDATE merged the base into the task branch, so PRs carried base merges and Jorge rebased them by hand. The task branch is a working branch built to land on the base, so 0.30.0 takes the base only by rebase:

- **UPDATE rebases.** Mode UPDATE rebases the task branch onto `origin/<base>` with REBASE's rules (mechanical conflicts only, generated files regenerated, typecheck, reset to the old head on any failure). REBASE no longer skips a pushed branch.
- **Lease push.** After the PR is open, every push of the task branch is `git push --force-with-lease=<branch>:<PR headRefOid>`. A rejected lease (someone else pushed) raises CI-STUCK. No other force-push is allowed, and a pushed branch is still never folded.

### QA proves it live (0.29.0)

The last three pod1um QA reports (PD-154, PD-156, PD-1603: 64 criteria) passed every criterion by Method TEST. None started the API, opened the web app or ran a phone build, and none saved a screenshot. 0.29.0 makes QA use the product as its user would:

- **Live criteria.** Each Spec criterion carries a `Live:` line: the surface (API, WEB, ANDROID, IOS, CLI), setup, steps, what to expect and the evidence file. QA depth is inferred per criterion (triage-rubric 3.11): a new feature, changed logic, a new screen or flow is LIVE; a cosmetic change, an added response field, a refactor or a config value reads `Live: NONE (<class>: <why>)` and passes on the test that asserts it. Unsure is LIVE. A task whose criteria are all TEST starts no app.
- **QA runs the app.** QA (now Opus in every lane) starts the surfaces `tempo_config.py qa` prints through `tempo_procs.py start`, then checks each criterion by curl, headless Playwright, or an emulator or simulator, and saves the evidence under `qa/`. A PASS cites that file; the checker refuses one that does not. Tests are supporting evidence only.
- **Designs are compared.** A design or prototype the ticket names is saved into `design/` before Triage. A criterion that changes a screen names its frame, and QA compares the app with it side by side (DESIGN, DESIGN-FLOW). An unreachable frame is BLOCKED with MISSING-SOURCE, never a stand-in.
- **Shortcuts reverted.** No `CI` criteria, no S-lane QA skip, no pattern-task skip, no citing integrator runs as proof of a LIVE criterion, no Sonnet QA. A BLOCKED criterion stops the PR. Fix rounds and CI rounds re-check the touched criteria at their depth, plus a smoke pass of the other LIVE criteria and the tests of the `Live: NONE` ones, before the push.
- **Config.** A `qa:` block (surfaces, accounts, seed) in the repo or workspace config; `/tempo:init` detects it.

### Merged task branches are deleted (0.28.1)

A squash-merged PR left its local task branch behind (`[origin/...: gone]`), because no ancestry check can see a squash.

- **`tempo_branches.py shipped`.** Deletes the task branch with `-D` only when `gh` reports its PR MERGED with this branch as head, the local tip equals the PR's `headRefOid`, every remote copy is gone or at that commit, and no worktree has it checked out. It works for squash, rebase and merge commits.
- **CI-WAIT runs it on MERGED**, after `git fetch --prune origin` and the work-branch prune. A KEPT line that names commits not in the PR is reported; that work did not ship.
- **`sweep` and `/tempo:cleanup` run it** for every DONE task with a `pr`, so leftovers from earlier runs clear in one pass.

### Local proof before CI (0.28.0)

CI-WAIT on a real repo spent most of its CI minutes on reds a laptop run would have caught, and re-ran deterministic failures it could not read.

- **LAST runs whole packages under `full_bars: ci`.** The final integrate, and a fix integrate that touches production code, run each touched package's whole unit-test folder, plus the LAST commands a project's standing decisions add (a server's whole unit suite and its touched int and end-to-end specs). Routine waves stay LOCAL. The build and platform targets stay in CI.
- **`collect` reads a self-cancelled job.** A fail-fast step that cancels its own run leaves the failing job `cancelled`, and `--log-failed` prints nothing. `collect` now reads the job's steps and keeps the failed step's log. Jobs cancelled with no failed step of their own count under a new `CANCELLED: <n>` field, not NO-EVIDENCE, unless nothing in the round failed on its own.
- **CI-WAIT reproduces before it pushes.** Each failing test from the round runs locally first. A test that fails locally is a finding; one that passes twice locally, outside the diff, is a flake candidate: when it is the round's only red, the run's failed and cancelled jobs are re-run once (`gh run rerun --failed`, which counts as a round), and red again makes it a finding. Format, analyze, lint, typecheck and compile failures are never re-run. The fix push waits until the round's failing tests pass locally, and a round's fixes and any base merge go in one push.

### CI tier and CI-WAIT (0.27.0)

For a repo whose PR checks run the suites and an AI review, so a weak laptop runs only what proves the change. Every key is opt-in; a config without them runs as 0.26.0 did.

- **Light local tier, `gates.full_bars: ci`.** `bars` prints `BARS: LOCAL` and `DEFERRED: ci`. Every integrate runs the touched tests and their mirrors, the ALWAYS files, one typecheck of the touched packages and lint (from 0.28.0 the final integrate adds each touched package's whole unit folder): no build, no platform target, no baseline compare. The architect writes tests only CI can run as `CI` lines that builders and the integrator never run locally; from 0.29.0 QA still proves those criteria live, or marks them BLOCKED. QA runs a `CI` line's test when it proves a `Live: NONE` criterion, and checks the criterion live when this machine cannot.
- **`commands.test_local`.** The test-one command for that tier, with the same placeholders, pointed at a runner that skips what only CI runs. Under `ci`, `cmd test_one` prints it.
- **`targets[].run: ci`.** A target only CI runs; it never prints here, `/tempo:verify` included. Under `full_bars: ci` every other target prints `# DEFERRED to CI`, and `/tempo:verify` still runs those.
- **The machine file, `.tempo/config.local.yaml`.** Merged last, kept out of git, and read from the main checkout by a linked worktree that has none. A slow laptop sets `limits.max_parallel_builders: 1` and a `-j 2` in its own `commands.test_one`, or in `commands.test_local` under `full_bars: ci`.
- **CI-WAIT, `limits.ci_rounds` above 0.** After SHIP the task does not end. `tempo_ci.py watch` (a background command the spawn guard allows by name) waits on `gh pr checks` and the PR state, up to an hour per call. `pr.required_checks` names checks that report late (a commit status posted when its run ends), which count as pending until they appear (the watcher warns when every other check has finished and one never appeared, usually a misspelled name); a window in which every `gh` call failed ends in `ERROR:` and CI-STUCK. On a red check, `tempo_ci.py collect` writes the failed jobs' log tails and the CRITICAL and HIGH findings of the `ai-review` artifact. These become `findings-ci-N.md`, which goes through the usual fix routing as plain commits, one CI round each, up to `ci_rounds`. A red check with no evidence is re-run once. A conflict with the base is merged in (integrator UPDATE), never rebased. Worktrees stay until `gh` reports the PR merged; then teardown, prune and DONE. Past the limit, or when the PR cannot move without a person, TEMPO raises CI-STUCK. TEMPO still never merges.
- **Required approvals.** At SHIP, `tempo_ci.py approvals` reads the base branch's rulesets and classic protection with `gh api`. When it requires approving reviews, the CI-WAIT progress line and the GATE-PR message say the PR waits on Jorge's approval: TEMPO's reviewers never approve on GitHub.
- **Tracker sync `merged`.** Moves the ticket when CI-WAIT sees the merge. Leave it unset when the repo's CI moves the ticket.
- **State and dashboard.** `tempo_state.py` knows the stage CI-WAIT, `init`/`set --ci-limit` and `bump ci`; the dashboard shows CI-WAIT under Ship. `/tempo:resume` on a CI-WAIT task starts the watcher again (a workspace parent: each ready child's, resume 4.2.1), and `ci-limit <N>` raises the limit.
- **Upgrade order.** A config that uses any of these keys fails `check` on 0.26 and older, so update every machine before such a config lands.

## How it runs inside Claude Code

- The main session is the orchestrator. Subagents cannot start other subagents, so the orchestrator starts every agent, including the parallel scouts, builders and reviewers.
- A run that stops for Jorge says so in a fixed shape. Every question is its own message whose first line is `TEMPO WAITING: <task-id> <stage> <file>`, the line `tempo_state.py wait` prints; it is asked with AskUserQuestion too when the session has it, and pushed as a notification when one is available. A progress line never holds a question. A watcher can match that line in the session, poll `state.json` (`status: WAITING-ON-JORGE`, `waiting: <file>`), or poll the dashboard's `/api/tasks`. `tempo_state.py wait <dir>` with no file prints the line again for a reminder.
- Judges never edit, and in a TEMPO session a hook holds them to it: `guard_write.py` refuses a Write or Edit by the reviewer outside `.tempo/<task-id>/review/`, the verifier outside `findings*`, QA outside `qa*` (its `qa/` folder and reports), and any by the scout. Their rules said so before; only the scout lacked the tool. The table is `ALLOWED` in the hook. The builders, the architect, the other agents and the main session are not limited, and a file a judge writes through Bash is not caught.
- Each builder gets its own git worktree at `.tempo/worktrees/<task-id>-wo-NN` on the work-order branch (default `tempo/{name}-wo-{nn}`, `tempo/AV-1-wo-01` for `feat/AV-1`, local only), prepared by the config's `worktree:` steps. The integrator merges them into the task branch (`git.branch`, default `{type}/{ticket}` or the repo's own convention), which becomes the PR branch and is the only branch pushed.
- Models are set per agent in the frontmatter (`opus` for architect, investigator, reproducer, reviewer, verifier; `opus` for qa in every lane; `sonnet` for the rest). The orchestrator passes `sonnet` only where it names an override (orchestrator §5.8): the architect in S and M (SPEC in M, HANDOFF in S and M), the correctness and spec reviewers in S and M on diffs of 150 lines or fewer, the ORDER reviewer (M and L), and the verifier in any lane on 3 candidates or fewer with none HIGH, on an all-LOW round, and in mode AUDIT. Everything else keeps its frontmatter model: the investigator, reproducer, security reviewer and QA stay on Opus.

## How review converges

- Explore reads how called services behave on repeats, timeouts and failures (scout lens CONSUMED-BEHAVIOUR), not just their DTOs.
- For retries, callbacks, scheduled jobs and idempotency keys, the spec has a §8 State model: every state and event pair with its result. The spec pre-check fails a missing pair.
- Every fix starts with an interaction check in the spec: each criterion that reads the same state is re-checked and gets a regression test.
- The verifier tags findings INTRODUCED BY the last fix. Two such rounds in a row in one area raise FIX-CHAIN, which recommends re-specifying that area, not another patch.
- A small fix (`limits.narrow_fix_lines`) gets a NARROW round: correctness plus the lenses that raised findings, on the fix diff only.
- Past `limits.review_rounds` Jorge may grant `limits.review_extensions` more rounds. After that, open findings ship as known risks, at every gate. Only `/tempo:resume <task-id> review-limit <N>` reopens review. A HIGH known risk opens the PR as draft, skips CI-WAIT and waits on Jorge, on autopilot too. The hard stop ends only the fix loop: only a PASS integration reaches QA and the PR, and an integrate that fails at or past the round limit stops for Jorge, on autopilot too, with no ship option. An integrate that fails inside a CI-WAIT round counts as a CI round instead and stops with CI-STUCK past `limits.ci_rounds`. `bump review --hold` (an integrate FAIL, findings after the PR) and a LOOP-LIMIT keep the round's count in the state, so the round itself never counts twice. A session that dies after a review bump and before the reviewers start does not count the round again on resume (`REUSED:`), and `log --to --next` writes a stage's result and the next step at once.

## Things to tune after the first test runs

- Size thresholds in `skills/triage-rubric/SKILL.md` §3.
- Loop limits, review extensions, the narrow-round size and parallel builder count in `limits:` of the repo or workspace config.
- Dropping the readback pass (0.6.0): T-007 had no misreadings; its stops were scope-list gaps, which 0.7.0 addresses at Handoff.
- The split thresholds (`limits.split_orders`, `limits.split_criteria`) and `limits.spec_slice_kb`, after the first split runs.
- Whether the order check (0.8.0) pays for its time; turn it off with `limits.order_check: false`.
- Whether scoped targets (0.10.0) miss failures a whole-suite run would catch; compare once a base is green and `advisory` is dropped.
- The fix-of-fix threshold (2 introduced findings in one round) and how often verifiers tag STATE.
- How often FOLD is skipped for a conflict; fixups that touch the same lines as a later commit cannot squash cleanly.
- Stage log minutes for parallel builders: each log starts the next stage clock, so read per-order minutes in state §5 for build time. An order issued for PREFLIGHT starts its clock early.
- PLAN-ONLY together with a split (plan.md slices per group of orders) has not run yet.
- Whether MISSING-SOURCE (0.13.0) stops for things Jorge would rather TEMPO stand in for, and whether the `decide` text check refuses real decisions; both show in the run's esc files and stderr.
- Whether slugs (0.11.0) read well as branch names, and whether outward text still names a local id; `git log --all | grep -E 'T-[0-9]+'` finds leftovers.

### No bars for a doc-only change (0.31.0)

The first real run of the TEMPO app took a one-line wording change in `docs/*.md` through Work. The integrator spent 5 minutes on the repo's whole `build` and `lint` commands for a diff that touched no code, because `bars` printed `BARS: NARROW` for any routine change. From 0.31.0:

- **`BARS: NONE`.** `<cfg> bars --paths` prints `BARS: NONE  WHY: no code paths (docs only)`, and no `ALWAYS:` or `SLOW:` line, when every path is Markdown, a `.rst`, `.txt` or `.adoc` file under `docs/`, an image or `LICENSE`, and none matches `gates.full_paths`. It wins over every `gates.full_bars` value and `--critical`. A new key, `gates.no_code_paths`, adds globs to that set. Any other file under `docs/` (a docs site's config, components, `.mdx` pages) is code and keeps its bars.
- **Integrator.** Under NONE it merges and runs no test, typecheck, build, lint or target command, and writes `Bars: NONE` with the reason in §4 of `integration.md`. The template's §4 now starts with a `Bars:` line.
- **Work orders.** Architect HANDOFF gets the `BARS:` line too. A doc-only order's §5 is a content check (`grep` for the new wording, the old wording gone) instead of build and lint.
- **Upgrade order.** A config that sets `gates.no_code_paths` fails `check` on 0.30 and older, so update every machine first.

### Saved rules and /tempo:distill (0.32.0)

Rules Jorge gave during a session ("from now on, run the API tests with make") stayed in that session's folder, and the next task never saw them. The folders also piled up under `.tempo/` with nothing ever clearing them. From 0.32.0:

- **`.tempo/rules.md`.** A TEMPO-owned file of short rules for every later task, one line each, at most 200 characters and 40 rules, no rule twice. Only `tempo_distill.py rules add | drop | show` writes it. TEMPO never writes these rules into `CLAUDE.md` or `REVIEW.md`.
- **Loaded every run.** The orchestrator reads it at the start (1.3.4) and passes it to triage, the architect, builders, reviewers (as a rules file, review-rules §1.7) and QA. When Jorge gives a rule for every later task mid-run, the orchestrator saves it at once (5.9).
- **`/tempo:distill`.** Reads the finished sessions' decisions, escalation answers, Task Card and PR body, folds what should hold from now on into `rules.md`, shows the rules to add and drop and the sessions to archive, and waits for a yes (`--yes` skips it). Then it archives the folders to `.tempo/archive/`, or deletes them with `--delete`.
- **What it never touches.** `tempo_distill.py list` decides, and `apply` checks again: only a DONE task whose PR merged, a delivered plan, a slice of such a task, or a workspace task whose every repo task qualifies. Running, FAILED, ABORTED, open-PR, closed-unmerged and no-PR tasks stay, as does any task with a worktree left or a PR state gh cannot read.
- **The suggestion.** A new key, `distill.suggest_after` (default 10, 0 = never), is how many finished sessions may pile up. When a task ends past it, the orchestrator says so in one line, once per pile (orchestrator §11). Distill runs only when Jorge calls it.
- **Upgrade order.** A config that sets `distill:` fails `check` on 0.31 and older, so update every machine first.

### Config tests run without uv (0.32.1)

`tests/test_config.py` ran `tempo_config.py` only through `uv run` and skipped the whole class without uv, so a machine without it printed `OK (skipped=N)` and 20 config tests never ran. From 0.32.1:

- **Same fallback as `tempo_procs.py`.** The tests run the script with `uv run --quiet` when uv is installed, else with the Python running the tests. `python3 -m unittest discover -s tests` needs either uv, or PyYAML and jsonschema importable by that `python3` (`pip install pyyaml jsonschema`).
- **A skip says so.** With neither, the run prints one line on stderr, `tempo: the config tests did not run: uv is not installed and <module> cannot be imported`, before the summary.

### Distill leaves no stale task records (0.32.2)

`tempo_distill.py apply` moved or deleted a session folder but left its record in `~/.cache/tempo/tasks/<tag>.json`, so records pointing at missing folders piled up. From 0.32.2:

- **`apply` cleans up.** Before it archives or deletes a folder, it removes every registry record that points at that folder. An archived session gets no new record: the tag is the folder's path, and the archive is not a live task.
- **Reading the registry prunes it.** `tempo_procs.py` drops the record of any folder that no longer exists when it reads the registry, so records left by a folder deleted by hand go too. A process still tagged with such a folder shows in `sweep` as LEFTOVER (`task UNREGISTERED`).

### Abandoned sessions and the archive (0.33.0)

`/tempo:distill` kept every FAILED, ABORTED, closed-unmerged and no-PR session forever, and never cleared `.tempo/archive/`, so both piled up with nothing offering to clear them (#24). From 0.33.0:

- **Abandoned sessions.** A new key, `distill.abandoned_after_days` (default 30, 0 = never). A session that never shipped and whose folder has had no write for that long shows as ABANDONED in `tempo_distill.py list --abandoned-after <days>`. A running task, an open PR, a PR state gh cannot read and a task with a worktree left stay KEPT at any age; a parent and its slices still go together.
- **Their rules count.** Distill reads an abandoned session's decisions, escalation answers, Task Card and PR body like a finished one's: a rule Jorge gave at a gate holds even when the PR died.
- **Only with an explicit yes.** Abandoned sessions come in their own list, and `--yes` never covers it. `apply` takes them only as `--abandoned <id>` with `--abandoned-after`, never as `--task`, and always with `--archive` (one that can still be resumed is never deleted); it refuses one written to since `list`.
- **Archive pruning.** A new key, `distill.archive_days` (default 90, 0 = never). `apply --archive` stamps each folder with `.archived`; `tempo_distill.py archive --days <n>` lists folders archived that long ago (a folder from before 0.33.0 counts from its last write), and `--delete <name> ...` deletes them. Distill shows them in their own list and deletes them only with an explicit yes.
- **Upgrade order.** A config that sets either key fails `check` on 0.32 and older, so update every machine first.

### Build and lint per package under NARROW (0.34.0)

0.31.0 dropped the bars for doc-only diffs, but a one-file code change in one package still ran the repo-wide `build` and `lint` at every NARROW integrate: about 5 minutes of workspace-wide analyze, format check and i18n check over every client package in the run behind #6. From 0.34.0:

- **`commands.build_scoped` and `commands.lint_scoped`.** Build and lint for one package, with `{package}` (`cd {package} && dart analyze`), like a target's `scoped_command`. Unset, nothing changes.
- **Integrator.** Under NARROW and LOCAL, each build and lint step runs the scoped form once per touched package, plus each package that depends on a touched shared module, as typecheck does. A file in no package, or a root file the build or lint reads (`analysis_options.yaml`, `.eslintrc*`, `tsconfig*.json`), still runs the repo-wide command. FULL bars always run the repo-wide `build` and `lint`.
- **Architect and builders.** §5 Verification lints each of the order's packages with the scoped command when it is set.
- **Check.** `tempo_config.py check` fails a scoped command that has no `{package}`.
- **Upgrade order.** A config that sets either key fails `check` on 0.33 and older, so update every machine first.


### Heavy runs wait for load (0.35.0)

Heavy runs were capped only by a fixed number of slots, so a heavy run took a free slot even on a machine already saturated by other tasks' scoped runs, emulators, dev servers or work outside TEMPO. From 0.35.0:

- **Load.** After it takes its slot, a heavy run waits while the 1-minute load average per CPU is above `limits.heavy_max_load` (default 1.5). It holds the slot while it waits, so the runs queued behind it do not all start the moment load drops. It starts as soon as load drops, with no restart. `STATE:` reads `waiting for load 14.2 / 10 CPUs`, and the summary adds the wait to `WAITED:` and names it in `WAITED FOR:`.
- **Memory.** `limits.heavy_min_free_mb` (default 0, off) also holds a heavy run while free memory is under that many MB (Linux `MemAvailable`; macOS free, inactive and speculative pages; Windows `GlobalMemoryStatusEx` from #143). A run killed with 137 is more often out of memory than out of CPU.
- **A cap.** After `limits.heavy_load_wait_minutes` (default 20) the run starts anyway, and `WAITED FOR:` ends with `started at the 20:00 cap`. A busy machine delays a run but never blocks it.
- **Per machine.** Set the keys in `config.local.yaml`, or with `TEMPO_HEAVY_MAX_LOAD`, `TEMPO_HEAVY_MIN_FREE_MB` and `TEMPO_HEAVY_LOAD_WAIT_MINUTES`, which override the config. `check` validates them. 0 turns a check off. Windows has no load average, so there only the memory check holds a heavy run.
- **Scoped runs never wait.** test-one with files, typecheck and lint are short and are the builders' inner loop, so they keep running freely.
- **Events.** `run-end` gains `load_wait`, the seconds spent waiting for load or memory, alongside `waited` (both waits) and `load1`.
- **Defaults are a guess.** No `run-end` events from real runs were at hand when the defaults were chosen. Read `load1`, `waited`, `load_wait` and `killed` after some runs, and tune the keys.
- **Upgrade order.** A config that sets any of these keys fails `check` on 0.34 and older, so update every machine first.

### Init covers every key, asks what it cannot infer, and sizes the machine (0.36.0)

`/tempo:init` detected commands, branches, docs and QA surfaces, but the keys the code cannot answer (CI, tracker, PRs, working style, this machine's concurrency) stayed at their defaults unless you knew to edit them, and init never asked (#27). From 0.36.0:

- **Every key has a row.** `commands/init.md` §11 lists every schema key with its area and how init sets it: `infer`, `ask` or `default` on purpose. A test fails when a schema key has no row, so a new key cannot be skipped.
- **Infer first, then ask.** New detection for CI (workflow files, required checks, CI-only platforms), the tracker (ticket keys in branches, commits and PR titles) and PR habits (`gh pr list`). What stays open is asked with AskUserQuestion in rounds by topic (CI, task management, PRs, working style, machine), at most 4 questions each, the inferred value first as `(Recommended)`.
- **This machine.** `tempo_config.py machine` reads the CPUs, total and free memory and the load (`sysctl` on macOS, `/proc/meminfo` on Linux, `GlobalMemoryStatusEx` on Windows, which has no load) and prints `SUGGEST: limits.max_parallel_builders`, `limits.heavy_slots` and `limits.heavy_min_free_mb`, plus `TEST_WORKERS` for a `-j N` flag. Init writes the accepted values to `.tempo/config.local.yaml`, never `config.yaml`.
- **`limits.heavy_slots`.** A new key (default 0 = CPUs / 4) for the machine-wide heavy-run slots, so they can live in `config.local.yaml`. `tempo_run.py` reads `--slots`, then `TEMPO_HEAVY_SLOTS`, then the key (with `--task`), then CPUs / 4.
- **Recorded, safe to rerun.** `tempo_config.py record --source detected|answered|guess|default|machine <key> ...` writes each key's value and source to `.tempo/init-answers.yaml`; an unchanged entry keeps its date, so a rerun with nothing new writes nothing. `tempo_config.py keys [prefix ...]` prints every key's value, the file that set it, its recorded source and a flag (`CHANGED`, `GUESS`, `UNRECORDED`). A rerun asks only about unrecorded keys, guesses and detections the code now contradicts, keeps your answers, and takes a hand edit as an answer.
- **One area.** `/tempo:init ci`, `/tempo:init machine`, `/tempo:init pr` ... redo that area's keys only.
- **Not covered.** TEMPO has no key for PR reviewers or labels; init says so when you name some.
- **Upgrade order.** A config that sets `limits.heavy_slots` fails `check` on 0.35 and older, so update every machine first.

### A task removes its own worktrees and branches, remote ones too (0.36.20, #134)

A split task (XIPP-24847: four slices, slice PRs #15 to #19 closed, everything shipped as one squash PR #20) ended with 20 clean worktrees, 15 local branches and 5 remote branches left behind. The agent tried a bulk `git worktree list | ... | xargs git worktree remove --force`, Claude Code stopped it, and Jorge got three `!` commands to run. `prune` keeps a pushed branch, and `shipped` needs the branch's own PR merged, so slice branches whose content shipped through another PR never qualified. Remote deletes were Jorge's by design.

- **`tempo_branches.py finish --repo R --task <dir>`.** One call at the end of a task, for the task and its slices and nothing else. It fetches first and prints a `REMOVED`, `DELETED`, `WOULD-REMOVE`, `WOULD-DELETE` (`--dry-run`) or `KEPT <reason>` line per item.
- **Worktrees.** A worktree is the task's only when it sits in `git.worktree_root` (`--worktree-root`) and its folder is named for the task or a slice, and it holds one of the task's branches or a detached HEAD in the base or in those branches (two checkouts can share an absolute root and a task id). The longest task id wins, so `T-001-2-wo-01` stays with task `T-001-2`. The main checkout, other tasks' worktrees and other checkouts' `.tempo/` are never touched. A worktree anywhere else that holds one of the task's branches is kept and named. One is removed only when it is not locked, `git status` lists nothing, and a detached HEAD has no commits found nowhere else. `--cfg "<cfg>"` runs its `worktree.teardown` lines first. Then `git worktree remove` without `--force`, so git still refuses a file written after the check. A task worktree whose folder is gone is removed by its path; there is no repo-wide `git worktree prune`.
- **Landed.** A branch's content is in the base when `git merge-tree --write-tree origin/<base> <branch>` gives the tree of `origin/<base>`: merging it would change nothing. A slice tip inside a task branch that landed counts too. On git older than 2.38 the branch is kept, and the line says why.
- **Local branches.** Work-order and repro branches go when their task branch holds their work (prune's rules) or their content landed. Task branches go when their content landed, or when their PR merged into the task's base at their tip (the PR keeps the commits).
- **Remote branches.** The task's and the slices' task branches go from origin when their PR is MERGED or CLOSED, none is open, the remote tip is the PR's `headRefOid`, the branch is not the base or the default branch, and the content is in the base. A PR merged into another branch, or merged and then reverted, does not count. The delete runs inside the script, with a lease on that tip; a rejected lease keeps the branch and prints git's reason. Each line names the PR, so the branch can be restored from the PR page. `tempo/` branches on a remote are still only reported (`pushed`).
- **Orchestrator.** SHIP (3.12) and CI-WAIT's `MERGED:` call `finish` in place of the hand-written worktree removal, `prune` and `shipped`. At GATE-PR the PR is still open, so the task branch stays until the merge. `git.delete_merged_local_branches: false` passes `--worktrees-only`.
- **`/tempo:cleanup`** runs `finish` for every DONE task, remote branches included.
- **HARD-TO-UNDO** still covers every other remote delete, and the push hook still denies a raw `git push --delete` in a TEMPO session.

### Explain before building (0.37.0)

`/tempo:feature --explain <request>` (or `/tempo:bug --explain`) stops once before HANDOFF (after the Spec in M and L lanes, after triage in S, after the root cause for a bug, a feature triage turned into a bug included) with `explain.md`: where the app already does this or part of it, one short paragraph on what is built, how and what changes, and the one to three choices that shaped it. It is written for someone who knows the app, not the code. Reply yes to build it, or say what to change: the Spec is amended and the explanation asked again. When GATE-SPEC stops anyway, it carries the explanation and there is one stop, not two. On `/tempo:plan` (or `--plan-only`) the explanation opens the GATE-PLAN message. Autopilot does not answer it, a workspace plan with `--explain` included. The state remembers it (`tempo_state.py init --explain`, `Explain: PENDING` in `state.md`) until Jorge answers (`set --explain off`), so a resume still stops, and the script refuses BUILD or any later stage while it is pending.

- **Already in the app.** Scouts (CODE-PATHS, PATTERNS-AND-TESTS, CROSS-REPO) report an `EXISTING:` line: a place that already does what the request asks, FULL or PART. The orchestrator writes it into `context.md` §4 as `Already in the app:`, so the architect reuses it with or without `--explain`. In S lane, `--explain` runs one PATTERNS-AND-TESTS scout so the check still happens.

### The explanation is read, not clicked (0.37.1, #137)

A `--explain` run in auto mode sent the explanation, then opened a question dialog in the same turn. The dialog covered the message, came back "Build it (Recommended)", and the builder started before Jorge had read anything. Every stop that carries the explanation (GATE-EXPLAIN, and a GATE-SPEC or GATE-PLAN while it is pending) now opens no dialog, autopilot never answers it, and it asks nothing else in that turn: the turn ends on the explanation, and only Jorge's own reply (or `/tempo:resume <task-id> <answer>`) answers it.

### Explain as a project default (0.38.0, #139)

`task.explain: true` in `.tempo/config.yaml` (or `config.local.yaml`) makes every `/tempo:feature`, `/tempo:bug` and `/tempo:plan` run as if `--explain` were given, the way `task.autopilot` stands for `--auto`. With both set, `/tempo:feature <request>` is `/tempo:feature --explain --auto <request>`. `--no-explain` turns it off for one task. `/tempo:init` asks both in one Working style question.

### QA evidence on the PR (0.39.0)

The QA report stayed in `.tempo/`, and the screenshots with it: the PR said "QA: PASS" and nothing a reviewer could look at. Now the QA report a push rests on goes into the PR as one comment (orchestrator 3.12.2). Per criterion it carries the criterion, the steps, what was seen, the screenshots inline, the saved responses, console logs and test output as excerpts, the design side-by-sides, and the regression run; Done-when steps too. It is posted at SHIP, after every later push a QA round checked (a PR comment fixed, a CI round, a rebase), and for a workspace task the joint QA on every child PR.

- **Where the images live.** Up to 0.39.0 they were committed to a `qa-evidence` branch; see 0.39.1.
- **What never leaves.** Text evidence is redacted in the excerpts: auth and cookie headers (indented, curl `-H`, `-u`, `-b`, HAR entries), bearer and basic tokens, JWTs, PEM private keys, GitHub, OpenAI, Slack, AWS and Google key shapes, passwords, secrets and tokens in JSON, YAML and `key=value` (quoted or not), credentials in URLs, and this machine's home path in any spelling. The repo path, `git.worktree_root` and any `.tempo/` path become `<repo>`, `<worktree>` and `<local path>`. Files that are neither text nor an image GitHub takes (a trace `.zip`) never leave. The QA account and seed line is left out; prose keeps its words ("a token generated for the user" stays), and `@name` and `#12` are posted so they notify and link nothing. `post` refuses a body that still has a leak.
- **Once per round, on the pushed tree.** The comment carries a marker for its round and head; `post` reads every page of the PR's comments and skips one it already has, and a push the post follows writes it into the Next action, so a resume posts it. `--head` names the pushed head: after FOLD it is the same tree and the comment says so; any other tree is refused, except a doc-only move after QA (`--doc-only-move`, 0.42.0), which the comment's footer names. A FAIL round is never posted, and earlier rounds' comments stay as they were.
- `pr.qa_comment: false` turns it off.

### QA screenshots are comment attachments, not commits (0.39.1)

0.39.0 committed the QA screenshots and evidence files to an orphan `qa-evidence` branch through the git data API. Evidence does not belong in git: it grew every clone, stayed in history for good and needed its own branch rules. Now `tempo_evidence.py post` attaches the screenshots to the comment with `gh pr comment --attach` (the GitHub CLI's upload; gh rewrites each `![alt](AC-2.png)` reference in the body to the uploaded file, up to 50 per comment). Images (png, gif, jpg, svg) and videos (mp4, mov, webm) up to 10 MB are attached; a video shows as a player. Text evidence goes in only as redacted excerpts, and the whole file stays local, as does any other type (`.webp`, a trace `.zip`). On a private repo, GitHub shows attachments only to people with access. A gh without `--attach` posts the comment with the screenshots named. `pr.evidence_branch` is ignored (`check` warns; remove it). A `qa-evidence` branch 0.39.0 made is no longer written to; delete it when you like. The comment body must sit in the task's `qa/` folder, so its references never name a local path, and `post` runs gh in that folder with each file named from there, so gh matches each reference to its file (see 0.41.1).

### Whole test folders take a slot, Windows starts .cmd programs, quiet logs are named (0.39.3, #143, #144, #145)

A Windows user's tasks ran 3 to 5 times slower than on macOS. Most of it was whole unit-test folder runs (the coach app, about 11,000 tests, 40 to 100 minutes each) running two at once, plus Windows-only failures.

- **A whole test folder is heavy (#143).** `tempo_run.py` gave a slot to the whole suite but never to test-one, so `cd {package} && flutter test`, `flutter test test/` or `flutter test -j 4` ran beside each other and each took twice as long; `--heavy` was overridden. Now test-one (or `commands.test_local`, or a target's `scoped_command`) whose `{tests}` names no test file (empty, folders only, options only) always takes a slot. Test files only stay free; files mixed with folders or options leave it to `--heavy`.
- **Memory on Windows (#143).** `tempo_run.py` and `tempo_config.py machine` read total and free memory with `GlobalMemoryStatusEx`, so `limits.heavy_min_free_mb` holds a heavy run there and `machine` suggests it. Windows still has no load average: `heavy_max_load` never holds a run there, and `machine` says so.
- **`.bat` and `.cmd` programs start (#144).** On Windows a run given as several arguments (`-- flutter test ...`) failed every time when the program was a `.bat` or `.cmd` (flutter, pnpm, npm): CreateProcess finds only `.exe`. Several arguments now run through Git Bash there, as one command line always did (without Git Bash, the program is found on PATH with PATHEXT). A command that cannot start at all, on any system, ends with `EXIT: 127` and `CANNOT START: <program>: <why>` instead of `WORKER DIED` and `KILLED: signal unknown`.
- **A quiet log is named (#145).** `wait` adds `LOG QUIET: <m:ss>  LAST: <last log line>` to the `RUNNING` line of a running command (not one waiting for a slot, lock or room) whose log has not grown for 8 minutes (`QUIET_MINUTES`). Nothing is stopped. Builder, integrator, QA and reproducer stop a quiet test run and run it again once; a second stall is reported BLOCKED.

### Whole test folders once per task (0.40.0, #142)

A Windows user's sessions ran 3 to 5 times slower than on macOS, mostly from whole unit-test folders: under `gates.full_bars: ci` every review, QA and CI fix round that touched production code ran each touched package's whole folder again (one folder of about 11,000 tests took 40 to 100 minutes). In one story, whole-folder runs took 14.6 of 28 hours, and the 18 fix-round runs among them were all green.

- **Once, at the final integrate.** Under LOCAL and NARROW bars each touched package's whole unit-test folder runs once per task, at LAST (the integrate after the last wave). An integrate that repeats LAST after it failed is LAST again until one passes.
- **Cheap red first.** LAST runs the targeted set first (the orders' §5 tests, mirror tests, ALWAYS files, SLOW files name-filtered; under LOCAL also the typecheck and lint) and stops before any whole folder when it fails.
- **Fix rounds run the targeted set.** Review, QA and CI-WAIT fix integrates run, on the fix diff only, the fix orders' §5 tests, the mirror tests of its changed lib files, the ALWAYS files, SLOW files name-filtered, the typecheck of the fix's packages and their dependents, and lint. The fix diff runs from the previous integrated head, which LOCAL integrates now get as NARROW ones do. A package the fix diff does not touch runs no tests but its ALWAYS files, and a rebase is not a fix: after a REBASE or UPDATE the fix diff is the round's own commits. The PR's CI (LOCAL) or `/tempo:verify` (NARROW) runs the whole suites.
- **NARROW keeps build.** With no CI to check the artifact, a NARROW fix that touches production code still runs `build` (instead of the typecheck). Its targets come from the new `targets --fix`: a `run: final` target with `scoped_command` runs scoped to the fix diff, and one without prints `# DEFERRED whole suite`, since it ran whole at the final integrate. Only the whole folders and whole suites go.
- Unchanged: FULL bars still run at most once per task (a fix round passes `bars --final` only while FULL never ran), a test-only fix still runs only its files, its package's ALWAYS files and typecheck, and CI-WAIT still runs each failing test from the round file locally before it pushes.

### One project language (0.41.0, #150)

Some projects keep their tickets, PRs and comments in a language other than the one Jorge uses with TEMPO.

- **`language:`** (top level, workspace `defaults:` or a repo entry; BCP 47, default `en`) sets the language of the handoff prose in `.tempo/`, issues and tracker comments. `git.commit.language` (commits) and `pr.language` (PR title, body, QA comment, review replies) now default to `null` and follow it. An explicit value still wins. `names` prints `language`, `commit_language` and `pr_language`, and `keys` and `record` show a key that follows as `null`.
- **The structure stays English.** Title lines, headings, tags, result words, the words templates offer as choices (severities, `Method:` values, `Live: NONE` classes), labels and whole `- DW-n:` lines stay as the templates give them, because the checker and the orchestrator read them (document-standard §1.5).
- **Talk stays in Jorge's language.** Progress lines, gates and questions follow the language he writes in, and a question quoted from an artifact is relayed in it. `/tempo:report` issues stay in English.
- **QA comment words.** `tempo_evidence.py labels` prints the comment's fixed words. `render --labels <file>` takes their translation, which the orchestrator writes once per task as `qa/labels-<pr_language>.json`. Render refuses unknown keys and placeholders that were changed, dropped, repeated or escaped.
- **Upgrade.** A config `/tempo:init` wrote before 0.41.0 may pin `git.commit.language: en` (it kept the `git` block whole); delete it when commits should follow `language`. A `pr.language` it detected or you answered was left out of the file as the old default, so PRs now follow `language`: `keys` shows it CHANGED and an init rerun asks whether to pin it. A record kept at the default is not flagged.
- **Checker.** A `### F-n` finding heading without HIGH, MEDIUM or LOW fails `SEVERITY`, so a translated severity cannot skip the MEDIUM checks.

### QA screenshots show inline on every gh (0.41.1, #151)

gh 2.100 matched a body reference to an `--attach` file only from its own working directory. `post` ran gh in the repo, so it matched none: every screenshot in the QA comment was a broken image, and the uploads were stacked unlabelled at the end. `post` now runs gh in the body's folder and names the body file and each attached file from there, so every gh version matches each reference, whether it resolves from the working directory (2.100) or from the body file's folder (later versions). After posting, `post` reads the comment back. When gh still left a reference local and appended its upload, `post` moves the upload back to its reference and updates the comment (`FIXED: <n> screenshots ...`). When the uploads cannot be matched (the comment was edited since, say), it prints `ERROR:` instead of `POSTED:`. Posting again checks a comment that is already up and fixes it when its uploads can still be matched: running `post` once more repairs a comment an older TEMPO left broken, as long as its screenshots are still in `qa/` and nobody edited the comment. A reference inside a code excerpt is text, so `post` neither attaches nor checks it. gh is given the repo's URL, so a GitHub Enterprise remote keeps its host.

### Project docs and ADRs (0.42.0)

TEMPO read a project's docs but never wrote them, so they drifted from the code and agents followed the drift.

- **`/tempo:docs build`**:
  - It sends read-only explorers over the code: architecture, conventions, domain and API, workflow and decision history, and the UI design system.
  - It shows one plan with the docs it will write, the ADR candidates and where each doc group already lives, then asks the questions the code cannot answer, with follow-up rounds when gaps remain (0.42.1: asked in the question dialog, with no cap).
  - Then it writes the docs and ADRs. Every claim cites the path it comes from; what nobody could answer is written `TO BE COMPLETED`, never guessed.
  - `--product` adds product docs (personas, journeys, features, strategy). It never commits.
  - It refuses to rebuild an active home unless you confirm in words, and it resumes a build that was cut short (a `building` index is written as soon as you approve the plan, and the stamp replaces it).
  - Saving a new home or ADR folder, and adding kept groups to `docs.paths`, is part of the plan you approve; a missing `.tempo/config.yaml` is created with `version: 1`. If you decline the home, it writes nothing.
- **Docs kept elsewhere.** Docs in other places stay supported through `docs.paths`, and build links them from its index by default. For each group the plan also offers:
  - `move` into the docs home: `tempo_docs.py move`, with `git mv` and every Markdown link and citation rewritten;
  - for an extra ADR folder, `merge` into the main one: `adr merge` renumbers it after the last ADR and adds `Formerly: ADR-0003 in <folder>`;
  - or `area` (below).

  What the script cannot rewrite safely, such as a code comment or a bare `ADR-0003` mention, is listed as `REF` lines for you. Several moves and merges can run in a row. Nothing is committed. A kept group is added to `docs.paths`, so every check still sees it. `--yes` does not answer these lines: an unanswered one is `keep`.
- **`update`** asks `tempo_docs.py status` which docs went stale, then proposes anchored edits and applies them on one yes. It re-stamps the index only when every proposal was applied or declined, no proposer hit its cap, and no stale doc was left out. Status reports:
  - `STALE`: a cited path changed after the stamp or after the last commit that changed the doc together with that path;
  - `GONE`: a cited path that was in the tree when the doc was written no longer exists;
  - broken links;
  - changed folders no doc covers.
- **`check`** reports drift and writes nothing.
- **ADRs:**
  - A file is `NNNN-title.md` with Status, Date and Source, and is never rewritten once Accepted: a new ADR supersedes an old one.
  - An existing folder keeps its own naming (`ADR-012-x.md`, `0007.md`, date-named), its width and a hand-kept index. An index without TEMPO markers, or a lone `README.md`, is FOREIGN: `adr index` leaves it alone and the one owning order adds the row by hand.
  - `docs.adr` may map code areas to ADR folders (`{"*": docs/adr, services/api: services/api/adr}`): an ADR goes to the folder of the area its code is in.
- **In tasks** (`docs.update: true`, the default):
  - Tasks read the docs as the base commit holds them; uncommitted docs get a one-line warning.
  - More agents read the docs: triage, the investigator, the reproducer, builders and the verifier.
  - Scouts report docs that disagree with the code (Context Map §9).
  - The architect plans doc updates and ADRs in Spec §10, and each Work Order's `DOCS` line carries its share.
  - Builders write them in the same commit as the code, and grep the docs for anything they renamed or removed.
  - Reviewers run a DOCS check at every depth. A stale rule doc, a missing ADR, or code that contradicts an Accepted ADR is MEDIUM.
  - The integrator owns ADR numbers and the generated ADR index. After each merge it renumbers a clash (`RENUMBERED`), and planned ADRs are matched by name. A doc several orders touch has one owner.
  - A rule doc the task changes is read as the task changes it. Code that contradicts an Accepted ADR needs a superseding ADR; an Accepted ADR is never edited.
  - After every review that passes, a doc-only sweep fixes the DOCS findings still open, with no tests and no review round. This includes CI rounds and rounds after the PR opened.
  - QA reports run docs that were wrong (QA §7).
  - A fix after QA whose files `bars` calls no-code (`BARS: NONE`) keeps the QA pass, and the QA comment notes it. A doc-only integrate writes `integration-docs-<n>.md`, so `integration.md` keeps the last code integrate. At the review hard stop the sweep keeps doc edits only.
  - The PR lists the doc changes (§10).
  - A "from now on" that is a decision about the code becomes a Spec §10 item instead of a saved rule.
  - `docs.update: false` turns off TEMPO's own upkeep only; a doc change the request asks for is still built.
  - Workspace JOINT QA gets each child's docs, and its Docs notes go to the owning child.
- **Active home.** The docs home counts once `/tempo:docs build` has stamped its index. Until then, tasks keep the listed docs current but write no new doc and no ADR, and an unrelated `docs/` folder is not pulled into every task.
- **Distill** proposes `DOC` candidates beside the rules: decisions about the code from sessions whose PR merged, that the PR did not put in the docs, checked against the code first.
  - They are tracked files, so they need Jorge's own yes, even with `--yes`.
  - They are written only into an active home, only when the checkout is on its base branch and up to date, and are left uncommitted.
  - The checkout is checked before any candidate is offered, and a session whose candidate could not be offered or written is kept.
  - Without an active home, such a decision can still become a rule.
- **Config:**
  - `docs.home` (default `docs`), `docs.adr` (default `<home>/adr`, or an area map) and `docs.update` (default true), per repo. A workspace's `defaults:` may now hold `docs:`.
  - `docs --ref <commit>` reads the doc list from a commit; a workspace root lists its shared docs without it.
  - A `docs:` block in `config.local.yaml` is now a warning (it was ignored silently).
  - **Upgrade order:** older TEMPO fails `check` on the new keys, so update TEMPO before adding them.
- **AUDIT.** The audit gains check 5, docs. Accepting a mismatch on it (option b) means a known-risk line in `pr.md` §5 for each missing item.
- **Templates.** Context Map §9, Spec §10, QA report §7 and PR Summary §10 are new sections, and the Work Order gains a `DOCS` line. A task started before 0.42.0 resumes as `/tempo:resume` says.

### Docs build asks its questions (0.42.1)

`/tempo:docs build` ended its plan on a list of questions for you to answer in text, capped at 10.

- It now asks them with AskUserQuestion, in rounds of up to 4 by topic: decisions and ADRs, scope, challenges, where the docs live, config, and product.
- Each question names the doc or ADR it feeds and its evidence. It offers options found in the code with the recommendation first, and the free-text field takes any other answer.
- A question about why something was chosen also offers `Unknown: write TO BE COMPLETED`.
- There is no cap: it asks as many questions as the docs need, with follow-up rounds until no gap is left. The plan's approval is the last question.
- Without the tool, the questions come in one numbered message with options and a recommendation each.

### Ticket sync, refused writes, run env, CI-WAIT reviews (0.42.2, #155-#159)

**Ticket start sync can no longer be skipped (#155).** A FULL run went from `init` straight to triage and left its ticket in Backlog for hours.

- `tempo_state.py` refuses a move into BUILD, SLICES or REPOS for a task with no parent while the config has a due `sync:` and no `start` sync is recorded; the message prints the exact command.
- `tempo_config.py sync` takes `--task DIR`, which records the sync in the state (`state.md` §1 shows it), and `--check`, which only prints `SYNC: DUE|OFF`.
- Children and slices, PLAN-ONLY tasks, requests with no ticket, configs with no `sync:` and tasks coming back from a later stage are never stopped. The orchestrator runs the sync at the new step 1.9.1, and a split task runs it once, at the parent (9.2.1).

**A refused write comes back in the reply (#156).** Some agents' Write of their artifact was refused, and the orchestrator improvised.

- Every agent that writes a file: if the environment refuses it, the reply starts `WRITE-REFUSED: <path>` and carries the whole file between `=== FILE <path> ===` and `=== END FILE ===`, with no shell workaround (document-standard §7).
- The orchestrator saves it with Write, runs the checker and goes on (5.2.3).

**Runs see the config's toolchain and their own tree (#157).** Builders could not find `pnpm`, `flutter` or `melos` under `tempo_run.py`, a worktree lacked a git-ignored `node_modules` that `check` never named, and an integrator's check ran in the main checkout.

- **The config's env.** With `--task`, `tempo_run.py` exports the config's `env` before the command, the same prefix `tempo_config.py cmd` prints. `worktree.before_run` steps get `env` plus `worktree.env`.
- **The tree's own tools.** Every run puts the tree's `node_modules/.bin` folders and the FVM-pinned Flutter SDK (`.fvm/flutter_sdk/bin`) first on PATH, ahead of the config's own PATH entries.
- **`--in DIR` and `AT:`.** A run can name its folder, and `TREE:` ends with `AT: <top>`. With `--task` and no `--in`, a run in a main checkout that has worktrees of this task is refused with `WRONG TREE`. Every agent that runs code passes `--in`, and the integrator records only runs in its integration worktree.
- **Dependency folders.** `tempo_config.py check` warns about a git-ignored `node_modules`, `Pods` or `.venv` that no `worktree.link`, `copy` or setup install line covers. It suggests the install from the lockfile beside the folder (`npm ci`, `pnpm install --frozen-lockfile`, `uv sync`, ...), or says no lockfile names the manager. Only real install commands count; global installs and Flutter apps' `Pods` do not.
- **zsh.** Agents and the orchestrator write each script out in full in every command, or define a shell function: zsh does not split `$CFG` into words.

**CI-WAIT reads PR reviews and comments (#158, #159).** A PR whose reviewers requested changes was reported as green and merged.

- `tempo_ci.py watch` also reads the review decision, reviews, review comments and PR comments since the last `ack`. `REVIEW: CHANGES_REQUESTED ...` and `COMMENTS: n new ...` win over green and timeout; a standing changes request is named on the green line; `REVIEW-OPEN:` comes before `MERGED:` or `CLOSED:`, and the end-of-run message lists those findings.
- TEMPO's own comments are told apart by a body marker (`qa-evidence`, `<!-- agent-reply -->`). Step 3.12.1 2.8 sorts the rest into a CI round, a reply, CI-STUCK or a progress line.
- `watch --known-red FILE`: a check that is red on the base too makes no `RED`; the orchestrator confirms it on the base head and tells you (#159).

### `/tempo:report` keeps project data out of the public repo (0.42.3, #165)

The TEMPO repo is public, and a report used to carry the project's paths, machine name, branch, commit subject and up to 8,000 characters of `state.md`. Now `context` is safe by default (OS, python, local task id, flow, lane, stage, status, with paths as `<repo>`, `<home>`, `<plugin>`, `<workspace>`), `--full-context` is for a private target only, and `file` scrubs a body for a public target (paths, emails, ticket keys, the remote's org, repo and host), then shows it for review before filing. A scrub hit that is TEMPO's own reference, such as `ADR-0002` or `#165` under a configured `ticket_pattern`, is rewritten with a placeholder like any other hit. Existing `tempo` issues that may carry project data are listed in PR #167.

### Ticket bodies are never silently skipped (0.42.4, #164)

Sessions kept logging "I didn't read the card body, because atl isn't on this shell's PATH". `tempo_config.py ticket <KEY>` now reads the body itself through `atl_script()` (newest cached atlassian-multi by version) or `gh issue view`, with no PATH needed. A failed read prints `TICKET-READ: FAILED <why and the fix>` and exits non-zero, and triage, the orchestrator and the config skill treat it as a MISSING source and ask, never sizing from the title alone. atlassian-multi 0.2.0 adds `atl init` and `atl doctor` (a version-independent shim on PATH), a `bin/atl` launcher, and a per-project `.atlassian.json` default for the Jira project and Confluence space (#163).

### Ticket ledger across runs (0.43.0, #162)

**A large ticket takes several runs, and nothing tracked its scope across them.** The first run shipped and moved the child stories to code review at merge; review findings, a fix in another repo and non-code tracker steps needed more tasks, started by hand under invented folder ids (`claim --id <ticket>` answered `EXISTS`), and two stories sat in code review only partly done.

- **The ledger.** `.tempo/tickets/<KEY>/ledger.md` (template `ledger.md`, written only by the new `tempo_ticket.py`): one line per child story, acceptance criterion, dependency (with its owner) and non-code step, each with a state (`OPEN`, `PARTLY`, `DONE`, `BLOCKED`, `ELSEWHERE`), and the task and PR that cover it. The orchestrator builds it once, before triage, when the ticket has child stories or this is a second task on the key (1.6.4). Every task on the key reads it, records the items it covers after triage and writes them back at SHIP.
- **Several tasks per ticket.** `tempo_state.py claim .tempo --id <KEY> --more` claims `<KEY>-2`, `<KEY>-3` ... when the key already holds a task, and lists it on the ledger. No invented ids. A task still running or waiting is resumed, as before.
- **Ticket sync follows the ledger.** `tempo_ticket.py cards` prints `READY`, `HOLD` or `MOVED` per card. A child card moves to code review (`sync pr`) or to its merged status only when every one of its items is `DONE`; the ticket itself only when the whole ledger is. A held card is named, with the items that hold it, in the progress line (orchestrator 1.10.2.2). A card with no item (an empty ledger, or a child no item names, passed with `cards --card`) holds too, and a held sync is recorded in the state (`synced --result HOLD`).
- **`/tempo:ticket <KEY>`** answers "what's done, what's left" from the ledger: the items left with their owners, which cards the sync may move, and the tasks that worked on the key. `refresh` adds scope the tracker gained.

### Several PRs per task (unreleased, #170, #171)

**A task that opened a second PR, in a dependency's repo, watched and reported only the main one.** The state held a single PR, so the orchestrator opened the library PR by hand, outside the task's model. CI-WAIT watched only the main PR, the end-of-run report came after its first verdict with a check still running on the other, that PR's red lint and test checks (pre-existing on its base) were neither compared nor named, and nobody read its reviews or comments.

- **A list of PRs, not a workspace task.** `state.json` gains `prs` (each with `url`, `repo`, `number`, `key`, `base`, `checkout`, `depends_on`, `state`) and `followups`. Chosen over promoting the task to a workspace task (section 6) because that path starts from a cross-repo plan with a child task, spec and QA per repo, and a dependency PR found mid-way is a small change in a repo the task never planned for; promotion would redo triage, spec and QA for it. A change that needs its own plan and QA still goes through section 6. `set --pr` still records the main PR (flagged `main`, whatever order `pr add` and `set --pr` ran in; `12`, `#12` and the URL name the same entry) and `pr` stays its URL, so the dashboard, `tempo_branches.py`, `tempo_distill.py` and every older reader work unchanged; a state.json written before this reads as a one-entry list.
- **`tempo_state.py pr <dir> add|merged|closed|list`** records each further PR with its own base branch and local checkout, and what must merge first (`--depends-on`). `state.md` §1 lists them and the dashboard shows a chip for each.
- **`tempo_state.py followup <dir> add|done|drop|list`** tracks work that waits on a PR merging (such as moving the dependency pin). `pr merged` prints a `READY:` line for each follow-up whose PRs all merged; `set --stage DONE` is refused while one is open (`--leave-open` ends the task with it named), and `/tempo:resume` reads them.
- **CI-WAIT watches every PR the same way** (orchestrator 3.12.1 step 0): one watch per open PR, each with its own ack and known-red files, and the same red-check rounds, reviews and comments, in that PR's own repo checkout.
- **`tempo_ci.py settle`** is the end-of-run check (3.12.3): it waits until no check is pending on any open PR (a PR with no check at all waits `--grace` seconds, then shows `none configured`), then prints each PR's counts and each red check as `NEW` or `PRE-EXISTING`, compared with that PR's own base branch in the repository of the PR's own URL (check runs and commit statuses), or `UNKNOWN` when the base's run is still going, the base has no check of that name (so nothing shows the failure is new) or it cannot be read. It runs as a background command like `watch` (the spawn guard allows it by name). The report says done only when nothing is pending, no new red check stands and no follow-up is open.
- **Distill keeps such a task** (#171): `tempo_distill.py` no longer offers a task for archiving while another PR of its list is open or a follow-up is open.
- **Known limit.** `tempo_branches.py finish` cleans the task branch of the repo it runs in (`task_branch` of the state), not the branches of PRs recorded in other repos; those branches stay until their repo's own cleanup. Teardown and `finish` wait for every PR and follow-up of the list (3.12.1 step 2.1).
