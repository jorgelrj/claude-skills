"""The orchestrator skill and its references/: every cited rule exists, every pointer leads to the rule, and the skill stays small.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import ast
import importlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

import _skill

PLUGIN = Path(__file__).resolve().parents[1]
ORCH = _skill.ORCH
REFERENCES = ORCH / "references"
sys.path.insert(0, str(ORCH / "scripts"))
import tempo_flow  # noqa: E402
import tempo_ledger  # noqa: E402
import tempo_next  # noqa: E402
import tempo_say  # noqa: E402
# Both ledgers as one: no run imports the second.
LEDGER = {**tempo_flow.RULES, **tempo_ledger.RULES}
# A number after one of these is another document's: `docs skill §7.8`, `triage-rubric 3.11.6`, `resume step 4.2`, `qa 1.4.1`.
OTHERS = re.compile(r"(?:rubric|review-rules|document-standard|skill|config|qa|resume|architect|builder|integrator|reviewer|"
                    r"triage|campaign|fleet|HANDOFF|SPEC|AMEND|PLAN|MERGE|before|TEMPO|older than)(?: step)?s?,? *§? *$")
NUMBER = re.compile(r"(?<![\w.#/-])(\d+(?:\.\d+)+)(?![\w%])")
LIMIT = 19_999
FLOOR = 895  # 20 below the citations counted after the skill was cut to its short lines

# Every rule of each section that left SKILL.md (§2, §3, 3.1 to 3.14, §9, §10, §11) and of the four files under
# references/ that were trimmed with them: a numbered rule by its number, a bullet by its section and first words, a
# sentence that mixed a condition and a judgement by two entries. Written from the text as it was before the removal,
# not from the ledger, so that a rule the ledger lacks is found.
MOVED_RULES = """
2.1; 2.2; 2.3; 2.4; 2.5; 2.5.1; 2.6; 2.6.0; 2.6.0.1; 2.6.1; 2.6.2; 2.7; 2.7.0; 2.7.0.1; 2.7.1
3 Stages
3.1 Route; 3.1 Ticket sync; 3.1 Fast lane; 3.1 Call; 3.1 Inputs; 3.1 Clarify; 3.1 Amend; 3.1 Autopilot; 3.1 Done-when
3.1 Critical; 3.1 Critical later
3.2 S lane; 3.2 Search; 3.2 External; 3.2 M lane; 3.2 L lane; 3.2 Consumed behaviour; 3.2 Inputs; 3.2 Retry
3.2 Missing lens; 3.2 Merge
3.3 One call; 3.3 Parts; 3.3 Reporter questions; 3.3 Reporter answer; 3.3 Log
3.4 Call; 3.4 Inputs; 3.4 Local ids; 3.4 Local ids rename; 3.4 Repro guard; 3.4 Guard check; 3.4 Old repro tests
3.4 Not reproduced
3.5 Sections; 3.5 Behaviour; 3.5 Behaviour answer; 3.5 Explain
3.6 One plan; 3.6 Explain order; 3.6 Recommended NIL; 3.6 Inputs; 3.6 Log; 3.6 Check orders; 3.6 Pattern task
3.6 Re-size; 3.6 Pre-check; 3.6 Pre-check AMEND; 3.6 AMEND; 3.6 LOW only; 3.6 Return; 3.6 No orders; 3.6 Gate
3.6 Gate message; 3.6 Gate answer; 3.6 SPLIT
3.6.1 PLAN-ONLY; 3.6.1 When; 3.6.1 Scout; 3.6.1 Write; 3.6.1 Already in the app; 3.6.1 GATE-SPEC
3.6.1 GATE-EXPLAIN; 3.6.1 Answer; 3.6.1 Done; 4.4.1
3.7 Written; 3.7 Call; 3.7 Inputs; 3.7 Child; 3.7 QA limits; 3.7 Output; 3.7 Re-size after; 3.7 Entering BUILD
3.7 S raised; 3.7 SPLIT; 3.7 COSTLY; 3.7 Bug order; 3.7 Criteria and scopes; 3.7 Verification; 3.7 Waves
3.8.1; 3.8.2; 3.8.2 A failed setup line; 3.8.3; 3.8.3 Order header; 3.8.4; 3.8.4.1; 3.8.5; 3.8.5 Log BUILD
3.8.6; 3.8.6 Judging; 3.8.6.1; 3.8.6.1 Acting; 3.8.6.2; 3.8.6.2 Fix; 3.8.6.2 LOW; 3.8.6.2 Not a wait; 3.8.7
3.8.7 Amending; 3.8.8; 3.8.8.1; 3.8.8.1 Rebasing; 3.8.9; 3.8.9 Fields; 3.8.9 Int tree
3.9 Task paths; 3.9 Base drift; 3.9 Rebasing; 3.9 Repro test after a rebase; 3.9 A failed repro guard
3.9 What runs; 3.9 NONE; 3.9 The PR names; 3.9 Integration worktree; 3.9 Run it; 3.9 WAVE; 3.9 Options
3.9 Its answer; 3.9 RESULT PASS; 3.9 IF FAIL; 3.9 CI round; 3.9 Count the FAIL; 3.9 LOOP-LIMIT; 3.9 Docs
3.9 Order checks first; 3.9 After the last wave
3.9.1; 3.9.1 Invariant; 3.9.1.1; 3.9.1.2; 3.9.1.3; 3.9.1.4; 3.9.1.5; 3.9.1.6; 3.9.1.6 Another head
3.9.1.6 Refused; 3.9.1.7; 3.9.1 Resume
3.13 Route; 3.13 Bug; 3.13 plan.md; 3.13 Split; 3.13 Stop
3.14 Start; 3.14 Base; 3.14 Ticket; 3.14 Not planned; 3.14 Continue; 3.14 Older plan
9.1; 9.2; 9.2.1; 9.3; 9.4; 9.4.1; 9.4.2; 9.5; 9.6
3.1.1 Agents; 3.1.1 Fit; 3.1.1 Fit conditions; 3.1.1 Brief; 3.1.1 Criteria lines; 3.1.1 Build; 3.1.1 Limits
3.1.1.4; 3.1.1.4 LANE: S; 3.1.1.4 LANE: M; 3.1.1 Review; 3.1.1 Criteria; 3.1.1 Move to M; 3.1.1 Move at repro
3.1.1 Move at review
3.10; 3.10.1; 3.10.2; 3.10.3; 3.10.3.1; 3.10.3.2; 3.10.3.3; 3.10.4; 3.10.4 Depth; 3.10.4 The previous round head
3.10.4 Call one reviewer; 3.10.4 Empty diff; 3.10.4 READING; 3.10.4 Replies; 3.10.4 Bug flow; 3.10.4 The SPEC reviewer
3.10.4 Findings file; 3.10.4.1 INCOMPLETE; 3.10.4.2 CHECK; 3.10.4 Its last line; 3.10.4 A NEW; 3.10.4 Set aside
3.10.5; 3.10.5.1; 3.10.5.2; 3.10.5.2.1; 3.10.5.2.2; 3.10.5.3; 3.10.5.4; 3.10.6; 3.10.6.0; 3.10.6.1; 3.10.6.1.1
3.10.6.2; 3.10.6.3; 3.10.6.4; 3.10.7
3.11; 3.11 Reviewed head; 3.11 QA starts; 3.11 Stop a void QA; 3.11 Depth after; 3.11 Docs sweep; 3.11 Docs delivery
3.11 Check; 3.11 Apply; 3.11 A lost session; 3.11 Fallback; 3.11 QA not PASS; 3.11 Other layers
3.11 Then status once more; 3.11 Criteria; 3.11 Call qa; 3.11 QA checks each criterion; 3.11 IF FAIL
3.11 Kinds of not-PASS; 3.11 A BLOCKED criterion; 3.11 S feature lane; 3.11 Sensitive; 3.11 Audit after QA
3.11 QA docs notes
3.12; 3.12 Card check; 3.12 Docs check; 3.12 Write pr.md; 3.12 SHIP SHALL NOT run; 3.12 Doc-only move
3.12 QA evidence; 3.12 Assumptions; 3.12 Ticket lines not built; 3.12 Autopilot decisions
3.12 pr.md is the internal record; 3.12 PR; 3.12 Outward text; 3.12 Bodies go in files; 3.12 Fold fixes
3.12 Task branch name; 3.12 Existing PR; 3.12 Work below; 3.12 Run the dupes check; 3.12 IF pushing; 3.12 Audit
3.12 PR size; 3.12 Once the PR is open; 3.12 Required approvals; 3.12 CI-WAIT; 3.12 Teardown first
3.12 Finish the task; 3.12 More PRs; 3.12 state set stage DONE; 3.12 Final message
3.12.1; 3.12.1.0; 3.12.1.1; 3.12.1.1.1; 3.12.1.2; 3.12.1.2.1; 3.12.1.2.2; 3.12.1.2.3; 3.12.1.2.4; 3.12.1.2.5
3.12.1.2.6; 3.12.1.2.7; 3.12.1.2.8; 3.12.1.3; 3.12.1.4; 3.12.1.5
3.12.2; 3.12.2.1; 3.12.2.1.1; 3.12.2.2; 3.12.2.2.1; 3.12.2.2.2; 3.12.2.2.3; 3.12.2.3; 3.12.2.4; 3.12.2.5; 3.12.2.6
3.12.2.7; 3.12.3
10; 10.1; 10.2; 10.3; 10.4; 10.5; 10.6; 10.7; 10.7.1; 10.8; 10.9; 11; 11.1; 11.2; 11.2.1; 11.3
0.1; 0.2; 0.3; 0.4; 0.5; 0.5.0; 0.5.1; 0.5.2; 0.6; 0.7; 0.8; 0.9; 0.26; 0.26.1; 0.26.2; 0.27; 0.28; 0.29; 0.30; 0.31
0.32; 0.33; 0.34; 0.35; 0.36; 0.38; 0.10; 0.11; 0.11.2; 0.11.3; 0.11.1; 0.12; 0.13; 0.14; 0.15; 0.16; 0.17; 0.18
0.19; 0.20; 0.21; 0.22; 0.23; 0.24; 0.25
1.0; 1.0.1; 1.0.2; 1.0.3; 1.0.4; 1.0.5; 1.0.6; 1.0.7; 1.0.8; 1.0.9; 1.0.10; 1.0.11; 1.1; 1.1.1; 1.1.2; 1.1.3
1.2; 1.2.1; 1.2.2; 1.3; 1.3.0; 1.3.0.1; 1.3.0.2; 1.3.0.3; 1.3.1; 1.3.1.0; 1.3.1.1; 1.3.1.2; 1.3.1.3; 1.3.1.4; 1.3.2
1.3.4; 1.3.3; 1.3.3.1; 1.4; 1.5; 1.6; 1.6.0; 1.6.4; 1.6.1
4.1; 4.1.1; 4.1.2; 4.2; 4 1. Write; 4 1.0.1 §3; 4 1.1 LOOP-LIMIT and; 4 1.1.2 LOOP-LIMIT from; 4 1.1.3 LOOP-LIMIT from
4 1.1.1 MISSING-SOURCE; 4 1.2 GATE-PR; 4 1.3 No; 4 2. Run; 4 3. Send; 4 3.1 IF; 4 3.2 The; 4 4. End
4.0; 4.0.0; 4.0.1; 4.2.1; 4.3; 4.3.0; 4.3.1; 4.4
4.5; 4.5.1; 4.5 1. Write; 4.5 2. Run; 4.5 3. IF; 4.5 4. These; 4.5.1.1; 4.5.1.2; 4.5.2; 4.5.3; 4.5.4; 4.5.5; 4.5.6
4.5.6.1; 4.5.7
5.1; 5.2; 5.2.1; 5.2.2; 5.2.3; 5.2.4; 5.3; 5.4; 5.5; 5.6; 5.7; 5.8; 5.9; 5.9.1
8.1; 8.2; 8.3; 8.4; 8.5; 8.6; 8.7; 8.8; 8.9; 8.10
"""
MOVED_RULES = [x.strip() for line in MOVED_RULES.strip().splitlines() for x in line.split(";")]

# Each CHECK and REFUSE rule of the stage rules, and the test that exercises it: `<file>.<class>.<test without test_>`.
TESTED = {}
for test in """
test_flow_plan.Triage.triage_done_moves_to_the_next_stage_of_the_route: 3 Stages; 3.1 Route
test_flow_plan.Triage.ticket_sync_comes_first: 3.1 Ticket sync
test_flow_plan.FastLane.fit_then_write_order_then_build: 3.1 Fast lane; 3.1.1 Fit; 3.1.1 Brief
test_flow_plan.Triage.no_task_card_calls_triage_in_every_lane_and_flow: 3.1 Call
test_flow_plan.Triage.an_answer_later_than_the_triage_run_calls_it_again: 3.1 Amend
test_flow_plan.Triage.without_autopilot_a_question_is_asked: 3.1 Clarify
test_flow_plan.Triage.autopilot_accepts_the_other_questions_first: 3.1 Autopilot
test_flow_plan.Triage.a_critical_card_sets_the_state: 3.1 Critical
test_flow_plan.Explore.lane_s_skips_explore: 3.2 S lane
test_flow_plan.Explore.search_first_and_its_result_is_judged: 3.2 Search
test_flow_plan.Explore.lane_m_calls_a_scout_only_on_thin_or_external: 3.2 M lane; 3.2 Consumed behaviour
test_flow_plan.Explore.lane_l_calls_two_scouts: 3.2 L lane
test_flow_plan.Explore.a_scout_is_started_at_most_twice_and_a_missing_lens_is_named: 3.2 Retry; 3.2 Missing lens
test_flow_plan.Bug.the_reproducer_writes_the_missing_document: 3.3 One call; 3.4 Call
test_flow_plan.Bug.hypotheses_done: 3.3 Log
test_flow_plan.Bug.after_the_answer_the_investigator_then_the_reproducer: 3.3 Parts
test_flow_plan.Bug.repro_done_runs_the_guard: 3.4 Guard check
test_flow_plan.Bug.no_repro_comes_before_anything_of_the_root_cause: 3.4 Not reproduced
test_flow_plan.Bug.root_cause_agent_when_the_sections_are_nil: 3.5 Sections
test_flow_plan.Bug.behaviour_change_is_asked_before_handoff: 3.5 Behaviour
test_flow_plan.Bug.the_explanation_comes_before_handoff: 3.5 Explain
test_flow_plan.Plan.the_plan_call: 3.6 One plan
test_flow_plan.Plan.the_explanation_is_written_before_the_gate: 3.6 Explain order
test_flow_plan.Handoff.no_order_calls_the_architect_in_handoff_mode: 3.7 Call
test_flow_plan.Plan.a_spec_with_no_orders_gets_them_after_the_gate: 3.6 No orders
test_flow_plan.Plan.the_gate: 3.6 Log; 3.6 Gate
test_flow_plan.Plan.the_plan_checks_once_orders_exist: 3.6 Check orders; 3.7 Criteria and scopes
test_flow_plan.Plan.return_amends: 3.6 Return
test_flow_plan.Plan.precheck_for_features_in_lane_l_or_m_with_a_state_model: 3.6 Pre-check
test_flow_plan.Plan.a_blocking_precheck_amends_then_checks_again: 3.6 Pre-check AMEND
test_flow_plan.Plan.the_sibling_rule_sets_pattern: 3.6 Pattern task
test_flow_plan.Handoff.the_move_to_build: 3.7 Written
test_flow_plan.Handoff.a_split_plan_moves_to_slices: 3.7 SPLIT
test_flow_plan.Handoff.lane_l_rise_owes_the_precheck_and_the_gate: 3.7 Re-size after
test_flow_plan.Handoff.costly_in_lane_s_or_a_bug: 3.7 COSTLY
test_flow_plan.Handoff.plan_only: 3.6.1 PLAN-ONLY; 3.13 plan.md; 3.13 Stop
test_flow_plan.Handoff.lane_s_feature_explains_before_the_plan_call: 3.6.1 When; 3.6.1 Scout
test_flow_plan.Plan.jorge_at_the_gate_settles_both: 3.6.1 GATE-SPEC
test_flow_plan.Plan.autopilot_at_the_gate_still_asks_the_explanation: 3.6.1 GATE-EXPLAIN
test_flow_plan.OrderCheck.a_changed_explanation_is_raised_again: 3.6.1 Done
test_flow_plan.FastLane.not_reproduced_or_a_behaviour_change_leaves_the_lane: 3.1.1 Move at repro
test_flow_plan.Triage.a_slice_goes_to_build_by_any_of_its_three_names_and_is_never_triaged: 3.1 Slice
test_flow_plan.Triage.a_workspace_child_is_placed_by_the_parent_plan_and_triaged_only_when_large_or_open: 3.1 Child lane
test_flow_plan.Triage.a_child_keeps_the_lane_the_plan_gave_it: 3.1 Child size
test_flow_plan.Flow.a_card_of_the_other_type_corrects_the_flow_first: 3.1 Flow
test_flow_plan.Children.a_child_sent_straight_to_handoff_gets_no_spec: 3.6 Child route
test_flow_plan.Answers.a_return_rewrites_the_explanation_and_turns_it_off: 3.6.1 Rewrite
test_flow_build.Scope.fix_is_owed_until_a_builder_run_after_the_judgement_ends: 3.8.6 Again
test_flow_build.Integrate.an_older_report_of_the_same_head_is_not_the_result_of_the_new_run: 3.9 Report age
test_flow_build.Integrate.a_judgement_of_an_earlier_round_on_the_same_head_is_void: 3.9 Judgement void
test_flow_build.Chain.each_condition_alone_stops_it: 3.8.8.1 Chain only
test_flow_build.Removed.unmerged_commits_keep_their_branch: 3.8.9 Keep branch
test_flow_build.PlanChecks.an_amend_is_checked_before_the_builder_starts: 3.7 Build checks
test_flow_build.OpenPlan.no_builder_step_while_the_plan_is_open: 3.7 Open plan
test_flow_build.Wave.the_low_notes_of_the_precheck_reach_each_builder: 3.6 LOW notes
test_state.TicketSync.a_planned_task_syncs_before_build: 3.7 Entering BUILD
test_flow_build.Build.a_parallel_wave_starts_in_one_step_with_one_line_per_order: 3.8.4
test_flow_build.Build.build_done_moves_to_integrate: 3.8.5 Log BUILD
test_flow_build.Build.the_scope_check_lists_what_it_found: 3.8.6
test_flow_build.Build.a_deviation_and_a_stale_doc_are_judged: 3.8.6.1
test_flow_build.Build.an_order_check_is_marked_then_run_then_fixed: 3.8.6.2; 3.8.6.2 Fix
test_flow_build.Build.a_chain_is_forwarded_and_the_check_does_not_hold_it_back: 3.8.6.2 Not a wait; 3.8.8
test_flow_build.Build.a_blocked_report_goes_to_the_architect_then_is_rebuilt: 3.8.7
test_flow_build.Build.a_late_finding_is_fixed_before_the_chain_is_rebased: 3.8.8.1
test_flow_build.Build.an_integrate_fail_is_counted_then_fixed: 3.9 Count the FAIL
test_flow_build.Build.a_count_past_the_limit_asks_jorge: 3.9 LOOP-LIMIT
test_flow_build.Integrate.base_drift_comes_first: 3.9 Base drift
test_flow_build.Integrate.a_rebased_bug_runs_the_repro_guard: 3.9 Repro test after a rebase
test_flow_build.Integrate.a_wave_pass_goes_back_to_build: 3.9 WAVE
test_flow_build.Integrate.a_judged_agent_gets_the_integrator_once: 3.9 Its answer
test_flow_build.Integrate.a_pass_of_the_overlap_head_is_logged: 3.9 RESULT PASS; 3.9.1.6
test_flow_build.Integrate.a_fail_stops_what_runs_then_logs: 3.9 IF FAIL
test_flow_build.Integrate.the_review_runs_beside_an_overlap_with_no_round: 3.9.1
test_flow_build.Integrate.the_last_integrate_merges_first: 3.9.1.1
test_flow_build.Integrate.a_pass_on_another_head_moves_the_overlap_first: 3.9.1.6 Another head
test_flow_build.Integrate.a_run_that_goes_on_is_waited_for: 3.9.1 Resume
test_state.Overlap.only_a_report_of_the_open_head_passes_it: 3.9.1.6 Refused
test_flow_build.FastLane.a_passed_integrate_runs_the_limits_first: 3.1.1.4
test_flow_review.Review.count_round: 3.10.1
test_flow_review.Review.loop_limit: 3.10.2
test_flow_review.Review.round_kind: 3.10.3; 3.10.3.1; 3.10.3.3
test_flow_review.Review.reviewers_per_lane_and_slice: 3.10.4
test_flow_review.Review.high_check_and_merge: 3.10.4.2 CHECK; 3.10.4 Findings file
test_flow_review.Routing.fix_chain: 3.10.5.1
test_flow_review.Routing.reading: 3.10.5.2.2
test_flow_review.Routing.pass_and_undo: 3.10.5
test_flow_review.Routing.hard_stop_by_a_refused_bump: 3.10.6
test_flow_review.Routing.extra_round_after_the_last_fix: 3.10.6.2
test_flow_review.Routing.extra_round_again_after_a_qa_fail: 3.10.6.4
test_flow_review.Routing.loop_limit_ship: 3.10.6.1
test_flow_review.Routing.a_refused_pass_has_a_way_to_the_next_round: 3.10.6.2 Log
test_flow_review.AfterQa.ask_gate_and_audit: 3.10.6.1.1
test_flow_review.FastLane.to_lane_m: 3.1.1.5
test_flow_review.Qa.criteria_script_then_one_agent: 3.11 Criteria
test_flow_review.AfterQa.docs_status_starts_qa_beside_it: 3.11 QA starts; 3.11 Check
test_flow_review.Qa.a_report_of_another_head_or_round_does_not_count: 3.11 Head
test_flow_review.Qa.fail: 3.11 IF FAIL
test_flow_review.Qa.blocked_and_its_way_out: 3.11 BLOCKED
test_flow_review.Qa.known_limit: 3.11 KNOWN-LIMIT
test_flow_review.Qa.loop_limit: 3.11 Limit
test_flow_review.AfterQa.audit_then_pass: 3.11 Audit after QA
test_flow_review.AfterQa.delivery_no_second_qa_and_no_third_delivery: 3.11 Apply; 3.11 Once more
test_flow_review.AfterQa.fallback_and_notes: 3.11 Fallback; 3.11 Notes
test_flow_review.Qa.a_sensitive_script_report_owes_the_qa_agent: 3.11 Sensitive
test_flow_review.Void.stop_qa: 3.11 Stop a void QA
test_flow_ship.Ship.card_news: 3.12 Card check
test_flow_ship.Ship.docs_check: 3.12 Docs check
test_flow_ship.Ship.qa_again_when_code_moved_after_qa: 3.12 QA on the head
test_flow_ship.Ship.repro_guard: 3.12 Repro guard
test_flow_ship.Ship.pr_md: 3.12 pr.md
test_flow_ship.Ship.gate_pr: 3.12 HIGH risk
test_flow_ship.Ship.fold: 3.12 Fold fixes
test_flow_ship.Ship.re_ship_with_an_open_pr: 3.12 Existing PR
test_flow_ship.Ship.first_push: 3.12 Work below; 3.12 Dupes
test_flow_ship.Ship.push_of_a_tempo_branch_renames_it_first: 3.12 Branch name
test_flow_ship.Ship.audit: 3.12 Audit
test_flow_ship.Ship.open_pr: 3.12 PR
test_flow_ship.Ship.qa_comment: 3.12.2.1
test_flow_ship.Ship.after_pr: 3.12 Once the PR is open; 3.12 Required approvals
test_flow_ship.Ship.ci_wait: 3.12 CI-WAIT
test_flow_ship.End.order: 3.12 Teardown first; 3.12 Finish the task; 10.5
test_flow_ship.End.flags: 3.12 Done; 11.1; 11.2; 11.2.1
test_flow_ship.CiWait.parent: 3.12.1 Workspace child
test_flow_ship.CiWait.watch: 3.12.1.1; 3.12.1.1.1; 3.12.1.0
test_flow_ship.CiWait.merged_closed_stuck_error: 3.12.1.2; 3.12.1.2.2
test_flow_ship.CiWait.refused_bump: 3.12.1.2 CI-STUCK
test_flow_ship.CiWait.round_push_goes_through_the_audit: 3.12.1.3
test_state.ReviewAudit.qa_is_refused_while_a_lens_is_missing: 3.11 Reviewed head
test_state.ShipNeedsQa.no_report_a_fail_a_blocked_and_a_missing_criterion_are_refused: 3.12 SHIP SHALL NOT run
test_flow_gates.OpenStop.it_is_asked_at_every_stage_before_agents_and_the_stage_rule: 4.0
test_flow_gates.Gates.the_plan_of_a_workspace_is_accepted_on_autopilot_and_asked_off_it: 4.4
test_flow_gates.Autopilot.a_code_is_asked_and_named: 4.5.1
test_flow_gates.Autopilot.a_verdict_of_none_is_accepted_with_its_decide: 4.5.2
test_flow_gates.Autopilot.the_kinds_that_are_always_asked_and_what_cannot_be_read: 4.5 4. These
test_flow_gates.Gates.a_plan_only_plan_is_always_asked: 4.5.5
""".strip().splitlines():
    name, _, listed = test.partition(": ")
    TESTED.update({x.strip(): name for x in listed.split(";")})

# Sections that SKILL.md no longer holds, heading or text.
GONE = ("2", "3", "3.1", "3.1.1", "3.2", "3.3", "3.4", "3.5", "3.6", "3.6.1", "3.7", "3.8", "3.9", "3.9.1", "3.10",
        "3.10.7", "3.11", "3.12", "3.12.1", "3.12.2", "3.12.3", "3.13", "3.14", "9", "10", "11")


def holds(text, key):
    """Whether a file holds the rule `key`: a line that starts with its number, or, for `<number> <words>`, a line of
    that section that starts with the words, which the number may come before."""
    number, _, words = key.partition(" ")
    text = text.replace("`", "")
    if not words:
        return bool(re.search(rf"(?m)^(?:#{{2,4}} | *- |){re.escape(number)}[ .:,]", text))
    lead = r"(?:#{2,4} | *(?:- |\d+\. )?)"
    if re.search(rf"(?m)^{lead}{re.escape(number)} {re.escape(words)}[ .:,]", text):
        return True
    start = re.search(rf"(?m)^#{{2,4}} {re.escape(number)}[ ,].*$", text)
    if not start:
        return False
    section = re.split(r"(?m)^#{2,4} ", text[start.end():])[0]
    return bool(re.search(rf"(?m)^{lead}{re.escape(words)}[ .:,]", section))


def step_held(text, number, step):
    """Whether step `step` is under rule `number`: a line with its whole number, or its parts as a nested list."""
    start = re.search(rf"(?m)^(?:#{{2,4}} )?{re.escape(number)}[ .]", text)
    if not start:
        return False
    major = number.partition(".")[0]
    block = re.split(rf"(?m)^(?:#{{2,4}} |{major}\.\d+ )", text[start.end():])[0]
    if re.search(rf"(?m)^ *(?:- )?{re.escape(step)}[ .]", block):
        return True
    for part in step.split("."):
        found = re.search(rf"(?m)^( *)(?:- )?(?:{re.escape(step)}|{part})\.? ", block)
        if not found:
            return False
        block = re.split(rf"(?m)^{found[1]}\d+\. ", block[found.end():])[0]
    return True


def cited(text):
    """[(number, the words before it)] of the rules a text cites by number; its code and its own line numbers left out."""
    text = re.sub(r"`[^`\n]*`", "`x`", text)
    out = []
    for m in NUMBER.finditer(text):
        before = text[text.rfind("\n", 0, m.start()) + 1:m.start()]
        if not before.strip(" -#"):
            continue  # the line's own number
        out.append((m[1], before))
    return out


def known():
    """Every number a citation may name: the rules of the skill and its references/, and those the engine holds."""
    return _skill.numbers() | set(LEDGER)


# The lines of SKILL.md that keep a rule's number and its core, in their order.
SHORT_LINES = """
0.1 0.5.0 0.5.1 0.7 0.8 0.11 0.12 0.38
1.0 1.1 1.2 1.3 1.0.9 1.0.10 1.0.11 1.3.0 1.3.1 1.3.2 1.3.4 1.3.3 1.3.3.1 1.4 1.5 1.6 1.6.0 1.6.4 1.6.1 1.9
4.1 4.2 4.0 4.2.1 4.3 4.3.0 4.3.1 4.4.1
4.5.1 4.5.1.1 4.5.7
5.2.3 5.2.4 5.4 5.6 5.9
""".split()

# The names of section 0 that a command or a file under references/ may use.
NAMES = ("orch", "cfg", "state", "bl", "audit", "sens", "find", "prompt", "slice", "int", "affected", "land", "asks",
         "search", "cost", "lane", "crit", "next", "br", "run", "procs", "report", "base", "ci", "distill", "ev", "docs",
         "ticket", "inv", "fleet", "campaign", "notify", "stale")
# What tempo_next.held() gave for each section a stage or a flow reads, before the rules left the skill.
HELD = {"3.1": "plan.md", "3.2": "plan.md", "3.3": "bug.md", "3.4": "bug.md", "3.5": "bug.md", "3.6": "plan.md",
        "3.6.1": "explain.md", "3.7": "plan.md", "3.8": "build.md", "3.9": "integrate.md", "3.13": "plan-only.md",
        "3.14": "plan-only.md", "6.5": "workspaces.md", "6.6": "workspaces.md", "6.7": "workspaces.md",
        "9": "split-tasks.md", "12": "standalone-qa.md", "13": "investigation.md"}


def defines(text, name):
    """Whether a text says what `<name>` is: ``<name>` is ...`, or `This skill's directory is `<name>``."""
    return bool(re.search(rf"`<{name}>` is |directory is `<{name}>`", text))


class Names(unittest.TestCase):
    """A path that is taken from "section 0", the compaction note and the sections the engine names still lead to text."""

    def setUp(self):
        skill = (ORCH / "SKILL.md").read_text(encoding="utf-8")
        self.zero = skill[skill.index("## 0 "):skill.index("## 1 ")]
        self.named = {f: (REFERENCES / f).read_text(encoding="utf-8") for f in ("scripts.md", "session-scripts.md")}

    def test_section_0_names_the_two_files_of_the_scripts(self):
        for name in self.named:
            self.assertIn(f"references/{name}", self.zero)

    def test_section_0_says_which_file_holds_each_group(self):
        line = next(x for x in self.zero.splitlines() if x.startswith("0.5.0 "))
        for number in re.findall(r"(?m)^(0\.\d+) ", self.named["session-scripts.md"]):
            if number != "0.5.0":
                self.assertIn(number, line.partition("session-scripts.md")[2], number)

    def test_every_name_a_command_or_a_file_uses_is_defined(self):
        missing = []
        for p in [*sorted((PLUGIN / "commands").glob("*.md")), *sorted(REFERENCES.glob("*.md"))]:
            text = p.read_text(encoding="utf-8")
            for name in NAMES:
                if f"<{name}>" in text and not any(defines(x, name) for x in (text, self.zero, *self.named.values())):
                    missing.append(f"{p.name}: <{name}>")
        self.assertEqual(missing, [])

    def test_each_section_is_held_where_it_was(self):
        held = tempo_next.held()
        wanted = {s for secs in (*tempo_flow.SECTIONS.values(), *tempo_flow.FLOW_SECTIONS.values()) for s in secs}
        self.assertEqual({s: held.get(s) for s in wanted | {"3.6.1"}}, {s: HELD[s] for s in wanted | {"3.6.1"}})
        self.assertEqual(held.get("4.5"), "autopilot.md")

    def test_the_start_of_an_integrator_passes_its_mode_file(self):
        rule = (REFERENCES / "stacked.md").read_text(encoding="utf-8")
        line = next(x for x in rule.splitlines() if "call `integrator` in mode START" in x)
        for words in ("`BASE: AGENT`", "`Mode file: <orch>/../../modes/integrator-start.md`", "absolute path"):
            self.assertIn(words, line)


class Commands(unittest.TestCase):
    """What the commands say of a stop: resume takes an open stop and an accept on autopilot from the engine."""

    def setUp(self):
        self.resume = (PLUGIN / "commands" / "resume.md").read_text(encoding="utf-8").splitlines()

    def line(self, start):
        return next(x for x in self.resume if x.startswith(start))

    def test_an_accept_on_autopilot_is_the_engines(self):
        line = self.line("   - IF no answer is given and autopilot is ON")
        for words in ("`<next> <dir>`", "`CRITICAL: NO`"):
            self.assertIn(words, line)
        self.assertNotIn("4.5.1 says that the open stop is not critical", "\n".join(self.resume))

    def test_an_open_stop_is_the_engines(self):
        line = self.line("7. ")
        for words in ("`ASK stop`", "`RUN accept-stop`", "wait"):
            self.assertIn(words, line)

    def test_no_other_order_of_the_steps(self):
        for p in sorted((PLUGIN / "commands").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            self.assertNotIn("as the escalation rules say", text, p.name)
        self.assertNotRegex(self.line("4.2 CI-WAIT"), r"show me its question, options and recommendation again and stop")


class SkillReferences(unittest.TestCase):
    def setUp(self):
        self.numbers = known()
        self.files = [ORCH / "SKILL.md", *sorted(REFERENCES.glob("*.md"))]

    def test_every_cited_rule_exists(self):
        missing, seen = [], 0
        for p in self.files:
            for n, before in cited(p.read_text(encoding="utf-8")):
                if OTHERS.search(before):
                    continue
                seen += 1
                step = re.search(r"(\d+(?:\.\d+)+) steps? (?:[\d.]+(?:,| and| to) )*$", before)
                if n not in self.numbers and not (step and f"{step[1]}.{n}" in self.numbers) and "docs skill" not in before[-40:]:
                    missing.append(f"{p.name}: {before[-50:]}{n}")
        self.assertGreater(seen, FLOOR)
        self.assertEqual(missing, [])

    def test_every_rule_that_other_files_cite_exists(self):
        missing, seen = [], 0
        for folder, kind in (("commands", "*.md"), ("agents", "*.md"), ("hooks", "*.py"), ("skills", "**/*.md"), ("skills", "**/*.py"),
                             ("docs", "*.md"), ("modes", "*.md")):
            for p in sorted((PLUGIN / folder).glob(kind)):
                for m in re.finditer(r"orchestrator(?: skill)?(?:'s)?(?: section| step)? §?(\d+(?:\.\d+)*)", p.read_text(encoding="utf-8")):
                    seen += 1
                    if m[1] not in self.numbers:
                        missing.append(f"{p.relative_to(PLUGIN)}: {m[0]}")
        self.assertGreater(seen, 60)
        self.assertEqual(missing, [])

    def test_a_number_that_is_nowhere_is_not_known(self):
        self.assertIn("7.3", self.numbers)
        self.assertNotIn("7.99", self.numbers)

    def test_every_pointer_leads_to_the_rule(self):
        """A line of the skill that names a file under references/ stands for the rule of its own number, which that file holds.
        A file the skill never names holds rules of the ledger: a step of tempo_next.py sends the session to it."""
        named, head = set(), ""
        for line in (ORCH / "SKILL.md").read_text(encoding="utf-8").splitlines():
            m = re.match(r"(?:#{2,4} | *- |)(\d+(?:\.\d+)*) ", line)
            if line.startswith("#"):
                head = m[1] if m else ""
            for f in re.findall(r"`references/([\w-]+\.md)`", line):
                named.add(f)
                text = (REFERENCES / f).read_text(encoding="utf-8")
                n = m[1] if m else head
                self.assertRegex(text, rf"(?m)^(?:#{{2,4}} | *- |){re.escape(n)} ", f"{f} does not hold {n}")
        named |= {r.where.partition("/")[2] for r in LEDGER.values() if r.where.startswith("references/")}
        self.assertEqual(named, {p.name for p in REFERENCES.glob("*.md")},
                         "a file that neither the skill nor the ledger names is never read")

    def test_the_skill_stays_small(self):
        self.assertLessEqual(len((ORCH / "SKILL.md").read_bytes()), LIMIT)
        for p in REFERENCES.glob("*.md"):
            self.assertLess(len(p.read_bytes()), 20_000, p.name)


class Ledger(unittest.TestCase):
    """`RULES` holds each rule that left the skill: its number, kind, place and words."""

    def test_no_number_is_in_both_ledgers(self):
        self.assertEqual(sorted(tempo_flow.RULES.keys() & tempo_ledger.RULES.keys()), [])

    def test_every_row_has_a_kind_words_and_a_place_that_is_there(self):
        modules = ("tempo_flow", "tempo_flow_gates", "tempo_flow_plan", "tempo_flow_build", "tempo_flow_review",
                   "tempo_flow_ship", "tempo_say", "tempo_state")
        for n, rule in LEDGER.items():
            with self.subTest(n):
                self.assertIn(rule.kind, ("CHECK", "REFUSE", "PRINT", "JUDGE", "AGENT", "DROP"))
                self.assertTrue(rule.words.strip())
                module, _, name = rule.where.partition(".")
                if rule.where.startswith("references/"):
                    self.assertEqual(rule.kind, "AGENT")
                    self.assertTrue(holds((ORCH / rule.where).read_text(encoding="utf-8"), n), rule.where)
                elif rule.where.startswith("agents/"):
                    self.assertTrue(holds((PLUGIN / rule.where).read_text(encoding="utf-8"), n), rule.where)
                elif rule.where.startswith("hooks/"):
                    self.assertTrue((PLUGIN / rule.where).is_file(), rule.where)
                elif rule.where == "NIL":
                    self.assertEqual(rule.kind, "DROP")
                else:
                    self.assertIn(module, modules, rule.where)
                    self.assertTrue(callable(getattr(importlib.import_module(module), name, None)), rule.where)
                    if rule.kind == "REFUSE":
                        self.assertEqual(module, "tempo_state")

    def test_every_rule_of_the_removed_sections_has_a_row(self):
        self.assertEqual(len(MOVED_RULES), len(set(MOVED_RULES)))
        self.assertEqual([n for n in MOVED_RULES if n not in LEDGER], [])

    def test_every_rule_a_step_cites_is_in_its_file(self):
        """The stage rules name a file and rules of it: `ref(facts, 'x.md', '3.6 Gate')`, `t.read("x.md", "3.8 step 6")`."""
        cited_in, seen = [], 0
        for module in ("tempo_flow_gates.py", "tempo_flow_plan.py", "tempo_flow_build.py", "tempo_say.py"):
            source = (ORCH / "scripts" / module).read_text(encoding="utf-8")
            cited_in += re.findall(r"""(?:ref\(facts, |t\.read\()["']([\w-]+\.md)["'], ["']([^"']+)["']""", source)
        for name, rule in cited_in:
            text = (REFERENCES / name).read_text(encoding="utf-8")
            number, _, rest = re.sub(r" \(.*\)$", "", rule).partition(" ")
            if re.match(r"steps? ", rest):
                keys = [f"{number}.{n}" if number != "3.1.1" else number for n in re.findall(r"\d+(?:\.\d+)*", rest)]
            elif rest:
                keys = [f"{number} {x}" for x in rest.split(" and ")]
            else:
                keys = [number]
            for key in keys:
                seen += 1
                with self.subTest(f"{name} {key}"):
                    head = key.partition(" ")[0]
                    self.assertTrue(holds(text, key) or head == key and re.search(rf"(?m)^#{{2,4}} {re.escape(head)} ", text))
        self.assertGreater(seen, 30)

    def test_every_rule_a_late_step_cites_is_in_its_file(self):
        """The stage rules after the integrate name a file and a rule of it: `_ref(t, "review.md", "3.10.5")`."""
        files = {"_ship_ref": "ship.md", "_ci_ref": "ci-rounds.md", "_watch_ref": "pr-watch.md"}
        cited_in = []
        for module in ("tempo_flow_gates.py", "tempo_flow_review.py", "tempo_flow_ship.py"):
            source = (ORCH / "scripts" / module).read_text(encoding="utf-8")
            cited_in += re.findall(r"""_ref\(t, ["']([\w-]+\.md)["'], ["']([^"']+)["']\)""", source)
            cited_in += [(files[f], x) for f, x in re.findall(r"""(_ship_ref|_ci_ref|_watch_ref)\(t, ["']([^"']+)["']\)""", source)]
        self.assertGreater(len(cited_in), 60)
        for name, rule in cited_in:
            text = (REFERENCES / name).read_text(encoding="utf-8")
            number, _, rest = re.sub(r" \(.*\)$", "", rule).partition(" ")
            both = re.match(r"and (\d+(?:\.\d+)+)$", rest)
            if name == "fast-lane.md" or number.startswith("step"):
                keys = []  # a step of the file's own list
            elif re.match(r"steps? ", rest):
                keys = [f"{number} {rest}"]
            else:
                keys = [number, both[1]] if both else [f"{number} {rest}".strip()]
            for key in keys:
                with self.subTest(f"{name} {key}"):
                    step = re.match(r"(\S+) steps? (\S+)$", key)
                    head = key.partition(" ")[0]
                    heading = re.search(rf"(?m)^#{{2,4}} {re.escape(head)}[ ,]", text)
                    if step:
                        full = f"{step[1]}.{step[2]}"
                        self.assertTrue(holds(text, full) or heading, key)
                    else:
                        self.assertTrue(holds(text, key) or head == key and heading, key)

    def test_every_file_and_rule_a_step_names_in_its_text_is_there(self):
        """Also the places a step writes without `ref` or `read`: `SKILL.md §4.2 step 1.1.3`, `split-tasks.md 9.3`."""
        named = []
        for module in ("tempo_flow_gates.py", "tempo_flow_plan.py", "tempo_flow_build.py", "tempo_flow_review.py",
                       "tempo_flow_ship.py", "tempo_say.py"):
            lines = (ORCH / "scripts" / module).read_text(encoding="utf-8").split("# ---------- the ledger ----------")[0]
            for name, number, step in re.findall(
                    r"(SKILL\.md|[a-z-]+\.md)`?,? \(?§?(\d+(?:\.\d+)+)(?: steps? (\d+(?:\.\d+)*))?", lines):
                named.append((name, number, step))
        self.assertGreater(len(named), 5)
        for name, number, step in named:
            with self.subTest(f"{name} {number} {step}"):
                path = ORCH / name if name == "SKILL.md" else REFERENCES / name
                text = path.read_text(encoding="utf-8")
                self.assertTrue(step_held(text, number, step) if step else holds(text, number)
                                or re.search(rf"(?m)^#{{2,4}} {re.escape(number)} ", text))

    def test_each_check_and_refusal_names_its_test(self):
        rules = LEDGER
        self.assertEqual(sorted(TESTED), sorted(n for n, r in rules.items() if r.kind in ("CHECK", "REFUSE")))
        classes = {}
        for n, name in TESTED.items():
            module, cls, test = name.split(".")
            if module not in classes:
                source = (PLUGIN / "tests" / f"{module}.py").read_text(encoding="utf-8")
                classes[module] = {c.name: {f.name for f in c.body if isinstance(f, ast.FunctionDef)}
                                   for c in ast.parse(source).body if isinstance(c, ast.ClassDef)}
            self.assertIn(f"test_{test}", classes[module].get(cls, ()), n)

    def test_the_skill_holds_no_removed_rule(self):
        lines = (ORCH / "SKILL.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual([x for x in lines if x.startswith("## 7 ")], [])
        dotted = [n for n in LEDGER if "." in n and " " not in n]
        # an indented line is a sub-step of a section that stays (3.12.1 step 2.1), not the rule of that number
        starts = [x.removeprefix("- ").split(" ")[0].rstrip(".") for x in lines if not x.startswith(" ")]
        self.assertEqual([n for n in starts if n in dotted], SHORT_LINES,
                         "the short lines: the whole rule is in references/")

    def test_the_moved_sections_are_gone(self):
        lines = (ORCH / "SKILL.md").read_text(encoding="utf-8").splitlines()
        headings = [m[1] for m in (re.match(r"#{2,4} (\d+(?:\.\d+)*) ", x) for x in lines) if m]
        self.assertEqual([n for n in headings if n in GONE], [])
        text = "\n".join(lines)
        for words in ("Run the stages the Task Card's ROUTE lists", "- Lane S skips", "Run the checker on the artifact",
                      "- Call `triage` with", "- Repro guard.", "4. Build: call `builder`", "Merge only. The `<int>` call",
                      "Read `references/plan-only.md`", "Read `references/split-tasks.md`", "Read `references/explain.md`: it"):
            self.assertNotIn(words, text)


class MovedWhole(unittest.TestCase):
    """The rules that left the skill are whole where they are now, and say what the printed step does."""
    NEW = ("review.md", "qa.md", "ship.md", "pr-watch.md", "teardown.md")

    def read(self, name):
        return (REFERENCES / name).read_text(encoding="utf-8")

    def test_no_sentence_is_cut_in_two(self):
        ship = self.read("ship.md")
        for words in ('It reviews better split by sub-task or slice.", in `pr.language`), and to the final message.',
                      "TEMPO never approves, and GitHub takes none from the PR's own author.\" to the final message",
                      '"The same rule holds for each open PR below it."'):
            self.assertIn(words, ship)
        odd = [f"{name}:{n}" for name in self.NEW for n, line in enumerate(self.read(name).splitlines(), 1)
               if line.count('"') % 2]
        self.assertEqual(odd, [])

    def test_the_approvals_are_those_of_the_branch_the_step_reads(self):
        self.assertIn("`<pr.base>` here is the base `RUN after-pr` prints", self.read("ship.md"))
        self.assertIn("the branch the stack merges into", self.read("ship.md"))

    def test_the_lease_holds_the_head_tempo_pushed_last(self):
        rule = next(x for x in self.read("pr-watch.md").splitlines() if x.startswith("3.12.1.3 "))
        self.assertIn("the head TEMPO pushed last", rule)
        self.assertNotIn("the pushed head from `gh pr view", rule)
        for words in ("somebody else's", "push nothing and raise CI-STUCK", "merge-base --is-ancestor"):
            self.assertIn(words, rule)
        safety = (PLUGIN / "docs" / "safety.md").read_text(encoding="utf-8")
        self.assertIn("with a lease on the head TEMPO pushed last", safety)


    def test_a_report_the_script_writes_is_told_by_its_label(self):
        rule = next(x for x in self.read("qa.md").splitlines() if x.startswith("- Criteria a command proves."))
        self.assertIn("--label criteria", rule)
        self.assertIn("the engine tells the writer of a report by that label", rule)
        fast = [x for x in self.read("fast-lane.md").splitlines() if "-- <crit> <dir>" in x]
        self.assertTrue(fast)
        for line in fast:
            self.assertIn("the engine tells the writer of a report by that label", line)

    def test_an_accept_of_check_3_ends_a_round_that_did_not_pass(self):
        rule = next(x for x in self.read("qa.md").splitlines() if x.startswith("- Kinds of not-PASS"))
        self.assertIn("Jorge's accept of check 3 at the head ends a BLOCKED or FAIL round", rule)

    def test_one_more_round_on_a_high_risk_gets_its_file_and_keeps_the_limit(self):
        rule = next(x for x in self.read("review.md").splitlines() if "3.10.6.1.1 A HIGH known risk" in x)
        option = rule[rule.rindex("(b) "):rule.rindex("(c) ")]
        for words in ("hand out the file that holds the HIGH", "a CI round's review file included",
                      "never lower the limit"):
            self.assertIn(words, option)


class Texts(unittest.TestCase):
    """Two rules that the engine's steps and the session must read the same way."""

    def rule(self, name, start):
        return next(x for x in (REFERENCES / name).read_text(encoding="utf-8").splitlines() if x.startswith(start))

    def test_a_gone_worktree_keeps_its_branch_only_when_no_integrate_took_the_order_in(self):
        text = self.rule("build.md", "3.8.9 Int tree")
        gone = text.split("IF it is there")[0]
        self.assertRegex(gone, r"without `-B`[^.]*only when[^.]*no passed integrate took the order in since its last build")
        self.assertIn("After SHIP, a fold, a rebase or an update", gone)

    def test_no_sync_rules_are_there(self):
        rule = self.rule("flags.md", "1.0.12 ")
        for words in ("remove it", "`--no-sync` to `init`", "`--onto`", "`<state> set <dir> --no-sync on`", "Ticket sync: off"):
            self.assertIn(words, rule)
        for words in ("1.0.7.1", "1.0.7.2", "not on a refused `--onto`", "before any other step of the round"):
            self.assertIn(words, rule)  # a refused `--onto` must not turn the sync off
        self.assertIn("6.2", rule)
        self.assertIn("`--no-sync`", self.rule("workspaces.md", "6.2 "))  # a workspace task runs 6.2, not 1.9
        cards = self.rule("ticket-ledger.md", "  - 1.10.2.2 ")
        for words in ("Ticket sync off:", "run none of this step", "move no card"):
            self.assertIn(words, cards[:300])
        skill = (ORCH / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`--no-sync`", next(x for x in skill.splitlines() if x.startswith("1.0 Flags")))

    def test_a_change_at_the_spec_gate_raises_no_new_stop(self):
        text = self.rule("explain.md", "- Answer.")
        explain, _, spec = text.partition("A change at GATE-SPEC:")
        self.assertIn("A change at GATE-EXPLAIN:", explain)
        self.assertIn("raise that gate again", explain)
        self.assertIn("raise no new stop", spec)
        self.assertNotIn("raise the gate again", text)

    def test_build_clears_the_plan_wait_before_a_step_that_can_raise_another_stop(self):
        """A second wait would replace the one on plan.md and leave GATE-PLAN with no answer."""
        resume = (REFERENCES / "plan-only.md").read_text(encoding="utf-8").partition("### 3.14 ")[2].split("\n### ")[0]
        self.assertEqual(resume.count("wait <dir> --clear"), 1)
        clear = resume.index("wait <dir> --clear")
        self.assertLess(resume.index("BASE: STOP"), clear)
        for words in ("SPEC-PRECHECK", "1.7.0.1", "Card check"):
            self.assertLess(clear, resume.index(words), words)
        repos = (REFERENCES / "workspaces.md").read_text(encoding="utf-8").partition("\n6.6 ")[2].split("\n6.7 ")[0]
        self.assertEqual(repos.count("wait <dir> --clear"), 1)
        self.assertLess(repos.index("wait <dir> --clear"), repos.index("Card check"))

    def test_the_workspace_plan_gate_is_asked_of_the_engine(self):
        """A session that judges the plan itself goes on to REPOS with no GATE-PLAN recorded."""
        plan = self.rule("workspaces.md", "6.5 PLAN:")
        order = [plan.index(x) for x in ("`<state> log <dir> PLAN plan.md PASS`", "`<next> <dir>`", "`set --stage REPOS`")]
        self.assertEqual(order, sorted(order))
        for words in ("Do not raise or accept it from your own reading", "`RUN accept-gate`", "`<cost>`",
                      "`Explain: PENDING`", "PLAN-ONLY"):
            self.assertIn(words, plan)
        repos = self.rule("workspaces.md", "6.6 REPOS:")
        sentence = repos.index("did not come through `build`")
        self.assertIn("`<next> <dir>`", repos[sentence:repos.index("ticket sync `start`")])

    def test_an_amend_lets_the_builder_go_on_only_after_the_plan_checks(self):
        for start in ("3.8.6.1 Acting", "3.8.7 Amending"):
            self.assertIn("`<next>` no longer asks for the plan checks", self.rule("build.md", start), start)


class Start(unittest.TestCase):
    """What follows the claim: references/start.md, the `RUN init` answer and /tempo:resume."""

    def test_the_init_command_holds_every_flag_the_start_file_always_passes(self):
        rule = next(x for x in (REFERENCES / "start.md").read_text(encoding="utf-8").splitlines() if x.startswith("1.9 "))
        flags = re.findall(r"--[a-z][a-z-]*", rule.split("Add `--parent")[0])
        self.assertEqual(len(flags), 10)
        facts = {"dir": "/r/.tempo/T-001", "label": "T-001", "claimed": True, "scripts": "/s", "skill": "/k", "held": {}, "ready": []}
        command = next(x for x in tempo_flow.next_action(None, facts)["do"] if "tempo_state.py" in x and " init " in x)
        self.assertEqual([f for f in flags if f"{f} " not in command], [])

    def test_resume_asks_the_engine(self):
        text = (PLUGIN / "commands" / "resume.md").read_text(encoding="utf-8")
        steps = {x.split(" ")[0]: x for x in text.splitlines() if x[:1].isdigit()}
        for n in ("4.", "4.1", "5.2", "7."):
            self.assertIn("<next>", steps[n], n)
            self.assertNotRegex(steps[n], r"orchestrator (?:section )?7\b", n)
        for words in ("RUN init", "ask for the request", "stop"):
            self.assertIn(words, steps["4."])
        rule = next(x for x in (ORCH / "SKILL.md").read_text(encoding="utf-8").splitlines() if x.startswith("0.38 "))
        self.assertIn("agents did not finish before the previous session ended", rule)


class Sections(unittest.TestCase):
    def test_every_reader_takes_a_heading_inside_a_fence_as_quoted_text(self):
        import tempo_asks, tempo_evidence, tempo_findings, tempo_notify, tempo_search, tempo_spec_slice  # noqa: E401
        check_doc = tempo_findings.check_doc
        text = "# Doc\n\n## 3 Scope\n- one\n```\n## 4 Quoted\n- no\n```\n- two\n\n## 4 Real\n- four\n"
        lines = text.splitlines()
        first, end = tempo_spec_slice.section(lines, 3)
        for body in ("\n".join(lines[first:end]), tempo_asks._section(text, 3), tempo_notify.section(text, 3), tempo_search.section(text, 3)):
            self.assertIn("- two", body)
            self.assertNotIn("- four", body)
        nested = "# Doc\n\n## 2 Found\n````md\n## 3 Quoted\n```sh\nx\n```\n## 6 Answer\na\n````\n- after\n\n## 6 Answer\nNIL\n"  # ```` quotes ```
        self.assertIn("- after", tempo_asks._section(nested, 2))
        with tempfile.TemporaryDirectory() as tmp:
            esc = Path(tmp) / "esc-1.md"
            esc.write_text(nested)
            self.assertFalse(check_doc.answered_by_jorge(esc))
            esc.write_text(nested.replace("NIL", "a, 2026-12-29"))
            self.assertTrue(check_doc.answered_by_jorge(esc))
        label = "# Doc\n\n## 1 One\n- Output: ```\n  x\n  ```\n\n## 2 Two\n- `a` and ``` in words\n- two\n"  # a fence may open after its label
        self.assertIn("- two", tempo_asks._section(label, 2))
        self.assertIsNone(check_doc.tempo_fence.fences(label.splitlines())[1])
        inline = "# Doc\n\n## 1. Question\n  ```cmd```\n- one\n\n## 3 Scope\n  ```cmd```\n- two\n"  # a fence on one line hides nothing
        self.assertIn("- one", tempo_asks._section(inline, 1))
        self.assertIn("- two", tempo_notify.section(inline, 3))
        found = tempo_evidence.sections(text)
        self.assertEqual((found[3][-1], found[4]), ("two", ["four"]))
        self.assertEqual(tempo_asks._section(text.replace("```\n- two", "- two"), 4), "- no\n- two")  # a fence left open quotes nothing


if __name__ == "__main__":
    unittest.main()
