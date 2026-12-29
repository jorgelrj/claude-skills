---
name: artifact-templates
description: Templates for every TEMPO handoff artifact (Task Card, Context Map, Hypotheses, Repro and Root Cause Report, Spec, Work Order, Work Report, Integration Report, Raw Findings, Findings, QA Report, PR Summary, Escalation, Task State, Ticket Ledger, QA Criteria, Investigation). Use when an agent writes or reads a file in .tempo/<task-id>/.
---

# TEMPO artifact templates

All templates live in `templates/` next to this file.
Every artifact follows the `document-standard` skill: structured markdown in the template's shape.

## How to use a template

1. Read the template file.
2. Copy it to the target path in `.tempo/<task-id>/`.
3. Replace every `{{placeholder}}`. Repeat a bullet or `###` item for each entry.
4. Write `NIL` in any section with nothing to say. Do not delete sections.
5. Run the checker from the `document-standard` skill. It checks structure only. Fix every finding before handing on.

## Index

| Artifact file in `.tempo/<task-id>/` | Template | Written by | Read by |
|---|---|---|---|
| none: the task state, in the store (`<state> show <dir>` prints it) | `task-state.md` | `tempo_state.py` only | orchestrator, `/tempo:resume` |
| `.tempo/tickets/<KEY>/ledger.md` (outside a task folder) | `ledger.md` | `tempo_ticket.py` only | every task on the ticket, `/tempo:ticket` |
| `explain.md` | `explain.md` | orchestrator (`--explain` or `task.explain`) | Jorge (gate) |
| `plan.md` | `plan.md` | orchestrator (single repo), architect (workspace) | Jorge (gate), child tasks |
| `tracker.md` | none, generated | `tempo_state.py tracker` | Jorge (workspace tasks) |
| `prompts/<label>.md`, `prompts/<label>-<mode>.md` (a continuation) | none | orchestrator | orchestrator after a restart |
| `decisions.md` | none, generated | `tempo_state.py decide` | Jorge, copied into the PR body (autopilot only) |
| `task.md` | `task.md` | triage | everyone downstream |
| `context.md` | `context.md` | `tempo_search.py`; the orchestrator merges scout reports into it | architect |
| `hypotheses.md` | `hypotheses.md` | reproducer (mode BUG), or investigator | reproducer |
| `repro.md` | `repro.md` | reproducer (sections 1–4), then reproducer in root-cause mode (5–9) | architect, builder via Work Order, reviewers, qa |
| `spec.md` | `spec.md` | architect | Jorge (gate), reviewers, qa |
| `wo-NN.md` | `work-order.md` | architect | one builder; `tempo_findings.py`, for owners |
| `report-NN.md` | `work-report.md` | builder | integrator |
| `integration.md` | `integration.md` | `tempo_integrate.py`, or integrator | reviewers, qa |
| `integration-docs-N.md` | `integration.md` | `tempo_integrate.py` (or integrator, for an ACK list), a FIX under `BARS: NONE` (`integration.md` keeps the last code integrate) | orchestrator (SHIP reads the newest) |
| `review/<lens>-rN.md` | `raw-findings.md` | reviewer | `tempo_findings.py merge` |
| `review/check-<round>.md` | none: one verdict line per HIGH candidate (review-rules §3.8) | reviewer (lens HIGH-CHECK), only for a round with a HIGH candidate | `tempo_findings.py merge` |
| `review/order-NN.md` | `raw-findings.md` | reviewer (lens ORDER), only for an order marked `check: owed` (orchestrator 3.8) | the order's builder (FIX), the SPEC reviewer |
| `review/docs-delivery-N-K.md` | none: a `DOC:` line, then the DOCS-DELIVERY proposals (`FILE` / `ANCHOR` / `REPLACE-WITH` / `WHY` blocks, or `DOCS: no updates required`) | reviewer, one file per doc (docs skill §7.7) | `tempo_docs.py deliver`; the owning builder for a doc it cannot place |
| `docs/` (LOCAL docs home only) | none: `base/`, `new/`, `deleted.txt`, `acks.txt`, `applied.json`, `conflict/`, written by `tempo_docs.py stage` and `apply` | builders through `stage`, orchestrator (`stage --ack`, `apply`) | reviewers (`staged --diff`); the live home at the merge (docs skill §7.8) |
| `findings-rN.md` | `findings.md` | `tempo_findings.py merge` | orchestrator, builders |
| `qa-rN.md` | `qa.md` | qa | orchestrator |
| `findings-ci-N.md` | `findings.md` | orchestrator, from `ci/round-N.md` (`tempo_ci.py collect`) in CI-WAIT | builders, architect |
| `findings-ci-N-review.md` | `findings.md` | `tempo_findings.py merge`, CI round N's local review (orchestrator 3.12.1 step 5) | builders |
| `findings-qa-M.md` | `findings.md` | `tempo_findings.py merge`, the review of a fix past the hard stop: the last one before QA (orchestrator 3.10.6.2, M 0 before the first QA) or a QA fix (3.10.6.4) | orchestrator, `pr.md` §5 |
| `pr.md` | `pr-summary.md` | orchestrator | Jorge, becomes the PR body |
| `esc-N.md` | `escalation.md` | any agent, sent by orchestrator | Jorge |
| `criteria.md` (flow QA, `/tempo:qa`) | `qa-criteria.md` | orchestrator (orchestrator 12.6) | Jorge (GATE-CRITERIA), qa in mode STANDALONE |
| `investigation.md` (flow INV, `/tempo:investigate`) | `investigation.md` | investigator, mode QUESTIONS | Jorge; a later task's triage, scouts and architect with `--from` (orchestrator 1.0.8) |

The task state is a live ledger. It is in the store, not in a file of the task folder: `<state>` (`python3 <orch>/scripts/tempo_state.py`, orchestrator skill) writes it, and `<state> show <dir>` prints it as `task-state.md` shows.

## Folder layout for one task

```
.tempo/
  T-042/
    .task               (the task's id in the store)
    task.md
    context.md          (feature flow)
    hypotheses.md       (bug flow, user feedback only)
    repro.md            (bug flow)
    spec.md             (feature flow, M and L lanes)
    wo-01.md  report-01.md
    wo-02.md  report-02.md
    integration.md
    integration-docs-1.md (a doc-only fix integrate)
    review/correctness-r1.md  review/security-r1.md  review/spec-r1.md
    review/docs-delivery-1-1.md (the docs delivery's doc checks)
    findings-r1.md
    qa-r1.md
    docs/               (LOCAL docs home only: staged docs, base/ new/ acks.txt, applied.json after the merge)
    qa/                 (QA evidence: AC-n.http.txt, AC-n.png, AC-n.txt, design/, progress.md; pr-comment-rN.md, the PR comment)
    pr.md
    worktree-files/     (git-ignored files saved from a removed worktree, one folder each)
    esc-1.md
    decisions.md        (autopilot only)
  QA-AV-12/             (/tempo:qa: criteria.md, qa-r1.md, qa/)
  INV-AV-12/            (/tempo:investigate: investigation.md)
  worktrees/
    T-042-wo-01/        (git worktree, removed after integration)
```
