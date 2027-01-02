[Back to the README](../README.md)

# Flows, lanes and stops

Read this to know which stages a task runs, where it stops for you, and what autopilot changes. For the review and QA stages in depth, read [review-and-qa.md](review-and-qa.md).

![The TEMPO stages: feature and bug flows, the gates that stop for you, and the fix loops](assets/stages.svg)

## The stages

From triage to the end of the task, `tempo_next.py` prints each step from the stored state; the orchestrator skill holds no text for these stages.

| Stage | Agent | Writes | Runs in |
|---|---|---|---|
| Triage | `triage` | `task.md` (Task Card): type, clarity check, lane, route | every flow |
| Explore | `tempo_search.py`, a script; in L also up to two `scout` agents, in M one only when the search finds nothing for the target or a called service decides the result | `context.md`; `explore/<LENS>.md`, merged into it | feature, M and L |
| Investigate | `reproducer` (mode BUG) | `hypotheses.md` | bug from user feedback only |
| Reproduce | `reproducer` | a failing test and `repro.md` | every bug |
| Root cause | `reproducer` | `repro.md`: why, where, since when, and the bug's criteria | every bug |
| Spec | `architect`, one call that writes the Work Orders too | `spec.md`: testable criteria, design, state model, tasks with files and commands; `wo-NN.md` | feature, M and L |
| Explain | (the orchestrator) | `explain.md` | only with `--explain` |
| Handoff | `architect` | `wo-NN.md` Work Orders; a script refuses a file that is in two | an agent call of its own for bugs, S, workspace children, and after `--explain`; otherwise done in Spec |
| Build | `builder`, one per Work Order, in parallel | code, tests, `report-NN.md` | every flow |
| Integrate | `tempo_integrate.py`, or `integrator` when there is something to decide | the task branch, `integration.md` | after each wave and each fix |
| Review | `reviewer` per lens, then `tempo_findings.py` | `review/<lens>-rN.md`, `findings-rN.md` | every flow |
| QA | `qa` | `qa-rN.md` and evidence in `qa/` | every flow and lane |
| Ship | (the orchestrator) | the pushed branch, the PR, `pr.md` | every flow |
| CI-WAIT | (the orchestrator) | `findings-ci-N.md` per red round | unless `limits.ci_rounds` is 0 |

Review starts as soon as the merge commit exists, while Integrate's tests still run, and QA once review passes, unless it would share a database, server, port or device with them. Nothing ships until all three passed on the same head; red tests void that review and QA, which run again on the fixed head ([Review](review-and-qa.md#review-beside-the-integrates-tests)).

The main session runs the stages. Each agent starts with a fresh context and reads only the documents it is handed, so every handoff is a file in `.tempo/<task-id>/`.

```mermaid
flowchart LR
  T[Triage] --> E["Search (L: plus scouts)"] --> S["Spec and Work Orders"] --> B[Build] --> I[Integrate] --> R[Review] --> Q[QA] --> P[PR]
  R -- findings --> B
  Q -- a criterion fails --> B
  T -- bug --> V[Investigate] --> X[Reproduce] --> C[Root cause] --> H[Handoff] --> B
  T -- lane S --> H
  T -- known bug --> X
```

## Lanes

Triage sizes the task from the request; the plan re-sizes an M: more than 8 production files in its Work Orders, or a schema, design or dependency change, makes it an L that keeps the plan. `--quick` or `--lane` overrides both.

| Lane | Production files | What runs | Rough time |
|---|---|---|---|
| S | 1 to 3 | Work Order from the Task Card, Build, correctness review (plus security when the script finds [sensitive code](review-and-qa.md) or the task is Critical), QA, PR | ~15 min |
| M | 4 to 8, one area | scripted search, Spec and Work Orders in one architect call, Build, correctness and spec review (plus security when it applies), QA, PR | ~25 min |
| L | more than 8, a new design, schema or dependency | scripted search, up to 2 scouts, Spec and Work Orders in one architect call, plan pre-check, spec gate, parallel Build, three-lens review, QA, PR | 60+ min |

- Lane M runs two agents before its first builder: triage and the architect. A plan with a state model (retries, callbacks, concurrent writers) also gets the independent pre-check.
- The Spec is the plan, and the only document you approve. It comes with its Work Orders, which are parts of it.
- The approval message opens with what QA costs: `COST: <total> min for QA`, then each expensive criterion (a device, a whole suite, repeated runs, more than about 30 minutes) with its runs, minutes and what it blocks. The minutes come from this machine's past QA runs, or from a default marked `estimate`. The cheaper proof is the default; the expensive one is a choice you are offered.
- A pattern task, an M feature that copies a sibling feature, reviews at a lighter depth. QA still checks every criterion.
- Locale and generated files do not count toward the size.
- An S lane rises to M on evidence. After Handoff (and after each amend of its orders), when the orders hold more than 3 production files, or change a schema on real data, add a screen or flow design, or add a dependency, the lane becomes M: M's review depth and time estimate. It does not go back for Explore or Spec, so its criteria stay the Work Order's. You get one line, `Lane S → M: <reason>`, kept in `.tempo/<task-id>/lane.md` until Ship copies it into the PR summary. A lane you set yourself (`--quick`, `--lane`) stays, with a note.
- A task past `limits.split_orders` Work Orders (default 4) or `limits.split_criteria` criteria (default 30) is cut into stacked slices of 1 to 3 orders. Each slice builds and gets a short review; slice n builds while slice n-1 is in review. One QA and one PR at the end.

### The fast lane

For a small, clear request, turned on with `--fast` or for every request with `gates.fast_lane: true` (default false). It is lane S with fewer agents: the session writes the Task Card and the Work Order itself, and scripts do the rest.

| | Agents | Checked by |
|---|---|---|
| Feature | a builder and a reviewer | `tempo_criteria.py` runs each criterion's test or command and writes the QA report; a QA agent runs only for a screen |
| Bug | the reproducer first, then the same two | the same |

- It is for one repo and at most 3 production files and 150 changed lines, with nothing sensitive, no new dependency or screen, no concurrency and no CI file. Anything unclear goes to triage and the normal route.
- `tempo_lane.py` checks those limits on the real diff after the build, after each fix and before the PR. When one breaks, the task moves to lane M and keeps its commits: it then gets M's full review and QA. So does a bug that cannot be reproduced or whose fix changes behaviour, a confirmed HIGH finding, and a finding that still blocks after one fix.
- `--quick` and `--lane S` that you type yourself keep the task in lane S. A sensitive change still gets its security review.

## Where you are needed

Every stop comes with a recommended answer, so "yes" is always enough. A stop is its own message whose first line is `TEMPO WAITING: <task-id> <stage> <file>`; it is asked in a dialog too when the session has one (never in a fleet worker: answer it with `/tempo:fleet answer`). Answer in the session, or later with `/tempo:resume <task-id> <answer>`. While a task waits, its servers and emulators are stopped.

`tempo_next.py` raises the stops of its stage rules and the gates on `spec.md` and `plan.md`. A question the session writes itself is found at the next ask. Off autopilot the script prints `ASK` with the `wait` command, the message and how the answer is recorded.

### Gates

| Gate | When | You |
|---|---|---|
| GATE-CLARIFY | triage finds the request unclear (target, outcome, anchor or check missing) | answer 1 to 3 questions, each with options found in the code |
| GATE-SPEC | lane L, or lane M with open decisions | read what QA costs, then approve the Spec, or say what to change |
| GATE-EXPLAIN (optional) | only with `--explain` or `task.explain: true`, before Handoff | read the plain-words explanation, then say yes or what to change |
| GATE-PLAN | a plan-only run, and every workspace task after its plan | approve the plan; build it later with `/tempo:resume <task-id> build` |
| GATE-CRITERIA | `/tempo:qa`, before QA runs, unless `--auto` | approve the criteria list in `criteria.md`, or say what to change |
| GATE-PR | a confirmed HIGH finding could not be fixed, before the PR opens | open the PR with the risk named in it, allow one more round, or stop. Without one there is no gate: the run ends with its final message once the PR is green and quiet, and you review and merge. |

### Escalations

| Escalation | When | You |
|---|---|---|
| NO-REPRO | the bug did not reproduce within the budget | relay the questions for the reporter, or give more detail |
| BEHAVIOUR-CHANGE | the fix changes intended behaviour | decide whether that is wanted |
| OUT-OF-ORDER-DECISION | a builder's question cannot be answered without changing the goal | pick an option |
| LOOP-LIMIT | review or QA passed its round limit | grant an extension round, ship open review findings as known risks, or go back to the plan |
| FIX-CHAIN | the last fix introduced a new blocking finding | go back to the plan for that area, cut that scope, or ship as known risks |
| HARD-TO-UNDO | a new dependency, a migration on real data, secrets, a deploy, a force-push, deleting a remote branch | say yes or no |
| MISSING-SOURCE | a linked ticket, design, doc or asset the work depends on cannot be opened | share it, name a stand-in per item, or drop those items |
| CI-STUCK | the PR ran out of fix rounds, its checks did not move for an hour, or it cannot move without a person | watch it again, raise the CI round limit, or end the task |
| CHILD-STOPPED | a repo of a workspace task cannot go on | fix and resume it, drop it, or abort |
| REPRO-TEST | the reproduction test changed in a way the guard cannot judge (the guard compares the reproduction test's own source, a test source hash, and falls back to the file blob for a non-Python test or a test it cannot find) | accept its current content, or treat the change as a finding |
| COSTLY | a decision whose wrong reading costs data, access or a cross-repo contract ([below](#costly-decisions)); in L and M lanes it rides on GATE-SPEC, in a workspace task on GATE-PLAN | pick the reading, or resume with no words to take the recommendations |
| AUDIT | the read-only audit before the PR opens or a push found the run off its rules, including a review lens the task owed that never ran (check 6); or QA is due, a lens is missing and the review limit is reached | let TEMPO go back (for a missing lens, a full review round), or accept the branch as it is for that head (on autopilot TEMPO accepts it itself only when the only files no review saw are ADDS-ONLY or BOOKKEEPING conflict resolutions, and lists that decision in the PR) |
| ASK | any other stop that needs your word: a duplicate PR or branch of the same ticket, the Critical flag, a config fix | answer |

TEMPO has one approver by design: you answer every gate and escalation, merge, and run distill, sweep and config. Deploys and operations after merge, design and user-facing copy have no TEMPO agent; you or the named sources own them.

Bug reporters: TEMPO cannot reach them. The investigator's questions go into the NO-REPRO stop and the PR body under "Questions for the reporter". Relay them, then feed the answer back with `/tempo:resume <task-id> reporter: <their words>`.

## Autopilot

With `--auto` (or `task.autopilot: true`), TEMPO answers its own questions with its recommendation and keeps going. Each accepted stop is logged with `tempo_state.py decide` into `decisions.md`, and Ship copies the list into the PR body, so you review them at the PR.

`tempo_next.py` judges each stop with `tempo_asks.py critical`. When that finds nothing, it prints `RUN accept-stop` (`RUN accept-gate` for `spec.md` and `plan.md`) with the `decide` commands, one for each open question; else it prints `ASK` with the code and the reason. A GATE-CLARIFY or GATE-EXPLAIN stop, a stop that carries the explanation, a stop of `/tempo:qa` or `/tempo:investigate` and the plan of a plan-only run are always asked.

It stops only for the critical list, the same one a campaign or a fleet batch stops for after your yes:

- real data lost or migrated;
- secrets, accounts or money;
- permissions opened;
- a HIGH finding shipped;
- scope added, or a ticket line dropped (a deploy, a force-push or a deleted remote branch counts);
- a missing source. A stand-in TEMPO could pick (an older version, another brand's file) is never a recommendation;
- a question with no recommendation, or the second stop of one kind whose first recommendation did not settle it (stuck checks, a stopped child, the audit, the bug's test, failed QA or a failed integrate). Repeated review rounds with only medium or low findings are not on the list.

The list lives in one script. `tempo_asks.py critical` prints it, and `tempo_asks.py critical <esc-N.md>` judges one question by what its recommended choice does. Every other question takes its recommendation, a COSTLY decision and a third fix round with only MEDIUM or LOW findings included. When the script cannot tell, or the question has no `Critical:` mark it can read, the question is yours. An escalation has one such mark, and so does each open decision of a Spec or plan; a `NO` that the recommended choice plainly contradicts is not believed.

It also stops for an explanation you asked for (`--explain`), and for a ticket that somebody else works on or that is merged already. Merging is always yours.

`/tempo:plan --auto` still stops at the plan, and remembers autopilot for `/tempo:resume <task-id> build`. Autopilot never widens what TEMPO may do: it never merges, never pushes to the base branch, and never force-pushes except the leased push of its own task branch.

## COSTLY decisions

Most open decisions have a cheap wrong answer. A few do not. A decision is marked `COSTLY: DATA|ACCESS|CONTRACT` only when all three hold:

1. the request has two defensible readings;
2. no source (the ticket, the docs, the code) decides between them;
3. the wrong one is expensive to undo: it loses or corrupts data, grants or removes access, or breaks a contract another repo relies on.

At most 3 per task, in Spec §1, `plan.md` or an S-lane `wo-01.md`. Triage flags costly readings first (rubric 2.11); on autopilot it turns them into tagged assumptions that the architect judges again after reading the code.

| | What happens |
|---|---|
| Any lane | the run stops before BUILD. On autopilot only when the recommended choice is on the [critical list](#autopilot); else it is taken and listed in the PR |
| L and M | it rides on GATE-SPEC, so you get one stop |
| Workspace | it rides on GATE-PLAN |
| `/tempo:resume <id>` with no words | each recommendation is taken as an assumption tagged `(COSTLY <class>, taken without words)`, and the Spec or plan is approved |
| First seen after BUILD started | an assumption, no stop |

Every assumption TEMPO takes, COSTLY or not, is written in three parts in `task.md`, `spec.md`, `decisions.md` and the PR body: `<chosen> — instead of <other reading> — if wrong: <what changes>`. Criteria the architect drafted, rather than found in the request, are marked `(derived)`.

## Draft runs

`--needs <branch>[,<branch>]` says that the task needs the code of other branches, merged or not; the fleet and a campaign pass it for you. A script (`tempo_base.py pick`) then finds the base: the base branch when everything has merged, the PR's branch when one is open, the highest one when several form a stack, and the first of several separate PRs with the others merged in. The task records that commit, and its tests, review and QA read only the work after it. While it runs, before its PR and on a resume, `tempo_base.py below` asks whether a PR below moved or merged. If so, the task moves only its own commits onto the new base and retests what both sides changed, so a squash merge below neither loses nor repeats a commit. Once its PR is open, `tempo_base.py link` puts it and the PRs below into one GitHub stack; where that is not possible it stays an ordinary chained PR, and its text says what to merge first.

`--draft` opens the PR as a draft and watches it as one. TEMPO never runs `gh pr ready` on it. A workspace task ignores it: its child PRs already open as drafts, and TEMPO marks them ready once the joint QA and the audit pass. `--base <branch>` builds the run on another branch and opens its PR against it, and is read as `--needs <branch>` when that branch is another open PR's head. Both are kept in the task's state (`draft`, `pr_base`), and `<state> show <dir>` shows them in §1 ([commands.md](commands.md#script-commands-you-may-run-by-hand)).

## PR adjustments

`/tempo:feature --onto <task-id> <change>` (or `/tempo:bug`) changes the open PR of an earlier task instead of starting a new task. It runs as a review round on that PR's branch (orchestrator 3.10.7), with your change as its one finding. A new or changed criterion goes through the architect; every criterion the PR already met is re-checked by the QA retest and smoke pass so it does not regress. After the push, one line goes under "PR adjustments" in the PR body. The task then watches the PR again and ends when it is green and quiet. The final message of every task gives this command filled in. A task stopped on a question (an escalation) shows that question first. A task in CI-WAIT whose watcher runs in another session, or in a fleet worker, is refused: give the change there, or end that session or worker first, so two sessions never run CI rounds on one branch.

| Refused when | Why |
|---|---|
| the PR is merged or closed | there is nothing to adjust: start a new task |
| another session runs that task | two writers on one branch |
| you have uncommitted edits on its branch | it stops and asks; your unpushed commits join the change |
| the local branch has diverged from the PR | it stops and says so |
| with `--base` or `--draft` | the PR already has its base and its draft state |

`/tempo:resume <task-id> <what to change>` on a DONE task still works for review comments that arrived after the task ended.

## Report-only flows

| Flow | Command | Stages | You |
|---|---|---|---|
| QA | `/tempo:qa` | QA → DONE, with GATE-CRITERIA first unless `--auto` | approve the criteria; decide what to do with a FAIL (it goes to the PR author, not to a build) |
| INV | `/tempo:investigate` | INVESTIGATE → DONE | read the answers; pass `--from <inv-id>` to a later task to build on them |

Neither builds, pushes or opens a PR, and neither skips to another stage. A `/tempo:qa` FAIL raises no loop limit. Both are linked on the ticket's ledger when one exists. On the dashboard, a finished one with no PR counts as done.

## Explain before building

`--explain` stops once before Handoff (after the Spec in M and L, after triage in S, after the root cause for a bug) with `explain.md`: where the app already does this or part of it, one short paragraph on what is built and how, and the one to three choices that shaped it. It is written for someone who knows the app, not the code. When GATE-SPEC stops anyway, it carries the explanation and you get one stop, not two. On a plan it opens the GATE-PLAN message. This stop opens no dialog and autopilot never answers it: only your own reply does.

## Before every run

- **Fresh base.** Every run fetches the base branch and fast-forwards it before triage. It never resets, rebases, stashes or merges your branch; when it cannot fast-forward it stops and says why. `--offline` skips this. When your checkout is on another branch, agents read a separate base worktree, and your checkout is never switched.
- **Sources.** Every source the request or ticket names (a linked ticket, attachments, designs, docs) is opened before triage. One that cannot be opened becomes a question, not a guess. A ticket body that cannot be read is a missing source too.
- **Saved rules.** `.tempo/rules.md` (written by [distill](commands.md)) is loaded and passed to every agent.
- **Duplicates.** Open PRs and live branches of the same ticket are checked at claim time, before each integrate and before the first push. A hit stops and asks.

## Tickets across several tasks

A large ticket can take several tasks. The ledger, `.tempo/tickets/<KEY>/ledger.md`, holds one line per child card (a child story, Sub-task or sub-issue), criterion, dependency and non-code step, each with its state and the task and PR that cover it. It is built before triage when the ticket has child cards or a second task starts on the key. Every task on the key reads it and writes back what it covered; a task on one child card (a single Sub-task, say) uses its parent's ledger. Children already done when the ledger is built start as done. Tracker sync moves a card only when every item on it is done. A split task's slices never touch the ledger: each slice names the items it builds, and the parent marks them at its SHIP, so its PR moves every Sub-task card it holds. A card is recorded as moved only when the tracker moved it; with no status set for an event (`merged` when CI owns that move), the child cards stay where the `pr` move left them. `/tempo:ticket <KEY>` shows what is left.

## One task, several PRs

A task that needs a second PR in a dependency's repo records it in its state with its own base and checkout, and what must merge first. CI-WAIT watches every open PR the same way, and the run ends when all of them are green and quiet. A follow-up that needs a merge first (such as moving the dependency pin) is named in the final message, and `/tempo:resume <task-id>` does it after that merge. A change that needs its own plan and QA in another repo is a [workspace task](workspaces.md) instead.
