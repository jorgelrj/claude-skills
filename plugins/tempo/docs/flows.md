[Back to the README](../README.md)

# Flows, lanes and stops

Read this to know which stages a task runs, where it stops for you, and what autopilot changes. For the review and QA stages in depth, read [review-and-qa.md](review-and-qa.md).

![The TEMPO stages: feature and bug flows, the gates that stop for you, and the fix loops](assets/stages.svg)

## The stages

| Stage | Agent | Writes | Runs in |
|---|---|---|---|
| Triage | `triage` | `task.md` (Task Card): type, clarity check, lane, route | every flow |
| Explore | `scout`, one per lens, in parallel | `explore/<LENS>.md`, merged into `context.md` | feature, M and L |
| Investigate | `investigator` | `hypotheses.md` | bug from user feedback only |
| Reproduce | `reproducer` | a failing test and `repro.md` | every bug |
| Root cause | `reproducer` | `repro.md`: why, where, since when, and the bug's criteria | every bug |
| Spec | `architect` | `spec.md`: testable criteria, design, state model, task list | feature, M and L |
| Explain | (the orchestrator) | `explain.md` | only with `--explain` |
| Handoff | `architect` | `wo-NN.md` Work Orders with non-overlapping file scopes | every flow |
| Build | `builder`, one per Work Order, in parallel | code, tests, `report-NN.md` | every flow |
| Integrate | `integrator` | the task branch, `integration.md` | after each wave and each fix |
| Review | `reviewer` per lens, then `verifier` | `review/<lens>-rN.md`, `findings-rN.md` | every flow |
| QA | `qa` | `qa-rN.md` and evidence in `qa/` | every flow and lane |
| Ship | (the orchestrator) | the pushed branch, the PR, `pr.md` | every flow |
| CI-WAIT | (the orchestrator) | `findings-ci-N.md` per red round | when `limits.ci_rounds` is above 0 |

The main session runs the stages. Each agent starts with a fresh context and reads only the documents it is handed, so every handoff is a file in `.tempo/<task-id>/`.

```mermaid
flowchart LR
  T[Triage] --> E[Explore] --> S[Spec] --> H[Handoff] --> B[Build] --> I[Integrate] --> R[Review] --> Q[QA] --> P[PR]
  R -- findings --> B
  Q -- a criterion fails --> B
  T -- bug --> V[Investigate] --> X[Reproduce] --> C[Root cause] --> H
  T -- known bug --> X
```

## Lanes

Triage sizes the task from the request; Explore re-sizes it from the files it actually found. `--quick` or `--lane` overrides both.

| Lane | Production files | What runs | Rough time |
|---|---|---|---|
| S | 1 to 3 | Work Order from the Task Card, Build, correctness review (plus security when the change touches auth, input, secrets, money or a dependency), QA, PR | ~15 min |
| M | 4 to 8, one area | 2 scouts, Spec and Work Orders in one architect call, Build, correctness and spec review (plus security when it applies), QA, PR | ~25 min |
| L | more than 8, a new design, schema or dependency | 3 scouts, Spec, spec pre-check, spec gate, parallel Build, three-lens review, QA, PR | 60+ min |

- A pattern task, an M feature that copies a sibling feature, skips the per-order check and reviews at a lighter depth. QA still checks every criterion.
- Locale and generated files do not count toward the size.
- A task past `limits.split_orders` Work Orders (default 4) or `limits.split_criteria` criteria (default 30) is cut into stacked slices of 1 to 3 orders. Each slice builds and gets a short review; slice n builds while slice n-1 is in review. One QA and one PR at the end.

## Where you are needed

Every stop comes with a recommended answer, so "yes" is always enough. A stop is its own message whose first line is `TEMPO WAITING: <task-id> <stage> <file>`; it is asked in a dialog too when the session has one. Answer in the session, or later with `/tempo:resume <task-id> <answer>`. While a task waits, its servers and emulators are stopped.

### Gates

| Gate | When | You |
|---|---|---|
| GATE-CLARIFY | triage finds the request unclear (target, outcome, anchor or check missing) | answer 1 to 3 questions, each with options found in the code |
| GATE-SPEC | lane L, or lane M with open decisions | approve the Spec, or say what to change |
| GATE-EXPLAIN (optional) | only with `--explain` or `task.explain: true`, before Handoff | read the plain-words explanation, then say yes or what to change |
| GATE-PLAN | a plan-only run, and every workspace task after its plan | approve the plan; build it later with `/tempo:resume <task-id> build` |
| GATE-PR | the PR is open, QA passed on the pushed head, and the audit passed | review the PR and the decisions TEMPO took, and merge it yourself |

### Escalations

| Escalation | When | You |
|---|---|---|
| NO-REPRO | the bug did not reproduce within the budget | relay the questions for the reporter, or give more detail |
| BEHAVIOUR-CHANGE | the fix changes intended behaviour | decide whether that is wanted |
| OUT-OF-ORDER-DECISION | a builder's question cannot be answered without changing the goal | pick an option |
| LOOP-LIMIT | review or QA passed its round limit | grant an extension round, ship open review findings as known risks, or re-spec |
| FIX-CHAIN | fixes keep causing new findings in the same area | re-spec that area, ship as known risks, or revert the last fix |
| HARD-TO-UNDO | a new dependency, a migration on real data, secrets, a deploy, a force-push, deleting a remote branch | say yes or no |
| MISSING-SOURCE | a linked ticket, design, doc or asset the work depends on cannot be opened | share it, name a stand-in per item, or drop those items |
| CI-STUCK | CI-WAIT ran out of rounds, or the PR cannot move without a person | fix or merge, raise the CI round limit, or end the task |
| CHILD-STOPPED | a repo of a workspace task cannot go on | fix and resume it, drop it, or abort |
| REPRO-TEST | the reproduction test changed in a way the guard cannot judge | accept its current content, or treat the change as a finding |
| AUDIT | the read-only audit before GATE-PR found the run off its rules | let TEMPO go back, or accept the branch as it is |
| ASK | any other stop that needs your word: a duplicate PR or branch of the same ticket, the Critical flag, a config fix | answer |

TEMPO has one approver by design: you answer every gate and escalation, merge, and run distill, sweep and config. Deploys and operations after merge, design and user-facing copy have no TEMPO agent; you or the named sources own them.

Bug reporters: TEMPO cannot reach them. The investigator's questions go into the NO-REPRO stop and the PR body under "Questions for the reporter". Relay them, then feed the answer back with `/tempo:resume <task-id> reporter: <their words>`.

## Autopilot

With `--auto` (or `task.autopilot: true`), TEMPO answers its own questions with its recommendation and keeps going. Each accepted stop is logged with `tempo_state.py decide` into `decisions.md`, and Ship copies the list into the PR body, so you review them at the PR.

It no longer stops for: clarify questions that have a recommendation, the Spec and the workspace plan, review loop limits, the first fix chain, and small config asks.

It still stops for:

- a clarify question triage marks NEEDS-JORGE (the outcome is missing, or the code offers nothing to recommend);
- NO-REPRO, BEHAVIOUR-CHANGE, OUT-OF-ORDER-DECISION and HARD-TO-UNDO;
- MISSING-SOURCE, including a missing secret or test account a live check needs. A stand-in TEMPO could pick (an older version, another brand's file) is never a recommendation;
- a second fix chain, CI-STUCK, CHILD-STOPPED, REPRO-TEST, AUDIT, a QA loop limit, an integrate that is red at the round limit, and any open decision with no recommended option;
- GATE-EXPLAIN, when you asked for it;
- GATE-PR: you always review and merge. A HIGH known risk opens the PR as draft and waits on you.

`/tempo:plan --auto` still stops at the plan, and remembers autopilot for `/tempo:resume <task-id> build`. Autopilot never widens what TEMPO may do: it never merges, never pushes to the base branch, and never force-pushes except the leased push of its own task branch.

## Explain before building

`--explain` stops once before Handoff (after the Spec in M and L, after triage in S, after the root cause for a bug) with `explain.md`: where the app already does this or part of it, one short paragraph on what is built and how, and the one to three choices that shaped it. It is written for someone who knows the app, not the code. When GATE-SPEC stops anyway, it carries the explanation and you get one stop, not two. On a plan it opens the GATE-PLAN message. This stop opens no dialog and autopilot never answers it: only your own reply does.

## Before every run

- **Fresh base.** Every run fetches the base branch and fast-forwards it before triage. It never resets, rebases, stashes or merges your branch; when it cannot fast-forward it stops and says why. `--offline` skips this. When your checkout is on another branch, agents read a separate base worktree, and your checkout is never switched.
- **Sources.** Every source the request or ticket names (a linked ticket, attachments, designs, docs) is opened before triage. One that cannot be opened becomes a question, not a guess. A ticket body that cannot be read is a missing source too.
- **Saved rules.** `.tempo/rules.md` (written by [distill](commands.md)) is loaded and passed to every agent.
- **Duplicates.** Open PRs and live branches of the same ticket are checked at claim time, before each integrate and before the first push. A hit stops and asks.

## Tickets across several tasks

A large ticket can take several tasks. The ledger, `.tempo/tickets/<KEY>/ledger.md`, holds one line per child story, criterion, dependency and non-code step, each with its state and the task and PR that cover it. It is built before triage when the ticket has child stories or a second task starts on the key. Every task on the key reads it and writes back what it covered. Tracker sync moves a card only when every item on it is done. `/tempo:ticket <KEY>` shows what is left.

## One task, several PRs

A task that needs a second PR in a dependency's repo records it in its state with its own base and checkout, and what must merge first. CI-WAIT watches every open PR the same way, and the run ends only when nothing is pending, no new red check stands, and no follow-up (such as moving the dependency pin after a merge) is open. A change that needs its own plan and QA in another repo is a [workspace task](workspaces.md) instead.
