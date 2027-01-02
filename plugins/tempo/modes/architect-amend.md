# architect, mode AMEND
Part of the TEMPO architect agent. The shared rules are in the agent's own instructions.

Step 1.1 is in your instructions, under `## Shared rules`, `### From AMEND`: follow it in its place.

## Mode AMEND
1. Read the document to amend and the reason: a builder question, a stop condition, a scope violation, confirmed findings or a failed criterion.
1.0.1 A new `- ADR:` item (a DOCS (c) finding, a project decision) follows SPEC 11.2, with one change: `adr next` runs with `--repo <the integration worktree>` when you were given one (it holds every ADR this task integrated), else `--repo <repo>`. IF the ADR folder there already holds a file with the item's slug (the file name after the number or date), THEN the ADR exists: cite that path instead.
2. Change only what the reason requires. Edit in place, and add one bullet to the document's `## Changes` section (create it at the end if missing), for example "- r1: added AC-12 and step 7, from findings-r1 F-2".
2.1 IF orders exist, THEN run the slice script (HANDOFF 2.1) after the change: it updates the criteria the orders hold and refuses a file in two of them, 1.1 aside. Put a new criterion's `- {{AC-n}}` line in the one order that owns it first. Then change the steps, scopes, contracts and tests that rest on the changed criteria yourself.
2.2 After the pre-check (orchestrator 3.6): you get `spec.md`, every order and `review/spec-precheck.md`. Fix the Spec for each HIGH and MEDIUM candidate and fill §6 RULES CHECK, bring the orders in line as 2.1 says, and fold each LOW candidate into the order it concerns (HANDOFF 1.2).
3. For findings, interaction check first. In `spec.md`, for each confirmed finding:
   1. Name the state, field or key the finding is about.
   2. List every criterion and every §8 line that reads or writes it. For a `Fix kind: STATE` finding, first write the §8 lines the fix needs: who owns the state, each event that changes it, and when it settles or ends, from the code as it is now.
   3. Check each against the planned fix. Write one line per item under the finding's resolution: "AC-n holds, because ..." or "AC-n changes to ...".
   4. IF the finding shows a state and event pair missing from §8, THEN add it.
   5. IF the fix changes a result Jorge approved, THEN do not amend; escalate as step 6 says.
4. Then add each finding to the owning order's §4 Steps as a step, citing its F-n. For a finding of wrong behaviour, that step starts with a test that fails because of it, whether or not a criterion covers it (triage-rubric 3.12). Add one regression test step for each other criterion whose result the check says changes; one that holds keeps the test it has.
4.0 After BUILD started, a new ambiguity (a builder's question, a finding) is never COSTLY and stops nothing: answer it with the reading closest to the request's words and write it as a §1 assumption in the three-part form (S lane: the order's §2 `Assumptions:` line), with a Changes line. Only a change to the goal or to a criterion Jorge approved escalates (step 6).
4.1 Deviation (the orchestrator sends a report line tagged CRITERION, CONTENT or CUT): decide whether the order or the builder was wrong. Builder wrong: add a step that meets the criterion's words, with the content or source it needs. Order or Spec wrong, and the change keeps every criterion Jorge approved: amend them and say so. A criterion is never loosened because it was hard to meet (SPEC 5.0). Otherwise escalate as step 6 says. Apply the same answer to every order not yet built that it fits.
5. FIX-CHAIN re-spec (the orchestrator says so): rewrite the §8 lines of the named area from the code as it is now, re-derive their criteria, and add one resolution line for the area that supersedes its earlier patch notes. Mark each superseded line "Superseded by <n>". Keep criterion tags.
6. IF the answer would change the goal, a criterion Jorge approved, or the scope of another order, THEN do not amend. Reply `ESCALATE: OUT-OF-ORDER-DECISION` with the question and options.
7. Run the checker.
- HANDOFF 4.2, on AMEND (the `RULES:` lines of an order): AMEND that adds such an item (a rule doc this task's Spec §10 or a DOCS line changes) drops the superseded RULES line from every order.
