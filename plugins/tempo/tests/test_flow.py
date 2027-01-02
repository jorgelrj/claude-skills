"""Tests for tempo_flow.py, which decides the one next action of a task: made-up states, no store.

Run: python3 plugins/tempo/tests/run_tests.py test_flow
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_flow  # noqa: E402
import test_flow_build as built  # noqa: E402
import test_flow_plan as planned  # noqa: E402
import test_flow_review as reviewed  # noqa: E402
import test_flow_ship as shipped  # noqa: E402

MOVED = ("TRIAGE", "EXPLORE", "INVESTIGATE", "REPRODUCE", "ROOT-CAUSE", "SPEC", "HANDOFF", "BUILD", "INTEGRATE",
         "REVIEW", "QA", "SHIP", "CI-WAIT")
GONE = ("3.10", "3.10.7", "3.11", "3.12", "3.12.1", "3.12.2", "3.12.3", "10", "11")

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
HELD = {"3.6.1": "explain.md", "3.10.7": "pr-changes.md", "3.12.3": "several-prs.md", "12": "standalone-qa.md",
        "6.5": "workspaces.md", "3.13": "plan-only.md", "3.14": "plan-only.md", "9": "split-tasks.md"}


def answer(state, **facts):
    return tempo_flow.next_action(state, {"dir": DIR, "label": "T-001", "claimed": False, "scripts": SCRIPTS,
                                          "skill": SKILL, "held": HELD, "ready": [], **facts})


def task(stage="REVIEW", status="RUNNING", **more):
    return {"task": "T-001", "flow": "FEATURE", "mode": "FULL", "stage": stage, "status": status, "next": None,
            "waiting": None, **more}


def text(a):
    return "\n".join(a["do"])


class Start(unittest.TestCase):
    def test_a_claimed_folder_is_told_to_run_init(self):
        a = answer(None, claimed=True)
        self.assertEqual((a["action"], a["stage"], a["task"], a["dir"]), ("RUN init", "NIL", "T-001", DIR))
        self.assertIn(f"{SKILL}/references/start.md", a["do"][0])
        self.assertIn(f"python3 {SCRIPTS}/tempo_state.py init {DIR} --task T-001 ", a["do"][1])
        for flag in ("--task", "--flow", "--mode", "--title", "--base-branch", "--base-commit", "--task-branch",
                     "--review-limit", "--review-extensions", "--qa-limit"):
            self.assertIn(f" {flag} ", a["do"][1])
        self.assertIn("ask for it", a["do"][-1])
        self.assertEqual(a["then"], "the command records itself; then do 1.9.1 and 1.9.2 of references/start.md")
        self.assertIn("references/start.md, 1.6.2 to 1.10.3,", a["do"][0])

    def test_the_title_is_printed_so_that_no_request_text_runs(self):
        do = answer(None, claimed=True)["do"]
        self.assertIn("--title '<request, one line>' ", do[1])
        self.assertIn("write each single quote of the request as '\\''", text({"do": do}))

    def test_the_other_starts_are_each_named(self):
        do = text(answer(None, claimed=True))
        for words in ("a workspace task: 6.2 of references/workspaces.md",
                      "an investigation: 13.3 of references/investigation.md",
                      "a QA task: 12.4 of references/standalone-qa.md",
                      "a workspace child: add --parent (6.6.4 of references/workspaces.md)"):
            self.assertIn(words, do)

    def test_a_folder_with_a_space_is_quoted(self):
        a = answer(None, claimed=True, dir="/my repo/.tempo/T-001")
        self.assertIn("init '/my repo/.tempo/T-001' ", a["do"][1])


class Read(unittest.TestCase):
    def test_the_sections_and_the_stored_next_action(self):
        a = answer(task("JOINT-QA", next="JOINT-QA round 2"))
        self.assertEqual((a["action"], a["stage"]), ("READ section", "JOINT-QA"))
        self.assertIn(f"{SKILL}/SKILL.md §6.7 and §4, {SKILL}/references/after-stage.md", a["do"][0])
        self.assertNotRegex(a["do"][0], r"§2\b")
        self.assertIn('"JOINT-QA round 2"', a["do"][0])
        self.assertIn("JOINT-QA", a["why"])

    def test_the_references_files_the_task_calls_for(self):
        state = task("REVIEW", explain=True, fast=True, below=[{"branch": "x"}], brief="/repo/brief.md")
        names = tempo_flow.references(state, tempo_flow.sections(state), HELD)
        for name in ("after-stage.md", "fast-lane.md", "stacked.md", "brief.md"):
            self.assertIn(name, names)
        state = task("SPEC", explain=True, fast=True, below=[{"branch": "x"}], brief="/repo/brief.md")
        secs = tempo_flow.sections(state)
        self.assertEqual(secs, ["3.6", "3.7", "3.6.1"])
        names = tempo_flow.references(state, secs, HELD)
        for name in ("after-stage.md", "explain.md", "fast-lane.md", "stacked.md", "brief.md"):
            self.assertIn(name, names)

    def test_the_stages_after_the_build_name_no_section_that_left(self):
        for stage in ("REVIEW", "QA", "SHIP", "CI-WAIT"):
            state = task(stage, overlap={"head": "x"})
            self.assertEqual(tempo_flow.sections(state), [], stage)
            self.assertNotIn("build.md", tempo_flow.references(state, [], HELD), stage)
        self.assertEqual(tempo_flow.sections(task("BUILD", overlap={"head": "x"})), ["3.8"])
        self.assertLessEqual(set(GONE), tempo_flow.REMOVED)

    def test_planned_and_slices_name_their_file_and_no_removed_section(self):
        for stage, name, more in (("PLANNED", "plan-only.md", {"mode": "PLAN-ONLY"}), ("SLICES", "split-tasks.md", {})):
            a = answer(task(stage, **more), held={})
            self.assertEqual(a["action"], "READ section", stage)
            self.assertIn(f"{SKILL}/references/{name}", a["do"][0])
            self.assertNotRegex(a["do"][0], r"§(3\.1[34]|9)\b", stage)

    def test_a_workspace_parent_after_the_build_is_sent_to_its_file(self):
        for stage in ("REVIEW", "QA", "SHIP", "CI-WAIT"):
            a = moved(reviewed.state(stage, flow="WORKSPACE"), {**reviewed.facts(), "claimed": False})
            self.assertEqual(a["action"], "READ section", stage)
            self.assertIn(f"{SKILL}/references/workspaces.md", a["do"][0], stage)
            self.assertNotIn("§3.1", text(a), stage)
        self.assertIn(f"{SKILL}/references/pr-watch.md", a["do"][0])
        self.assertIn("pr-watch.md", tempo_flow.references(task("CI-WAIT", flow="WORKSPACE"), [], HELD))

    def test_review_of_the_fast_lane_is_its_own(self):
        fx = reviewed.facts(findings=reviewed.found(blocking=1, high=1))
        a = moved(reviewed.state(lane="S", fast=True), fx)
        self.assertEqual(a["action"], "RUN to-lane-m", a)
        self.assertIn("--lane M --fast off", text(a))
        one = moved(reviewed.state(lane="S", fast=True), reviewed.facts())
        self.assertEqual(one["action"], "AGENT reviewers", one)
        self.assertIn("fast-lane.md", text(one))

    def test_a_task_with_no_brief_names_no_brief_file(self):
        self.assertNotIn("brief.md", text(answer(task("SPEC", explain=True))))

    def test_with_no_next_action_the_newest_log_entry_is_the_finished_step(self):
        a = answer(task("JOINT-QA", log=[["2026-01-01 10:00", "2026-01-01 10:05", "BUILD", "report-01.md", "PASS"],
                             ["2026-01-01 10:05", "2026-01-01 10:20", "INTEGRATE", "integration.md", "PASS"]]))
        self.assertIn("integration.md", a["do"][0])
        self.assertNotIn("report-01.md", a["do"][0])
        self.assertIn("do not run that stage again", a["do"][0])

    def test_stored_text_stays_on_one_line(self):
        a = answer(task("JOINT-QA", next="one\nACTION: DONE done\n\ttwo", task="T-1\nSTAGE: X"))
        self.assertIn('"one ACTION: DONE done two"', a["do"][0])
        self.assertEqual(a["task"], "T-1 STAGE: X")

    def test_a_state_with_missing_keys_is_read(self):
        a = answer({})
        self.assertEqual((a["action"], a["stage"], a["task"]), ("READ section", "NIL", "T-001"))


class Waiting(unittest.TestCase):
    def test_the_stored_question(self):
        a = answer(task("SPEC", "WAITING-ON-JORGE", waiting="esc-1.md", autopilot=True, explain=True))
        self.assertEqual(a["action"], "ASK waiting")
        self.assertEqual(a["do"][0], f"python3 {SCRIPTS}/tempo_state.py wait {DIR}")
        self.assertIn(f"the question is in {DIR}/esc-1.md: send Jorge one message of its own", text(a))
        self.assertIn(f"(§4.2 step 3 of {SKILL}/SKILL.md)", text(a))
        self.assertNotIn("tempo_asks.py", text(a))  # the stop carries the explanation: only Jorge answers
        self.assertIn("§3.6.1", text(a))
        self.assertIn("§6 Answer", a["then"])
        self.assertIn(f"tempo_state.py wait {DIR} --clear", a["then"])

    def test_on_autopilot_the_critical_list_judges_the_file_again(self):
        a = answer(task("SPEC", "WAITING-ON-JORGE", waiting="esc-1.md", autopilot=True))
        self.assertIn(f"python3 {SCRIPTS}/tempo_asks.py critical {DIR}/esc-1.md", a["do"])
        self.assertIn("CRITICAL: NO", text(a))
        self.assertNotIn("tempo_asks.py", text(answer(task("SPEC", "WAITING-ON-JORGE", waiting="esc-1.md"))))

    def test_a_pause_or_an_outside_wait_is_given_no_message(self):
        for kind in ("pause", "external"):
            a = answer(task("SPEC", "WAITING-ON-JORGE", waiting="task.md", autopilot=True, wait_kind=kind))
            self.assertEqual(a["action"], "ASK waiting")
            self.assertNotIn("send Jorge", text(a))
            self.assertNotIn("tempo_asks.py", text(a))

    def test_the_explanation_is_answered_in_its_section_4(self):
        self.assertIn("§4", answer(task("SPEC", "WAITING-ON-JORGE", waiting="explain.md", explain=True))["then"])

    def test_a_report_only_flow_is_given_its_own_sections(self):
        a = answer(task("QA", "WAITING-ON-JORGE", flow="QA", waiting="criteria.md"))
        self.assertIn("§12", text(a))
        self.assertIn(f"{SKILL}/references/standalone-qa.md", text(a))

    def test_a_wait_with_no_file_says_so(self):
        a = answer(task("SPEC", "WAITING-ON-JORGE"))
        self.assertEqual(a["action"], "ASK waiting")
        self.assertIn("no file", a["why"])

    def test_a_ci_wait_on_pr_md_is_no_question(self):
        a = answer(task("CI-WAIT", "WAITING-ON-JORGE", waiting="pr.md"))
        self.assertEqual(a["action"], "RUN wait-clear")
        self.assertEqual(a["do"][0], f"python3 {SCRIPTS}/tempo_state.py wait {DIR} --clear")
        self.assertIn("watch the PR", text(a))
        self.assertIn("references/pr-watch.md, 3.12.1", text(a))
        self.assertNotIn("§3.12", text(a))

    def test_pr_md_outside_ci_wait_is_a_question(self):
        self.assertEqual(answer(task("SHIP", "WAITING-ON-JORGE", waiting="pr.md"))["action"], "ASK waiting")


AGENTS = {"agent-1": {"label": "scout-x", "output": "explore/x.md", "prompt": "prompts/scout-x.md"},
          "agent-2": {"label": "builder-01", "output": "report-01.md", "prompt": "prompts/builder-01-fix.md"},
          "agent-3": {"label": "verifier-r1", "output": "review/verify.md", "prompt": "prompts/verifier-r1.md"}}
CHILDREN = {"api": {"folder": "/api/.tempo/T-001", "status": "RUNNING"},
            "web": {"folder": "/web/.tempo/T-001", "status": "DONE"},
            "app": {"folder": "/app/.tempo/T-001", "status": "RUNNING", "dropped": True},
            "lib": {"folder": None, "status": None}}


class Agents(unittest.TestCase):
    def test_each_agent_is_named_with_the_way_to_set_it_going(self):
        a = answer(task("JOINT-QA", agents=AGENTS, next="wave 1"))
        self.assertEqual(a["action"], "WAIT agents")
        first, second, third, last = a["do"][:4]
        for words in ("scout-x", "agent-1", f"{DIR}/explore/x.md", "The session restarted.", f"{DIR}/prompts/scout-x.md",
                      "tempo_state.py agent"):
            self.assertIn(words, first)
        self.assertNotIn("An earlier agent began this.", first)
        self.assertLess(second.index(f"{DIR}/prompts/builder-01.md"), second.index(f"{DIR}/prompts/builder-01-fix.md"))
        self.assertIn("An earlier agent began this. Read `git log <start>..HEAD` and `git status` in your worktree and "
                      "go on from what is there.", second)
        self.assertIn("step 6.2.2 of commands/resume.md", third)
        self.assertNotIn("The session restarted.", third)
        self.assertIn("without asking", last)
        self.assertIn("§6.7 and §4", a["do"][4])
        self.assertIn('"wave 1"', a["do"][4])
        built_stage = answer(task("BUILD", agents=AGENTS, next="wave 1"))
        self.assertEqual((built_stage["action"], built_stage["do"]), ("WAIT agents", a["do"][:4]))
        late = answer(task("SHIP", agents=AGENTS), **{k: v for k, v in shipped.facts().items() if k not in ("dir", "scripts", "skill", "held", "ready")})
        self.assertEqual((late["action"], late["do"]), ("WAIT agents", a["do"][:4]))

    def test_a_path_stored_from_the_checkout_is_not_joined_to_the_task_folder_again(self):
        agents = {"agent-1": {"label": "scout-x", "output": ".tempo/T-001/explore/x.md",
                              "prompt": ".tempo/T-001/prompts/scout-x.md"}}
        first = answer(task("BUILD", agents=agents))["do"][0]
        self.assertIn(f"Write {DIR}/explore/x.md.", first)
        self.assertIn(f"its prompt file {DIR}/prompts/scout-x.md,", first)
        self.assertNotIn(".tempo/T-001/.tempo", first)

    def test_only_a_running_child_is_asked_in_turn(self):
        for agents in (AGENTS, {}):
            with self.subTest(agents=bool(agents)):
                do = text(answer(task("REPOS", flow="WORKSPACE", agents=agents, children=CHILDREN)))
                self.assertIn("/api/.tempo/T-001", do)
                self.assertIn("tempo_next.py", do)
                for folder in ("/web/", "/app/"):
                    self.assertNotIn(folder, do)

    def test_a_wait_carries_the_same_agent_lines(self):
        running = answer(task("BUILD", agents=AGENTS))["do"][:4]
        a = answer(task("BUILD", "WAITING-ON-JORGE", waiting="esc-1.md", agents=AGENTS))
        self.assertEqual(a["action"], "ASK waiting")
        self.assertEqual(a["do"][-4:], running)


class Paused(unittest.TestCase):
    def test_resume_goes_on(self):
        a = answer(task("BUILD", "WAITING-ON-JORGE", waiting="esc-1.md", paused={"at": "2026-01-01 10:00"},
                        agents=AGENTS))
        self.assertEqual(a["action"], "WAIT paused")
        self.assertIn("/tempo:resume T-001", a["do"][0])
        self.assertIn("scout-x", text(a))


class Ended(unittest.TestCase):
    def test_a_followup_that_waits_on_no_pr_is_named_as_ready(self):
        state = task("DONE", "DONE", followups=[
            {"id": "F-1", "text": "after the merge", "after": ["https://github.com/o/r/pull/1"], "status": "OPEN"},
            {"id": "F-2", "text": "left open", "after": [], "status": "OPEN"}])
        first, second = answer(state, ready=["F-1", "F-2"])["do"][:2]
        self.assertEqual(first, "follow-up F-1, its PRs have merged: after the merge")
        self.assertEqual(second, "follow-up F-2, ready (it waits on no PR): left open")

    def test_each_end_is_named(self):
        for status, code in (("DONE", "done"), ("FAILED", "failed"), ("ABORTED", "aborted"), ("DROPPED", "dropped")):
            with self.subTest(status):
                a = answer(task("BUILD", status, next="no base", dropped={"why": "not wanted"}, agents=AGENTS,
                                paused={"at": "x"}))
                self.assertEqual(a["action"], f"DONE {code}")
                if code in ("failed", "aborted"):
                    self.assertIn("/tempo:resume T-001", text(a))
                    self.assertIn("no base", a["why"])
                if code == "dropped":
                    self.assertIn("/tempo:resume T-001 revive", text(a))
                    self.assertIn("not wanted", a["why"])

    def test_the_done_stage_is_an_end_whatever_the_status(self):
        self.assertEqual(answer(task("DONE"))["action"], "DONE done")

    def test_a_ready_followup_of_a_done_task(self):
        state = task("DONE", "DONE", followups=[{"id": "F-1", "text": "update\nthe client", "status": "OPEN"},
                                                {"id": "F-2", "text": "later", "status": "OPEN"}])
        a = answer(state, ready=["F-1"])
        self.assertEqual(a["action"], "READ followup")
        do = text(a)
        self.assertIn("F-1", do)
        self.assertIn("update the client", do)
        self.assertNotIn("F-2", do)
        self.assertIn(f"{SKILL}/references/several-prs.md", do)
        self.assertIn(f"{SKILL}/references/pr-changes.md", do)
        bare = answer(state, ready=["F-1"], held={})
        self.assertNotIn("SKILL.md", text(bare))
        self.assertEqual(answer({**state, "status": "ABORTED"}, ready=["F-1"])["action"], "DONE aborted")


def moved(state, f, **more):
    return tempo_flow.next_action({**state, **more}, {"claimed": False, **f})


def plan_steps():
    for state, f in planned.each_step():
        yield state, {**f, "held": HELD}


def build_steps():
    """One made-up (state, facts) for each Moved stage of the build module."""
    yield built.state(), built.facts(built.TWO, task_head="")
    yield (built.state("INTEGRATE", orders={"WO-01": built.stored("WO-01")}),
           built.facts(git={"WO-01": built.built("WO-01")}, runs=[built.builder("WO-01", 1)]))


def late_steps():
    """One made-up (state, facts) for each stage after the integrate."""
    held = {"held": HELD, "claimed": False}
    yield reviewed.state(), {**reviewed.facts(), **held}
    yield reviewed.state("QA"), {**reviewed.facts(), **held}
    yield shipped.state(), {**shipped.facts(), **held}
    yield shipped.state("CI-WAIT", pr=shipped.URL), {**shipped.facts(prs=shipped.ONE), **held}


def each_stage():
    yield from plan_steps()
    yield from build_steps()
    yield from late_steps()


class Wired(unittest.TestCase):
    def test_every_moved_stage_is_answered_by_its_rule(self):
        seen = set()
        for state, f in each_stage():
            a = moved(state, f)
            self.assertNotEqual(a["action"].split()[0], "WAIT")
            self.assertNotEqual(a["action"], "READ unplaced", a)
            self.assertNotRegex("\n".join([*a["do"], a["then"]]), r"SKILL\.md §(3\.|1[01]\b)", a)
            seen.add(a["stage"])
        self.assertEqual(seen, set(MOVED))

    def test_the_ledger_holds_the_rows_of_both_modules(self):
        for rules in (tempo_flow.tempo_flow_plan.RULES, tempo_flow.tempo_flow_build.RULES,
                      tempo_flow.tempo_flow_review.RULES, tempo_flow.tempo_flow_ship.RULES):
            for number, rule in rules.items():
                self.assertEqual(tempo_flow.RULES[number], rule)
        self.assertIn("7.3", tempo_flow.RULES)

    def test_a_key_in_two_ledgers_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "2.1"):
            tempo_flow._ledger({"2.1": 1}, {"2.1": 2})


ONE_AGENT = {"a1": {"label": "scout-x", "output": "explore/x.md", "prompt": ""}}


class Beside(unittest.TestCase):
    def test_a_plan_stage_waits_whatever_is_owed(self):
        for state, f in plan_steps():
            a = moved(state, f, agents=ONE_AGENT)
            self.assertEqual(a["action"], "WAIT agents", state["stage"])
            self.assertIn("agent scout-x (a1)", a["do"][0])
            self.assertIn("in flight", a["why"])

    def test_build_starts_the_other_order_of_the_wave_and_names_the_agents(self):
        state = built.state(orders={"WO-01": built.stored("WO-01", "ISSUED")},
                            agents={"a1": built.agent("builder-01", "report-01.md")})
        f = built.facts(built.TWO, task_head="", git={"WO-01": built.built("WO-01")},
                        runs=[built.builder("WO-01", 1, end=None)])
        a = moved(state, f)
        self.assertEqual(a["action"], "AGENT wave", a)
        self.assertIn("WO-02", a["do"][0])
        self.assertIn("agent builder-01 (a1)", text(a))

    def test_build_with_a_builder_for_each_order_waits(self):
        agents = {"a1": built.agent("builder-01", "report-01.md"), "a2": built.agent("builder-02", "report-02.md")}
        state = built.state(orders={k: built.stored(k, "ISSUED") for k in ("WO-01", "WO-02")}, agents=agents)
        f = built.facts(built.TWO, task_head="", git={k: built.built(k) for k in ("WO-01", "WO-02")},
                        runs=[built.builder(k, n, end=None) for n, k in enumerate(("WO-01", "WO-02"), 1)])
        a = moved(state, f)
        self.assertEqual(a["action"], "WAIT agents", a)
        self.assertEqual(a, moved(state, f))

    def test_integrate_starts_a_dead_run_again_beside_the_reviewers(self):
        state = built.state("INTEGRATE", orders={"WO-01": built.stored("WO-01")},
                            judged=[(f"drift:{built.SEVEN['WO-01']}", "none")],
                            overlap={"head": built.TASK, "files": {}, "took": None},
                            counters={"review": 1, "review_limit": 3},
                            agents={"a1": built.agent("reviewer-correctness-r1", "review/correctness-r1.md")})
        f = built.facts(git={"WO-01": built.built("WO-01", in_task=True)}, runs=[built.builder("WO-01", 1)])
        a = moved(state, f)
        self.assertEqual(a["action"], "RUN integrate", a)
        self.assertIn("agent reviewer-correctness-r1 (a1)", text(a))


    def test_review_starts_the_lens_nobody_runs_then_waits(self):
        state, f = next(late_steps())
        one = {"a1": reviewed.agent("reviewer-correctness-r1", "review/correctness-r1.md")}
        a = moved(state, f, agents=one)
        self.assertEqual(a["action"], "AGENT reviewers", a)
        self.assertIn("agent reviewer-correctness-r1 (a1)", text(a))
        every = {f"a{i}": reviewed.agent(f"reviewer-{x}-r1", f"review/{x}-r1.md") for i, x in enumerate(reviewed.ALL)}
        a = moved(state, f, agents=every)
        self.assertEqual(a["action"], "WAIT agents", a)
        self.assertEqual(a, moved(state, f, agents=every))

    def test_a_failed_round_stops_the_qa_that_runs(self):
        a = moved(reviewed.state(), {**reviewed.facts(findings=reviewed.found(blocking=1)), "held": HELD},
                  agents={"q": reviewed.agent("qa", "qa-r1.md")})
        self.assertEqual(a["action"], "RUN stop-qa", a)

    def test_ship_and_ci_wait_wait_whatever_is_owed(self):
        for state, f in [*late_steps()][2:]:
            a = moved(state, f, agents=ONE_AGENT)
            self.assertEqual(a["action"], "WAIT agents", state["stage"])
            self.assertIn("agent scout-x (a1)", a["do"][0])
            self.assertEqual(a, moved(state, f, agents=ONE_AGENT))


class Unknown(unittest.TestCase):
    NEEDS = {**tempo_flow.tempo_flow_plan.NEEDS, **tempo_flow.tempo_flow_build.NEEDS,
             **tempo_flow.tempo_flow_review.NEEDS, **tempo_flow.tempo_flow_ship.NEEDS}

    def test_each_needed_fact_of_each_moved_stage_is_unplaced(self):
        self.assertEqual(set(self.NEEDS), set(MOVED))
        seen = set()
        for state, f in each_stage():
            for name in self.NEEDS[state["stage"]]:
                a = moved(state, {**f, name: None}, next="do the thing")
                self.assertEqual(a["action"], "READ unplaced", (state["stage"], name))
                self.assertIn(name, a["why"])
                self.assertIn('"do the thing"', a["do"][0])
                seen.add((state["stage"], name))
        self.assertEqual(seen, {(s, n) for s, names in self.NEEDS.items() for n in names})

    def test_an_unknown_order_check_counts_as_on(self):
        state = built.state(lane="L", orders={"WO-01": built.stored("WO-01")}, judged=built.passed("WO-01"))
        on, off = (built.facts(built.CHAIN, git={"WO-01": built.built("WO-01")},
                               limits={"max_parallel_builders": 4, "order_check": check})
                   for check in (None, False))
        self.assertEqual(moved(state, on)["action"], "RUN order-check-owed")
        self.assertNotIn(moved(state, off)["action"], ("RUN order-check-owed", "READ unplaced"))

    def test_an_unknown_builder_limit_changes_only_the_text(self):
        f = built.facts(built.CHAIN, task_head="", limits={"max_parallel_builders": None, "order_check": True})
        a = moved(built.state(), f)
        self.assertEqual(a["action"], "AGENT wave")
        self.assertIn("limits.max_parallel_builders from the config", a["then"])

    def test_an_absent_value_is_never_unplaced(self):
        for stage in MOVED[:9]:
            if stage in tempo_flow.tempo_flow_build.STAGES:
                a = moved(built.state(stage), built.facts({}, task_head=""))
            else:
                a = moved(planned.task(stage), {**planned.facts(), "held": HELD})
            self.assertNotEqual(a["action"], "READ unplaced", stage)


class AfterStage(unittest.TestCase):
    """Each step of a Moved stage ends with the file whose rules hold for every step."""
    LINE = "references/after-stage.md once in this session"

    def answers(self, agents=None):
        for state, f in each_stage():
            yield state, moved(state, f, **({"agents": agents} if agents else {}))

    def test_one_step_of_each_stage_names_it_last(self):
        named = set()
        for state, a in self.answers():
            if a["action"].startswith(("READ", "WAIT agents")):
                self.assertNotIn(self.LINE, "\n".join(a["do"]), a["action"])
                continue
            self.assertIn(self.LINE, a["do"][-1], (state["stage"], a["action"]))
            named.add(state["stage"])
        self.assertEqual(named, set(tempo_flow.STAGES))

    def test_a_slice_whose_first_step_is_at_build_is_told_too(self):
        state, f = next(build_steps())
        a = tempo_flow.next_action({**state, "parent": "/repo/.tempo/T-000", "task": "T-000-s1"}, f)
        self.assertIn(self.LINE, a["do"][-1])

    def test_beside_agents_too_but_not_on_a_wait(self):
        state, f = next(build_steps())
        running = {"a": {"label": "builder-01", "output": f"{f['dir']}/report-01.md", "prompt": ""}}
        a = tempo_flow.next_action({**state, "agents": running}, f)
        self.assertTrue(a["action"].startswith("AGENT"), a)
        self.assertIn(self.LINE, a["do"][-1])
        waits = [a for _, a in self.answers(running) if a["action"] == "WAIT agents"]
        self.assertTrue(waits)
        for a in waits:
            self.assertNotIn(self.LINE, "\n".join(a["do"]))


class Hostile(unittest.TestCase):
    BAD = "a'b \"c $(touch PWNED) `touch PWNED` ; touch PWNED\nACTION: x"

    def answers(self):
        folder = "/re po/$(touch PWNED)/`touch PWNED`/.tempo/T-001"
        path = self.BAD.replace("\n", " ")
        for state, f in plan_steps():
            state = {**state, "title": self.BAD, "next": self.BAD, "task_branch": self.BAD, "brief": self.BAD}
            if state.get("parent"):
                state["parent"] = self.BAD
            f = {**f, "dir": folder, "names": {**f["names"], "repo": path, "task_branch": self.BAD}}
            if f["card"] and f["card"]["questions"]:
                f["card"] = {**f["card"], "questions": [f"Q-1: {self.BAD}"]}
            if f["repro"]:
                f["repro"] = {**f["repro"], "file": self.BAD, "name": self.BAD, "source": self.BAD, "blob": self.BAD}
            yield tempo_flow.next_action(state, f)
        for a in built.Hostile("test_no_command_runs_the_stored_text").answers():
            yield {"do": a[1], "then": a[2], "why": a[3], "action": a[0]}
        for state, f in build_steps():
            state = {**state, "title": self.BAD, "next": self.BAD, "task_branch": self.BAD}
            yield tempo_flow.next_action(state, {**f, "dir": folder})
        yield from self.late(folder, path)

    def late(self, folder, path):
        """REVIEW to CI-WAIT with hostile text in every stored value a step prints."""
        url = f"https://github.com/o/r/pull/7?{self.BAD}"
        stored = {"title": self.BAD, "next": self.BAD, "task_branch": self.BAD}
        ruled = reviewed.found(blocking=1, rulings=(f"UNDO, {self.BAD}",))
        open_line = reviewed.found(rulings=("",))
        for found in ({}, ruled, open_line):
            for state, f in late_steps():
                open_prs = [{"number": 7, "url": url, "state": "OPEN"}]
                state = {**state, **stored, **({"pr": url} if state["stage"] == "CI-WAIT" else {})}
                f = {**f, "dir": folder, "names": {**f["names"], "repo": path, "task_branch": self.BAD,
                                                    "worktree_root": path}}
                if state["stage"] == "CI-WAIT":
                    f["prs"] = open_prs
                if found and state["stage"] in ("REVIEW", "SHIP"):
                    f["findings"] = {**found, "set_aside": [{"line": f"SET ASIDE (SPEC): {self.BAD}",
                                                             "ruling": x["ruling"]} for x in found["set_aside"]]}
                yield tempo_flow.next_action(state, f)

    def commands(self, a):
        """What a session would run: a DO line that is a command, and each command between backticks."""
        for line in [*a["do"], a["then"]]:
            found = re.findall(r"`((?:python3|git|gh|uv|cfg|mkdir|mv|printenv) [^`]*)`", line)
            if found:
                yield from found
            elif line.startswith(("python3 ", "git ", "uv ", "cfg ")):
                yield line

    def test_no_printed_command_runs_stored_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python3", "git", "gh", "uv", "cfg", "mkdir", "mv", "printenv"):
                stub = Path(tmp) / name
                stub.write_text("#!/bin/sh\n")
                stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}
            ran = 0
            for a in self.answers():
                for line in [a["action"], *a["do"], a["then"], a["why"]]:
                    if "tempo_flow" not in line:
                        self.assertNotIn("\n", line, a["action"])
                for command in self.commands(a):
                    command = re.sub(r"<[\w .|/-]+>", "X", command)
                    subprocess.run(["sh", "-c", command], cwd=tmp, env=env, capture_output=True, timeout=30)
                    ran += 1
                self.assertEqual([p.name for p in Path(tmp).glob("PWNED")], [], a)
            self.assertGreater(ran, 60)


if __name__ == "__main__":
    unittest.main()
