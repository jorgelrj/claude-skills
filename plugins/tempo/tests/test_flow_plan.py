"""Tests for tempo_flow_plan.py, the stage rules from TRIAGE to HANDOFF and the fast lane: made-up states and facts.

Run: python3 plugins/tempo/tests/run_tests.py test_flow_plan
"""
import shlex
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_flow_plan as plan  # noqa: E402
import tempo_say  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
CFG = "uv run /plug/tempo_config.py"


def task(stage, flow="FEATURE", lane="L", **more):
    return {"task": "T-001", "flow": flow, "mode": "FULL", "stage": stage, "status": "RUNNING", "lane": lane,
            "title": "add a filter", "base_commit": "abc1234", "next": None, "parent": None, **more}


def card(**more):
    return {"type": "FEATURE", "feedback": False, "lane": "L", "critical": False, "questions": [],
            "fast_author": False, **more}


def repro(**more):
    return {"result": "REPRODUCED", "behaviour_change": False, "root_cause": True, "commit": "def5678",
            "file": "tests/test_a.py", "name": "test_a", "source": "aa11", "blob": "bb22", **more}


def spec(**more):
    return {"open_decisions": 0, "state_model": False, "sibling": False, **more}


def orders(*keys, costly=False):
    return {k: {"depends": [], "files": [f"src/{k[-2:]}.py"], "costly": costly} for k in keys or ("WO-01",)}


def run(label, output, position, end=True):
    return {"label": label, "output": f"{DIR}/{output}", "position": position, "end": position + 1 if end else None}


def said(kind, position, by="jorge"):
    return {kind: {"position": position, "by": by}}


def facts(*files, **more):
    return {"files": frozenset(files) | {"prompts/common.json"}, "card": {}, "repro": {}, "spec": {}, "split": [],
            "orders": {}, "precheck": {}, "decided": {}, "runs": [], "sync_due": False,
            "names": {"repo": "/repo", "base_branch": "develop", "task_branch": "feat/x",
                      "worktree_root": "/wt", "cfg": CFG},
            "dir": DIR, "label": "T-001", "claimed": False, "scripts": SCRIPTS, "skill": SKILL, "held": {},
            "ready": [], **more}


def judged(**choices):
    return {code.replace("_", "-"): {"choice": c, "why": "w", "at": ""} for code, c in choices.items()}


def ask(state, f):
    return plan.STAGES[state["stage"]](state, f)


def body(answer):
    return "\n".join([*answer[1], answer[2]])


class Case(unittest.TestCase):
    def says(self, state, f, action, *words):
        answer = ask(state, f)
        self.assertEqual(answer[0], action, answer)
        for word in words:
            self.assertIn(word, body(answer))
        return answer


class Triage(Case):
    def test_ticket_sync_comes_first(self):
        self.says(task("TRIAGE"), facts(sync_due=True), "RUN ticket-sync", f"{CFG} sync start --repo /repo",
                  "--text 'add a filter'", f"--task {DIR}")
        self.says(task("TRIAGE", lane=None, parent="/repo/.tempo/T-000"), facts(sync_due=True), "RUN child-lane")

    def test_a_slice_goes_to_build_by_any_of_its_three_names_and_is_never_triaged(self):
        parent = "/repo/.tempo/T-000"
        for state, f in ((task("TRIAGE", lane=None, parent=parent, task="T-000-s2"), facts()),
                         (task("TRIAGE", lane=None, parent=parent), facts(dir="/repo/.tempo/T-000-s2")),
                         (task("TRIAGE", lane=None, parent=parent, task_branch="feat/x-s2"), facts()),
                         (task("TRIAGE", parent=parent, task="T-000-s2"), facts("task.md", card=card()))):
            a = self.says(state, f, "RUN slice-build", f"{parent}/plan.md", "### S-2", "split-tasks.md 9.3",
                          f"set {f['dir']} --lane '<S|M|L>' --stage BUILD")
            self.assertNotIn("--role triage", body(a))

    def test_a_workspace_child_is_placed_by_the_parent_plan_and_triaged_only_when_large_or_open(self):
        parent = "/ws/.tempo/T-000"
        a = self.says(task("TRIAGE", lane=None, parent=parent), facts(), "RUN child-lane", f"{parent}/plan.md", "§7",
                      f"set {DIR} --lane '<S|M>' --stage HANDOFF", f"set {DIR} --lane '<the slice size>'",
                      "workspaces.md 6.6.4")
        self.assertNotIn("BUILD", body(a))
        self.says(task("TRIAGE", lane="L", parent=parent), facts(), "AGENT triage")
        for f in (facts("task.md", card=card()), facts(runs=[run("triage", "task.md", 2)])):
            self.assertNotEqual(ask(task("TRIAGE", lane=None, parent=parent), f)[0], "RUN child-lane")

    def test_a_task_with_no_parent_is_triaged_whatever_its_name(self):
        self.says(task("TRIAGE", lane=None, task="T-001-s2", task_branch="feat/x-s2"),
                  facts(dir="/repo/.tempo/T-001-s2"), "AGENT triage")

    def test_a_child_keeps_the_lane_the_plan_gave_it(self):
        f = facts("task.md", card=card(lane="L"))
        self.says(task("TRIAGE", lane="S", parent="/ws/.tempo/T-000"), f, "RUN triage-done", f"set {DIR} --lane S",
                  "--to HANDOFF")

    def test_no_task_card_calls_triage_in_every_lane_and_flow(self):
        for flow in ("FEATURE", "BUG"):
            for lane in (None, "S", "M", "L"):
                a = self.says(task("TRIAGE", flow, lane), facts(), "AGENT triage",
                              "--role triage", "--output task.md", f"tempo_state.py agent {DIR} start")
                self.assertNotIn("common", body(a))

    def test_the_shared_facts_are_set_before_the_first_agent(self):
        self.says(task("TRIAGE"), facts(files=frozenset()), "AGENT triage", "tempo_prompt.py common", "`NOT SET:`")

    def test_an_answer_later_than_the_triage_run_calls_it_again(self):
        f = facts("task.md", card=card(questions=["Q-1: which? NEEDS-JORGE"]),
                  runs=[run("triage", "task.md", 2)], decided=said("GATE-CLARIFY", 6))
        self.says(task("TRIAGE"), f, "AGENT triage", "--again")

    def test_a_question_left_by_the_newer_run_is_asked_again(self):
        f = facts("task.md", card=card(questions=["Q-1: which?"]), runs=[run("triage", "task.md", 8)],
                  decided=said("GATE-CLARIFY", 6))
        self.says(task("TRIAGE"), f, "ASK clarify", f"tempo_state.py wait {DIR}")

    def test_autopilot_accepts_the_other_questions_first(self):
        f = facts("task.md", card=card(questions=["Q-1: which? Recommended: a", "Q-2: who? NEEDS-JORGE",
                                                  "Q-3: keep? COSTLY: DATA"]), runs=[run("triage", "task.md", 2)])
        a = self.says(task("TRIAGE", autopilot=True), f, "RUN clarify-accept", "decide", "GATE-CLARIFY",
                      "--from task.md")
        self.assertIn("Q-1", body(a))
        self.assertNotIn("Q-2", body(a))
        self.assertNotIn("Q-3", body(a))
        f["decided"] = said("GATE-CLARIFY", 5, "autopilot")
        accepted = [{"kind": "GATE-CLARIFY", "question": "Q-1: which? Recommended: a"}]
        self.says(task("TRIAGE", autopilot=True, decisions=accepted), f, "ASK clarify", "Q-2")
        f["decided"] = said("GATE-CLARIFY", 9)
        self.says(task("TRIAGE", autopilot=True), f, "AGENT triage")

    def test_autopilot_sends_the_accepted_answers_back(self):
        f = facts("task.md", card=card(questions=["Q-1: which?"]), runs=[run("triage", "task.md", 2)],
                  decided=said("GATE-CLARIFY", 5, "autopilot"))
        accepted = [{"kind": "GATE-CLARIFY", "question": "Q-1: which?"}]
        self.says(task("TRIAGE", autopilot=True, decisions=accepted), f, "AGENT triage")

    def test_autopilot_sends_costly_questions_to_triage_undecided(self):
        f = facts("task.md", card=card(questions=["Q-1: keep? COSTLY: DATA"]), runs=[run("triage", "task.md", 2)])
        a = self.says(task("TRIAGE", autopilot=True), f, "AGENT triage")
        self.assertNotIn(" decide ", body(a))

    def test_without_autopilot_a_question_is_asked(self):
        self.says(task("TRIAGE"), facts("task.md", card=card(questions=["Q-1: keep? COSTLY: DATA"])), "ASK clarify")

    def test_a_critical_card_sets_the_state(self):
        f = facts("task.md", card=card(critical=True))
        self.says(task("TRIAGE"), f, "RUN critical", f"set {DIR} --critical on")
        self.says(task("TRIAGE", critical=True), f, "RUN triage-done")

    def test_triage_done_moves_to_the_next_stage_of_the_route(self):
        for flow, lane, feedback, stage in (("FEATURE", "S", False, "HANDOFF"), ("FEATURE", "M", False, "EXPLORE"),
                                            ("FEATURE", "L", False, "EXPLORE"), ("BUG", "S", False, "REPRODUCE"),
                                            ("BUG", "M", True, "INVESTIGATE"), ("BUG", "L", False, "REPRODUCE")):
            f = facts("task.md", card=card(type=flow, lane=lane, feedback=feedback))
            self.says(task("TRIAGE", flow, None), f, "RUN triage-done", f"set {DIR} --lane {lane}",
                      f"log {DIR} TRIAGE task.md PASS --to {stage}", "Done-when")


class Explore(Case):
    def ex(self, lane, *files, judgements=None, **more):
        return task("EXPLORE", lane=lane, judgements=judgements or {}), facts("task.md", *files, **more)

    def test_search_first_and_its_result_is_judged(self):
        for lane in ("M", "L"):
            self.says(*self.ex(lane), "RUN search", "tempo_search.py", "--ref abc1234", "judge", "search")

    def test_a_search_left_unjudged_in_lane_m_is_run_again(self):
        self.says(*self.ex("M", "context.md"), "RUN search")

    def test_external_behaviour_is_judged(self):
        self.says(*self.ex("L", "context.md"), "JUDGE external", f"judge {DIR} external")

    def test_lane_l_calls_two_scouts(self):
        a = self.says(*self.ex("L", "context.md", judgements=judged(external="no")), "AGENT scouts")
        self.assertIn("explore/CODE-PATHS.md", body(a))
        self.assertIn("explore/PATTERNS-AND-TESTS.md", body(a))
        a = self.says(*self.ex("L", "context.md", judgements=judged(external="yes")), "AGENT scouts")
        self.assertIn("explore/CONSUMED-BEHAVIOUR.md", body(a))
        self.assertNotIn("PATTERNS-AND-TESTS", body(a))

    def test_lane_m_calls_a_scout_only_on_thin_or_external(self):
        self.says(*self.ex("M", "context.md", judgements=judged(search="found", external="no")), "RUN explore-done",
                  f"log {DIR} EXPLORE context.md PASS --to SPEC")
        a = self.says(*self.ex("M", "context.md", judgements=judged(search="thin", external="no")), "AGENT scouts")
        self.assertIn("CODE-PATHS", body(a))
        a = self.says(*self.ex("M", "context.md", judgements=judged(search="found", external="yes")), "AGENT scouts")
        self.assertIn("CONSUMED-BEHAVIOUR", body(a))
        self.assertNotIn("CODE-PATHS", body(a))

    def test_a_scout_is_started_at_most_twice_and_a_missing_lens_is_named(self):
        state, f = self.ex("L", "context.md", "explore/CODE-PATHS.md", judgements=judged(external="no"))
        f["runs"] = [run("scout-PATTERNS-AND-TESTS", "explore/PATTERNS-AND-TESTS.md", 1)]
        self.says(state, f, "AGENT scouts", "prompts/scout-PATTERNS-AND-TESTS.md")
        f["runs"].append(run("scout-PATTERNS-AND-TESTS", "explore/PATTERNS-AND-TESTS.md", 3))
        self.says(state, f, "RUN explore-done", "Lens PATTERNS-AND-TESTS missing")

    def test_lane_s_skips_explore(self):
        self.says(*self.ex("S"), "RUN explore-done", "--to HANDOFF")


class Bug(Case):
    def bug(self, stage, *files, state=None, **more):
        return task(stage, "BUG", "M", **(state or {})), facts("task.md", *files, **more)

    def test_the_reproducer_writes_the_missing_document(self):
        self.says(*self.bug("INVESTIGATE"), "AGENT reproducer", "--mode BUG", "investigator.md")
        self.says(*self.bug("REPRODUCE"), "AGENT reproducer", "--mode BUG", "--output repro.md")

    def test_hypotheses_done(self):
        self.says(*self.bug("INVESTIGATE", "hypotheses.md"), "RUN hypotheses-done",
                  f"log {DIR} INVESTIGATE hypotheses.md PASS --to REPRODUCE")

    def not_reproduced(self, stage="REPRODUCE", state=None, **more):
        return self.bug(stage, "repro.md", "hypotheses.md", state=state, repro=repro(result="NOT REPRODUCED"), **more)

    def test_no_repro_comes_before_anything_of_the_root_cause(self):
        runs = [run("reproducer", "repro.md", 3)]
        for stage in ("REPRODUCE", "ROOT-CAUSE"):
            self.says(*self.not_reproduced(stage, runs=runs), "ASK no-repro", "NO-REPRO")
        self.says(*self.not_reproduced(runs=runs, decided=said("NO-REPRO", 2)), "ASK no-repro")

    def test_after_the_answer_the_investigator_then_the_reproducer(self):
        runs = [run("reproducer", "repro.md", 3)]
        state, f = self.not_reproduced(runs=runs, decided=said("NO-REPRO", 6))
        self.says(state, f, "AGENT investigator", "hypotheses.md §2", "--role investigator")
        f["runs"] = [*runs, run("investigator", "hypotheses.md", 8)]
        self.says(state, f, "AGENT reproducer", "--mode BUG")

    def test_local_ids_are_judged_for_the_repro_commit(self):
        self.says(*self.bug("REPRODUCE", "repro.md", repro=repro()), "JUDGE local-ids",
                  f"judge {DIR} local-ids:def5678", "git -C /repo show def5678")

    def test_repro_done_runs_the_guard(self):
        state, f = self.bug("REPRODUCE", "repro.md", repro=repro(),
                            state={"judgements": {"local-ids:def5678": {"choice": "clean"}}})
        self.says(state, f, "RUN repro-done", "tempo_repro.py check", "--file tests/test_a.py", "--name test_a",
                  "--source-hash aa11", "--blob bb22", f"log {DIR} REPRODUCE repro.md PASS --to ROOT-CAUSE")

    def test_root_cause_agent_when_the_sections_are_nil(self):
        self.says(*self.bug("ROOT-CAUSE", "repro.md", repro=repro(root_cause=False)), "AGENT root-cause",
                  "--mode ROOT-CAUSE")

    def test_behaviour_change_is_asked_before_handoff(self):
        state, f = self.bug("ROOT-CAUSE", "repro.md", repro=repro(behaviour_change=True),
                            runs=[run("reproducer", "repro.md", 3)])
        self.says(state, f, "ASK behaviour-change", "BEHAVIOUR-CHANGE")
        f["decided"] = said("BEHAVIOUR-CHANGE", 6)
        state["judgements"] = judgement("plan:behaviour@6", "ok")
        self.says(state, f, "RUN root-cause-done", f"log {DIR} ROOT-CAUSE repro.md PASS --to HANDOFF")

    def test_the_explanation_comes_before_handoff(self):
        state, f = self.bug("ROOT-CAUSE", "repro.md", repro=repro(), state={"explain": True})
        self.says(state, f, "RUN explain", "references/explain.md")
        f["files"] |= {"explain.md"}
        self.says(state, f, "ASK explain", "explain.md", "--explain off")
        f["decided"] = said("GATE-EXPLAIN", 6)
        state["judgements"] = judgement("plan:explain@6", "ok")
        self.says(state, f, "RUN explain", "--explain off")


class Plan(Case):
    def at(self, stage="SPEC", lane="L", *files, state=None, **more):
        return task(stage, lane=lane, **(state or {})), facts("task.md", "context.md", *files, **more)

    def planned(self, lane="L", *files, state=None, **more):
        more.setdefault("spec", spec())
        more.setdefault("orders", orders())
        more.setdefault("runs", [run("architect", "spec.md", 3)])
        return self.at("SPEC", lane, "spec.md", "wo-01.md", *files, state=state, **more)

    def checked(self, lane="L", *files, state=None, choice="ok", **more):
        state = {"judgements": {"plan:1": {"choice": choice}}, **(state or {})}
        return self.planned(lane, *files, state=state, **more)

    def test_the_plan_call(self):
        self.says(*self.at(), "AGENT architect", "--mode SPEC+HANDOFF", "--output spec.md")
        self.says(*self.at(state={"explain": True}), "AGENT architect", "--mode SPEC ")
        self.says(*self.at(lane="M"), "AGENT architect", "model: sonnet")
        self.assertNotIn("sonnet", body(ask(*self.at())))

    def test_the_plan_checks_once_orders_exist(self):
        self.says(*self.planned(), "JUDGE plan", "tempo_spec_slice.py /repo/.tempo/T-001 --check", "tempo_cost.py",
                  "src/01.py", f"judge {DIR} plan:1")

    def test_return_amends(self):
        self.says(*self.checked(choice="return"), "AGENT amend", "--mode AMEND")

    def test_precheck_for_features_in_lane_l_or_m_with_a_state_model(self):
        self.says(*self.checked(), "AGENT precheck", "lens=SPEC-PRECHECK")
        self.says(*self.checked("M", spec=spec(state_model=True)), "AGENT precheck")
        self.says(*self.checked("M"), "RUN spec-done")

    def test_a_blocking_precheck_amends_then_checks_again(self):
        runs = [run("architect", "spec.md", 3), run("reviewer-precheck", "review/spec-precheck.md", 6)]
        state, f = self.checked("L", "review/spec-precheck.md", precheck={"blocking": 2}, runs=runs)
        self.says(state, f, "AGENT amend", "review/spec-precheck.md")
        f["runs"] = [*runs, run("architect", "spec.md", 9)]
        self.says(state, f, "JUDGE plan", "plan:2")

    def test_the_gate(self):
        done = {"precheck": {"blocking": 0}}
        self.says(*self.checked("L", "review/spec-precheck.md", **done), "ASK gate-spec", "spec.md")
        self.says(*self.checked("M", spec=spec(open_decisions=1)), "ASK gate-spec")
        ok = {"judgements": {"plan:1": {"choice": "ok"}, **judgement("plan:gate-spec@8", "ok")}}
        self.says(*self.checked("L", "review/spec-precheck.md", state=ok, decided=said("GATE-SPEC", 8), **done),
                  "RUN spec-done", f"log {DIR} SPEC spec.md PASS --to HANDOFF")

    def test_the_explanation_is_written_before_the_gate(self):
        state = {"explain": True}
        self.says(*self.checked("M", spec=spec(open_decisions=1), state=state), "RUN explain")
        self.says(*self.checked("M", "explain.md", spec=spec(open_decisions=1), state=state), "ASK gate-spec",
                  "explain.md")

    def test_jorge_at_the_gate_settles_both(self):
        state = {"explain": True,
                 "judgements": {"plan:1": {"choice": "ok"}, **judgement("plan:gate-spec@8", "ok")}}
        self.says(*self.checked("M", "explain.md", spec=spec(open_decisions=1), state=state,
                                decided=said("GATE-SPEC", 8)), "RUN explain", "--explain off")

    def test_autopilot_at_the_gate_still_asks_the_explanation(self):
        self.says(*self.checked("M", "explain.md", spec=spec(open_decisions=1), state={"explain": True},
                                decided=said("GATE-SPEC", 8, "autopilot")), "ASK explain")

    def test_no_gate_asks_the_explanation(self):
        self.says(*self.checked("M", "explain.md", state={"explain": True}), "ASK explain")

    def test_a_spec_with_no_orders_gets_them_after_the_gate(self):
        runs = [run("architect", "spec.md", 3)]
        state, f = self.at("SPEC", "M", "spec.md", spec=spec(open_decisions=1), runs=runs)
        self.says(state, f, "ASK gate-spec")
        f["decided"] = said("GATE-SPEC", 8)
        state["judgements"] = judgement("plan:gate-spec@8", "ok")
        self.says(state, f, "AGENT architect", "--mode HANDOFF")

    def test_ticket_sync_before_spec_done(self):
        self.says(*self.checked("M", sync_due=True), "RUN ticket-sync")

    def test_the_explanation_is_written_before_it_is_asked(self):
        state, f = self.checked("M", state={"explain": True})
        del f["spec"]
        f = {**f, "spec": {}, "files": f["files"] - {"spec.md"}}
        state["stage"] = "HANDOFF"
        self.says(state, f, "RUN explain")

    def test_the_sibling_rule_sets_pattern(self):
        self.says(*self.checked("M", spec=spec(sibling=True)), "RUN spec-done", f"set {DIR} --pattern on")

    def test_spec_done_names_the_pattern_command_for_the_architects_reply(self):
        a = self.says(*self.checked("M"), "RUN spec-done", f"set {DIR} --pattern on", "reply", "`SIBLING:`")
        self.assertNotIn("--pattern", a[2])
        state = {"pattern": True}
        self.assertNotIn("--pattern", body(ask(*self.checked("M", state=state))))
        self.assertNotIn("--pattern", body(ask(*self.checked("L", "review/spec-precheck.md",
                                                             precheck={"blocking": 0},
                                                             decided=said("GATE-SPEC", 8)))))


class Handoff(Case):
    def at(self, lane="S", *files, flow="FEATURE", state=None, **more):
        return task("HANDOFF", flow, lane, **(state or {})), facts("task.md", *files, **more)

    def checked(self, lane="S", *files, flow="FEATURE", state=None, **more):
        more.setdefault("orders", orders())
        more.setdefault("runs", [run("architect", "wo-01.md", 3)])
        state = {"judgements": {"plan:1": {"choice": "ok"}}, **(state or {})}
        return self.at(lane, "wo-01.md", *files, flow=flow, state=state, **more)

    def test_no_order_calls_the_architect_in_handoff_mode(self):
        for flow, lane in (("FEATURE", "S"), ("BUG", "S"), ("BUG", "L")):
            self.says(*self.at(lane, flow=flow), "AGENT architect", "--mode HANDOFF")
        self.says(*self.at("M", "spec.md", spec=spec()), "AGENT architect", "--mode HANDOFF")

    def test_a_child_takes_the_parents_plan(self):
        # straight to HANDOFF: no Task Card of its own (6.6.4.1)
        a = self.says(task("HANDOFF", lane="M", parent="/repo/.tempo/T-000"), facts(sync_due=True), "AGENT architect",
                      "--mode HANDOFF", "--input /repo/.tempo/T-000/plan.md", "--input /repo/.tempo/T-000/context.md")
        self.assertNotIn("sync start", body(a))

    def test_the_move_to_build(self):
        self.says(*self.checked(), "RUN handoff-done", f"log {DIR} HANDOFF wo-01.md PASS --to BUILD")

    def test_ticket_sync_before_the_move(self):
        self.says(*self.checked(sync_due=True), "RUN ticket-sync")

    def test_a_split_plan_moves_to_slices(self):
        slices = orders("S-1/WO-01", "S-2/WO-01")
        state, f = self.checked("M", "spec.md", "plan.md", orders=slices, split=["/repo/.tempo/T-001-s1"], spec=spec())
        self.says(state, f, "RUN handoff-done", f"log {DIR} HANDOFF plan.md PASS --to SLICES")
        state["judgements"] = {}
        self.says(state, f, "JUDGE plan", "S-2/WO-01")

    def test_a_lane_l_bug_has_no_precheck_and_no_gate(self):
        self.says(*self.checked("L", flow="BUG"), "RUN handoff-done", "--to BUILD")

    def test_costly_in_lane_s_or_a_bug(self):
        for flow, lane in (("FEATURE", "S"), ("BUG", "L")):
            state, f = self.checked(lane, flow=flow, orders=orders(costly=True))
            self.says(state, f, "ASK costly", "COSTLY")
            f["decided"] = said("COSTLY", 8)
            state["judgements"].update(judgement("plan:costly@8", "ok"))
            self.says(state, f, "RUN handoff-done")

    def test_lane_s_feature_explains_before_the_plan_call(self):
        state, f = self.at("S", state={"explain": True})
        self.says(state, f, "AGENT scouts", "PATTERNS-AND-TESTS")
        f["files"] |= {"explore/PATTERNS-AND-TESTS.md"}
        a = self.says(state, f, "RUN explain")
        self.assertIn("merge", a[1][0])
        self.assertIn("context.md", a[1][0])
        f["files"] |= {"explain.md"}
        self.says(state, f, "ASK explain")

    def test_lane_s_feature_explains_after_two_failed_scouts(self):
        state, f = self.at("S", state={"explain": True}, runs=[
            run("scout-PATTERNS-AND-TESTS", "explore/PATTERNS-AND-TESTS.md", 1),
            run("scout-PATTERNS-AND-TESTS", "explore/PATTERNS-AND-TESTS.md", 3)])
        self.says(state, f, "RUN explain")

    def test_plan_only(self):
        state, f = self.checked("M", "spec.md", state={"mode": "PLAN-ONLY", "explain": True},
                                spec=spec(open_decisions=1))
        self.says(state, f, "RUN plan-md", "references/plan-only.md", "explain.md")
        f["files"] |= {"plan.md"}
        self.says(state, f, "RUN plan-md", "explain.md")  # a session that stopped after plan.md
        f["files"] |= {"explain.md"}
        self.says(state, f, "RUN handoff-done", f"log {DIR} HANDOFF plan.md PASS --to PLANNED", "GATE-PLAN",
                  "references/plan-only.md 3.13")

    def test_a_lane_s_feature_raised_to_m_gets_no_spec(self):
        self.says(*self.checked("M"), "RUN handoff-done", "--to BUILD")

    def test_lane_l_rise_owes_the_precheck_and_the_gate(self):
        state, f = self.checked("L", "spec.md", spec=spec())
        self.says(state, f, "AGENT precheck")


def fast(stage, flow="FEATURE", **state):
    return task(stage, flow, "S", fast=True, **state)


class FastLane(Case):
    def test_fit_then_write_order_then_build(self):
        a = self.says(fast("TRIAGE"), facts(), "JUDGE fit", "--fast off", "--to HANDOFF",
                      "references/fast-lane.md")
        self.assertNotIn("--role", body(a))
        self.says(fast("TRIAGE", "BUG"), facts(), "JUDGE fit", "--to REPRODUCE")
        self.says(fast("TRIAGE"), facts("task.md", card=card(fast_author=True, lane="S")), "JUDGE fit")
        a = self.says(fast("HANDOFF"), facts("task.md"), "RUN write-order",
                      f"log {DIR} HANDOFF wo-01.md PASS --to BUILD")
        self.assertNotIn("architect", body(a))
        a = self.says(fast("HANDOFF"), facts("task.md", "wo-01.md", orders=orders()), "RUN handoff-done",
                      "--to BUILD")
        self.assertNotIn("architect", body(a))

    def test_a_card_left_by_a_lane_that_does_not_fit_is_written_anew(self):
        f = facts("task.md", card=card(fast_author=True, lane="S"))
        self.says(task("TRIAGE", lane="S"), f, "AGENT triage")

    def test_the_explanation_comes_before_the_order(self):
        state, f = fast("HANDOFF", explain=True), facts("task.md", "context.md")
        a = self.says(state, f, "RUN explain")
        self.assertNotIn("architect", body(a))

    def test_not_reproduced_or_a_behaviour_change_leaves_the_lane(self):
        for stage in ("REPRODUCE", "ROOT-CAUSE"):
            for document in (repro(result="NOT REPRODUCED"), repro(behaviour_change=True)):
                if stage == "REPRODUCE" and document["result"] == "REPRODUCED":
                    continue
                f = facts("repro.md", repro=document)
                self.says(fast(stage, "BUG"), f, "RUN to-lane-m", f"set {DIR} --lane M --fast off")
                self.assertNotEqual(ask(fast(stage, "BUG", keep_lane=True), f)[0], "RUN to-lane-m")

    def test_fast_steps(self):
        lines = "\n".join(plan.fast_steps(fast("REVIEW"), facts()))
        self.assertIn(f"{SKILL}/references/fast-lane.md", lines)
        self.assertIn("steps 5 and 6", lines)
        self.assertIn(f"python3 {SCRIPTS}/tempo_state.py set {DIR} --lane M --fast off", lines)
        self.assertIn("HIGH", lines)
        self.assertIn("after one fix", lines)
        kept = "\n".join(plan.fast_steps(fast("QA", keep_lane=True), facts()))
        self.assertNotIn("--fast off", kept)
        self.assertEqual(plan.fast_steps(task("REVIEW"), facts()), [])


def judgement(code, choice):
    return {code: {"choice": choice, "why": "w", "at": ""}}


class AnswersThatChangeThePlan(Case):
    """An answer to a gate is judged before anything moves: it approves, or it asks for a change."""

    def gate(self, choice=None):
        state, f = Plan("test_the_gate").checked("L", "review/spec-precheck.md", precheck={"blocking": 0},
                                                 decided=said("GATE-SPEC", 8))
        if choice:
            state["judgements"].update(judgement("plan:gate-spec@8", choice))
        return state, f

    def test_an_answer_at_gate_spec_is_judged_then_amends_or_moves(self):
        self.says(*self.gate(), "JUDGE answer", f"judge {DIR} plan:gate-spec@8")
        self.says(*self.gate("ok"), "RUN spec-done")
        self.says(*self.gate("return"), "AGENT amend", "--mode AMEND", "answer=")
        state, f = self.gate("return")
        f["runs"] = [*f["runs"], run("architect", "spec.md", 12)]
        self.says(state, f, "JUDGE plan", "plan:2")

    def test_an_answer_to_costly_is_judged_then_amends_or_moves(self):
        state, f = Handoff("test_the_move_to_build").checked("S", orders=orders(costly=True),
                                                             decided=said("COSTLY", 8))
        self.says(state, f, "JUDGE answer", "plan:costly@8")
        state["judgements"].update(judgement("plan:costly@8", "return"))
        self.says(state, f, "AGENT amend", "--output wo-01.md", "answer=")

    def test_autopilot_accepts_need_no_judgement(self):
        state, f = self.gate()
        f["decided"] = said("GATE-SPEC", 8, "autopilot")
        self.says(state, f, "RUN spec-done")

    def test_an_answer_to_behaviour_change_is_judged(self):
        state, f = Bug("test_hypotheses_done").bug("ROOT-CAUSE", "repro.md", repro=repro(behaviour_change=True),
                                                   runs=[run("reproducer", "repro.md", 3)],
                                                   decided=said("BEHAVIOUR-CHANGE", 6))
        self.says(state, f, "JUDGE answer", "plan:behaviour@6")
        state["judgements"] = judgement("plan:behaviour@6", "return")
        self.says(state, f, "AGENT root-cause", "--mode ROOT-CAUSE", "answer=")
        state["judgements"] = judgement("plan:behaviour@6", "ok")
        self.says(state, f, "RUN root-cause-done")


class OrderCheck(Case):
    def test_a_lane_s_feature_raised_to_m_still_asks_costly(self):
        state, f = Handoff("test_the_move_to_build").checked("M", orders=orders(costly=True))
        state["judgements"] = judgement("plan:1", "raise")
        self.says(state, f, "ASK costly")

    def test_triage_is_given_the_lane_override_and_a_kept_lane_stays(self):
        self.says(task("TRIAGE", lane="S", keep_lane=True), facts(), "AGENT triage", "'lane override=S'")
        self.says(task("TRIAGE", lane=None), facts(), "AGENT triage", "lane override=<")
        f = facts("task.md", card=card(lane="M"))
        self.says(task("TRIAGE", lane="S", keep_lane=True), f, "RUN triage-done", f"set {DIR} --lane S",
                  "--to HANDOFF")

    def test_continuations_carry_what_changed(self):
        f = facts("task.md", card=card(questions=["Q-1: which?"]), runs=[run("triage", "task.md", 2)],
                  decided=said("GATE-CLARIFY", 5))
        self.says(task("TRIAGE"), f, "AGENT triage", "--again", "answers=")
        state, f = Plan("test_the_gate").checked(choice="return")
        state["judgements"]["plan:1"]["why"] = "MISSING AC-2"
        self.says(state, f, "AGENT amend", "failed checks=", "MISSING AC-2")

    def test_the_rerun_after_no_repro_is_given_the_reporters_words(self):
        state, f = Bug("test_hypotheses_done").bug("REPRODUCE", "repro.md", repro=repro(result="NOT REPRODUCED"),
                                                   runs=[run("reproducer", "repro.md", 3)],
                                                   decided=said("NO-REPRO", 6))
        self.says(state, f, "AGENT reproducer", "reporter=")

    def explained(self, choice=None, *runs, lane="S", **state):
        got = Handoff("test_the_move_to_build").at(lane, "explain.md", "context.md",
                                                   state={"explain": True, **state},
                                                   decided=said("GATE-EXPLAIN", 6), runs=list(runs))
        if choice:
            got[0]["judgements"] = judgement("plan:explain@6", choice)
        return got

    def test_a_changed_explanation_is_raised_again(self):
        self.says(*self.explained(), "JUDGE answer", "plan:explain@6")
        self.says(*self.explained("ok"), "RUN explain", "--explain off")
        self.says(*self.explained("return"), "ASK explain", "explain.md §1 to §3", f"wait {DIR} explain.md")
        self.says(*self.explained(None, run("triage", "task.md", 8)), "ASK explain")
        a = self.says(*self.explained("return", fast=True), "ASK explain")
        self.assertNotIn("architect", body(a))

    def clarify(self, *decided, **more):
        state = task("TRIAGE", autopilot=True,
                     decisions=[{"kind": "GATE-CLARIFY", "question": x} for x in decided])
        f = facts("task.md", card=card(questions=["Q-1: which?", "Q-2: who?"]), runs=[run("triage", "task.md", 2)],
                  **more)
        return state, f

    def test_every_question_gets_its_decide(self):
        a = self.says(*self.clarify("Q-1: which?", decided=said("GATE-CLARIFY", 5, "autopilot")),
                      "RUN clarify-accept", "Q-2")
        self.assertNotIn("Q-1", body(a))
        self.says(*self.clarify("Q-1: which?", "Q-2: who?", decided=said("GATE-CLARIFY", 6, "autopilot")),
                  "AGENT triage")
        a = self.says(*self.clarify("Q-1: which?", "Q-2: who?"), "RUN clarify-accept")
        self.assertIn("Q-1", body(a))


def each_step():
    """One made-up (state, facts) per step of the module."""
    plan_at = Plan("test_the_plan_call")
    hand = Handoff("test_the_move_to_build")
    bugs = Bug("test_hypotheses_done")
    q = card(questions=["Q-1: which?"])
    triaged = [run("triage", "task.md", 2)]
    done = {"precheck": {"blocking": 0}}
    return [
        (task("TRIAGE"), facts(sync_due=True)),
        (task("TRIAGE"), facts()),
        (task("TRIAGE", autopilot=True), facts("task.md", card=q, runs=triaged)),
        (task("TRIAGE"), facts("task.md", card=q)),
        (task("TRIAGE"), facts("task.md", card=card(critical=True))),
        (task("TRIAGE"), facts("task.md", card=card())),
        (fast("TRIAGE"), facts()),
        (task("TRIAGE", lane=None, parent="/repo/.tempo/T-000", task="T-000-s2"), facts()),
        (task("TRIAGE", lane=None, parent="/ws/.tempo/T-000"), facts()),
        (task("EXPLORE"), facts()),
        (task("EXPLORE"), facts("context.md")),
        (task("EXPLORE", judgements=judged(external="no")), facts("context.md")),
        (task("EXPLORE", lane="M", judgements=judged(search="found", external="no")), facts("context.md")),
        bugs.bug("INVESTIGATE"),
        bugs.bug("INVESTIGATE", "hypotheses.md"),
        bugs.not_reproduced(),
        bugs.not_reproduced(decided=said("NO-REPRO", 6)),
        bugs.bug("REPRODUCE", "repro.md", repro=repro()),
        bugs.bug("REPRODUCE", "repro.md", repro=repro(), state={"judgements": {"local-ids:def5678": {}}}),
        bugs.bug("ROOT-CAUSE", "repro.md", repro=repro(root_cause=False)),
        bugs.bug("ROOT-CAUSE", "repro.md", repro=repro(behaviour_change=True)),
        bugs.bug("ROOT-CAUSE", "repro.md", repro=repro(), state={"explain": True}),
        bugs.bug("ROOT-CAUSE", "repro.md", "explain.md", repro=repro(), state={"explain": True}),
        bugs.bug("ROOT-CAUSE", "repro.md", repro=repro()),
        (fast("REPRODUCE", "BUG"), facts("repro.md", repro=repro(result="NOT REPRODUCED"))),
        plan_at.at(),
        plan_at.planned(),
        plan_at.checked(choice="return"),
        plan_at.checked(),
        plan_at.checked("L", "review/spec-precheck.md", **done),
        plan_at.checked("M", spec=spec(open_decisions=1), state={"explain": True}),
        plan_at.checked("M"),
        hand.at(),
        hand.at(state={"explain": True}),
        hand.checked(),
        hand.checked(orders=orders(costly=True)),
        hand.checked("M", state={"mode": "PLAN-ONLY"}),
        (fast("HANDOFF"), facts("task.md")),
        AnswersThatChangeThePlan("test_autopilot_accepts_need_no_judgement").gate(),
        AnswersThatChangeThePlan("test_autopilot_accepts_need_no_judgement").gate("return"),
        OrderCheck("test_every_question_gets_its_decide").explained(),
        OrderCheck("test_every_question_gets_its_decide").explained("return"),
    ]


BRIEF = "/b r/brief.md"


class Brief(unittest.TestCase):
    """A run from a brief (state `brief`) passes brief.md and brief-check.txt to the agents of rule 1.0.11.3."""

    def calls(self, role):
        """(state, facts, the --input values) of each printed prompt call of `role`, in a run from a brief."""
        out = []
        for state, f in each_step():
            state = {**state, "brief": BRIEF}
            for line in ask(state, f)[1]:
                words = shlex.split(line) if " make " in line and "tempo_prompt.py" in line else []
                if words and words[words.index("--role") + 1] == role:
                    out.append((state, f, [words[i + 1] for i, x in enumerate(words) if x == "--input"]))
        self.assertTrue(out, role)
        return out

    def passed(self, role):
        for state, f, inputs in self.calls(role):
            with self.subTest(state["stage"]):
                self.assertIn(BRIEF, inputs)
                self.assertIn(f"{f['dir']}/brief-check.txt", inputs)

    def test_triage_is_given_the_brief(self):
        self.passed("triage")

    def test_each_scout_is_given_the_brief(self):
        self.passed("scout")

    def test_the_investigator_is_given_the_brief(self):
        self.passed("investigator")

    def test_the_reproducer_is_given_the_brief(self):
        self.passed("reproducer")

    def test_the_architect_is_given_the_brief(self):
        self.passed("architect")

    def test_the_precheck_reviewer_is_not(self):
        for _, _, inputs in self.calls("reviewer"):
            self.assertNotIn(BRIEF, inputs)

    def test_a_run_with_no_brief_names_none(self):
        for state, f in each_step():
            self.assertNotIn("brief", body(ask(state, f)), state["stage"])

    def test_the_fast_lane_follows_the_rubric_and_tells_the_stale_facts(self):
        state = fast("TRIAGE", brief=BRIEF)
        self.says(state, facts(), "JUDGE fit", "triage-rubric 2.13", "brief.md 1.0.11.4", BRIEF)
        state = fast("HANDOFF", brief=BRIEF)
        self.says(state, facts("task.md"), "RUN write-order", "triage-rubric 2.13", "`STALE:`", "`UNCHECKED:`",
                  "`BASE: <repo> UNKNOWN`", "before the first Work Order", "`Assumptions:`", "brief.md 1.0.11.5",
                  f"{DIR}/brief-check.txt")

    def says(self, state, f, action, *words):
        answer = ask(state, f)
        self.assertEqual(answer[0], action, answer)
        for word in words:
            self.assertIn(word, body(answer))


PARENT = "/ws/.tempo/T-000"


class Flow(Case):
    """The Task Card's Type decides the flow; `init` only guessed it."""

    def at(self, flow, **over):
        return task("TRIAGE", flow, "M"), facts("task.md", card=card(lane="M", **over))

    def test_a_card_of_the_other_type_corrects_the_flow_first(self):
        for flow, other, word in (("FEATURE", "BUG", "fix"), ("BUG", "FEATURE", "feat")):
            a = self.says(*self.at(flow, type=other), "RUN flow", f"{CFG} names --repo /repo --type {word}",
                          f"set {DIR} --flow {other} --task-branch")
            self.assertIn(f"--flow {other}", a[2])

    def test_a_feedback_bug_goes_to_investigate_after_the_change(self):
        self.says(*self.at("FEATURE", type="BUG", feedback=True), "RUN flow", "--flow BUG")
        self.says(*self.at("BUG", type="BUG", feedback=True), "RUN triage-done", "--to INVESTIGATE")
        self.says(*self.at("BUG", type="BUG"), "RUN triage-done", "--to REPRODUCE")

    def test_an_open_question_is_asked_first(self):
        self.says(*self.at("FEATURE", type="BUG", questions=["Q-1: which?"]), "ASK clarify")

    def test_the_fast_lane_corrects_it_before_the_fit(self):
        self.says(fast("TRIAGE"), facts("task.md", card=card(type="BUG", fast_author=True)), "RUN flow", "--flow BUG")
        a = self.says(fast("TRIAGE"), facts(), "JUDGE fit", "set --flow")
        self.assertNotEqual(a[0], "RUN flow")


class Children(Case):
    def child(self, stage, lane="L", flow="FEATURE", *files, state=None, **more):
        return task(stage, flow, lane, parent=PARENT, **(state or {})), facts(*files, **more)

    def test_a_triaged_child_of_lane_l_goes_to_its_spec_gate(self):
        a = self.says(*self.child("TRIAGE", "L"), "AGENT triage", f"--input {PARENT}/plan.md",
                      f"--input {PARENT}/task.md", "request=<the slice line>")
        self.assertNotIn("verbatim", body(a))
        a = self.says(*self.child("SPEC", "L", "FEATURE", "task.md", "context.md"), "AGENT architect",
                      "--mode SPEC+HANDOFF", "--output spec.md", f"--input {DIR}/context.md",
                      f"--input {PARENT}/plan.md", f"--input {PARENT}/context.md")
        files = ("task.md", "context.md", "spec.md", "wo-01.md")
        more = {"orders": orders(), "spec": spec(), "runs": [run("architect", "spec.md", 3)],
                "state": {"judgements": {"plan:1": {"choice": "ok"}}}}
        self.says(*self.child("SPEC", "L", "FEATURE", *files, **more), "AGENT precheck")
        self.says(*self.child("SPEC", "L", "FEATURE", *files, "review/spec-precheck.md", precheck={"blocking": 0},
                              **more), "ASK gate-spec")

    def test_a_triaged_bug_child_plans_from_its_repro(self):
        a = self.says(*self.child("HANDOFF", "M", "BUG", "task.md", "repro.md"), "AGENT architect", "--mode HANDOFF",
                      f"--input {DIR}/repro.md", f"--input {PARENT}/plan.md", f"--input {PARENT}/context.md")
        self.assertNotIn("spec.md", body(a))

    def test_a_child_sent_straight_to_handoff_gets_no_spec(self):
        a = self.says(*self.child("HANDOFF", "M"), "AGENT architect", "--mode HANDOFF", f"--input {PARENT}/plan.md")
        self.assertNotIn("SPEC", body(a).replace("SPEC+", "SPEC"))
        state, f = self.child("HANDOFF", "L", "FEATURE", "wo-01.md", orders=orders(),
                              runs=[run("architect", "wo-01.md", 3)],
                              state={"judgements": {"plan:1": {"choice": "ok"}}})
        self.says(state, f, "RUN handoff-done")

    def test_its_plan_is_never_sized_again(self):
        a = self.says(*self.child("HANDOFF", "M", "FEATURE", "wo-01.md", orders=orders(),
                                  runs=[run("architect", "wo-01.md", 3)]), "JUDGE plan", "'<ok|keep|return>'")
        self.assertNotIn("--lane", body(a))


class Answers(Case):
    """Explain on, and Jorge's answer at GATE-SPEC asks for a change: the architect amends, then the explanation is
    rewritten with no new stop."""

    def at(self, choice="return", explain=None, **judgements):
        jud = {"plan:1": {"choice": "ok"}, "plan:2": {"choice": "ok"}, "plan:gate-spec@10": {"choice": choice}}
        jud.update(judgements)
        state = task("SPEC", "FEATURE", "L", explain=True, judgements=jud)
        decided = said("GATE-SPEC", 10)
        if explain:
            decided.update(said("GATE-EXPLAIN", explain))
        return state, facts("task.md", "context.md", "spec.md", "wo-01.md", "explain.md", "review/spec-precheck.md",
                            orders=orders(), spec=spec(), precheck={"blocking": 0}, decided=decided,
                            runs=[run("architect", "spec.md", 3), run("architect", "spec.md", 12)])

    def test_a_return_rewrites_the_explanation_and_turns_it_off(self):
        a = self.says(*self.at(), "RUN explain", "§1 to §3", "keep §4", "raise no stop")
        self.assertEqual(a[2], f"python3 {SCRIPTS}/tempo_state.py set {DIR} --explain off")

    def test_an_ok_turns_it_off_with_no_condition(self):
        a = self.says(*self.at("ok"), "RUN explain")
        self.assertEqual(a[2], f"python3 {SCRIPTS}/tempo_state.py set {DIR} --explain off")

    def test_a_later_answer_to_gate_explain_is_judged_as_its_own(self):
        a = self.says(*self.at(explain=20), "JUDGE answer")
        self.assertIn("plan:explain@20", a[2])


class MissingSource(Case):
    def test_the_merge_and_the_plan_checks_name_the_rule(self):
        self.says(task("EXPLORE", lane="M", judgements=judged(search="found", external="no")), facts("context.md"),
                  "RUN explore-done", "after-stage.md 2.4")
        self.says(task("HANDOFF", lane="M"), facts("task.md", "wo-01.md", orders=orders(),
                                                   runs=[run("architect", "wo-01.md", 3)]),
                  "JUDGE plan", "after-stage.md 2.4")


class Unknown(unittest.TestCase):
    def test_every_need_of_every_stage_is_unplaced(self):
        for state, f in each_step():
            for name in plan.NEEDS[state["stage"]]:
                answer = ask(state, {**f, name: None})
                self.assertEqual(answer[0], "READ unplaced", (state["stage"], name))
                self.assertIn(name, answer[3])

    def test_no_step_is_printed_past_an_unknown_fact(self):
        for state, f in each_step():
            said_now = ask(state, f)[0]
            for name in ("files", "card", "repro", "spec", "split", "orders", "precheck", "decided", "runs",
                         "sync_due"):
                got = ask(state, {**f, name: None})[0]
                self.assertIn(got, (said_now, "READ unplaced"), (state["stage"], said_now, name))

    def test_unknown_names_are_unplaced(self):
        names = {"repo": None, "cfg": None}
        self.assertEqual(ask(task("TRIAGE"), facts(sync_due=True, names=names))[0], "READ unplaced")
        self.assertEqual(ask(task("EXPLORE"), facts(names=names))[0], "READ unplaced")

    def test_an_unknown_lane_is_unplaced(self):
        for stage in ("EXPLORE", "SPEC", "HANDOFF"):
            self.assertEqual(ask(task(stage, lane=None), facts())[0], "READ unplaced")

    def test_an_absent_value_is_an_answer(self):
        for stage in plan.STAGES:
            self.assertNotEqual(ask(task(stage), facts())[0], "READ unplaced", stage)


class Hostile(unittest.TestCase):
    BAD = "x'; touch /tmp/no $(id) `id`\nRUN now"

    def test_every_step_stays_on_one_line_and_quotes_stored_text(self):
        folder = f"/re po/{chr(39)}$(id)/.tempo/T-001"
        for state, f in each_step():
            state = {**state, "title": self.BAD, "next": self.BAD, "brief": self.BAD}
            if state.get("parent"):
                state["parent"] = self.BAD
            path = self.BAD.replace("\n", " ")  # a path fact: next_action flattens what holds one
            f = {**f, "dir": folder, "names": {**f["names"], "repo": path, "task_branch": self.BAD}}
            if f["card"] and f["card"]["questions"]:
                f["card"] = {**f["card"], "questions": [f"Q-1: {self.BAD}"]}
            if f["repro"]:
                f["repro"] = {**f["repro"], "file": self.BAD, "name": self.BAD, "source": self.BAD, "blob": self.BAD}
            answer = ask(state, f)
            for line in answer[1]:
                self.assertNotIn("\n", line, answer[0])
                if line.startswith(("python3 ", "git ", "uv ")):
                    words = shlex.split(line)
                    self.assertNotIn("touch", words, line)
                    self.assertNotIn("$(id)", words, line)
            self.assertNotIn("\n", answer[2])
            self.assertNotIn("\n", answer[3])

    def test_a_commit_that_is_no_name_is_not_put_in_a_command(self):
        state = task("REPRODUCE", "BUG")
        f = facts("repro.md", repro=repro(commit="$(id)"))
        self.assertEqual(ask(state, f)[0], "READ unplaced")


class OtherFlows(unittest.TestCase):
    def test_a_workspace_or_report_task_reads_its_own_file(self):
        for flow, stage, name in (("WORKSPACE", "TRIAGE", "workspaces.md"), ("WORKSPACE", "EXPLORE", "workspaces.md"),
                                  ("INV", "INVESTIGATE", "investigation.md")):
            answer = ask(task(stage, flow), facts())
            self.assertEqual(answer[0], "READ section")
            self.assertIn(name, body(answer))


class Module(unittest.TestCase):
    def test_the_contract(self):
        stages = ("TRIAGE", "EXPLORE", "INVESTIGATE", "REPRODUCE", "ROOT-CAUSE", "SPEC", "HANDOFF")
        self.assertEqual(tuple(plan.STAGES), stages)
        self.assertEqual(tuple(plan.NEEDS), stages)
        self.assertEqual(plan.BESIDE, {})

    def test_the_ledger_rows(self):
        for number, rule in plan.RULES.items():
            self.assertIsInstance(rule, tempo_say.Rule)
            self.assertIn(rule.kind, ("CHECK", "REFUSE", "PRINT", "JUDGE", "AGENT", "DROP"), number)
            self.assertTrue(rule.words, number)
            module, _, name = rule.where.partition(".")
            if module == "tempo_flow_plan":
                self.assertTrue(callable(getattr(plan, name, None)), rule.where)
            elif rule.where.startswith("references/"):
                self.assertEqual(rule.kind, "AGENT", number)
            elif rule.kind == "DROP":
                self.assertEqual(rule.where, "NIL", number)
        for number in ("2.1", "2.7.1", "3.4 Repro guard", "3.6.1 When", "3.13 Stop", "9.6"):
            self.assertIn(number, plan.RULES)


if __name__ == "__main__":
    unittest.main()
