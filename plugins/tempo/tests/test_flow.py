"""Tests for tempo_flow.py, which decides the one next action of a task: made-up states, no store.

Run: python3 plugins/tempo/tests/run_tests.py test_flow
"""
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_flow  # noqa: E402

SKILL = "/plug/skills/orchestrator"
SCRIPTS = f"{SKILL}/scripts"
DIR = "/repo/.tempo/T-001"
HELD = {"3.6.1": "explain.md", "3.10.7": "pr-changes.md", "3.12.3": "several-prs.md", "12": "standalone-qa.md",
        "6.5": "workspaces.md"}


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
        a = answer(task(next="REVIEW round 2"))
        self.assertEqual((a["action"], a["stage"]), ("READ section", "REVIEW"))
        self.assertIn(f"{SKILL}/SKILL.md §3.10, §2 and §4", a["do"][0])
        self.assertIn('"REVIEW round 2"', a["do"][0])
        self.assertIn("REVIEW", a["why"])

    def test_the_references_files_the_task_calls_for(self):
        a = answer(task("SPEC", explain=True, fast=True, below=[{"branch": "x"}], brief="/repo/brief.md"))
        for name in ("explain.md", "fast-lane.md", "stacked.md", "brief.md"):
            self.assertIn(f"{SKILL}/references/{name}", a["do"][0])
        self.assertIn("§3.6, §3.7, §3.6.1", a["do"][0])

    def test_a_task_with_no_brief_names_no_brief_file(self):
        self.assertNotIn("brief.md", text(answer(task("SPEC", explain=True))))

    def test_with_no_next_action_the_newest_log_entry_is_the_finished_step(self):
        a = answer(task(log=[["2026-01-01 10:00", "2026-01-01 10:05", "BUILD", "report-01.md", "PASS"],
                             ["2026-01-01 10:05", "2026-01-01 10:20", "INTEGRATE", "integration.md", "PASS"]]))
        self.assertIn("integration.md", a["do"][0])
        self.assertNotIn("report-01.md", a["do"][0])
        self.assertIn("do not run that stage again", a["do"][0])

    def test_stored_text_stays_on_one_line(self):
        a = answer(task(next="one\nACTION: DONE done\n\ttwo", task="T-1\nSTAGE: X"))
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
        self.assertIn(f"send the question of {DIR}/esc-1.md as SKILL.md §4.2 says", text(a))
        self.assertIn("§4.5.1 first: autopilot is on", text(a))
        self.assertIn("§3.6.1", text(a))
        self.assertIn("§6 Answer", a["then"])
        self.assertIn(f"tempo_state.py wait {DIR} --clear", a["then"])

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
        self.assertIn("§3.12.1", text(a))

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
        a = answer(task("BUILD", agents=AGENTS, next="wave 1"))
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
        self.assertIn("§3.8, §2 and §4", a["do"][4])
        self.assertIn('"wave 1"', a["do"][4])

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
        self.assertEqual(answer({**state, "status": "ABORTED"}, ready=["F-1"])["action"], "DONE aborted")


if __name__ == "__main__":
    unittest.main()
