---
description: Show what is done and what is left of a ticket across every TEMPO task that worked on it, from its ledger. Builds or refreshes the ledger when asked.
argument-hint: <ticket key> [refresh]
---

TEMPO ticket ledger: $ARGUMENTS

1. Load the TEMPO `orchestrator` skill (listed as `tempo:orchestrator` when installed as a plugin) for its paths (section 0). `<ticket>` is `python3 <orch>/scripts/tempo_ticket.py` (0.20). The first word above is the ticket key. IF there is none, THEN list the folders in `<repo>/.tempo/tickets/` (and the workspace's, if any) and ask which one. Stop.
2. Run `<ticket> show <repo>/.tempo <key>`. IF it prints `NIL` and the ticket has a parent in the tracker (a Sub-task's Story) whose ledger `show` finds, THEN that ledger holds this key's card (orchestrator 1.6.4.5): show it, say which items are card `<key>`'s, and go on with it as the ledger. IF it prints `NIL` otherwise, THEN no task has built a ledger for this key: offer to build it from the ticket and its children (orchestrator 1.6.4.1), and stop without a yes. Never build it without it.
3. IF the words above include `refresh`, THEN read the ticket and its children from the tracker again and add each child card (a child story, Sub-task or sub-issue), criterion, dependency or non-code step the ledger lacks (`<ticket> add`), in the state the tracker shows it (orchestrator 1.6.4.1: a child already done or closed `--state DONE`, one someone else must do `ELSEWHERE` with `--owner`), without changing the state of any item the ledger has. A state changes only with `<ticket> set`, and only on what you saw: a merged PR, a passed QA report, Jorge's word.
4. Tell me in plain words, in my language: how many items are done of the total, then each item that is left with its state, owner and the task or PR that covers it, grouped by card; which cards the sync may move to code review (`<ticket> cards <repo>/.tempo <key>`, `READY`) and which it holds back and why; and the tasks that worked on the key. End with the next step you would take (a follow-up task with `/tempo:feature <key> <the items>` covers a scope; a step only a person can do is named with its owner).
5. Change nothing else: no task starts, no tracker is written.
