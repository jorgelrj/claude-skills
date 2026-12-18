# TEMPO changelog

Newest first. Each release says what changed and why, usually with the runs that showed the problem. For how TEMPO works today, read the [README](README.md) and [docs/](docs/).

The entries from 0.6.0 to 0.43.1 were moved here word for word from the README, where they used to sit. Where one says "above", "below" or "described under ...", it points at a README section that now lives in `docs/`. Links to the old README anchors (`README.md#...`) no longer resolve; find the entry here by its version.

<!-- Every change adds its lines under Unreleased. The release that bumps plugin.json renames the heading to the version. -->
## Unreleased

- **A Story's Sub-task cards move as its work ships, split runs included (#196).** Two fleet runs on 0.46.3 left every Sub-task card in To Do after a clean run: a single run on a Story with one Sub-task, and a three-slice SPLIT on a Story with three. Their Stories moved on; their Sub-tasks did not, because no ledger was built (fixed in 0.46.6, #193). With a ledger, `tempo_ticket.py` already moves each card right: new tests in `test_ticket.py` run both cases through `set`, `cards` and `moved` and see every Sub-task card READY at `pr` once SHIP marks its items, and a card the PR only partly holds stays held, and the Story with it. Two gaps were left in the orchestrator. A split parent had no way to know which slices built which card: the plan now gives each slice a `- Ledger:` line with the items it builds (architect HANDOFF 1.3, plan template, orchestrator 9.2), and 9.4.2 says the parent sets each Sub-task's `STORY` item at its SHIP from those slices, never at a slice's DONE (a slice has no QA and no PR), then runs the `pr` and `merged` moves by card. And 1.10.2.2 ran `<ticket> moved` after any sync: in a repo with `sync.merged` unset (the CI moves the ticket on merge), the `merged` sync prints `SYNC: OFF`, so the ledger recorded Sub-task moves that never happened. It now records a move only after a `MOVED:` line, and the end-of-run message names the child cards left at `sync.pr`; setting `sync.merged` to the CI's status moves them too. docs/flows.md says the same.
- **A job that failed and then cancelled its own run is a finding, not an all-cancelled run (#197).** On a PR whose `server` job runs a fail-fast `gh run cancel` step, `pnpm typecheck` died of out-of-memory (exit 134) and the step cancelled every other job. `collect` found the failed step but showed the wrong lines under it: `pnpm lint` had passed with 43 warnings in the same second typecheck started, and the longest part of that window won, so the round file showed "Found 43 warnings and 0 errors". CI-WAIT read the round as all jobs cancelled with no evidence, re-ran it with `--failed` (which re-runs the cancelled jobs too: attempt 2 had new ids for all of them), was cancelled again the same way, and raised CI-STUCK as a runner problem. The whole re-run the person then chose was cancelled the same way too; the round after it read the job's log, found the heap limit, and the fix made CI pass. `collect` now keeps the part of the job log under the failed step's own `##[group]` header (without one, the part holding the runner's `##[error]` beats a longer part with none), and the round file says the job failed on its own. Orchestrator 3.12.1 step 2.7.3 now says a check with a `- failed step:` line is evidence even when the lines shown hold no error: read the step in the job's whole log, and never call the round NO-EVIDENCE or re-run it. The `--failed` re-run for a round where no job failed on its own stays: it re-runs failed and cancelled jobs.
- **One failed log download no longer makes a check NO-EVIDENCE (#202).** In the same round, `collect` could not download ci-gate's log once (`dial tcp ... i/o timeout`), wrote `log not read` and counted ci-gate under `NO-EVIDENCE:`, which fed the misreading above. It now tries a failed log read once more; only a second failure counts the check as having no evidence.
- **Autopilot accepts an AUDIT check 6 whose unreviewed files only add the base's lines or are bookkeeping (#198).** A fleet worker on autopilot merged its base into the task branch to clear a conflict on its open PR. QA round 2 and the integrate's bars passed on the merged head, but the AUDIT before the push failed check 6: a test file and `docs/.acks.json` were conflict-resolved and no review round saw them in that form. The test file's resolution removed 0 lines against the reviewed commit; it only added the base's own tests next to the task's. The worker raised AUDIT and waited hours for a person, who took its recommendation unchanged. Nothing told a resolution that only adds lines apart from one that rewrites reviewed code. `tempo_state.py reviews` now prints a `RESOLUTION:` line for each `UNREVIEWED` file, classed from the file at the newest reviewed head: BOOKKEEPING when the file alone runs `bars` NONE (docs text and images, LICENSE, the docs home's `.acks.json`, `gates.no_code_paths`); ADDS-ONLY when every reviewed line is still there, byte for byte and in order, and every added line is one the base added to that file; REWRITES otherwise. A dropped, edited, re-indented or moved line, a line the resolution wrote itself, or a deleted or binary file is always REWRITES. On a FAIL it also prints `AUTOPILOT: ACCEPTABLE` (no lens missing, every file ADDS-ONLY or BOOKKEEPING) or `AUTOPILOT: ASK (why)`. The verifier names each file's class in its MISMATCH line. It ends a FAIL with `AUTOPILOT: ACCEPT-6` only when every mismatch is such a file, check 3 passed at the head and the newest integration report passed at it. Otherwise it ends with `AUTOPILOT: ASK`. On `ACCEPT-6`, autopilot runs `decide <dir> SMALL-ASK --from "3.12 check 6" --accept-audit 6 --hash <head>` (orchestrator 3.12, 4.5.1, 4.5.2). That command runs the review audit again, refuses a REWRITES file, a missing lens or a workspace task, and writes the D-n and an `A-n ... Autopilot accepted (D-n)` line, which the PR body lists. Any other check-6 FAIL still stops for a person.

## A Story whose children are Sub-tasks gets a ticket ledger; a Sub-task's task uses its Story's (0.46.6)

- **A Story whose children are Sub-tasks gets a ticket ledger (#193).** Orchestrator 1.6.4.1 built the ledger only when the ticket had child stories or a second task started on the key. A fleet worker on a Story with three Sub-tasks therefore ran TRIAGE to a three-slice SPLIT with no ledger: `tempo_ticket.py show` said `NIL`, nothing recorded which Sub-tasks shipped, and the per-card `pr` and `merged` syncs (1.10.2.2) never ran for them. The trigger is now any child card the tracker lists under the ticket, whatever its type (child story, Sub-task, sub-issue); each becomes a `STORY` item with `--card` its key, and a criterion the ticket itself holds takes no `--card`. Each child is added in the state the tracker shows: one already done or closed is `DONE`, one someone else must do is `ELSEWHERE`. The card sync never moves a child the tracker already shows at or past the event's status, so a Sub-task done before the task is not moved back to code review. For these Stories, the Story's own `pr` and `merged` moves now follow the ledger like an epic's: the Story moves only when every item is DONE. A Sub-task's `STORY` item with no criteria of its own is DONE when the PR holds what built it (1.6.4.3). `/tempo:ticket refresh`, the ledger script's docstring and docs/flows.md say the same.
- **A task on a Sub-task key uses its Story's ledger (#195).** A task started on one Sub-task (one fleet worker per Sub-task, say) never read or wrote the parent Story's ledger, so the Story never learned that Sub-task shipped. New orchestrator 1.6.4.5: when the ticket's parent has a ledger, the task links to it, covers and writes back the items of its own card there, and runs the card sync against the parent with `--card <KEY>`. This comes before the second-task trigger, so a follow-up on the Sub-task keeps using the Story's ledger. A key with its own ledger and a parent with one (a Story with Sub-tasks under an epic with a ledger) also sets the parent's item for it at SHIP. The task looks for the parent's ledger again at SHIP, since a fleet batch may build it meanwhile. `/tempo:ticket` on such a Sub-task shows the parent's ledger instead of offering to build one, and a QA task links to the parent's ledger too.

## Fleet status gives each PR's state and CI verdict; a gh failure is no longer read as "no checks" (0.46.5)

- **Fleet status says whether a worker's PR merged and how its CI stands (#188).** `tempo_fleet.py status --wait <KEY>` printed a DONE line with the PR link only, so the session running the fleet had to call `gh pr view` and `gh pr checks` itself, which the fleet docs tell it not to do. `status <KEY>` and `status --wait <KEY>` now follow the worker's line with one line per PR of its task, a workspace task's children's included: `  PR: <url>  state OPEN|MERGED|CLOSED  ci green|pending|red|none` (`ci -` for a merged or closed PR, whose checks are not read). `status <KEY> --json` adds them as `pr_status: [{url, state, ci}]`. Each gh call is cut at 10 s and the PRs are read a few at a time; gh missing, failing or offline gives `?`, and a task with no PR calls no gh. With `--wait`, a `TEMPO WAITING:` line stays second, before the PR lines. The PRs are read through `tempo_ci.py`, as the dashboard reads them, so the two never disagree. The worker's line and the all-workers `status` (no KEY) are unchanged. `/tempo:fleet` now reads these lines instead of calling gh.
- **A gh failure is no longer read as "no checks" (#191).** `tempo_ci.py` read `gh pr checks` exiting 1 with nothing printed as a PR with no checks. Exit 1 is also gh's answer to a bad token, an HTTP 5xx or a rate limit, so `watch` said `pending (no checks reported yet)`, `settle` reported the PR as having none, and the dashboard's Open PRs strip showed zero checks. It now counts "no checks" only when gh says so; any other failure is reported as gh not answering.
- **A gh error names its cause, not gh's hint (#192).** `tempo_ci.py` reported the last line gh printed on a failure. With a bad token that line is gh's hint ("Try authenticating with:  gh auth login -h github.com"), so `watch`, `snapshot`, the dashboard and the fleet lost the `HTTP 401: Bad credentials`. It now reports the line starting with `HTTP`, else the first line that is not a hint.

## /tempo:fleet loads only the triage rubric, not the whole orchestrator (0.46.4)

- **`/tempo:fleet` no longer loads the whole orchestrator (#187).** Its step 1 loaded the full stage machine (sections 1 to 13) only for its paths, in a session that never builds, reviews or ships anything itself. It now loads only the triage rubric and writes out what it uses: `<orch>` (found from the rubric's folder), `<fleet>` (0.22), `<cfg>` (0.7) and the no-shell-variable rule (0.5.1). No fleet path needs the stage machine: each worker drives its task in its own session, and `--onto`, the one entry that would, is refused. Orchestrator 0.22 says to keep fleet step 1 in step with those lines. A test checks that fleet step 1 matches orchestrator 0.7 and 0.22 word for word. After a compaction, the fleet session re-reads only its command, though TEMPO's reminder may list its workers' tasks.

## A multi-word command kept in a variable is denied before zsh fails on it (0.46.3)

- **A multi-word command kept in a shell variable is denied before it runs (#176).** The orchestrator kept writing `C="uv run --quiet .../tempo_config.py"; $C check`. zsh does not split a variable into words, so the call failed with "no such file or directory", although SKILL.md 0.5.1 forbids it. `guard_spawn.py` now denies running a variable that the same command set to several words, and its reason gives the command written out in full. It does so in every session when the value names a TEMPO script (`tempo_*.py`), since the first config call comes before any task is registered, and otherwise only in a TEMPO session, since under bash the command works. A space inside an expansion (`PY="$(command -v python3)"`) or in a path (`"$HOME/Library/Application Support/x"`) does not count, except in a value that names a TEMPO script. `${=C}`, `eval "$C ..."`, a variable used as an argument, one set again by `for`, `read`, `local`, `typeset` or `declare`, and a case pattern (`$X)`) still pass. The body of a case branch is checked. Plugin `bin/` wrappers were not used: they would make only `<cfg>` and `<state>` one word, while `<run> --task ...` and the other scripts stay multi-word.

## Resume and Follow-up never act on another repo's task (0.46.2)

- **An action on a task never resumes another repo's task (#180).** A `T-NNN` id is numbered per repo, and `/tempo:resume <id>` reads the session's own `.tempo/<id>`. The panel's Resume and Follow-up filled a bare id for every repo's task, so from another repo they resumed a different task with the same id. They now fill the prompt only when the task's `.tempo/` is in the session's folder (compared by real path), where `/tempo:resume` reads it. For any other task the pane and the `tasks` tool say "open a session in `<folder>` and run `/tempo:resume T-007`", with Copy its folder. A workspace child's Resume goes to its parent, which runs its children; its Follow-up stays on the child, which owns the PR. `/tempo:resume` also takes `<project>/<id>` (always looked up, and refused when several checkouts share the name) and a task folder, and refuses a task from another folder, naming where it lives, without resuming anything. The dashboard's resume line now reads `/tempo:resume <task folder>` and names the folder to run it in. Fleet answers were already safe: they go to the worker's own session, in the task's repo.

## Fleet workers skip GATE-EXPLAIN, open in Herdr, re-arm their notifiers (0.46.1)

Fixes from a real `/tempo:fleet` run (#178, #179, #183, #184).

- **No fleet worker stops at GATE-EXPLAIN.** `task.explain: true` in config turned GATE-EXPLAIN on for every worker, on autopilot too, and only the `--explain` flag was refused. `fleet start` now adds `--no-explain` to every worker.
- **hc workers show in the Herdr window.** A worker on the hc backend opens as a space named after its key (`herdr-app do space.new`) and its terminal carries the usual `tempo-fleet` labels, so status, answer and stop work the same. If the window does not answer, the worker runs as a background terminal (`hc run --bg`). Ending a worker closes its space only when the worker's terminal is the only one in it. If a space may have started but cannot be found again, the worker is not started a second time. `start` and `status KEY` say where to see the worker.
- **Notifiers are armed again after answer and resume.** A notifier fires once. After `fleet answer`, the session did not arm it again, so two workers ended unreported. `start`, `answer` and `resume` now end with a `NOTIFY:` line, the exact `status --wait <KEY>` command to run in the background, and `/tempo:fleet` runs it each time.

## Local docs home, docs delivered with each task, monorepo and workspace docs (0.46.0)

Jorge's decisions of 2026-12-17. A task ended by saying "<n> project docs look stale. `/tempo:docs update` refreshes them." even when its own diff had made them stale, and STALE was mechanical: a doc the task read and found right stayed STALE until the next stamp. Most of Jorge's projects cannot carry TEMPO's docs or config in git. In a monorepo the docs sat in each package folder. keel-ai's auto-ship treats the docs a change makes wrong as part of the delivery; TEMPO now does too.

### Where the docs live

- **Local home by default.** `docs.home` defaults to `.tempo/docs` at the git toplevel, kept out of git through `.git/info/exclude`. A home git does not track (under `.tempo/`, or git-ignored) is LOCAL; a tracked one (`docs.home: docs`) works as before. The docs line reads `DOCS HOME: <home> (ACTIVE|INACTIVE, LOCAL|TRACKED) · ...`, and `tempo_config.py docs --format json` adds `home_abs`, `home_local`, `scope`, `legacy_home` and `layers`. A local home is read live from the main checkout, never with `--ref`, and the "uncommitted docs" warning applies only to a tracked one.
- **Existing `docs/` homes keep working.** With no `docs.home` set, a `docs/index.md` holding the TEMPO stamp keeps `docs/` as a tracked home (`"legacy_home": true`), and `/tempo:docs` offers once per run to move it: `tempo_docs.py move --from docs --to .tempo/docs --local` copies the docs, leaves `git rm --cached docs` staged for Jorge, and lists every tracked file still naming the old path (`REF` lines, never rewritten). `docs.home: docs` stops the offer.
- **Monorepo: one home per git repo.** Package docs mirror the code folders (`.tempo/docs/packages/api/`, its own index linked from the root). `/tempo:docs build` at the toplevel writes the root docs and one subtree per package it finds; `--repo <package>` covers that subtree only. The docs line adds `· SCOPE: <scope>`.
- **Package `.tempo/` on top of the root's.** A package folder with its own `.tempo/config.yaml` layers it over the toplevel's config, key by key. A package `.tempo/docs` is a package home: `layers` lists the root, then `{"role": "package"}`, the docs line adds `· PACKAGE DOCS: <folder>`, and agents read the root index, then the package home's, then the package subtree. `/tempo:docs build --repo <package>` builds it.
- **Workspace layer.** `<workspace>/.tempo/docs` holds the cross-repo docs; each repo keeps its own home. Agents read the workspace index first (`· WORKSPACE DOCS: <folder>` on the docs line). `/tempo:docs` at a workspace root offers "workspace docs". The layer is stamped with `tempo_docs.py stamp --workspace <ws>` and its docs join every child's docs list once ACTIVE. A workspace task's delivery step also runs `status --workspace <ws> --since <repo>=<base>@<child integration worktree> ...`, stages workspace-doc edits in the parent folder and applies them when every child PR merged; `/tempo:cleanup` applies what a parent left staged.

### Docs delivered with the task

- **Docs delivery step** (docs skill §7.7). Right after each docs sweep, and again at SHIP as the safety net, `tempo_docs.py status --since <task base>` marks each STALE or GONE doc the task's own diff caused with ` TASK` (`TASK-DOCS: <n> EARLIER: <n>`). Each such doc goes to a read-only reviewer in the new lens DOCS-DELIVERY, at most 8 at once, which returns keel-style `FILE` / `ANCHOR` / `REPLACE-WITH` / `WHY` blocks or `DOCS: no updates required`. The owning builder applies the blocks verbatim as a doc-only FIX (`BARS: NONE`, no review round, the QA pass kept). One more round at most; what is left is a `doc not updated: <doc>: <why>` line, never a "run /tempo:docs again".
- **Acks.** `<home>/.acks.json` records, per doc, the git object of each path it cites when it was confirmed current (`tempo_docs.py ack`; `stamp` rewrites it too). A doc found current is acked instead of edited, and a delivered doc is acked too: tracked homes get an integrator commit `docs: confirm docs current` (a conflict in `.acks.json` is mechanical for the integrator). Local homes count a changed staged copy as acked. Acks match content, so they survive a squash merge.
- **The closing line** now counts only staleness that predates the task: "<n> project docs were already stale before this task. `/tempo:docs update` refreshes them."

### Local docs in a task

- **Staged, applied at the merge.** A task never edits a local home: builders stage their doc changes with `tempo_docs.py stage --task-dir <dir>` in `.tempo/<task-id>/docs/` and edit the `STAGED` copy, then stage it again after the code commit (that refreshes its baseline, so a doc staged before its code does not read TASK-stale); a package home stages with `--layer package` in `docs-package/`; reviewers read `staged --diff`; `adr next --task-dir` counts staged ADRs. When the task's main PR merges (CI-WAIT `MERGED:`; never before it, so a library PR merging first and a main PR that then closes leave the live docs alone), the orchestrator runs `apply`, once per local layer, and again on each later merge of a follow-up; it is idempotent and picks up copies staged after an earlier run: a 3-way merge into the live home, a clashing new ADR renumbered, the ADR index regenerated, every applied doc acked at the merge commit. A `CONFLICT` leaves the live doc alone and names the file with conflict markers in the end-of-run report, with how to resolve it: merge by hand, then `apply --task-dir <dir> --resolved <doc>` (`RESOLVED <doc>`); a conflict already reported reads `CONFLICT-KNOWN` and is named once per run. A PR that closes unmerged drops the staged docs.
- **Private.** The PR body names no local doc; the closing message says "<n> local docs update on merge". Reviewers and the verifier get the docs script and the task folder with a LOCAL home, so they can read `staged --diff`. An ADR clash between a staged and a live ADR is left for `apply` at SHIP. After the legacy move, commit the staged `docs/` deletion before starting tasks.
- **`/tempo:cleanup`** applies the staged docs of a DONE task whose PRs merged after the task ended, and of a workspace task whose child PRs all merged; it no longer skips a task that already has `applied.json`. `/tempo:distill` keeps such a session until then, and writes a local home directly (it runs outside tasks).

## The panel looks like keel-ai's Ships panel (0.45.0)

Jorge asked on 2026-12-17 for the panel to look as close as possible to keel-ai's Ships panel. Mostly the look changed: what the panel reads and what its actions do stay the same (they only fill the prompt or copy). One addition: Refresh (`u`) on the Open PRs tab asks at once instead of waiting up to 3 minutes; `tempo_dash.py prs` still asks GitHub about a PR at most once every 120 s.

- Each task row has a colored state icon (● running, ■ waits on you, ● in the warning color when a workspace child needs you, ◌ stalled (its session is gone), ✖ failed, □ aborted, ✔ done, `!` done with work left), the project/id in bold, the title dimmed, and one fact on the right: the stage and how long it has been in it, the PR and what is wrong with it, or the state. The Tasks tab counts every row it lists, children included. A line under it says why the task is where it is.
- Section headers read `NEEDS YOU · 2`, with NEEDS YOU in the warning color. The tabs show counts (`Tasks 5 · 1 !`, `PRs 3 · 1 !`), and a Refresh button (`u`) sits beside them.
- A task under NEEDS YOU has Resume, Follow-up and Open PR right under its row.
- The detail view has `← Back` and a primary Resume or Follow-up, a title line, a dimmed line with flow, lane, autopilot and time in the stage, labelled fields (State, Criteria, Issues, PR with a link, Status, Waiting, Next), then WAITING ON YOU, CHILDREN and DETAILS.
- The Open PRs tab colors each PR's state and lists the repos with a red PR first.

## Panel names the project, and opens with /tempo:panel (0.44.1)

- **Each task is named by its project.** The panel's status line, notifications and rows showed only the task id, and a `T-NNN` id is numbered per repo, so "1 needs you (T-007)" did not say which project it came from (worse when the repo is itself called `tempo`). They now read `<checkout>/<id>`, as in `1 needs you (tempo/T-007)`. The status line also drops its own `TEMPO` prefix, since Claude Code already shows the plugin's name in front of it.
- **`/tempo:panel`, like every other TEMPO command.** The panel opened with `/tempo-panel`, because a mod's own command cannot hold a colon. It is now `commands/panel.md` (`/tempo:panel [task-id]`), which the panel answers itself without a model turn. Where the panel does not run (`claude -p`, a fleet worker, the scripts missing), the command says why and prints `tempo_dash.py list` instead. `/tempo-panel` is gone.
- **A task is found by `<project>/<id>`.** `/tempo:panel <id>` and the panel's `tasks` tool take the label the panel shows. A bare id that two projects share no longer picks the first one: the tool names both, and the command opens the list and says so. The tool's children and "Listed:" lines use labels too.
- **Only you run `/tempo:panel`.** The model cannot start it (`disable-model-invocation`), since it reads tasks through the `tasks` tool, and a model-started run skipped the panel and claimed it was off. If the pane cannot open, the command says so instead of falling through to that text.

## Fleet, panel, review audit, standalone QA and docs (0.44.0)

**Ideas ported from keel-ai, rebuilt in TEMPO's own terms.** Several runs showed the same gaps: a review lens that never ran still reached GATE-PR, a costly misreading of the request was settled on autopilot, QA called a flaky failure real, a compacted session lost its place in the stage machine, a finished task's PR went red with nobody looking, and running more than one task meant juggling sessions by hand. No keel-ai code or text was copied.

### Docs

- **Docs.** The README is now a short landing page. What it held moved to `docs/` (commands, flows, workspaces, config, project docs, review and QA, dashboard, fleet, safety, internals, install), and the version notes moved to this file. Two diagrams, `docs/assets/stages.svg` and `docs/assets/workspace.svg`, show the stages and a workspace task. Old `README.md#...` anchors no longer resolve. `tests/test_docs_reference.py` fails when a command has no row in `docs/commands.md`, or an agent or skill has none in `docs/internals.md`.

### Review discipline

- **Review audit.** `tempo_state.py reviews <dir> --head H [--repo R] [--order-check] [--record]` checks that every review lens your task owes actually ran. The owed lenses come from the lane, the pattern flag, Critical and the slice flag as they are now, so turning Critical on mid-task adds security.
  - Only a FULL round with every owed lens clears a missing lens. A NARROW, CI or QA round does not.
  - A lens counts as run only when its `review/<lens>-<round>.md` exists and an `agent start` with a known subagent id wrote it. An id is known when this machine's subagent metadata names it, or when an earlier `agent start`, `agent done` or `reviews --record` saw it there and kept it in `state.json` `agents_seen`: Claude Code deletes old sessions' metadata, and a review that ran stays counted after that cleanup.
  - The newest reviewed head must cover the PR head. A rebase or a doc-only change since then still passes.
  - `--record` keeps the result in `state.json` `review_audit` (shown in state.md §4 and sent to the dashboard) and logs an event.
- **AUDIT check 6.** The verifier's AUDIT before GATE-PR now fails on a missing lens (`MISMATCH: 6`), on autopilot too. Option (a) is a FULL review round. Option (b) is `decide --accept-audit 6 --hash <head>`, which passes that head only. In a workspace task the accept is recorded on the workspace task, and `tempo_state.py reviews` on each child counts it (`--accepts <dir>`, or the child's `--parent`).
- **Reading the request.** The SPEC reviewer, and the CORRECTNESS reviewer at QUICK or SLICE depth, now read the Task Card request verbatim before the criteria. They write `- Reading: Wanted: <your interpretation of the request>. Delivered: <the behaviour this diff ships>.` and raise a READING finding when the two differ. A READING finding goes to architect AMEND, or to OUT-OF-ORDER-DECISION or BEHAVIOUR-CHANGE when only you can say which reading you meant. It never takes the small-fix path.
- **Criteria check** (review-rules §3.5): follow each criterion to where its behaviour happens; read limiting words and quoted text literally; split a multi-condition criterion and judge it by its weakest part; a test that mocks the piece being judged proves nothing; a placeholder or hard-coded value is not met. "Difficulty never lowers a criterion" is now also in the architect and builder.
- **Set aside.** Reviewers list where they judged in the branch's favour in a new raw-findings §4. The orchestrator rules on each line: KEEP ships as a PR assumption, UNDO becomes a fix.
- **Empty diffs and primed prompts.** The orchestrator checks `git diff --shortstat` before review and restarts a reviewer that replies `EMPTY DIFF` or `FILES: 0/<n>`. New rule 5.2.4: reviewer, verifier and QA prompts carry facts, never verdicts or lists of things to ignore.
- **COSTLY stops.** A decision whose wrong reading costs data, access or a cross-repo contract is marked `COSTLY: DATA|ACCESS|CONTRACT`, only when the request has two defensible readings, no source decides between them, and the wrong one is expensive to undo.
  - At most 3 per task. They go in Spec §1, `plan.md` or an S-lane `wo-01.md`.
  - A COSTLY decision stops in every lane, on autopilot too, and `decide` refuses it. In a feature's L and M lanes it rides on GATE-SPEC, and in workspace tasks on GATE-PLAN; the S lane and the bug flow, which have no Spec, judge it at HANDOFF; on autopilot `decide` refuses that gate while spec.md or plan.md holds a COSTLY D-n.
  - A bare `/tempo:resume <id>` takes each COSTLY recommendation as an assumption tagged `(COSTLY <class>, taken without words)` and approves the Spec or plan.
  - An ambiguity first seen after BUILD started is an assumption, with no stop. Triage flags costly readings (rubric 2.11).
- **Three-part assumptions.** Assumptions now read "<chosen> — instead of <other reading> — if wrong: <what changes>" in task.md, spec.md, pr.md and decisions.md (autopilot's `decide --instead-of … --if-wrong …`, orchestrator 4.5.3). The older one-part form still passes check_doc. Criteria the architect drafted are marked `(derived)` in the Spec and the PR.
- **Invented anchors.** A path, endpoint or field goes into a Task Card, Spec or Work Order only when it was seen in the ticket, a named source or the code.
- **Builder.** It rereads the criteria and assumptions its order serves before the first edit. Improvements outside its order go into the report's new `Out of scope, not done:` line, not into the code.
- **check_doc.** New rules READING, SETASIDE, ASSUMPTION and COSTLY. Raw-findings §4 may be missing from files written before it existed.

### Hardening

- **Compaction safety.** A new SessionStart hook with matcher `compact` (`hooks/reorient.py`). After the conversation is compacted it adds one note per open TEMPO task: its stage and status, the orchestrator sections to re-read (the stage's own, plus §2 and §4), its `state.md` and its next action. The update check still runs too; the two outputs never set the same key. Orchestrator 7.5.
- **QA hardening.**
  - A live FAIL is re-run from fresh state before it counts (`Reproduced: 2/2`; check_doc rule REPRO).
  - A product failure seen in only some runs is `FAIL ... INTERMITTENT` and goes to BUILD.
  - A test harness that cannot give a stable run is `BLOCKED FLAKY`.
  - QA resets the data between criteria that need a clean state.
  - Mocked services are listed in §2. A criterion whose outcome is the mocked exchange is `BLOCKED MOCKED`.
  - New config key `qa.limitations` (`[{name, why}]`): what QA on this machine cannot reach. Criteria that need one are written `Live: NONE (external: ...)`. A LIVE one is `BLOCKED KNOWN-LIMIT` and goes back to the architect, not to you.
  - Triage-rubric 3.11.5: each LIVE outcome that can fail for its user gets an error-path criterion.
- **The S lane rises to M on evidence.** After HANDOFF or AMEND, orders that hold more than 3 production files, or a schema, design or dependency change, raise the lane to M. You get one line, kept in `.tempo/<task-id>/lane.md` until SHIP copies it into the PR summary. The task keeps its Work Order criteria for review and QA (it has no Spec). A lane you set yourself stays.
- **Full worktrees.** `tempo_config setup` turns sparse-checkout off and fills submodules in a new worktree when the checkout needs it. `check` warns on a sparse checkout.
- **Cleanup names what it deletes.** `tempo_branches finish` (and `/tempo:cleanup`) prints `IGNORED <worktree>` with the git-ignored files (build folders, `.env` files, also inside submodules) that are deleted with the worktree.
- **Distill learns from corrections.** `list` names each session's CORRECTIONS (external and CI findings, CI rounds, failed QA rounds) and its LEARNED lines. Work Report, Integration Report and QA Report have an optional `## Learned` section. New `rules edit N` rewrites a rule in place, and the header of `.tempo/rules.md` names it. Distill proposes every candidate at once and corrects an existing rule instead of adding a near-duplicate. Every rule still needs your yes.
- **Agent frontmatter is checked.** `test_agents.py` fails on a key Claude Code does not apply to plugin agents. Plugin agents do honour `effort:` (measured on Claude Code 2.1.351), but no agent's effort was lowered: that needs a replay of past tasks first ([internals](docs/internals.md#agent-effort)).

### Entry points

- **Per-run base and draft.** `/tempo:feature`, `/tempo:bug` and `/tempo:plan` take `--base <branch>`. That run builds on `<branch>` instead of `git.base_branch`, and its PR targets that branch. The run stops when `origin/<branch>` does not exist. When the branch is another open PR's head, the PR body gets a "Depends on" line. They also take `--draft`: the PR opens as a draft, CI-WAIT is skipped and GATE-PR waits for you (the same path as a HIGH known risk). TEMPO never marks it ready. Both are kept in state.json (`pr_base`, `draft`) and shown in state.md §1.
- **PR adjustments.** `/tempo:feature --onto <task-id> <change>` (or `/tempo:bug`) changes an open PR of an earlier task instead of starting a new one. It runs as a review round on that PR's branch (orchestrator 3.10.7). Every criterion the PR already met is re-checked so it does not regress. Each adjustment is logged under "PR adjustments" in the PR body. A draft PR at GATE-PR and a green PR waiting on its merge can be adjusted; the task then waits again. It is refused for a merged or closed PR, for uncommitted edits, for a local branch that has diverged from the PR, and while the task waits on a question (it shows the question). A task in CI-WAIT whose watcher still runs elsewhere (another session, or a fleet worker) is refused too: two sessions would run CI rounds on one branch.
- **New `/tempo:qa`.** Report-only QA of any PR or branch, in the running product, in a detached worktree. Criteria come from the TEMPO task that owns the PR, else the ticket, else the PR body, else your words. You approve the list first (GATE-CRITERIA) unless you pass `--auto`. Failures go to the PR author and nothing is fixed. It posts on the PR only with `--post`; the post is redacted, is its own comment, and can be a FAIL report, marked "report only". New flow QA, task id `QA-<KEY>`, linked on the ticket ledger.
- **New `/tempo:investigate`.** Read-only answers to up to six closed questions about the code. Each answer is FACT (path:line or a command), INFERENCE or NOT FOUND, and questions only people can answer are listed with who can. It writes `.tempo/INV-<KEY>/investigation.md`. A later `/tempo:feature|bug|plan --from <inv-id>` builds on it. Answers about files that changed, moved or were deleted since the investigation are marked stale and checked again. With no `--from`, an investigation of the same ticket is only mentioned.
- The investigator agent no longer has Edit. The write guard lets it write only `hypotheses.md` and `investigation.md`.
- New checker rules: ANSWERS (investigation), CRITERIA (the /tempo:qa criteria list), STANDALONE (a standalone QA report names no Work Order).
- New script `tempo_inv.py` (find, check). New templates `qa-criteria.md` and `investigation.md`.

### Dashboard and panel

- **See what needs you.** Every task now has a section (needs you, running, done) and a one-line reason, in the dashboard, in `tempo_dash.py list` and in the panel. A finished task can still need you: its criteria are not met, a follow-up is ready, or its PR has red CI, a conflict, has fallen behind its base, or has changes requested.
- Criteria met x/y comes from the newest QA report's §3. A finished QA or investigation run with no PR counts as finished, with no review round owed.
- A task stays listed past `--hours` while one of its PRs is not recorded MERGED or CLOSED. A missing state counts as open. It drops off once GitHub's last good answer says merged or closed, even when a later look fails. Task folders whose `state.json` cannot be read are listed as unreadable, not dropped.
- New `tempo_dash.py list [--json] [--hours N] [--lite] [--only-roots]` lists the tasks in the terminal. `/tempo:resume` with no id uses it with `--only-roots`, so it offers only this repo's (and the workspace's) tasks, never another repo's task with the same id.
- **Open PRs.** The page's Open PRs strip and `tempo_dash.py prs` show the open PRs of the listed tasks, grouped by repo, in `depends_on` merge order, with what GitHub says now (CI, mergeability, review). gh runs only when the page, the panel or `tempo_dash.py prs` asks, only for open PRs (not recorded merged or closed, and not seen merged or closed by GitHub's last good answer), at most once per PR every 120 s, and only to read. A look marked "unverified" means gh failed, or nobody has asked in the last 10 minutes.
- New `tempo_ci.py snapshot`: one look at each PR, no waiting. New `tempo_state.py pr <dir> refresh`: records PRs that merged or closed on GitHub. `/tempo:cleanup` runs it.
- **Review not run.** The chip reads the review audit TEMPO recorded for the task (`state.json` `review_audit`). The dashboard never runs the audit itself. A FAIL shows each lens that did not run and the files changed since the newest reviewed head; an OK or accepted audit shows nothing.
- **TEMPO panel, inside the plugin.** In an interactive Claude Code session, `/tempo-panel [task-id]` opens a pane beside the chat with NEEDS YOU, RUNNING and DONE (a workspace's children under their parent), a detail view and an Open PRs tab (it asks GitHub only while its list is on screen, not while a task opened from it is). The status line counts what needs you and what runs. You get notifications only for changes seen while the panel watches: never for a task it sees for the first time, and no "waits on you" for the task this session runs (a workspace parent's session runs its children too). One child stop gives one notification, never a second one for its workspace parent. The model can call a read-only `tasks` tool. Its actions only fill the prompt (Resume, Follow-up) or copy a path; nothing runs until you send it. It does nothing in `claude -p` or fleet workers, and stays quiet when the tempo scripts are missing.

### Fleet

- **`/tempo:fleet` and `tempo_fleet.py`.** You can run several TEMPO tasks at once, one Claude Code session each, from one batch you approve once. `/tempo:fleet` triages the batch with the rubric, asks every NEEDS-JORGE question in one message, and launches on your yes. Each worker runs on autopilot (`--auto`); `--explain` is refused. The session runs in a herdr terminal (`hc`) when herdr's server answers, else in tmux, else as headless `claude -p` (`fleet.backend` forces one).
- Workers are controlled, not just waited on. A worker waiting on a question is seen from its state.json, and your answer goes into its live session as `/tempo:resume <task> <answer>` (headless: a new run). It is sent once: the worker stays RUNNING while its resume catches up, and you are not notified again until it asks a new question. A usage limit is waited out and the worker resumes by itself (`fleet.limit_retries`, `limit_max_hours`, optional `fleet.on_limit`). A session showing a dialog is reported BLOCKED, and a quiet one STALLED.
- `--repo` may be a git checkout or a TEMPO workspace root (`.tempo/workspace.yaml`, no git repo): the workers then run workspace tasks there, with the workspace's config.
- Workers queue past `limits.max_parallel_tasks` (default 3, counted across every repo on the machine), behind `--after`/`--stack-on`, and behind the shared usage limit. The queue always states its reason. A worker that comes back on its own (a headless CI verdict, a usage limit's reset) waits for a slot the same way; one you answer or resume runs at once, even over the cap. `--after` a workspace worker waits for its children's PRs, or for it to be DONE.
- `stop` ends only sessions the fleet started and marks the task ABORTED. `resume` continues a stalled, failed or stopped worker; the fleet keeps watching the new session (headless: the new run) until its resume writes the task's state, so a usage limit that refuses that run is waited out and your words go again after the reset. Without words it never resumes a task that waits on a question: it resends the answer you already gave, else it shows the question. A workspace child that stops for you is such a question too: its `TEMPO WAITING:` line is reported from the child's folder, `answer` takes it, and a bare `resume` is refused. A draft or HIGH-risk GATE-PR (`pr.md` outside CI-WAIT) is a question as well: only your words answer it (resume step 5 now says how). A green PR waiting on its merge (`pr.md` at CI-WAIT) is no question, and a bare `resume` picks it up; a headless worker's green PR is watched by the fleet until it merges, and a bare `resume` there starts a run now. Words for a worker that is starting a run are refused, and an answer that comes in while a session starts or while the supervisor looks is never dropped or reported over. `resume KEY <words>` on a worker waiting out a limit sends the words; a worker whose session ended before its task folder existed starts again from its request. A gate asked again on the same file after your answer is reported again (`wait_seq`), and every key gets its own terminal name. `repair` takes over workers whose supervisor died. `resume KEY <words>` never starts a second run next to a running headless worker (it refuses; wait for the run or stop it), and refuses a worker about to relaunch, whose words would be replaced. At a headless worker's CI-WAIT your words stop the fleet's watch and start the new run; a CI verdict that comes in meanwhile never replaces them.
- `ledger.tsv` in `~/.cache/tempo/fleet/` keeps minutes, turns, USD (headless only, when the run reports it), limits, denied permissions (counted once), PR and status for each worker. You get an OS notification when a worker waits on you, stalls or ends.
- Workers default to `--permission-mode bypassPermissions`; TEMPO's guard hooks stay on. `fleet.permission_mode` keeps prompts ([fleet.md](docs/fleet.md#permission-mode)).
- Config: new `limits.max_parallel_tasks` and a `fleet:` block (`backend`, `permission_mode`, `models`/`effort` per lane, `keep_plugins`, `ci_detach`, `limit_retries`, `limit_max_hours`, `limit_wait_minutes`, `on_limit`, `max_usd`, `stall_minutes`, `poll_seconds`, `notify`).
- `state.json` gains `fleet: <KEY>` for a task a fleet worker started. Orchestrator 0.22 names the script; 3.12.1 step 1.1: a headless fleet worker leaves the CI watch to the fleet, which watches every OPEN PR of the task with that PR's own checkout and files (step 0) and resumes it with `ci-verdict:` on the first verdict, naming the PR when there are several (resume 4.2.0). A workspace parent's children's PRs are watched in each child's repo with its own files, and the verdict names the PR (resume 4.2.1). Only a run that ended at its watch (Next `CI-WAIT: watch PR <n>`) is detached: a run, or an idle hc or tmux session, that stops inside a CI round is STALLED or checked for a usage limit, never watched. A usage limit's reset that cannot type its resume past a dialog shows BLOCKED, and the fleet types it once the dialog is gone; a reset never types into a worker being stopped or one your words reached first. An hc or tmux session parked at its CI watch whose verdict turn the account refused is a usage limit too, not a silent CI-WAIT. A worker whose first hc or tmux launch failed is STALLED and its supervisor ends (`resume` starts it). guard_spawn allows the `tempo_fleet.py status --wait` notifier in the background when it is the whole command.

### Fixed

- A workspace task's COSTLY decisions now reach GATE-PLAN. The architect's PLAN mode (6.1) judges triage's COSTLY questions again and marks each that still qualifies `COSTLY:` in `plan.md` §7, which has a slot for it, and its reply counts them. Before, nothing wrote the marker, so autopilot approved a cross-repo contract decision at GATE-PLAN without the stop.
- The review audit no longer fails a head CI-WAIT rebased onto a newer base. With no reviewed head on the rebased head's line, it compares the newest round (not r1) from where that round left the base, and finds the base on the base branch when `set --base-commit` never ran. Orchestrator 3.12.1 step 2.5 now records the `BASE:` of every `UPDATE: DONE`, as 3.9 does for REBASE.
- The review audit no longer fails a task after a CI round whose fix changed only test files, test helpers or fixtures, or CI configuration: the rounds orchestrator 3.12.1 step 5 does not review. A NOTE line lists those paths instead. Production code changed after the newest reviewed head is still UNREVIEWED.
- `/tempo:cleanup` and SHIP's finish now remove the worktree of a repo with submodules once nothing in it changed, and never delete submodule commits made in a task worktree: such a worktree is removed with `--force` only when every commit its submodules hold (HEAD, local branches, stash) is on the submodule's remote or in the main checkout's copy. Every submodule git dir in the worktree's own git dir counts, a deinitialized submodule's included, and one git cannot read keeps the worktree. Otherwise it is KEPT, and the commits are named.
- `/tempo:cleanup` never deletes the branch a `/tempo:qa` or `/tempo:investigate` task looked at, such as the PR author's head branch. It is listed as kept, and only that task's own worktree is removed.
- `/tempo:qa --post` posts its own comment. Before, it could take the owning task's QA comment, or an earlier `/tempo:qa` of the same head, for its report and never post. A QA comment that names a local `QA-<KEY>` or `INV-<KEY>` id (also from GitHub issue numbers and lowercase keys) is caught before posting, like a `T-NNN` id.
- `--from <inv-id>`: the stale check flags an answer whose cited file was renamed, moved or deleted, and checks absolute-path and extensionless citations (`Makefile:12`).
- Fleet: hc workers read the nested status `hc get --json` returns. A dialog shows BLOCKED, a long working turn is no longer marked STALLED, and a usage limit is no longer read off the screen of a working session. A headless run is read from its final summary event; a limit is spotted from the rate-limit event, a 429 or the limit message.
- The compact hook names orchestrator §12 for a `/tempo:qa` task and §13 for a `/tempo:investigate` task, not the feature flow's QA section or the bug flow's Investigate section.
- `/tempo:resume` of a `/tempo:investigate` task no longer moves its base commit to the new HEAD, which hid stale answers from `--from`. Resume skips the base sync for flow INV as it does for QA, and `tempo_state.py set` refuses `--base-commit` on flow INV.
- `--draft` is ignored for a workspace task, whose child PRs already open draft and are marked ready at 6.8 after the joint QA and audit. Before, every child got `draft` and 6.8 then marked them ready and could not enter CI-WAIT. `tempo_state.py` refuses `--draft` on a WORKSPACE flow or with `--parent`.
- check_doc accepts a FACT that cites an extensionless or absolute path:line (`Makefile:3`), as the investigator prompt and `tempo_inv.py` do. A time such as `10:30` is still no citation.
- `/tempo:qa` no longer takes itself, an earlier `/tempo:qa` or an investigation of the same head branch as the task that owns the PR (orchestrator 12.6.1): flows QA and INV are left out.
- `test_ci.py`: the one-blip watch test no longer fails when the clock has not moved between the start and the first look.
- A `--draft` or HIGH-known-risk run no longer ends DONE at GATE-PR with its wait still on. SHIP's last step now stops there WAITING-ON-JORGE on `pr.md` until your words end it (resume step 5), and `tempo_state.py set` refuses `--stage DONE` while that wait stands. Any DONE now clears the task's wait.
- The review audit reads tasks that recorded the Agent tool's live output file as a reviewer's `--output`: the label (`reviewer-<name>`, or `reviewer--r<N>` with the lens as the id's last word) says which review it wrote, and `reviews --record` keeps such an agent's id, so the review still counts once Claude Code prunes its metadata. Orchestrator 2.7 now says the output is the artifact the agent writes, and `agent start` refuses a `reviewer-` label whose output is not a `review/` file.
- `--onto` holds the CI watch of a green PR waiting on its merge (`pr.md` at CI-WAIT) as it does for a task RUNNING in CI-WAIT: a fleet worker or another session that still watches it stops the adjustment. Before, a headless fleet worker's watch and the `--onto` session could both run CI rounds on one branch.
- `decide` refuses a GATE-CLARIFY question that the Task Card marks `COSTLY:` (`Q-n ... COSTLY:`), and verifier AUDIT check 1 fails such a line: it becomes an assumption, never a decision (orchestrator 4.5.2).
- `/tempo:fleet` refuses `--onto` in a batch item: it starts no task the fleet can follow, so its worker always ended STALLED.
- Fleet: a bare `resume` of a DONE task in a live hc or tmux session is DONE again once the session sits idle for a minute, instead of STALLED. An `hc get` that fails with anything but `not_found` is no longer read as the session's end: the supervisor looks again later, and `stop` says the session may still run. When it stays down past `stall_minutes` of quiet, a worker that should be working is STALLED and you are told; one that waits on you, on a merge at CI-WAIT or on a usage limit stays as it is.
- Panel: a workspace child that ends FAILED, ABORTED or DONE gives one notification, not a second one for its parent.

## Several PRs per task (0.43.1, #170, #171)

**A task that opened a second PR, in a dependency's repo, watched and reported only the main one.** The state held a single PR, so the orchestrator opened the library PR by hand, outside the task's model. CI-WAIT watched only the main PR, the end-of-run report came after its first verdict with a check still running on the other, that PR's red lint and test checks (pre-existing on its base) were neither compared nor named, and nobody read its reviews or comments.

- **A list of PRs, not a workspace task.** `state.json` gains `prs` (each with `url`, `repo`, `number`, `key`, `base`, `checkout`, `depends_on`, `state`) and `followups`. Chosen over promoting the task to a workspace task (section 6) because that path starts from a cross-repo plan with a child task, spec and QA per repo, and a dependency PR found mid-way is a small change in a repo the task never planned for; promotion would redo triage, spec and QA for it. A change that needs its own plan and QA still goes through section 6. `set --pr` still records the main PR (flagged `main`, whatever order `pr add` and `set --pr` ran in; `12`, `#12` and the URL name the same entry) and `pr` stays its URL, so the dashboard, `tempo_branches.py`, `tempo_distill.py` and every older reader work unchanged; a state.json written before this reads as a one-entry list.
- **`tempo_state.py pr <dir> add|merged|closed|list`** records each further PR with its own base branch and local checkout, and what must merge first (`--depends-on`). `state.md` §1 lists them and the dashboard shows a chip for each.
- **`tempo_state.py followup <dir> add|done|drop|list`** tracks work that waits on a PR merging (such as moving the dependency pin). `pr merged` prints a `READY:` line for each follow-up whose PRs all merged; `set --stage DONE` is refused while one is open (`--leave-open` ends the task with it named), and `/tempo:resume` reads them.
- **CI-WAIT watches every PR the same way** (orchestrator 3.12.1 step 0): one watch per open PR, each with its own ack and known-red files, and the same red-check rounds, reviews and comments, in that PR's own repo checkout.
- **`tempo_ci.py settle`** is the end-of-run check (3.12.3): it waits until no check is pending on any open PR (a PR with no check at all waits `--grace` seconds, then shows `none configured`), then prints each PR's counts and each red check as `NEW` or `PRE-EXISTING`, compared with that PR's own base branch in the repository of the PR's own URL (check runs and commit statuses), or `UNKNOWN` when the base's run is still going, the base has no check of that name (so nothing shows the failure is new) or it cannot be read. It runs as a background command like `watch` (the spawn guard allows it by name). The report says done only when nothing is pending, no new red check stands and no follow-up is open.
- **Distill keeps such a task** (#171): `tempo_distill.py` no longer offers a task for archiving while another PR of its list is open or a follow-up is open.
- **Known limit.** `tempo_branches.py finish` cleans the task branch of the repo it runs in (`task_branch` of the state), not the branches of PRs recorded in other repos; those branches stay until their repo's own cleanup. Teardown and `finish` wait for every PR and follow-up of the list (3.12.1 step 2.1).

## Ticket ledger across runs (0.43.0, #162)

**A large ticket takes several runs, and nothing tracked its scope across them.** The first run shipped and moved the child stories to code review at merge; review findings, a fix in another repo and non-code tracker steps needed more tasks, started by hand under invented folder ids (`claim --id <ticket>` answered `EXISTS`), and two stories sat in code review only partly done.

- **The ledger.** `.tempo/tickets/<KEY>/ledger.md` (template `ledger.md`, written only by the new `tempo_ticket.py`): one line per child story, acceptance criterion, dependency (with its owner) and non-code step, each with a state (`OPEN`, `PARTLY`, `DONE`, `BLOCKED`, `ELSEWHERE`), and the task and PR that cover it. The orchestrator builds it once, before triage, when the ticket has child stories or this is a second task on the key (1.6.4). Every task on the key reads it, records the items it covers after triage and writes them back at SHIP.
- **Several tasks per ticket.** `tempo_state.py claim .tempo --id <KEY> --more` claims `<KEY>-2`, `<KEY>-3` ... when the key already holds a task, and lists it on the ledger. No invented ids. A task still running or waiting is resumed, as before.
- **Ticket sync follows the ledger.** `tempo_ticket.py cards` prints `READY`, `HOLD` or `MOVED` per card. A child card moves to code review (`sync pr`) or to its merged status only when every one of its items is `DONE`; the ticket itself only when the whole ledger is. A held card is named, with the items that hold it, in the progress line (orchestrator 1.10.2.2). A card with no item (an empty ledger, or a child no item names, passed with `cards --card`) holds too, and a held sync is recorded in the state (`synced --result HOLD`).
- **`/tempo:ticket <KEY>`** answers "what's done, what's left" from the ledger: the items left with their owners, which cards the sync may move, and the tasks that worked on the key. `refresh` adds scope the tracker gained.

## Ticket bodies are never silently skipped (0.42.4, #164)

Sessions kept logging "I didn't read the card body, because atl isn't on this shell's PATH". `tempo_config.py ticket <KEY>` now reads the body itself through `atl_script()` (newest cached atlassian-multi by version) or `gh issue view`, with no PATH needed. A failed read prints `TICKET-READ: FAILED <why and the fix>` and exits non-zero, and triage, the orchestrator and the config skill treat it as a MISSING source and ask, never sizing from the title alone. atlassian-multi 0.2.0 adds `atl init` and `atl doctor` (a version-independent shim on PATH), a `bin/atl` launcher, and a per-project `.atlassian.json` default for the Jira project and Confluence space (#163).

## `/tempo:report` keeps project data out of the public repo (0.42.3, #165)

The TEMPO repo is public, and a report used to carry the project's paths, machine name, branch, commit subject and up to 8,000 characters of `state.md`. Now `context` is safe by default (OS, python, local task id, flow, lane, stage, status, with paths as `<repo>`, `<home>`, `<plugin>`, `<workspace>`), `--full-context` is for a private target only, and `file` scrubs a body for a public target (paths, emails, ticket keys, the remote's org, repo and host), then shows it for review before filing. A scrub hit that is TEMPO's own reference, such as `ADR-0002` or `#165` under a configured `ticket_pattern`, is rewritten with a placeholder like any other hit. Existing `tempo` issues that may carry project data are listed in PR #167.

## Ticket sync, refused writes, run env, CI-WAIT reviews (0.42.2, #155-#159)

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

## Docs build asks its questions (0.42.1)

`/tempo:docs build` ended its plan on a list of questions for you to answer in text, capped at 10.

- It now asks them with AskUserQuestion, in rounds of up to 4 by topic: decisions and ADRs, scope, challenges, where the docs live, config, and product.
- Each question names the doc or ADR it feeds and its evidence. It offers options found in the code with the recommendation first, and the free-text field takes any other answer.
- A question about why something was chosen also offers `Unknown: write TO BE COMPLETED`.
- There is no cap: it asks as many questions as the docs need, with follow-up rounds until no gap is left. The plan's approval is the last question.
- Without the tool, the questions come in one numbered message with options and a recommendation each.

## Project docs and ADRs (0.42.0)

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

## QA screenshots show inline on every gh (0.41.1, #151)

gh 2.100 matched a body reference to an `--attach` file only from its own working directory. `post` ran gh in the repo, so it matched none: every screenshot in the QA comment was a broken image, and the uploads were stacked unlabelled at the end. `post` now runs gh in the body's folder and names the body file and each attached file from there, so every gh version matches each reference, whether it resolves from the working directory (2.100) or from the body file's folder (later versions). After posting, `post` reads the comment back. When gh still left a reference local and appended its upload, `post` moves the upload back to its reference and updates the comment (`FIXED: <n> screenshots ...`). When the uploads cannot be matched (the comment was edited since, say), it prints `ERROR:` instead of `POSTED:`. Posting again checks a comment that is already up and fixes it when its uploads can still be matched: running `post` once more repairs a comment an older TEMPO left broken, as long as its screenshots are still in `qa/` and nobody edited the comment. A reference inside a code excerpt is text, so `post` neither attaches nor checks it. gh is given the repo's URL, so a GitHub Enterprise remote keeps its host.

## One project language (0.41.0, #150)

Some projects keep their tickets, PRs and comments in a language other than the one Jorge uses with TEMPO.

- **`language:`** (top level, workspace `defaults:` or a repo entry; BCP 47, default `en`) sets the language of the handoff prose in `.tempo/`, issues and tracker comments. `git.commit.language` (commits) and `pr.language` (PR title, body, QA comment, review replies) now default to `null` and follow it. An explicit value still wins. `names` prints `language`, `commit_language` and `pr_language`, and `keys` and `record` show a key that follows as `null`.
- **The structure stays English.** Title lines, headings, tags, result words, the words templates offer as choices (severities, `Method:` values, `Live: NONE` classes), labels and whole `- DW-n:` lines stay as the templates give them, because the checker and the orchestrator read them (document-standard §1.5).
- **Talk stays in Jorge's language.** Progress lines, gates and questions follow the language he writes in, and a question quoted from an artifact is relayed in it. `/tempo:report` issues stay in English.
- **QA comment words.** `tempo_evidence.py labels` prints the comment's fixed words. `render --labels <file>` takes their translation, which the orchestrator writes once per task as `qa/labels-<pr_language>.json`. Render refuses unknown keys and placeholders that were changed, dropped, repeated or escaped.
- **Upgrade.** A config `/tempo:init` wrote before 0.41.0 may pin `git.commit.language: en` (it kept the `git` block whole); delete it when commits should follow `language`. A `pr.language` it detected or you answered was left out of the file as the old default, so PRs now follow `language`: `keys` shows it CHANGED and an init rerun asks whether to pin it. A record kept at the default is not flagged.
- **Checker.** A `### F-n` finding heading without HIGH, MEDIUM or LOW fails `SEVERITY`, so a translated severity cannot skip the MEDIUM checks.

## Whole test folders once per task (0.40.0, #142)

A Windows user's sessions ran 3 to 5 times slower than on macOS, mostly from whole unit-test folders: under `gates.full_bars: ci` every review, QA and CI fix round that touched production code ran each touched package's whole folder again (one folder of about 11,000 tests took 40 to 100 minutes). In one story, whole-folder runs took 14.6 of 28 hours, and the 18 fix-round runs among them were all green.

- **Once, at the final integrate.** Under LOCAL and NARROW bars each touched package's whole unit-test folder runs once per task, at LAST (the integrate after the last wave). An integrate that repeats LAST after it failed is LAST again until one passes.
- **Cheap red first.** LAST runs the targeted set first (the orders' §5 tests, mirror tests, ALWAYS files, SLOW files name-filtered; under LOCAL also the typecheck and lint) and stops before any whole folder when it fails.
- **Fix rounds run the targeted set.** Review, QA and CI-WAIT fix integrates run, on the fix diff only, the fix orders' §5 tests, the mirror tests of its changed lib files, the ALWAYS files, SLOW files name-filtered, the typecheck of the fix's packages and their dependents, and lint. The fix diff runs from the previous integrated head, which LOCAL integrates now get as NARROW ones do. A package the fix diff does not touch runs no tests but its ALWAYS files, and a rebase is not a fix: after a REBASE or UPDATE the fix diff is the round's own commits. The PR's CI (LOCAL) or `/tempo:verify` (NARROW) runs the whole suites.
- **NARROW keeps build.** With no CI to check the artifact, a NARROW fix that touches production code still runs `build` (instead of the typecheck). Its targets come from the new `targets --fix`: a `run: final` target with `scoped_command` runs scoped to the fix diff, and one without prints `# DEFERRED whole suite`, since it ran whole at the final integrate. Only the whole folders and whole suites go.
- Unchanged: FULL bars still run at most once per task (a fix round passes `bars --final` only while FULL never ran), a test-only fix still runs only its files, its package's ALWAYS files and typecheck, and CI-WAIT still runs each failing test from the round file locally before it pushes.

## Whole test folders take a slot, Windows starts .cmd programs, quiet logs are named (0.39.3, #143, #144, #145)

A Windows user's tasks ran 3 to 5 times slower than on macOS. Most of it was whole unit-test folder runs (the coach app, about 11,000 tests, 40 to 100 minutes each) running two at once, plus Windows-only failures.

- **A whole test folder is heavy (#143).** `tempo_run.py` gave a slot to the whole suite but never to test-one, so `cd {package} && flutter test`, `flutter test test/` or `flutter test -j 4` ran beside each other and each took twice as long; `--heavy` was overridden. Now test-one (or `commands.test_local`, or a target's `scoped_command`) whose `{tests}` names no test file (empty, folders only, options only) always takes a slot. Test files only stay free; files mixed with folders or options leave it to `--heavy`.
- **Memory on Windows (#143).** `tempo_run.py` and `tempo_config.py machine` read total and free memory with `GlobalMemoryStatusEx`, so `limits.heavy_min_free_mb` holds a heavy run there and `machine` suggests it. Windows still has no load average: `heavy_max_load` never holds a run there, and `machine` says so.
- **`.bat` and `.cmd` programs start (#144).** On Windows a run given as several arguments (`-- flutter test ...`) failed every time when the program was a `.bat` or `.cmd` (flutter, pnpm, npm): CreateProcess finds only `.exe`. Several arguments now run through Git Bash there, as one command line always did (without Git Bash, the program is found on PATH with PATHEXT). A command that cannot start at all, on any system, ends with `EXIT: 127` and `CANNOT START: <program>: <why>` instead of `WORKER DIED` and `KILLED: signal unknown`.
- **A quiet log is named (#145).** `wait` adds `LOG QUIET: <m:ss>  LAST: <last log line>` to the `RUNNING` line of a running command (not one waiting for a slot, lock or room) whose log has not grown for 8 minutes (`QUIET_MINUTES`). Nothing is stopped. Builder, integrator, QA and reproducer stop a quiet test run and run it again once; a second stall is reported BLOCKED.

## QA screenshots are comment attachments, not commits (0.39.1)

0.39.0 committed the QA screenshots and evidence files to an orphan `qa-evidence` branch through the git data API. Evidence does not belong in git: it grew every clone, stayed in history for good and needed its own branch rules. Now `tempo_evidence.py post` attaches the screenshots to the comment with `gh pr comment --attach` (the GitHub CLI's upload; gh rewrites each `![alt](AC-2.png)` reference in the body to the uploaded file, up to 50 per comment). Images (png, gif, jpg, svg) and videos (mp4, mov, webm) up to 10 MB are attached; a video shows as a player. Text evidence goes in only as redacted excerpts, and the whole file stays local, as does any other type (`.webp`, a trace `.zip`). On a private repo, GitHub shows attachments only to people with access. A gh without `--attach` posts the comment with the screenshots named. `pr.evidence_branch` is ignored (`check` warns; remove it). A `qa-evidence` branch 0.39.0 made is no longer written to; delete it when you like. The comment body must sit in the task's `qa/` folder, so its references never name a local path, and `post` runs gh in that folder with each file named from there, so gh matches each reference to its file (see 0.41.1).

## QA evidence on the PR (0.39.0)

The QA report stayed in `.tempo/`, and the screenshots with it: the PR said "QA: PASS" and nothing a reviewer could look at. Now the QA report a push rests on goes into the PR as one comment (orchestrator 3.12.2). Per criterion it carries the criterion, the steps, what was seen, the screenshots inline, the saved responses, console logs and test output as excerpts, the design side-by-sides, and the regression run; Done-when steps too. It is posted at SHIP, after every later push a QA round checked (a PR comment fixed, a CI round, a rebase), and for a workspace task the joint QA on every child PR.

- **Where the images live.** Up to 0.39.0 they were committed to a `qa-evidence` branch; see 0.39.1.
- **What never leaves.** Text evidence is redacted in the excerpts: auth and cookie headers (indented, curl `-H`, `-u`, `-b`, HAR entries), bearer and basic tokens, JWTs, PEM private keys, GitHub, OpenAI, Slack, AWS and Google key shapes, passwords, secrets and tokens in JSON, YAML and `key=value` (quoted or not), credentials in URLs, and this machine's home path in any spelling. The repo path, `git.worktree_root` and any `.tempo/` path become `<repo>`, `<worktree>` and `<local path>`. Files that are neither text nor an image GitHub takes (a trace `.zip`) never leave. The QA account and seed line is left out; prose keeps its words ("a token generated for the user" stays), and `@name` and `#12` are posted so they notify and link nothing. `post` refuses a body that still has a leak.
- **Once per round, on the pushed tree.** The comment carries a marker for its round and head; `post` reads every page of the PR's comments and skips one it already has, and a push the post follows writes it into the Next action, so a resume posts it. `--head` names the pushed head: after FOLD it is the same tree and the comment says so; any other tree is refused, except a doc-only move after QA (`--doc-only-move`, 0.42.0), which the comment's footer names. A FAIL round is never posted, and earlier rounds' comments stay as they were.
- `pr.qa_comment: false` turns it off.

## Explain as a project default (0.38.0, #139)

`task.explain: true` in `.tempo/config.yaml` (or `config.local.yaml`) makes every `/tempo:feature`, `/tempo:bug` and `/tempo:plan` run as if `--explain` were given, the way `task.autopilot` stands for `--auto`. With both set, `/tempo:feature <request>` is `/tempo:feature --explain --auto <request>`. `--no-explain` turns it off for one task. `/tempo:init` asks both in one Working style question.

## The explanation is read, not clicked (0.37.1, #137)

A `--explain` run in auto mode sent the explanation, then opened a question dialog in the same turn. The dialog covered the message, came back "Build it (Recommended)", and the builder started before Jorge had read anything. Every stop that carries the explanation (GATE-EXPLAIN, and a GATE-SPEC or GATE-PLAN while it is pending) now opens no dialog, autopilot never answers it, and it asks nothing else in that turn: the turn ends on the explanation, and only Jorge's own reply (or `/tempo:resume <task-id> <answer>`) answers it.

## Explain before building (0.37.0)

`/tempo:feature --explain <request>` (or `/tempo:bug --explain`) stops once before HANDOFF (after the Spec in M and L lanes, after triage in S, after the root cause for a bug, a feature triage turned into a bug included) with `explain.md`: where the app already does this or part of it, one short paragraph on what is built, how and what changes, and the one to three choices that shaped it. It is written for someone who knows the app, not the code. Reply yes to build it, or say what to change: the Spec is amended and the explanation asked again. When GATE-SPEC stops anyway, it carries the explanation and there is one stop, not two. On `/tempo:plan` (or `--plan-only`) the explanation opens the GATE-PLAN message. Autopilot does not answer it, a workspace plan with `--explain` included. The state remembers it (`tempo_state.py init --explain`, `Explain: PENDING` in `state.md`) until Jorge answers (`set --explain off`), so a resume still stops, and the script refuses BUILD or any later stage while it is pending.

- **Already in the app.** Scouts (CODE-PATHS, PATTERNS-AND-TESTS, CROSS-REPO) report an `EXISTING:` line: a place that already does what the request asks, FULL or PART. The orchestrator writes it into `context.md` §4 as `Already in the app:`, so the architect reuses it with or without `--explain`. In S lane, `--explain` runs one PATTERNS-AND-TESTS scout so the check still happens.

## A task removes its own worktrees and branches, remote ones too (0.36.20, #134)

A split task (XIPP-24847: four slices, slice PRs #15 to #19 closed, everything shipped as one squash PR #20) ended with 20 clean worktrees, 15 local branches and 5 remote branches left behind. The agent tried a bulk `git worktree list | ... | xargs git worktree remove --force`, Claude Code stopped it, and Jorge got three `!` commands to run. `prune` keeps a pushed branch, and `shipped` needs the branch's own PR merged, so slice branches whose content shipped through another PR never qualified. Remote deletes were Jorge's by design.

- **`tempo_branches.py finish --repo R --task <dir>`.** One call at the end of a task, for the task and its slices and nothing else. It fetches first and prints a `REMOVED`, `DELETED`, `WOULD-REMOVE`, `WOULD-DELETE` (`--dry-run`) or `KEPT <reason>` line per item.
- **Worktrees.** A worktree is the task's only when it sits in `git.worktree_root` (`--worktree-root`) and its folder is named for the task or a slice, and it holds one of the task's branches or a detached HEAD in the base or in those branches (two checkouts can share an absolute root and a task id). The longest task id wins, so `T-001-2-wo-01` stays with task `T-001-2`. The main checkout, other tasks' worktrees and other checkouts' `.tempo/` are never touched. A worktree anywhere else that holds one of the task's branches is kept and named. One is removed only when it is not locked, `git status` lists nothing, and a detached HEAD has no commits found nowhere else. `--cfg "<cfg>"` runs its `worktree.teardown` lines first. Then `git worktree remove` without `--force`, so git still refuses a file written after the check. A task worktree whose folder is gone is removed by its path; there is no repo-wide `git worktree prune`.
- **Landed.** A branch's content is in the base when `git merge-tree --write-tree origin/<base> <branch>` gives the tree of `origin/<base>`: merging it would change nothing. A slice tip inside a task branch that landed counts too. On git older than 2.38 the branch is kept, and the line says why.
- **Local branches.** Work-order and repro branches go when their task branch holds their work (prune's rules) or their content landed. Task branches go when their content landed, or when their PR merged into the task's base at their tip (the PR keeps the commits).
- **Remote branches.** The task's and the slices' task branches go from origin when their PR is MERGED or CLOSED, none is open, the remote tip is the PR's `headRefOid`, the branch is not the base or the default branch, and the content is in the base. A PR merged into another branch, or merged and then reverted, does not count. The delete runs inside the script, with a lease on that tip; a rejected lease keeps the branch and prints git's reason. Each line names the PR, so the branch can be restored from the PR page. `tempo/` branches on a remote are still only reported (`pushed`).
- **Orchestrator.** SHIP (3.12) and CI-WAIT's `MERGED:` call `finish` in place of the hand-written worktree removal, `prune` and `shipped`. At GATE-PR the PR is still open, so the task branch stays until the merge. `git.delete_merged_local_branches: false` passes `--worktrees-only`.
- **`/tempo:cleanup`** runs `finish` for every DONE task, remote branches included.
- **HARD-TO-UNDO** still covers every other remote delete, and the push hook still denies a raw `git push --delete` in a TEMPO session.

## Init covers every key, asks what it cannot infer, and sizes the machine (0.36.0)

`/tempo:init` detected commands, branches, docs and QA surfaces, but the keys the code cannot answer (CI, tracker, PRs, working style, this machine's concurrency) stayed at their defaults unless you knew to edit them, and init never asked (#27). From 0.36.0:

- **Every key has a row.** `commands/init.md` §11 lists every schema key with its area and how init sets it: `infer`, `ask` or `default` on purpose. A test fails when a schema key has no row, so a new key cannot be skipped.
- **Infer first, then ask.** New detection for CI (workflow files, required checks, CI-only platforms), the tracker (ticket keys in branches, commits and PR titles) and PR habits (`gh pr list`). What stays open is asked with AskUserQuestion in rounds by topic (CI, task management, PRs, working style, machine), at most 4 questions each, the inferred value first as `(Recommended)`.
- **This machine.** `tempo_config.py machine` reads the CPUs, total and free memory and the load (`sysctl` on macOS, `/proc/meminfo` on Linux, `GlobalMemoryStatusEx` on Windows, which has no load) and prints `SUGGEST: limits.max_parallel_builders`, `limits.heavy_slots` and `limits.heavy_min_free_mb`, plus `TEST_WORKERS` for a `-j N` flag. Init writes the accepted values to `.tempo/config.local.yaml`, never `config.yaml`.
- **`limits.heavy_slots`.** A new key (default 0 = CPUs / 4) for the machine-wide heavy-run slots, so they can live in `config.local.yaml`. `tempo_run.py` reads `--slots`, then `TEMPO_HEAVY_SLOTS`, then the key (with `--task`), then CPUs / 4.
- **Recorded, safe to rerun.** `tempo_config.py record --source detected|answered|guess|default|machine <key> ...` writes each key's value and source to `.tempo/init-answers.yaml`; an unchanged entry keeps its date, so a rerun with nothing new writes nothing. `tempo_config.py keys [prefix ...]` prints every key's value, the file that set it, its recorded source and a flag (`CHANGED`, `GUESS`, `UNRECORDED`). A rerun asks only about unrecorded keys, guesses and detections the code now contradicts, keeps your answers, and takes a hand edit as an answer.
- **One area.** `/tempo:init ci`, `/tempo:init machine`, `/tempo:init pr` ... redo that area's keys only.
- **Not covered.** TEMPO has no key for PR reviewers or labels; init says so when you name some.
- **Upgrade order.** A config that sets `limits.heavy_slots` fails `check` on 0.35 and older, so update every machine first.

## Heavy runs wait for load (0.35.0)

Heavy runs were capped only by a fixed number of slots, so a heavy run took a free slot even on a machine already saturated by other tasks' scoped runs, emulators, dev servers or work outside TEMPO. From 0.35.0:

- **Load.** After it takes its slot, a heavy run waits while the 1-minute load average per CPU is above `limits.heavy_max_load` (default 1.5). It holds the slot while it waits, so the runs queued behind it do not all start the moment load drops. It starts as soon as load drops, with no restart. `STATE:` reads `waiting for load 14.2 / 10 CPUs`, and the summary adds the wait to `WAITED:` and names it in `WAITED FOR:`.
- **Memory.** `limits.heavy_min_free_mb` (default 0, off) also holds a heavy run while free memory is under that many MB (Linux `MemAvailable`; macOS free, inactive and speculative pages; Windows `GlobalMemoryStatusEx` from #143). A run killed with 137 is more often out of memory than out of CPU.
- **A cap.** After `limits.heavy_load_wait_minutes` (default 20) the run starts anyway, and `WAITED FOR:` ends with `started at the 20:00 cap`. A busy machine delays a run but never blocks it.
- **Per machine.** Set the keys in `config.local.yaml`, or with `TEMPO_HEAVY_MAX_LOAD`, `TEMPO_HEAVY_MIN_FREE_MB` and `TEMPO_HEAVY_LOAD_WAIT_MINUTES`, which override the config. `check` validates them. 0 turns a check off. Windows has no load average, so there only the memory check holds a heavy run.
- **Scoped runs never wait.** test-one with files, typecheck and lint are short and are the builders' inner loop, so they keep running freely.
- **Events.** `run-end` gains `load_wait`, the seconds spent waiting for load or memory, alongside `waited` (both waits) and `load1`.
- **Defaults are a guess.** No `run-end` events from real runs were at hand when the defaults were chosen. Read `load1`, `waited`, `load_wait` and `killed` after some runs, and tune the keys.
- **Upgrade order.** A config that sets any of these keys fails `check` on 0.34 and older, so update every machine first.

## Build and lint per package under NARROW (0.34.0)

0.31.0 dropped the bars for doc-only diffs, but a one-file code change in one package still ran the repo-wide `build` and `lint` at every NARROW integrate: about 5 minutes of workspace-wide analyze, format check and i18n check over every client package in the run behind #6. From 0.34.0:

- **`commands.build_scoped` and `commands.lint_scoped`.** Build and lint for one package, with `{package}` (`cd {package} && dart analyze`), like a target's `scoped_command`. Unset, nothing changes.
- **Integrator.** Under NARROW and LOCAL, each build and lint step runs the scoped form once per touched package, plus each package that depends on a touched shared module, as typecheck does. A file in no package, or a root file the build or lint reads (`analysis_options.yaml`, `.eslintrc*`, `tsconfig*.json`), still runs the repo-wide command. FULL bars always run the repo-wide `build` and `lint`.
- **Architect and builders.** §5 Verification lints each of the order's packages with the scoped command when it is set.
- **Check.** `tempo_config.py check` fails a scoped command that has no `{package}`.
- **Upgrade order.** A config that sets either key fails `check` on 0.33 and older, so update every machine first.

## Abandoned sessions and the archive (0.33.0)

`/tempo:distill` kept every FAILED, ABORTED, closed-unmerged and no-PR session forever, and never cleared `.tempo/archive/`, so both piled up with nothing offering to clear them (#24). From 0.33.0:

- **Abandoned sessions.** A new key, `distill.abandoned_after_days` (default 30, 0 = never). A session that never shipped and whose folder has had no write for that long shows as ABANDONED in `tempo_distill.py list --abandoned-after <days>`. A running task, an open PR, a PR state gh cannot read and a task with a worktree left stay KEPT at any age; a parent and its slices still go together.
- **Their rules count.** Distill reads an abandoned session's decisions, escalation answers, Task Card and PR body like a finished one's: a rule Jorge gave at a gate holds even when the PR died.
- **Only with an explicit yes.** Abandoned sessions come in their own list, and `--yes` never covers it. `apply` takes them only as `--abandoned <id>` with `--abandoned-after`, never as `--task`, and always with `--archive` (one that can still be resumed is never deleted); it refuses one written to since `list`.
- **Archive pruning.** A new key, `distill.archive_days` (default 90, 0 = never). `apply --archive` stamps each folder with `.archived`; `tempo_distill.py archive --days <n>` lists folders archived that long ago (a folder from before 0.33.0 counts from its last write), and `--delete <name> ...` deletes them. Distill shows them in their own list and deletes them only with an explicit yes.
- **Upgrade order.** A config that sets either key fails `check` on 0.32 and older, so update every machine first.

## Distill leaves no stale task records (0.32.2)

`tempo_distill.py apply` moved or deleted a session folder but left its record in `~/.cache/tempo/tasks/<tag>.json`, so records pointing at missing folders piled up. From 0.32.2:

- **`apply` cleans up.** Before it archives or deletes a folder, it removes every registry record that points at that folder. An archived session gets no new record: the tag is the folder's path, and the archive is not a live task.
- **Reading the registry prunes it.** `tempo_procs.py` drops the record of any folder that no longer exists when it reads the registry, so records left by a folder deleted by hand go too. A process still tagged with such a folder shows in `sweep` as LEFTOVER (`task UNREGISTERED`).

## Config tests run without uv (0.32.1)

`tests/test_config.py` ran `tempo_config.py` only through `uv run` and skipped the whole class without uv, so a machine without it printed `OK (skipped=N)` and 20 config tests never ran. From 0.32.1:

- **Same fallback as `tempo_procs.py`.** The tests run the script with `uv run --quiet` when uv is installed, else with the Python running the tests. `python3 -m unittest discover -s tests` needs either uv, or PyYAML and jsonschema importable by that `python3` (`pip install pyyaml jsonschema`).
- **A skip says so.** With neither, the run prints one line on stderr, `tempo: the config tests did not run: uv is not installed and <module> cannot be imported`, before the summary.

## Saved rules and /tempo:distill (0.32.0)

Rules Jorge gave during a session ("from now on, run the API tests with make") stayed in that session's folder, and the next task never saw them. The folders also piled up under `.tempo/` with nothing ever clearing them. From 0.32.0:

- **`.tempo/rules.md`.** A TEMPO-owned file of short rules for every later task, one line each, at most 200 characters and 40 rules, no rule twice. Only `tempo_distill.py rules add | drop | show` writes it. TEMPO never writes these rules into `CLAUDE.md` or `REVIEW.md`.
- **Loaded every run.** The orchestrator reads it at the start (1.3.4) and passes it to triage, the architect, builders, reviewers (as a rules file, review-rules §1.7) and QA. When Jorge gives a rule for every later task mid-run, the orchestrator saves it at once (5.9).
- **`/tempo:distill`.** Reads the finished sessions' decisions, escalation answers, Task Card and PR body, folds what should hold from now on into `rules.md`, shows the rules to add and drop and the sessions to archive, and waits for a yes (`--yes` skips it). Then it archives the folders to `.tempo/archive/`, or deletes them with `--delete`.
- **What it never touches.** `tempo_distill.py list` decides, and `apply` checks again: only a DONE task whose PR merged, a delivered plan, a slice of such a task, or a workspace task whose every repo task qualifies. Running, FAILED, ABORTED, open-PR, closed-unmerged and no-PR tasks stay, as does any task with a worktree left or a PR state gh cannot read.
- **The suggestion.** A new key, `distill.suggest_after` (default 10, 0 = never), is how many finished sessions may pile up. When a task ends past it, the orchestrator says so in one line, once per pile (orchestrator §11). Distill runs only when Jorge calls it.
- **Upgrade order.** A config that sets `distill:` fails `check` on 0.31 and older, so update every machine first.

## No bars for a doc-only change (0.31.0)

The first real run of the TEMPO app took a one-line wording change in `docs/*.md` through Work. The integrator spent 5 minutes on the repo's whole `build` and `lint` commands for a diff that touched no code, because `bars` printed `BARS: NARROW` for any routine change. From 0.31.0:

- **`BARS: NONE`.** `<cfg> bars --paths` prints `BARS: NONE  WHY: no code paths (docs only)`, and no `ALWAYS:` or `SLOW:` line, when every path is Markdown, a `.rst`, `.txt` or `.adoc` file under `docs/`, an image or `LICENSE`, and none matches `gates.full_paths`. It wins over every `gates.full_bars` value and `--critical`. A new key, `gates.no_code_paths`, adds globs to that set. Any other file under `docs/` (a docs site's config, components, `.mdx` pages) is code and keeps its bars.
- **Integrator.** Under NONE it merges and runs no test, typecheck, build, lint or target command, and writes `Bars: NONE` with the reason in §4 of `integration.md`. The template's §4 now starts with a `Bars:` line.
- **Work orders.** Architect HANDOFF gets the `BARS:` line too. A doc-only order's §5 is a content check (`grep` for the new wording, the old wording gone) instead of build and lint.
- **Upgrade order.** A config that sets `gates.no_code_paths` fails `check` on 0.30 and older, so update every machine first.

## Worktree links stay out of commits (0.30.3)

`worktree.link: [node_modules]` puts a symlink in each worktree, and the common `.gitignore` line `node_modules/` matches only a folder. On tempo-bench (TB-2 and a `/tempo:feature` run) a builder's `git add -A` committed the link, and it had to be removed and the report rewritten. From 0.30.3:

- **Setup.** `<cfg> setup` first adds every `worktree.link` and `worktree.copy` path to the repo's `info/exclude`, anchored and without a slash, so `git add -A` in any worktree skips them whatever `.gitignore` says.
- **Builders and the integrator.** They stage by path, never `git add -A`, `git add .` or `git commit -a`, and check the staged list and the merged diff for keep-out paths. The orchestrator's scope check sends such a path back to the builder to drop, not to the architect.
- **Check.** `tempo_config.py check` warns when a `worktree.link` path is ignored only as a folder (`node_modules/`) or not at all, and suggests the form without the slash. It also warns when the main checkout has no such path, so setup has nothing to link.
- **Links that resolve (#97).** Under Git Bash, `ln -s` copies or leaves a broken or self-pointing link unless Windows allows symlinks, and nothing checked: a worktree's `.fvm` pointed at itself and `melos run analyze` found no SDK. Each link step now checks that the path resolves to the main checkout's. On Windows (`uname` MINGW, MSYS or CYGWIN) it asks for a native symlink, then falls back to a directory junction (`cmd //c mklink //J`: MSYS would turn a bare `/J` into a path), then to a copy with a WARN that carries mklink's reason. A fallback copy is listed in the worktree's git dir (`tempo-copies`), so a rerun replaces it: it tries the link again and copies afresh only if that still fails, so the copy never goes stale. A result that still does not resolve prints `ERROR: worktree.link: ...` and the setup lines exit 1, on any OS. A leftover link from an earlier run (broken, self-pointing, stale) is replaced; any other real folder or file at the path is left alone with a WARN, never linked into.
- **Copies refresh, paths use forward slashes (#106).** Rerunning setup used to nest a `worktree.copy` folder inside its earlier copy (`cp -R src dst` onto an existing folder); it now copies the folder's contents into it and overwrites a file. On native Windows the setup and teardown lines printed `C:\...` paths into a bash script; they now print `C:/...`, which Git Bash reads in every tool.
- **Init.** `/tempo:init` makes link ignores symlink-safe and says to exclude `.tempo/**` from a test runner that walks the repo (vitest, jest, pytest), since worktrees live under `.tempo/worktrees/`.

## A Done-when step is never dropped (0.30.2)

On TP-62 the Done-when said a table is "posted on #92". Triage assumed posting was outside the sandbox and made the output a file for Jorge to post, the work order's OUT said "Nothing is posted to GitHub", and QA passed the card with the step "left to the owner". `gh` worked in the sandbox all along. From 0.30.2:

- **Triage.** The Task Card lists each Done-when step as `DW-n` (§4), outside actions included. No assumption drops, shrinks or reassigns one. A step triage thinks it cannot do is checked read-only first (`gh auth status`, `gh issue view`); if it still cannot, Outcome is not PRESENT and Jorge gets a NEEDS-JORGE question (rubric 2.10).
- **Architect.** Every `DW-n` maps to a criterion or a named later stage (Ship) in a Done-when map; an outside action is a criterion with its own Live line. Out of scope and an order's OUT never remove a step.
- **QA.** The report walks every `DW-n`. A step nobody did is FAIL; "left to the owner" is never a PASS.
- **Checker.** `check_doc.py` rule DONEWHEN fails a QA report that skips a Task Card step, passes one with no passing `By: AC-n`, or hands one to Jorge or the owner.
- The Done gate on the board is app-side (jorgelrj/TEMPO#107).

## Findings say whether a MEDIUM blocks (0.30.1)

The board's review bar (`blocking-medium`, the default) sends a card back for a MEDIUM only when the findings say `Blocking: yes` with a `Failure scenario:`. The verifier never wrote either, so on the board a confirmed MEDIUM that broke a Done-when line passed as "Review passed. Risk low." (tempo-bench TB-2, TB-3), while the terminal flow sent it back. From 0.30.1:

- **Verifier.** Every confirmed finding has a `Failure scenario:` and a `Blocking:` line. HIGH is yes, LOW is no. A MEDIUM is yes when it breaks an acceptance criterion or Done-when line (`Breaks: AC-n`), or is a correctness or security defect in a changed line (`Breaks: CODE`), and says why it can't wait. Any other MEDIUM is no and becomes a follow-up on the board. The terminal flow still sends every MEDIUM back, except a `Blocking: no` DOCS MEDIUM, which the docs sweep fixes (0.42.0).
- **Checker.** `check_doc.py` rule BLOCKING fails a confirmed MEDIUM without a real failure scenario or a `Blocking: yes|no` line, and a `Blocking: yes` without `Breaks:` and `Can't wait:`.

## Pushed task branches are rebased, not merged (0.30.0)

When a PR conflicted with its base, CI-WAIT's integrator UPDATE merged the base into the task branch, so PRs carried base merges and Jorge rebased them by hand. The task branch is a working branch built to land on the base, so 0.30.0 takes the base only by rebase:

- **UPDATE rebases.** Mode UPDATE rebases the task branch onto `origin/<base>` with REBASE's rules (mechanical conflicts only, generated files regenerated, typecheck, reset to the old head on any failure). REBASE no longer skips a pushed branch.
- **Lease push.** After the PR is open, every push of the task branch is `git push --force-with-lease=<branch>:<PR headRefOid>`. A rejected lease (someone else pushed) raises CI-STUCK. No other force-push is allowed, and a pushed branch is still never folded.

## QA proves it live (0.29.0)

The last three pod1um QA reports (PD-154, PD-156, PD-1603: 64 criteria) passed every criterion by Method TEST. None started the API, opened the web app or ran a phone build, and none saved a screenshot. 0.29.0 makes QA use the product as its user would:

- **Live criteria.** Each Spec criterion carries a `Live:` line: the surface (API, WEB, ANDROID, IOS, CLI), setup, steps, what to expect and the evidence file. QA depth is inferred per criterion (triage-rubric 3.11): a new feature, changed logic, a new screen or flow is LIVE; a cosmetic change, an added response field, a refactor or a config value reads `Live: NONE (<class>: <why>)` and passes on the test that asserts it. Unsure is LIVE. A task whose criteria are all TEST starts no app.
- **QA runs the app.** QA (now Opus in every lane) starts the surfaces `tempo_config.py qa` prints through `tempo_procs.py start`, then checks each criterion by curl, headless Playwright, or an emulator or simulator, and saves the evidence under `qa/`. A PASS cites that file; the checker refuses one that does not. Tests are supporting evidence only.
- **Designs are compared.** A design or prototype the ticket names is saved into `design/` before Triage. A criterion that changes a screen names its frame, and QA compares the app with it side by side (DESIGN, DESIGN-FLOW). An unreachable frame is BLOCKED with MISSING-SOURCE, never a stand-in.
- **Shortcuts reverted.** No `CI` criteria, no S-lane QA skip, no pattern-task skip, no citing integrator runs as proof of a LIVE criterion, no Sonnet QA. A BLOCKED criterion stops the PR. Fix rounds and CI rounds re-check the touched criteria at their depth, plus a smoke pass of the other LIVE criteria and the tests of the `Live: NONE` ones, before the push.
- **Config.** A `qa:` block (surfaces, accounts, seed) in the repo or workspace config; `/tempo:init` detects it.

## Merged task branches are deleted (0.28.1)

A squash-merged PR left its local task branch behind (`[origin/...: gone]`), because no ancestry check can see a squash.

- **`tempo_branches.py shipped`.** Deletes the task branch with `-D` only when `gh` reports its PR MERGED with this branch as head, the local tip equals the PR's `headRefOid`, every remote copy is gone or at that commit, and no worktree has it checked out. It works for squash, rebase and merge commits.
- **CI-WAIT runs it on MERGED**, after `git fetch --prune origin` and the work-branch prune. A KEPT line that names commits not in the PR is reported; that work did not ship.
- **`sweep` and `/tempo:cleanup` run it** for every DONE task with a `pr`, so leftovers from earlier runs clear in one pass.

## Local proof before CI (0.28.0)

CI-WAIT on a real repo spent most of its CI minutes on reds a laptop run would have caught, and re-ran deterministic failures it could not read.

- **LAST runs whole packages under `full_bars: ci`.** The final integrate, and a fix integrate that touches production code, run each touched package's whole unit-test folder, plus the LAST commands a project's standing decisions add (a server's whole unit suite and its touched int and end-to-end specs). Routine waves stay LOCAL. The build and platform targets stay in CI.
- **`collect` reads a self-cancelled job.** A fail-fast step that cancels its own run leaves the failing job `cancelled`, and `--log-failed` prints nothing. `collect` now reads the job's steps and keeps the failed step's log. Jobs cancelled with no failed step of their own count under a new `CANCELLED: <n>` field, not NO-EVIDENCE, unless nothing in the round failed on its own.
- **CI-WAIT reproduces before it pushes.** Each failing test from the round runs locally first. A test that fails locally is a finding; one that passes twice locally, outside the diff, is a flake candidate: when it is the round's only red, the run's failed and cancelled jobs are re-run once (`gh run rerun --failed`, which counts as a round), and red again makes it a finding. Format, analyze, lint, typecheck and compile failures are never re-run. The fix push waits until the round's failing tests pass locally, and a round's fixes and any base merge go in one push.

## CI tier and CI-WAIT (0.27.0)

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

## Sweep before each run (0.26.1)

From PD-47 in pod1um: Flutter runs in a task worktree leave plugin sources under `build/ios/SourcePackages/` and an untracked `ios/Podfile`. The next run's pub resolution and `dart format` pick them up and fail, and every prompt had to tell agents to clear them by hand.

- **`worktree.before_run`.** `tempo_run.py` runs these commands at the root of a linked worktree before each command it runs, and before it records `TREE`. They never run in the main checkout or outside git. When it cannot resolve the config, it says so in one `CONFIG: not resolved` line and runs the command without them.
- A step that fails prints `BEFORE RUN: exit <n>: <step>` in the summary. The command runs anyway.
- **Upgrade order.** A config that sets `worktree.before_run` fails `check` on 0.26.0 and older, so update every machine first.

## Faster test step (0.26.0)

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

## Several trackers and ticket sync (0.25.0)

- `task.trackers` lists every tracker a project takes tickets from (GitHub issues and Jira in one repo, for example), each with its own `ticket_pattern`. The ticket the request names first picks the tracker and becomes the task ID. The older `task.tracker` and `task.ticket_pattern` still work as a list of one; `check` fails a file that sets both forms.
- Opt-in `sync:` per tracker. `assign: true` and `start: <status>` assign the ticket to the signed-in account (`me` / `@me`, which is Jorge's by design: he owns the work, not the agents) and move it when the task starts building (after setup in a full run, or when a planned task is approved for build); `pr: <status>` moves it when the PR opens. Jira goes through atlassian-multi's `atl.py`, found in the plugin cache (a ticket body is read with `tempo_config.py ticket <KEY>`, which needs no `atl` on PATH and prints `TICKET-READ: FAILED` instead of skipping quietly); GitHub uses `gh issue edit` and the Status field of the Projects board in `project: <owner>/<number>` (gh needs the `project` scope). A tracker that refuses prints a `WARN:` and the task goes on. Child and slice tasks never sync; their parent does. Config skill 2.5.2 and 2.5.3, orchestrator 1.6 and 1.10.
- `tempo_config.py ticket` and `sync` do the work. `tests/test_config.py` covers the pick, the lint and the opt-out paths.

## Update check (0.24.1)

- A SessionStart hook, `hooks/check_update.py`, compares the installed version with `plugin.json` on GitHub main. When main is newer it shows `claude plugin marketplace update jorgelrj-skills && claude plugin update tempo@jorgelrj-skills`. It gives up silently after 2 seconds, offline, or on any error.

## Native Windows (0.24.0)

The state, run and process scripts imported `fcntl` and called `killpg`, `/proc` and `ps`, so on native Windows a task stopped before Triage. The platform calls now sit in `tempo_os.py`; macOS and Linux keep the same calls as before.

- Locks: `msvcrt` byte locks on Windows, placed past the text so a slot file still says who holds it.
- Processes: commands start in their own process group with no console window, and leave Claude Code's job object where the job allows that. Bash commands go through Git Bash (`CLAUDE_CODE_GIT_BASH_PATH`, or the `bash.exe` next to `git`), not the WSL launcher. The process table comes from PowerShell (`Get-CimInstance Win32_Process`). Each process TEMPO starts gets its own named job object, which its descendants join, so stopping one runs `taskkill /T /F` on its tree and then ends its job: Git Bash's fork and exec leave children whose parent PID is gone, which the tree walk alone misses.
- Limits on Windows: no process exposes its environment, so nothing carries the task mark. Teardown, `stop` and the session's end find a service by its ledger PID and a run by its worker PID, and stop the whole tree and its job. A program started through an app execution alias (a Store or install-manager `python.exe`) leaves the job; it is still stopped while its parent lives, but not once its parent has exited. `/tempo:sweep` lists no LEFTOVER there, only SUSPECT orphans.
- Every text file the scripts read or write is UTF-8, whatever the code page, and so is every script's and hook's stdin and stdout.
- Paths the scripts print for an agent to paste back (run `ID:`, `LOG:`, `DIR:`, `STATE:`, the hook's suggested lines) use forward slashes, which Git Bash keeps.
- Checked on a Windows machine with the handoff in PR #11, and the unit suite runs there (FIFO and `pgrep` tests skip). `tests/test_os.py` checks the lock, the liveness probe, the Git Bash lookup and the Windows table parser on any machine, and the job kill on Windows.

## Test load and safety (0.23.0)

A read of two story runs (POD-11 and POD-12, many subtasks at once on one Mac) showed test time lost with no stage at fault. The main session had written `--heavy` as the generic run line in 151 of 619 prompts, so one-minute runs queued behind whole suites: 175 to 414 minutes on POD-12. The QA counter was 0 in 62 of 65 tasks that had a QA report, because nothing bumped it. 0.23.0 changes no default and no stage:

- The script decides the heavy slot. With `--task` and a config it can read, `tempo_run.py` gives a slot to the whole test command and to a target's whole command (also when it is one `&&` part of a longer line, or behind `fvm`), and never to test-one with test files, typecheck or lint, whatever the flag says. From #143, test-one or a target's scoped line with no test file (a whole test folder) takes a slot too. For anything else (a target's scoped line, an app build, an unknown command) the caller's `--heavy` decides, as before. A whole suite spelled differently from the config is not recognised.
- `gates.full_bars: verify`, opt-in: the whole suite never runs inside a task, critical or not. `<cfg> bars` prints `BARS: NARROW` and, when the suite was owed, a second line `DEFERRED: critical change` or `DEFERRED: gates.full_paths matches ...`. The orchestrator then calls `<cfg> targets --scoped-only`, which prints scoped runs only, and `name<TAB># DEFERRED whole suite` for a target that has none. The PR body says the full suite was not run. It is meant for a story checkout, where the suite runs once on the story branch; a regression of a critical subtask is then found there, not in the task. The default stays `on_demand`: a lone critical task keeps its one full run at its final integrate. A config that names `verify` fails `check` on an older plugin, so keep it out of a tracked config until every machine is updated.
- A killed run says so. Exit 137 or 143, or a worker that died, puts `KILLED: signal <n>. Stopped from outside, not a test failure. Run it again once.` first in the summary. Builder, integrator and QA run the command again once and report BLOCKED when it is killed again. Every run that ends appends a `run-end` line to `events.jsonl`: exit, seconds, slot wait, load, killed, leftovers.
- Owner. `tempo_procs.py` takes the nearest Claude ancestor as the owning session and reads `TEMPO_OWNER` only when there is none (a detached worker), so a session started under a marked process owns what it starts. A session's end marks as stopped only the ledger rows that session owns.
- State. `tempo_state.py` holds a lock on `<task>/.state.lock` from its read to its write and releases it before a teardown. `log` of `qa-rN.md` raises the QA counter to N, and on a FAIL at or past the limit prints `LIMIT: qa rounds N of L; raise LOOP-LIMIT` (exit 0). `set --pr` logs SHIP when the last log entry is not SHIP. DONE clears the next action unless `--next` comes with it. `state.json` keeps its shape: a task folder from 0.21.0 works as it is.
- Tests: `tests/test_state.py`, `test_config.py`, `test_procs.py`, and more cases in `test_run.py`.

## Dashboard, cancelling a run, no kill by name (0.22.0)

- New `/tempo:dash` and `tempo_dash.py`: the local page described under Dashboard. `tempo_state.py` and `tempo_run.py` append to `<task>/events.jsonl`, which gives the page finished agents and runs with times to the second. `state.json` and `state.md` are written through a temp file and a rename.
- New `tempo_run.py stop <ID>`: ends one run, its worker and the command's process group, and nothing else. Until now a run could not be cancelled.
- `guard_spawn.py` refuses `pkill` and `killall` in a TEMPO session and names `stop` instead. On 2026-11-11, with four tasks running on one Mac, a builder ran `pkill -f flutter_tester` to cancel its own test run; two seconds later the commands of three other tasks' agents ended with exit 137 and their sessions stopped. The link is not proven, but a kill by name on a shared machine is wrong either way. `kill <pid>` stays allowed, and `TEMPO_ALLOW_KILL=1` in the command lets one through when Jorge asks for it.
- `guard_spawn.py` refuses, in a TEMPO session, an `rm` whose path holds a shell variable not written as `${NAME:?}` (`F=...; rm -f $F/*.pdf`, also inside `bash -c '...'`). Claude Code stops such a command with a "possibly-empty variable path" permission prompt that goes to Jorge, and on 2026-11-30 one QA run stopped on it several times (#132). The hook answers first, and its reason tells the agent to write `"${F:?}"` or the literal path, so the agent rewrites the command and carries on. It follows the shapes Claude Code's own check reaches (keywords like `do`/`then`, `VAR=x`, wrappers such as `sudo`, `env`, `xargs`, `/bin/rm`, `rmdir`, `find -exec rm`, `sh -c`) and skips what it skips (heredoc bodies, quoted text, redirects, single-quoted words). `TEMPO_ALLOW_RM=1` in the command lets one through when Jorge asks for it.
- Tests for all of it: `python3 -m unittest discover -s tests -v`.

## No app MCP, no rm guard (0.21.0)

- The `tempo-app` MCP server (`.mcp.json`, `mcp/tempo_app_bridge.py`) is gone: the TEMPO app's board no longer exists, and TEMPO runs from the plugin's commands and skills only. `TEMPO_APP_TOKEN` and `TEMPO_APP_URL` are no longer read.
- The `guard_rm.py` hook is gone. It refused deletes runs needed far more often than it caught a delete that mattered, and no stray delete was ever unrecoverable. Builders still delete only what they made (`agents/builder.md`). The push and spawn guards stay.

## Fresh base before every run (0.20.0)

On 2026-11-03 a `/tempo:plan --auto` in xipp (AV-5703) scouted and planned on the local `develop`, which sat at a commit from 2026-10-29, 51 commits behind `origin/develop`; 18 of the files the plan relied on had changed. Nothing fetched before Explore (the only fetch was the base-drift check at Integrate), so the plan was thrown away. 0.20.0:
- New `skills/orchestrator/scripts/tempo_base.py sync --repo R --branch B`: fetches the base from its remote and fast-forwards the local branch (moves the ref, or `merge --ff-only` in the worktree that has it checked out). It never resets, rebases, stashes, merges or pushes. It stops with the reason when the fetch fails, the local base has unpushed commits (ahead or diverged), or the checkout cannot fast-forward. A repo with no remote uses its local branch.
- Orchestrator 1.3.0: every run syncs the base before triage and before claiming a task folder; a STOP ends the run there, on autopilot too, and Jorge is told what to do. The recorded base commit is the synced head. Workspace tasks sync every repo first (6.1.1), report every STOP at once, and write `bases.txt` for the scouts; each child syncs again when it starts (6.6.4).
- When the repo's checkout is not the base head (another branch checked out), scouts, the investigator and the architect read a detached base worktree instead of the checkout (1.3.0.3). Jorge's checkout is never switched.
- `/tempo:resume` syncs before continuing and records a new base for a task that has not reached BUILD; resume-to-build (3.14) and `/tempo:verify` on the base branch sync too.
- `--offline` on `/tempo:plan`, `/tempo:feature` and `/tempo:bug` skips the fetch on purpose.

## Report a TEMPO problem from a run (0.19.0)

When TEMPO does something it should not mid-run, `/tempo:report <what went wrong>` files an issue on this repo (the `repository` in `plugin.json`, or `$TEMPO_REPORT_REPO`) labelled `tempo` and `bug`. With no words it takes the latest misstep in the session. The issue holds what happened with quoted lines, what was expected, the command, agent or skill section that governs it, the impact, a guessed fix, and the context `tempo_report.py context` collects. This repo is public, so the report describes TEMPO, never the project: the context is safe by default (plugin version, OS, python, the task's local id, flow, lane, stage and status, an artifact count; paths as `<repo>`, `<home>`, `<plugin>`; no machine name, branch, commit subject, `state.md`, artifact names or transcript path), and `--full-context` is for a private target repo only. Quotes are redacted to placeholders. `file` checks the target's visibility and, on a public one, blocks a body with an absolute path, email, ticket key (the project's `ticket_pattern`) or remote org, repo or host name (checked again after the snapshot line is added; `~/.cache/tempo/reports/` itself, with a configured pattern only TEMPO's tags pass; with the default shape `#N` and names like `UTF-8` pass), and asks for your confirmation of the final title and body before filing (`--no-review` skips it). The task folder's documents are copied to `~/.cache/tempo/reports/<stamp>/` so the evidence, and the project-specific part of it, outlives `/tempo:cleanup` without being published. It files with `gh issue create`; when gh is missing, signed out or fails, it saves the body and prints a prefilled new-issue link. `--dry-run` shows the body without filing. Reporting is not a gate: the task carries on.

## The TEMPO app over MCP (0.18.0; removed in 0.21.0)

The plugin now brings the TEMPO platform app's MCP server, `tempo-app`, so a Claude Code session can read boards and cards, see what needs Jorge, create cards and answer a blocked card's questions (app 0.7.0 or later). Set two environment variables where Claude Code starts, then restart it:

- `TEMPO_APP_TOKEN`: a token from the app's **Settings, API tokens**.
- `TEMPO_APP_URL` (optional): the app's address without `/mcp`, default `http://127.0.0.1:4310`; use the Tailscale `https://<mac>.<tailnet>.ts.net` address from another machine.

The server is a small bridge (`mcp/tempo_app_bridge.py`, python3) that passes messages to the app. Without a token, or when the app does not answer when Claude Code starts, it starts with no tools, so nothing shows as an error and the rest of the plugin works as before (0.18.1; 0.18.0 errored when the token was missing).

## Question lines (0.17.2)

On 2026-11-02 a card in the TEMPO app blocked on a decision, and Jorge had to type his choice out by hand even though TEMPO had offered options. Every question for Jorge is now one line in a fixed form (document-standard §2.4): `- <id>: <question> Options: (a) ... (b) .... Recommended: <letter>, because <reason>.`, or `NEEDS-JORGE` instead of a recommendation. The Task Card §6, spec and plan decisions, and the builder's report §6 and PREFLIGHT questions all use it, so the app can show each option as a button. "(c) other" is no longer listed; Jorge can always answer in his own words.

## Parallel task ids (0.17.1)

On 2026-11-02 Jorge started two tasks at once in one project and both took `T-001`: the orchestrator picked "the next free number" by looking at `.tempo/` and made the folder itself, so both runs saw the same number free. `tempo_state.py claim .tempo` now reserves the folder with an atomic mkdir and prints the id, moving on to the next number when another session got there first; numbering continues after the highest `T-NNN` prefix, so slices and worktree folders keep their ids reserved. `claim --id <ticket>` reserves a ticket folder and exits 3 when it exists. Workspace children claim their repo folder the same way. Existing `.tempo/` folders need no change. `tempo_procs.register` writes its files atomically, which kept 30 parallel claims from crashing it.

## Teardown (0.17.0)

On 2026-10-30 Jorge's Mac reached 11.4 of 12.3 GB swap and a load of 48. The memory sat in orphans of coding sessions: a headless Android emulator a TEMPO QA agent started with nohup (8.3 GB, 17 h), five Java services (3 GB), two `nest --watch` (1.9 GB, 42 h), and `tail -f /dev/null` keep-alives whose worktree was gone. `qa.md` already said to stop what it started, and nothing enforced it. 0.17.0 adds the teardown described above: marks on every process TEMPO starts, a `procs.json` ledger with stop commands, teardown run by `tempo_state.py` at every wait and every end (DONE, FAILED, the new ABORTED), a SessionEnd hook, per-run leftover cleanup in `tempo_run.py`, the `guard_spawn.py` hook, and `/tempo:sweep`. Orchestrator section 10.

## Unit tests per change, full runs when chosen (0.16.0)

On 2026-10-29, after 0.15.0, five tasks ran at once and Integrate took 45 to 96 minutes against 6 to 70 of Build. Integrate had logged 67 rounds with no failure across both projects, and the Chrome target no real catch in its kept reports, while review failed 28 of 86 rounds. Subagent commands were still moved to the background at 3 minutes, a harness cap that no `timeout` lifts, so agents kept polling. AV-6004 showed the other cost: review rounds, not tests. Report: https://claude.ai/artifact/XEVu3g95UqrL9CwpZGbJCB. 0.16.0:

- Full bars at a chosen point. `gates.full_bars: on_demand` (the default): Integrate runs NARROW bars, the touched packages' tests, build and lint. The full suite runs once, at the final integrate (`bars --final`; a fix round after it when it has not run yet), for a critical change or a change to `gates.full_paths` (lockfiles, toolchain pins), and on the new `/tempo:verify`. The PR body says when it did not run. `<cfg> bars` decides. `full_bars: integrate` restores the old behaviour. `full_bars: verify` (0.23.0) never runs it inside a task: see 0.23.0 below.
- Targets take `run: routine|critical`; an advisory target defaults to critical, so a routine task starts no Chrome and no base comparison.
- `tempo_run.py` runs the command in a detached worker. Each call blocks up to 110 seconds; a longer run returns `RUNNING` with an ID for `tempo_run.py wait`.
- QA no longer runs the full suite: it cites the head Integrate proved. That covers regression only; criteria are proven live (0.29.0).
- Heavy slots default to CPUs / 4. `worktree.setup` and the new `worktree.teardown` take `{worktree}`, for a per-task test database.
- Split tasks: each slice gets the order check and the correctness lens; the other lenses run once on the parent.
- Pattern tasks (triage-rubric §3.9): an M feature that copies a sibling skips the order check, reviews at QUICK depth. QA still checks every criterion at its inferred depth (triage-rubric 3.11).
- State: workspace tasks log the children's time as REPOS, so JOINT-QA holds only QA.

## Less waiting on tests (0.15.0)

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

## Pushed branches follow the repo's convention (0.14.0)

Up to 0.13.0 the task branch defaulted to `tempo/{ticket}`, and it is the branch that gets pushed and opens the PR. pod1um's remote filled with `tempo/5`, `tempo/T-007` ... and a config that fixed `feat/{ticket}` (xipp) put bug fixes on `feat/` too. Jorge's rule: `tempo/` names never reach git; pushed branches use Conventional Commits types or the repo's own convention. 0.14.0:
- Default `git.branch` is `{type}/{ticket}`. The orchestrator picks the type (orchestrator 1.6.3: `feat`, `fix`, `chore`, `docs`, `refactor` ...) and passes `names --type`. New `git.branch_types` maps a type to the repo's word (`{feat: feature, fix: bugfix}`).
- With no branch setting in any config file, `names` reads the type words from the remote branches (`story/`, `bugfix/` ...; `tempo/` ignored) and prints `branch_convention`. A CONTRIBUTING or docs branch rule wins and is written into the repo config (orchestrator 1.7.1).
- `tempo/` now marks local work branches only: work orders are `tempo/{branch}-wo-{nn}`, repro `tempo/{branch}-repro`. `check` fails a `git.branch` under `tempo/`, `names` refuses to make one, and a `feat/{ticket}`-style fixed prefix warns.
- New hook `hooks/guard_push.py` denies any `git push` whose destination is under `tempo/` (named, `HEAD`, a bare push from a `tempo/` branch, `--all`). Deleting a remote branch is allowed.
- A task started before 0.14.0 with a `tempo/` task branch is renamed before its first push (orchestrator 3.12). If already pushed, the push hook denies its next push, so TEMPO raises HARD-TO-UNDO: rename, push the new name, open a new PR and close the old one.
- `tempo_branches.py prune` and `sweep` match the new `tempo/...` names and the pre-0.14 ones; new `pushed` lists `tempo/` branches already on a remote (report only). `/tempo:cleanup` shows them.

## Autopilot stops for missing sources (0.13.0)

AV-6033 in xipp ran with `--auto`. The ticket said every item follows AV-6018's descriptions, images and assets, and the C6 v25 and +Família v14 prototypes. AV-6018 returned 404 to TEMPO's Jira account and v14 was nowhere on disk. Autopilot logged "use the older local +Família prototype and the C6 extracts" as decision D-3 before triage and carried on, and the architect was told every open decision must name a recommendation. Jorge had to step in. Autopilot stopped only when no option existed, and a stand-in is always an option. 0.13.0:
- Orchestrator 1.3.3: before triage, list every source the request and ticket name and try to open each. Another version or brand's file counts as MISSING. Triage writes them in Task Card §4 Sources and turns each MISSING one the work depends on into a `NEEDS-JORGE MISSING-SOURCE` question (rubric 2.9), so GATE-CLARIFY stops, on autopilot too.
- New escalation MISSING-SOURCE (4.1, 4.5.1) for sources found missing later: scouts report `MISSING SOURCE:` lines, the architect writes `Recommended: NIL. MISSING-SOURCE <source>` instead of choosing a stand-in (orchestrator 2.4). Options: Jorge shares it, names the stand-in per item, or drops those items.
- 4.5.1.1: an option existing is not enough to accept a stop; a stand-in for a named source is never a decision.
- `tempo_state.py decide` refuses the kinds autopilot never accepts and a question that reads like a missing source ("not found", "404", "no access", "only an older version"). `--not-a-source "<why>"` lets through a missing local file that is not a source of truth, such as a git-ignored SDK link. A small ask (a worktree gap, a config warning, a detected test command, a setup fix) is kind `SMALL-ASK` with `--from` its orchestrator section, so the audit before GATE-PR can check it. `decide --supersede D-n --gate "<answer>"` marks a decision the audit found should have stopped, once Jorge has answered that stop; the line stays in `decisions.md` and the PR body with a SUPERSEDED note. When Jorge accepts an audit mismatch as it is, decision lines get the same mark, and a QA or repro mismatch is recorded by its tree or blob with `decide --accept-audit 3|4 --hash`, so later audits (before each CI push) pass it until the head changes.

## Work branches are deleted after SHIP (0.12.0)

SHIP used `git branch -d` on the work-order and repro branches. `-d` compares with the checked-out branch (the base, e.g. `develop`), which never has those commits until the PR merges, so every run ended with "git refused to delete tempo/...-wo-NN" and the branches piled up. 0.12.0:
- `skills/orchestrator/scripts/tempo_branches.py prune` checks each branch against the task branch itself and deletes it with `-D` only when the task branch holds its work: its tip is merged, every missing commit has an equal patch there (`git cherry`), or it was folded (its tip is in an earlier tip of the task branch, from the reflog or the integrator's new `FOLD ... FROM: <hash>`, whose tree the task branch still has).
- It never deletes the task or base branch, a branch checked out in a worktree, a branch with an upstream or a same-named remote branch, or a branch with commits the task branch lacks; those print `KEPT` with the reason. Remote branches are never touched.
- `/tempo:cleanup` sweeps leftovers from earlier runs for every task at DONE: a dry run first, then deletes after Jorge says yes.

## Local task ids stay local (0.11.0)

A second machine running TEMPO on pod1um numbers its own tasks, so `tempo/T-004`, `fix(T-010): ...`, `T-015: merge WO-03` and issue text naming `T-015` meant nothing there, and a branch could collide with that machine's fourth task. 0.11.0:
- `names` takes `--ticket` and `--slug` and never uses the local id. With no ticket, branches carry a slug of the request (`tempo/fix-safari-export`, with `-2` when that name is already taken locally or on a remote), and the commit and PR templates drop the empty ticket with its brackets (`{type}({ticket}): {summary}` → `{type}: {summary}`). Defaults are `tempo/{ticket}` and `{type}({ticket}): {summary}`; `{task}` in old configs now means the ticket too.
- `check` fails a commit or PR title template that holds a `T-NNN` id. `{scope}` is documented as the code area, never the task id.
- `task.ticket_pattern` may have a capture group: `(?:#|/issues/)(\d+)` makes GitHub issue `#215` the ticket `215`.
- Orchestrator 1.6.1, builder 8.0 and the integrator's merge message keep `T-NNN`, `WO-NN`, `ESC-N` and `.tempo/` paths out of branches, commits, PR text, review replies, issues and trackers. SHIP checks the outward text before it pushes.

## Faster integration, fewer fix-of-fix rounds (0.10.0)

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

## The rm guard stops asking (0.9.1; removed in 0.21.0)

Up to 0.8.0 the guard turned every `rm` outside the session's working directory into a permission prompt. That caught Claude scratchpads (`/private/tmp/claude-501/...`), `/var/folders` temp files that were not `tmp.*`, `.tempo/<task>` files removed from inside a worktree, and every non-TEMPO session with the plugin installed, so Jorge had to step in far more than the risk warranted. Now it never prompts:

- **Allowed silently:** anything in the project (the main checkout and all its worktrees, found through `git rev-parse --git-common-dir`) and anything under `/tmp`, `/private/tmp`, `/var/folders` and `$TMPDIR`.
- **Refused, with a reason the model reads:** the project root itself, its `.git`, the home folder, `/`, a temp root itself, and any other path. The reason tells the agent to leave the path, carry on and name it in its report, not to ask.

Known cost: a stray delete inside a temp folder is no longer caught, and a delete you actually wanted outside the project (another repo, `~/Library/Caches`) is refused; run it yourself.

## Fewer fix commits (0.8.0)

Measured on pod1um PR #203 (T-007, 0.6.0): 7 feature commits, then 12 fix and 2 docs commits. All 14 were real defects: 2 from the screen check, 9 from review round 1, 3 from round 2 (each caused by a round-1 fix). Three of them, two HIGH, were already flagged in the builders' own reports. Six came from lock and retry behaviour the spec stated but never tested, four from tests that ran on the VM only or skipped edge inputs, and four from repo rules the builders never saw. 0.8.0:

- **Fixes fold into their commit.** Before the PR is pushed, fixes are `fixup!` commits of the commit they correct (`git.fold_fixes`, default on). At SHIP the integrator squashes them (mode FOLD), checks the tree is unchanged and that each commit still passes the cheapest check, or ships unfolded with a note. After the PR is open, fixes are plain commits.
- **Deviation gate.** Report deviations carry a tag: MECHANICAL, SCOPE, CRITERION, CONTENT or CUT. The last three go back to the architect before the next wave. Builders stop instead of meeting a criterion partly or inventing user-facing words.
- **Order check.** After each order builds, a sonnet reviewer checks its diff (lens ORDER: correctness with edge inputs, the order's criteria as worded, its rules, its contracts, its deviations). The same builder fixes HIGH and MEDIUM findings before the order integrates (`limits.order_check`, M and L lanes).
- **Specs prove their claims.** The §8 state model covers client state (write queues, optimistic updates, drafts) and concurrent writers, with failure classes (no network, refusal, 429, 5xx, user leaves) as events. Every concurrency promise in §4 is a criterion tested in both orders; the pre-check checks lock claims against foreign keys and indexes. Copied code is checked against §8 too.
- **Platform targets.** `targets:` in config lists extra test runs (e.g. Flutter on Chrome) with the paths they cover. Orders that touch those paths verify on them, and the integrator runs every target the diff touches.
- **Rules reach the builder.** Each order's §3 carries `RULES:` lines from CLAUDE.md, REVIEW.md and rule-stating docs; builders check their diff against them. Spec-wide rules (labels on every control, translated strings) become a test in each order that adds such a thing.
- **Contracts cross orders by name.** A signature, type, schema, route or event one order defines and another uses sits in both orders' §3 `CONTRACTS:` line, with its exact shape and owning order. A builder whose code does not match stops at PREFLIGHT or BUILD (BLOCKED), and the ORDER check verifies the order's side of each line.

Known cost: the order check adds about 5 to 10 minutes per order. On T-007 that is about 1 to 1.5 hours against the 1h45m its two fix rounds took.

## Large tasks and builder stops (0.7.0)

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

## Why not ICAO any more (0.6.0)

Up to 0.5.0 every artifact followed an aviation-style (ICAO) standard: numbered paragraphs, a DEFINITIONS section in every document, AMDT headers and amendment logs, SHALL/SHOULD capitals, a vague-word lint and a separate builder readback pass. Measured on the xipp runs of 24 to 26 Oct 2026 (20 task folders), definitions, numbering and amendment logs were about 24% of all handoff text, readbacks found a real issue in 4 of 34 cases (all plain builder questions), and none of the 41 review findings traced back to wording. 0.6.0 keeps the parts that did work (fixed sections, AC/F tags, concrete paths and commands, PASS/FAIL lines, the spec state model) and drops the rest. The builder now stops before its first edit when the order is unclear, and the orchestrator checks scope from the diff. Evaluation: https://claude.ai/artifact/R9rqkre5FagHwuEvCyVGFE
