"""Tests for the agent files' shared rules: the refused-write fallback (document-standard §7,
orchestrator 5.2.3, issue #156) is stated by every agent that writes an artifact, in the same form
the orchestrator reads; and every frontmatter key is one Claude Code applies to a plugin agent.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import unittest
from pathlib import Path

import _agents
import _skill
import test_flow_build
import test_flow_plan
import test_flow_review as reviewed
import test_flow_ship as shipped
import tempo_flow  # test_flow_build put the scripts on the path
import tempo_flow_review

PLUGIN = Path(__file__).resolve().parents[1]
AGENTS = PLUGIN / "agents"
STANDARD = PLUGIN / "skills" / "document-standard" / "SKILL.md"
ORCHESTRATOR = PLUGIN / "skills" / "orchestrator" / "SKILL.md"

MARKERS = ("WRITE-REFUSED: <absolute path>", "=== FILE <absolute path> ===", "=== END FILE ===")


def frontmatter_tools(text):
    m = re.search(r"^tools:\s*(.+)$", text, re.M)
    return {t.strip() for t in m.group(1).split(",")} if m else set()


class RefusedWriteTest(unittest.TestCase):
    def test_every_writing_agent_states_the_fallback(self):
        writers = []
        for p in sorted(AGENTS.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if not frontmatter_tools(text) & {"Write", "Edit"}:
                self.assertNotIn("WRITE-REFUSED", text, p.name)
                continue
            writers.append(p.stem)
            lines = [l for l in text.splitlines() if l.startswith("- Refused write:")]
            self.assertEqual(len(lines), 1, f"{p.name}: one Refused write rule")
            for marker in MARKERS:
                self.assertIn(marker, lines[0], p.name)
            self.assertIn("document-standard §7", lines[0], p.name)
            self.assertIn("TEMPO guard:", lines[0], p.name)
        self.assertGreaterEqual(len(writers), 9, writers)

    def test_standard_and_orchestrator_use_the_same_form(self):
        std = STANDARD.read_text(encoding="utf-8")
        sec = std[std.index("## 7 Refused write"):]
        for marker in MARKERS:
            self.assertIn(marker, sec)
        orch = _skill.orchestrator()
        rule = next(l for l in orch.splitlines() if l.startswith("5.2.3 "))
        for marker in ("WRITE-REFUSED: <path>", "=== FILE <path> ===", "=== END FILE ==="):
            self.assertIn(marker, rule)
        self.assertIn("document-standard §7", rule)


STATE_FILE = re.compile(r"(?<![\w-])(state\.md|state\.json|events\.jsonl)")


class NoStateFiles(unittest.TestCase):
    """The state is in the store: a prompt or a doc names the old state files only where it describes the import."""

    def pages(self):
        for folder in ("agents", "modes", "commands", "skills", "docs"):
            yield from sorted((PLUGIN / folder).rglob("*.md"))
        yield PLUGIN / "README.md"

    def test_the_old_files_are_named_only_beside_the_import(self):
        found = [f"{p.relative_to(PLUGIN)}:{n}: {line[:80]}"
                 for p in self.pages()
                 for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if STATE_FILE.search(line) and not re.search(r"import|Backup", line)]
        self.assertEqual(found, [])

    def test_the_fleet_page_names_no_file_of_the_fleets_records(self):
        files = re.compile(r"usage\.json|ledger\.tsv|fleet/usd|fleet/<KEY>\.json")
        text = (PLUGIN / "docs" / "fleet.md").read_text(encoding="utf-8")
        self.assertEqual([x[:80] for x in text.splitlines() if files.search(x) and "import" not in x], [])

    def test_the_campaign_page_names_no_file_of_the_campaigns_records(self):
        files = re.compile(r"campaign\.json|usage\.json|watcher[^ ]*\.state")
        text = (PLUGIN / "docs" / "campaign.md").read_text(encoding="utf-8")
        self.assertEqual([x[:80] for x in text.splitlines() if files.search(x) and "import" not in x], [])

    def test_what_read_the_files_asks_the_state_script(self):
        for rel in ("skills/orchestrator/SKILL.md", "commands/resume.md",
                    "skills/artifact-templates/SKILL.md", "skills/artifact-templates/templates/pr-summary.md",
                    "README.md", "docs/commands.md"):
            self.assertIn("<state> show", (PLUGIN / rel).read_text(encoding="utf-8"), rel)
        templates = PLUGIN / "skills" / "artifact-templates" / "templates"
        self.assertFalse((templates / "state.md").exists())
        self.assertIn("<state> show <dir>", (templates / "task-state.md").read_text(encoding="utf-8"))

    def test_a_resume_shows_the_line_of_an_import_that_waits(self):
        resume = (PLUGIN / "commands" / "resume.md").read_text(encoding="utf-8")
        step = next(l for l in resume.splitlines() if l.startswith("4. "))
        self.assertIn("IMPORT WAITS: session pid <pid>", step)
        self.assertNotIn("adopt", resume)


class ManyTasks(unittest.TestCase):
    """`show` registers the session on the task it reads, so a step that reads many tasks reads the list."""

    def line(self, rel, start):
        text = _skill.orchestrator() if "orchestrator" in rel else (PLUGIN / rel).read_text(encoding="utf-8")
        return next(x for x in text.splitlines() if x.lstrip("- ").startswith(start))

    def test_a_step_over_many_tasks_reads_the_list(self):
        for rel, start in (("skills/orchestrator/SKILL.md", "12.6.1 "), ("skills/distill/SKILL.md", "2.1 ")):
            line = self.line(rel, start)
            self.assertIn("list --json", line, f"{rel} {start}")
            self.assertNotIn("`<state> show <dir> --json`)", line, f"{rel} {start}")
        self.assertNotIn("show <dir>` of each", self.line("commands/resume.md", "3. "))

    def test_the_claim_step_stops_on_a_folder_that_is_not_imported(self):
        step = self.line("skills/orchestrator/SKILL.md", "1.6.0 ")
        for words in ("exits 4", "NOT IMPORTED:", "show Jorge", "stop"):
            self.assertIn(words, step)


    def test_the_claim_step_reads_a_taken_task_from_the_list(self):
        step = self.line("skills/orchestrator/SKILL.md", "1.6.0 ")
        self.assertIn("tempo_dash.py list --json --hours 0 --only-roots --root <repo>", step)
        self.assertNotIn("`<state> show <dir>` exits 0", step)


class PlanStep(unittest.TestCase):
    """Lane M runs two agents before its first builder, and a plan begun before that goes on as it is (#365)."""

    def test_lane_m_calls_triage_and_one_architect_before_the_first_builder(self):
        skill = _skill.orchestrator()
        self.assertIn("- Inputs. Call `triage` with", skill.split("### 3.1 TRIAGE")[1].split("### 3.2 ")[0])
        for number, step in (("3.1 Call", "triage_agent"), ("3.2 M lane", "scouts"), ("3.6 One plan", "architect_plan"),
                             ("3.6 Pre-check", "precheck"), ("3.7 Written", "handoff_done")):
            rule = tempo_flow.RULES[number]
            self.assertEqual((rule.kind, rule.where), ("CHECK", f"tempo_flow_plan.{step}"), number)
        ask = test_flow_plan.ask
        task, facts = test_flow_plan.task, test_flow_plan.facts
        self.assertEqual(ask(task("TRIAGE", lane="M"), facts())[0], "AGENT triage")
        found = task("EXPLORE", lane="M", judgements=test_flow_plan.judged(search="found", external="no"))
        self.assertEqual(ask(found, facts("context.md"))[0], "RUN explore-done")  # lane M: no scout
        plan_call = ask(task("SPEC", lane="M"), facts("task.md", "context.md"))
        self.assertEqual(plan_call[0], "AGENT architect")
        self.assertIn("--mode SPEC+HANDOFF", "\n".join(plan_call[1]))
        # a lane M feature whose plan call wrote the orders gets no call of its own at HANDOFF, and no pre-check
        # without a state model
        plan_at = test_flow_plan.Plan("test_the_plan_call")
        self.assertNotIn(ask(*plan_at.checked("M"))[0], ("AGENT architect", "AGENT precheck"))
        self.assertRegex(_agents.text("architect"), r"(?m)^## Mode SPEC\+HANDOFF ")

    def test_an_older_plan_has_a_way_on(self):
        resume = (PLUGIN / "commands" / "resume.md").read_text(encoding="utf-8")
        step = next(x for x in resume.splitlines() if x.startswith("6.2.1 "))
        for words in ("`explore/` files with no `context.md`", "`spec.md` with no `wo-NN.md`", "mode HANDOFF",
                      "the pre-check and HANDOFF run together"):
            self.assertIn(words, step)


class Overlap(unittest.TestCase):
    """The rules for review and QA beside a running integrate (orchestrator 3.9.1): the steps of tempo_next.py, and
    what references/integrate.md still says."""

    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.rules = _skill.orchestrator().split("#### 3.9.1 ")[1].split("## The limits of the fast lane")[0]
        self.reviewer = _agents.text("reviewer")
        f = test_flow_build
        self.at = f.Integrate("test_a_dead_run_is_started_again")
        self.at.setUp()
        self.head = {"head": f.TASK, "files": {}, "took": None}

    def rule(self, start):
        return next(x for x in self.rules.splitlines() if x.lstrip("- ").startswith(start))

    def step(self, **over):
        a = test_flow_build.integrate(self.at.s, over.pop("facts", None) or self.at.facts(**over))
        return a[0], "\n".join([*a[1], a[2]])

    def rows(self, **numbers):
        for number, step in numbers.items():
            number = number.replace("n", "").replace("_", ".")
            self.assertEqual(tempo_flow.RULES[number].where, f"tempo_flow_build.{step}", number)

    def test_another_head_stops_the_old_agents_and_logs_the_pass(self):
        self.assertEqual(tempo_flow.RULES["3.9.1.6 Another head"].where, "tempo_flow_build.overlap_moved")
        self.at.s["overlap"] = {**self.head, "head": "d" * 40, "took": "new"}
        action, said = self.step(facts=self.at.merged(integration=self.at.result(), integrate_run=self.at.run_("ended")))
        self.assertEqual(action, "RUN overlap")
        self.assertIn("stop what runs on ddddddd", said)
        self.assertIn(f"overlap {test_flow_build.DIR} --head {test_flow_build.TASK}", said)
        self.at.s["overlap"] = {**self.head, "took": "new"}
        action, said = self.step(facts=self.at.merged(integration=self.at.result(), integrate_run=self.at.run_("ended")))
        self.assertEqual(action, "RUN integrate-pass")
        self.assertIn("log ", said)

    def test_a_red_integrate_stops_runs_and_says_what_comes_next(self):
        self.rows(n3_9_1_7="integrate_fail")
        self.at.s["overlap"] = {**self.head, "took": "new"}
        self.at.s["agents"] = {"ag1": test_flow_build.agent("reviewer-spec", "review/spec-r1.md")}
        action, said = self.step(facts=self.at.merged(integration=self.at.result("FAIL"),
                                                      integrate_run=self.at.run_("ended")))
        self.assertEqual(action, "RUN integrate-fail")
        for words in ("tempo_run.py --task", "stop <ID>", f"agent {test_flow_build.DIR} done ag1", "teardown --worktree", "--next"):
            self.assertIn(words, said)

    def test_a_resume_waits_on_the_run_it_may_still_have(self):
        self.assertEqual(tempo_flow.RULES["3.9.1 Resume"].where, "tempo_flow_build.start_integrate")
        self.at.s["overlap"] = {**self.head, "took": "new"}
        action, said = self.step(integrate_run=self.at.run_("running"))  # never a second integrate beside it
        self.assertEqual(action, "RUN integrate-wait")
        self.assertIn("wait r7", said)
        action, said = self.step(integrate_run=self.at.run_("dead"))
        self.assertEqual(action, "RUN integrate")
        self.assertIn("record the ID it printed", said)
        self.assertIn("-qa", self.rule("3.9.1.4"))
        self.assertNotIn("dies with its session", self.rules)

    def test_the_script_rule_names_the_second_call(self):
        self.rows(n3_9_1_1="start_integrate")
        self.at.drifted()
        action, said = self.step()
        self.assertEqual(action, "RUN merge")
        self.assertIn("--merge-only", said)
        self.at.s["overlap"] = self.head
        action, said = self.step(integrate_run=self.at.run_("ended", 3))
        self.assertEqual(action, "AGENT review-beside")
        self.assertIn("the rest of the integrate", said)
        self.assertNotIn("--merge-only", said)

    def test_a_reviewer_is_told_the_integrate_shares_its_tree(self):
        self.at.s["overlap"] = self.head
        action, said = self.step(integrate_run=self.at.run_("ended", 3))
        self.assertIn(f"integrate=RUNNING on {test_flow_build.TASK[:7]}", said)
        self.assertIn("integrate=RUNNING", self.reviewer)

    def test_the_stop_of_a_void_qa_does_not_wait_for_the_integrate(self):
        self.assertIn("Stop a void QA", self.rule("3.9.1.5"))


class QaStart(unittest.TestCase):
    """QA never runs on, or holds up the fix of, a head the round is about to change (#324)."""

    def setUp(self):
        references = PLUGIN / "skills" / "orchestrator" / "references"
        self.review = (references / "review.md").read_text(encoding="utf-8")
        self.qa = (references / "qa.md").read_text(encoding="utf-8")

    def rule(self, text, start):
        return next(x for x in text.splitlines() if x.strip().startswith(start))

    def step(self, found, **more):
        """The engine's answer at REVIEW with these findings: (action, every line)."""
        action, do, then, _ = tempo_flow.STAGES["REVIEW"](reviewed.state(**more), reviewed.facts(findings=found))
        return action, " ".join([*do, then])

    def voided(self, **more):
        """The answer beside a QA that runs on a head whose review failed."""
        st = reviewed.state(agents={"q": reviewed.agent("qa", "qa-r1.md")}, **more)
        return tempo_flow.BESIDE["REVIEW"](st, reviewed.facts(findings=reviewed.found(blocking=1),
                                                              bumps={"review": {"count": 1, "refused": 0,
                                                                                "position": 5}, "ci": {}}))

    def test_set_aside_is_ruled_before_qa_starts(self):
        self.assertIn("before QA starts", self.rule(self.review, "- Set aside."))
        self.assertEqual(tempo_flow.RULES["3.10.4 Set aside"].kind, "JUDGE")
        self.assertEqual(self.step(reviewed.found(rulings=("",)))[0], "JUDGE set-aside")
        self.assertEqual(self.step(reviewed.found(rulings=("UNDO, do it",)))[0], "RUN review-fail")
        self.assertEqual(self.step(reviewed.found(rulings=("KEEP",)))[0], "RUN review-pass")
        # the hard stop opens no fix round, so QA must still run
        action, lines = self.step(reviewed.found(rulings=("UNDO, do it",)), judged=(("loop-limit:r1", "ship"),))
        self.assertNotIn("--to BUILD", lines, action)

    def test_a_failed_round_stops_the_running_qa(self):
        self.assertEqual(tempo_flow.RULES["3.11 Stop a void QA"].kind, "CHECK")
        action, do, _, _ = self.voided()
        self.assertEqual(action, "RUN stop-qa")
        stop = " ".join(do)
        for words in ("TaskStop", "tempo_run.py", " stop <ID>", "never the integrate's", " agent /repo/.tempo/T-001 done ",
                      "--services-only", "worktree remove", "wait for no reply"):
            self.assertIn(words, stop)
        self.assertIn(f"void/{reviewed.H7}", stop)  # else the next QA could cite the old head's evidence

    def test_the_hard_stop_keeps_its_running_qa(self):
        self.assertEqual(tempo_flow.RULES["3.10.6"].kind, "CHECK")
        answer = self.voided(judged=(("loop-limit:r1", "ship"),))
        self.assertNotEqual((answer or ("",))[0], "RUN stop-qa")

    def test_a_first_qa_is_never_cut_to_a_retest(self):
        rule = self.rule(self.qa, "- Depth after a void QA.")
        self.assertIn("IF the task has no logged `qa-rN.md`, THEN the next QA is a first QA", rule)
        self.assertIn("every fix since the head of the last logged QA", rule)

    def test_a_stopped_docs_check_runs_again(self):
        self.assertIn("a new check for every doc whose check you stopped", self.rule(self.qa, "- Stop a void QA."))
        self.assertIn("stopped before it wrote its file", self.rule(self.qa, "- QA not PASS."))


class NeededTestsOnly(unittest.TestCase):
    def test_no_prompt_brings_back_the_edge_input_checklist_or_a_test_per_branch(self):
        old = re.compile(r"edge inputs?\b|inputs a reviewer would try|\b(each|every|per) (changed|new|code) (branch|code path)\b"
                         r"|\btests? (per|for (each|every)) branch\b|changed code path with no test|sibling criterion", re.I)
        found = [f"{p.relative_to(PLUGIN)}: {m.group(0)}" for folder in ("agents", "modes", "commands", "skills")
                 for p in sorted((PLUGIN / folder).rglob("*")) if p.suffix in (".md", ".json")
                 for m in old.finditer(p.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "triage-rubric 3.12 says which tests to write")


class ReachableWrongOutcome(unittest.TestCase):
    """A doubt whose wrong side a user can reach is a finding, never a kept reading (#323)."""

    def test_reviewers_raise_it_as_a_candidate(self):
        rules = (PLUGIN / "skills" / "review-rules" / "SKILL.md").read_text(encoding="utf-8")
        rule = next(x for x in rules.split("### 3.6 READING")[1].splitlines() if x.startswith("5. "))
        for words in ("wrong under every sensible reading", "calls unwanted", "stays a Set aside line", "§2 candidate",
                      "not tagged READING", "accepts the outcome for this very case"):
            self.assertIn(words, rule)
        template = PLUGIN / "skills" / "artifact-templates" / "templates" / "raw-findings.md"
        for name, text in (("reviewer", _agents.text("reviewer")), (template.name, template.read_text(encoding="utf-8"))):
            self.assertIn("review-rules §3.6.5", text, name)

    def test_no_reviewer_drops_it_for_the_criterias_silence(self):
        text = (PLUGIN / "skills" / "review-rules" / "SKILL.md").read_text(encoding="utf-8")
        rule = next(x for x in text.splitlines() if x.strip().startswith("- 4.8.4 A correctness, security or spec candidate"))
        self.assertIn("the criteria's silence is no reason to drop it", rule)
        self.assertIn("neither causes nor changes, or that a later slice builds, is still out of scope", rule)

    def test_the_ruling_reads_the_cards_assumptions(self):
        skill = _skill.orchestrator()
        rule = next(x for x in skill.splitlines() if x.strip().startswith("- Set aside."))
        self.assertIn("`task.md` §1 and §5", rule)
        self.assertIn("THEN the ruling is UNDO", rule)


class ReproTestLocalIds(unittest.TestCase):
    """The committed reproduction test never names the local task id (#322)."""

    def test_the_reproducer_has_the_rule_and_applies_it_before_the_commit(self):
        text = _agents.text("reproducer")
        rule = next(x for x in text.splitlines() if x.startswith("- Local ids."))
        for words in ("`T-NNN`", "`WO-NN`", "`.tempo/` paths", "test names", "commit message"):
            self.assertIn(words, rule)
        self.assertIn("Rules, Local ids", next(x for x in text.splitlines() if x.startswith("7. IF reproduced")))

    def test_the_orchestrator_checks_the_test_and_each_order(self):
        skill = _skill.orchestrator()
        repro = skill.split("### 3.4 REPRODUCE")[1].split("### 3.5 ")[0]
        self.assertLess(repro.index("- Local ids rename."), repro.index("- Repro guard."))
        scope = next(x for x in skill.splitlines() if x.startswith("3.8.6 Judging."))
        self.assertIn("names this task's `T-NNN` id", scope)
        for number, step in (("3.4 Local ids", "tempo_flow_plan.local_ids"), ("3.8.6", "tempo_flow_build.scope")):
            self.assertEqual(tempo_flow.RULES[number].where, step, number)

class RunInTest(unittest.TestCase):
    def test_every_agent_that_runs_code_passes_in(self):
        """Review of PR 160: the reviewer ran `<run>` with no `--in` rule; the reproducer's rule had a backtick typo."""
        runners = []
        for p in sorted(AGENTS.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if "<run>" not in text:
                continue
            runners.append(p.stem)
            rules = [l for l in text.splitlines() if l.startswith("- Pass `--in <") and "on every `<run>` call" in l]
            self.assertEqual(len(rules), 1, f"{p.name}: one --in rule")
            self.assertRegex(rules[0], r"^- Pass `--in <[^`<>]+>` on every", p.name)
            for part in ("your Bash folder can reset to the main checkout", "AT: <the tree it ran in>", "`WRONG TREE` (exit 2)"):
                self.assertIn(part, rules[0], p.name)
        self.assertTrue({"builder", "integrator", "qa", "reproducer", "reviewer"} <= set(runners), runners)


class ReviewDisciplineTest(unittest.TestCase):
    """The review audit, READING and criteria discipline, and COSTLY stops are stated where each agent reads them."""

    def read(self, rel):
        if rel.startswith("agents/"):
            return _agents.text(Path(rel).stem)
        return (PLUGIN / rel).read_text(encoding="utf-8")

    def test_difficulty_never_lowers_a_criterion(self):
        for rel in ("agents/architect.md", "agents/builder.md", "skills/review-rules/SKILL.md"):
            self.assertRegex(self.read(rel), r"Difficulty never lowers a criterion", rel)

    def test_reading_and_criteria_check(self):
        rules = self.read("skills/review-rules/SKILL.md")
        for heading in ("### 3.5 Criteria check", "### 3.6 READING"):
            self.assertIn(heading, rules)
        self.assertIn("that exact string", rules)
        self.assertIn("replaces the unit under check with a mock or stub", rules)
        self.assertIn("`Wanted:`", rules)
        self.assertIn("`Delivered:`", rules)
        reviewer = self.read("agents/reviewer.md")
        self.assertIn("`FILES: <files you read>/<files in the diff>`", reviewer)
        self.assertIn("EMPTY DIFF", reviewer)
        self.assertIn("task.md", reviewer)
        orch = _skill.orchestrator()
        rule = next(l for l in orch.splitlines() if l.startswith("5.2.4 "))
        self.assertIn("never", rule.lower())
        self.assertEqual(tempo_flow.RULES["3.10.4 Empty diff"].kind, "PRINT")
        _, do, _, _ = tempo_flow.STAGES["REVIEW"](reviewed.state(), reviewed.facts())
        self.assertIn(f"diff --shortstat {reviewed.BASE}...{reviewed.HEAD}", " ".join(do))
        self.assertIn("review nothing", " ".join(do))
        self.assertIn("Ruling: KEEP", orch)  # the orchestrator rules on each Set aside line

    def test_the_review_audit_is_check_6(self):
        audit = self.read("skills/orchestrator/scripts/tempo_audit.py")
        self.assertIn("(6, check_reviews)", audit)
        self.assertIn("MISMATCH: <1-7>", audit)
        orch = _skill.orchestrator()
        self.assertIn("--accept-audit 6", orch)
        self.assertEqual(tempo_flow.RULES["3.12 Audit"].kind, "CHECK")
        _, do, _, _ = tempo_flow_review.audit(tempo_flow_review.Stage(reviewed.state("QA"),
                                                                      reviewed.facts(qa=reviewed.report())), "audit")
        self.assertIn(f"reviews {reviewed.DIR} --head {reviewed.HEAD} --record", " ".join(do))

    def test_one_place_says_what_stops_on_autopilot(self):
        """#337: the texts point at tempo_asks.critical, and none keeps a list of kinds of its own."""
        for rel in ("skills/orchestrator/SKILL.md", "commands/campaign.md", "commands/fleet.md"):
            self.assertIn("`<asks> critical", self.read(rel), rel)
        for rel in ("commands/campaign.md", "commands/fleet.md"):
            self.assertIn("rubric's costly readings (2.11)", self.read(rel), rel)  # asked before the start
        orch = _skill.orchestrator()
        self.assertNotRegex(orch, r"(?m)^\| (?:NO-REPRO|FIX-CHAIN, the second)[^|]*\| the (?:next|first)")
        template = self.read("skills/artifact-templates/templates/escalation.md")
        self.assertRegex(template, r"(?m)^Critical: \{\{NO \| DATA \| SECRETS \| ACCESS \| HIGH \| SCOPE \| SOURCE")

    def test_costly_questions_are_raised_and_a_bare_resume_takes_them(self):
        orch = _skill.orchestrator()
        self.assertRegex(orch, r"(?m)^\| COSTLY \| an open decision marked `COSTLY:`")
        self.assertIn("resumed without words", orch)
        self.assertIn("never COSTLY", self.read("agents/architect.md"))
        self.assertIn("2.11 Costly readings", self.read("skills/triage-rubric/SKILL.md"))
        self.assertIn("| COSTLY |", self.read("skills/artifact-templates/templates/escalation.md").replace("| COSTLY | ASK", "| COSTLY |"))

    def test_costly_stop_in_every_lane_and_on_resume(self):
        orch = _skill.orchestrator()
        self.assertIn("A \"COSTLY stop\" below, in resume step 5 and in AUDIT check 2 means either form", orch)
        resume = self.read("commands/resume.md").splitlines()
        answer = next(l for l in resume if l.startswith("   - IF an answer is given above"))
        bare = next(l for l in resume if l.startswith("   - IF no answer is given and the open stop is a COSTLY stop"))
        self.assertIn("--explain off", answer)  # a GATE-SPEC answer that carried the explanation clears it
        self.assertNotIn("copy the answer", bare)  # a bare resume has no answer to copy
        self.assertIn("GATE-SPEC or GATE-PLAN whose `spec.md` §1 or `plan.md` holds a `COSTLY:` D-n", bare)
        self.assertIn("(COSTLY <class>, taken without words)", orch)

    def test_no_agent_judges_the_findings_or_the_audit(self):
        """#361: the script merges what reviewers wrote, a second reviewer checks the HIGH ones, and the audit is a script."""
        gone = "verif" + "ier"
        # resume and the engine alone name it: each takes one that an older TEMPO left in flight off the task
        self.assertEqual([x.split()[0] for x in self.read("commands/resume.md").splitlines() if gone in x], ["4.1", "6.2.2"])
        found = [str(p.relative_to(PLUGIN)) for p in sorted(PLUGIN.rglob("*")) if p.suffix in (".md", ".py", ".yaml", ".json")
                 and p.name not in ("CHANGELOG.md", "test_agents.py", "resume.md", "tempo_flow.py", "test_flow.py")
                 and re.search(gone, p.read_text(encoding="utf-8"), re.I)]
        self.assertEqual(found, [])
        flow = self.read("skills/orchestrator/scripts/tempo_flow.py").splitlines()
        self.assertEqual([x.strip() for x in flow if re.search(gone, x, re.I)], [f'if label.startswith("{gone}"):'])  # to step 6.2.2
        reviewer = self.read("agents/reviewer.md")
        for lens in ("HIGH-CHECK", "REPRO-CHANGE"):
            self.assertIn(lens, reviewer)

    def test_autopilot_decisions_are_written_in_three_parts(self):
        orch = _skill.orchestrator()
        line = next(l for l in orch.splitlines() if l.startswith("4.5.3 Record every accepted stop."))
        self.assertIn('--instead-of "<the best option not taken>" --if-wrong "<what changes', line)

    def test_a_resume_never_resumes_another_repos_task(self):
        """A T-NNN id repeats across repos (#180): /tempo:resume takes <project>/<id> or a task folder, and refuses one
        that is not the session's repo, saying where it lives, instead of reading .tempo/<id> here."""
        resume = self.read("commands/resume.md")
        self.assertIn("<task-id | project/task-id | task folder>", resume.split("\n---", 1)[0])
        step = next(l for l in resume.splitlines() if l.startswith("2.0 Which repo."))
        for needle in ("`<project>/<id>`", "`.tempo/<id>`", "real path", "pwd -P", "resume nothing",
                       "open a session in <that folder> and run `/tempo:resume <id>`",
                       # a project is a folder name, and two checkouts can share one: always look it up, one match only
                       "always", "tempo_dash.py list --json --hours 0", "exactly one", "list their task folders"):
            self.assertIn(needle, step)
        # here is the session's folder, where step 4 reads `.tempo/<id>`, not git's top folder
        self.assertNotIn("show-toplevel", step)
        self.assertNotIn("repo folder name", step)  # the old match by name
        self.assertLess(resume.index("2.0 Which repo."), resume.index("\n4. Run `<state> show .tempo/<task-id>`"))

    def test_a_resume_passes_the_investigation_on(self):
        """The state keeps only `From: <inv-id>`: a resumed run checks the investigation again and passes it on."""
        resume = self.read("commands/resume.md")
        step = next(l for l in resume.splitlines() if l.startswith("4.0.1.1 From an investigation."))
        self.assertIn("`From: <inv-id>`", step)
        self.assertIn("<inv> check .tempo/<inv-id>", step)
        self.assertIn("investigation.md", step)

    def test_every_pr_base_of_a_base_run_is_the_state_pr_base(self):
        self.assertEqual(tempo_flow.RULES["3.12 Required approvals"].kind, "CHECK")
        for state_base, base in (("release/2", "release/2"), (None, "develop")):
            state = shipped.state(judged=[shipped.PUSHED, shipped.AUDITED], pr=shipped.URL, pr_base=state_base)
            facts = shipped.facts([shipped.PUSHED, shipped.AUDITED, shipped.COMMENTED], log=shipped.OPENED,
                                  prs=shipped.ONE)
            state["judgements"][shipped.COMMENTED[0]] = {"choice": shipped.COMMENTED[1], "why": "w", "at": ""}
            answer = tempo_flow.STAGES["SHIP"](state, facts)
            self.assertEqual(answer[0], "RUN after-pr", answer)
            self.assertIn(f"approvals --base {base} --repo /repo", " ".join(answer[1]))

    def test_a_bug_flow_judges_costly_questions_again_at_handoff(self):
        """The bug flow has no SPEC at any lane: an autopilot GATE-CLARIFY's COSTLY-tagged assumption is judged again
        at HANDOFF, as on an S lane, so the COSTLY stop is not lost on an M or L bug."""
        arch = self.read("agents/architect.md")
        self.assertIn("1.0.2 S lane or bug flow, costly ambiguity.", arch)
        self.assertIn("S lane or bug flow with a COSTLY question (1.0.2)", arch)
        orch = _skill.orchestrator()
        self.assertIn("- COSTLY. S lane or bug flow, costly ambiguity.", orch)
        self.assertIn("(S lane and bug flow, which have no SPEC: at HANDOFF 3.7;", orch)
        self.assertIn("S lane and bug flow: HANDOFF 1.0.2", self.read("skills/triage-rubric/SKILL.md"))

    def test_a_workspace_plan_marks_costly_decisions_for_gate_plan(self):
        """A workspace task runs PLAN, not SPEC: triage's COSTLY questions are judged again there, and the marker
        lands in plan.md §7, where `decide` and resume look for it at GATE-PLAN."""
        arch = self.read("agents/architect.md")
        plan_mode = arch.split("## Mode PLAN", 1)[1].split("\n## ", 1)[0]
        self.assertIn("6.1 COSTLY.", plan_mode)
        self.assertIn("`COSTLY: DATA|ACCESS|CONTRACT: <why>`", plan_mode)
        self.assertIn("judged again at SPEC or PLAN", plan_mode)
        self.assertIn("PLAN: one line per slice: `S-n | <repo> | size | blocks-start: <NIL|S-n>`, then "
                      "`EXTERNAL: <count>  OPEN DECISIONS: <count> (COSTLY <n>)`", arch)
        self.assertIn("judged again at SPEC or PLAN", _skill.orchestrator())
        line = next(l for l in self.read("skills/artifact-templates/templates/plan.md").splitlines() if l.startswith("- D-{{n}}"))
        self.assertIn("{{COSTLY: DATA | ACCESS | CONTRACT:", line)

    def test_anchors_and_builder_scope(self):
        self.assertIn("4.4 Anchors you saw", self.read("agents/architect.md"))
        self.assertIn("2.12 Anchors you saw", self.read("skills/triage-rubric/SKILL.md"))
        builder = self.read("agents/builder.md")
        self.assertIn("read again the criteria and the assumptions the order serves", builder)
        self.assertIn("Out of scope, not done:", builder)
        self.assertIn("Out of scope, not done:", self.read("skills/artifact-templates/templates/work-report.md"))

MODE_ROLES = ("architect", "builder", "integrator", "investigator", "qa", "reproducer", "reviewer")


class Modes(unittest.TestCase):
    """What one mode alone follows is in its Mode file, what the modes share in the agent file."""

    def agent(self, role):
        return (AGENTS / f"{role}.md").read_text(encoding="utf-8")

    def test_no_line_of_the_old_agent_files_is_lost(self):
        lost, role = [], None
        for start in LINE_STARTS.strip("\n").splitlines():
            if start[3:] in MODE_ROLES and start.startswith("## "):
                role, have = start[3:], _agents.text(start[3:]).splitlines()
                continue
            if not any(line.startswith(start) for line in have):
                lost.append(f"{role}: {start}")
        self.assertEqual(lost, [])

    def test_no_agent_file_holds_a_mode_section(self):
        for role in MODE_ROLES:
            self.assertNotRegex(self.agent(role), r"(?m)^## Mode", role)

    def test_the_mode_files_are_the_ones_the_prompt_script_names(self):
        named = {name for files in _agents.tempo_prompt.MODE_FILES.values() for name in files}
        self.assertEqual(sorted(named), sorted(p.stem for p in (PLUGIN / "modes").glob("*.md")))
        for p in (PLUGIN / "modes").glob("*.md"):
            role = p.stem.split("-")[0]
            lines = p.read_text(encoding="utf-8").splitlines()
            self.assertRegex(lines[0], rf"^# {role}, mode [A-Z+-]+$", p.name)
            self.assertIn(f"Part of the TEMPO {role} agent. The shared rules are in the agent's own instructions.",
                          lines, p.name)

    def test_a_rule_one_mode_alone_follows_is_not_in_the_agent_file(self):
        for role, starts in ONE_MODE.items():
            shared = self.agent(role).splitlines()
            for start in starts:
                self.assertEqual([x for x in shared if x.startswith(start)], [], f"{role}: {start}")

    def test_a_shared_rule_stays_in_the_agent_file_with_its_number(self):
        for role, groups in SHARED.items():
            rules = self.agent(role).split("\n## Shared rules\n", 1)[1].split("\n## ", 1)[0]
            for group, starts in groups.items():
                lines = rules.split(f"\n### From {group}\n", 1)[1].split("\n### ", 1)[0].splitlines()
                for start in starts:
                    self.assertEqual(len([x for x in lines if x.startswith(start)]), 1, f"{role} {group}: {start}")

    def test_a_sentence_for_amend_goes_to_its_mode_under_the_rules_number(self):
        line = next(x for x in (PLUGIN / "modes" / "architect-amend.md").read_text(encoding="utf-8").splitlines()
                    if "HANDOFF 4.2" in x and "superseded RULES line" in x)
        self.assertIn("AMEND", line)
        self.assertNotIn("superseded RULES line from every order", self.agent("architect"))

    def test_a_fix_builder_is_told_which_build_rules_hold_for_it(self):
        fix = (PLUGIN / "modes" / "builder-fix.md").read_text(encoding="utf-8")
        line = next((x for x in fix.splitlines() if "hold in this mode too" in x), "")
        for words in ("`### From BUILD`", "4.2 to 4.3", "6", "7.1"):
            self.assertIn(words, line)

    def test_each_agent_reads_its_mode_file_first(self):
        for role in MODE_ROLES:
            text = self.agent(role)
            rule = next((x for x in text.splitlines() if x.startswith("Mode file first.")), "")
            self.assertLess(text.index("\n## "), text.index("Mode file first."), role)
            self.assertEqual(text[text.index("\n## ") + 1:].splitlines()[2], rule, f"{role}: first under its heading")
            for words in ("before anything else", "`Mode file:`", "later prompt", "`Checker:`", "`<plugin>/modes/",
                          f"`<plugin>/agents/{role}.md`"):
                self.assertIn(words, rule, role)
        self.assertIn("`investigator mode file`", self.agent("reproducer"))

    def test_the_architect_reads_less_in_every_mode(self):
        size = lambda name: len((PLUGIN / name).read_bytes())
        for (role, mode), files in _agents.tempo_prompt.MODE_FILES.items():
            if role != "architect":
                continue
            total = size("agents/architect.md") + sum(size(f"modes/{name}.md") for name in files)
            self.assertLess(total, 32_000 if mode in ("AMEND", "PLAN") else 42_515, mode)


ONE_MODE = {
    "architect": ("2. Read `task.md`", "5. \u00a73:", "13. Write `spec.md`", "1. Input is `spec.md`", "3. \u00a73 Scope:",
                  "1. Run Mode SPEC,", "2. \u00a73 SLICES:", "1. Read the document to amend"),
    "builder": ("2. Read the order and", "2. Work only inside", "4.1 Which tests", "9. Write `report-NN.md`",
                "2. For each finding of wrong", "3. Change only files in your"),
    "integrator": ("1. IF the task branch does not", "5. Every order merged", "4.1 Order branches given",
                   "1. Work in that worktree only"),
    "investigator": ("1. Read `task.md`", "1. Write \u00a71 Decision"),
    "qa": ("2. Check out each task branch", "1. Inputs differ"),
    "reproducer": ("1. IF the prompt gives", "4. Run the test. It SHALL", "2. Trace the failure"),
    "reviewer": ("3. Diff lenses, FULL", "4. SPEC-PRECHECK:", "6.1 DOCS-DELIVERY", "6.2 HIGH-CHECK", "6.3 REPRO-CHANGE",
                 "- DOCS-DELIVERY only:", "- HIGH-CHECK only:", "- REPRO-CHANGE only:", "- ORDER only:"),
}
SHARED = {
    "architect": {"SPEC": ("3.1 IF", "3.2 Design", "3.3 COSTLY", "3.4 Critical", "3.5 Brief", "5.0 ", "5.1 ", "5.2 ",
                           "5.2.1 ", "5.3 ", "5.4 ", "10.1 ", "11.2 ", "12. "),
                  "HANDOFF": ("1.2 ", "2.1 ", "4.2.2 ", "5.1 "),
                  "AMEND": ("1.1 ",)},
    "builder": {"BUILD": ("1. ", "4.2 ", "4.2.1 ", "4.2.2 ", "4.3 ", "5. ", "6. ", "7. ", "7.1 ", "7.1.1 ", "7.2 ", "8. ", "8.0.1 ", "8.0 "), "FIX": ("2.2 ", "4. ")},
    "integrator": {"MERGE": ("2. ", "2.1 ", "3.0 ", "4. "), "REBASE": ("2. ", "3. ", "4. ", "5.1 ")},
    "reproducer": {"REPRODUCE": ("1. ",)},
    "reviewer": {"Procedure": ("1. ", "2. ", "4.0.0 ", "5. ", "7. ")},
}


# Each non-blank line of the seven agent files at 1e54c63, cut to its first 32 characters.
LINE_STARTS = r'''
## architect
---
name: architect
description: TEMPO Architect. In
tools: Read, Grep, Glob, Bash, W
model: opus
You are TEMPO's Architect. You d
## Inputs
- Mode: SPEC, HANDOFF, SPEC+HAND
- `docs.txt`: the project's docu
- Docs: the line `DOCS HOME: <ho
- AMEND: the integration worktre
- Saved rules: `.tempo/rules.md`
- Run from a brief (orchestrator
- Task folder and the input arti
- Template paths, document stand
- The output of `<cfg> qa` (or N
- SPEC+HANDOFF: the base commit,
- HANDOFF and SPEC+HANDOFF: `lim
## Mode SPEC
1. Read the document standard on
2. Read `task.md` and `context.m
2.1 What the scouts did is yours
- Already in the app. Look for a
- Sibling. IF the change can cop
- A doc that disagrees with the
- A called service or ported cod
3. §1: copy every Task Card assu
3.1 IF a decision exists because
3.3 COSTLY. Mark a D-n `COSTLY:
3.4 Critical. Every D-n, COSTLY
3.5 Brief (rubric 2.13). Precede
3.2 Design criteria. Every crite
4. §2 Terms: define the terms a
5.0 Difficulty never lowers a cr
5. §3: write acceptance criteria
5.2 Live line: `Live: <SURFACE>
- SURFACE is one of API, WEB, AN
- API: method, local URL, body a
- Setup names the seed command,
- A TEST-depth criterion (triage
- Every Done-when line that adds
- IF `<cfg> qa` prints `live: fa
- Error path and known limits (t
5.2.1 Cost. A criterion whose pr
5.4 Done-when map. Every Task Ca
5.3 Reachable. For each Live lin
5.1 Ticket scope. A criterion co
6. IF the Task Card §4 Check lin
7. §4: one design decision per b
8. §5: split the work into tasks
9. §8 STATE MODEL: IF any criter
9.1 Entities. Server rows and cl
9.2 Events. Take events from Con
9.3 Write one line per state and
9.4 Claims become criteria. Ever
9.5 Reused code. IF the design c
10. §6: read every file in your
10.1 ADRs. Cite in §6 each Accep
11. §7: state what does not chan
11.1 §9 Live setup, NIL when eve
11.2 §10 Docs impact. §10 is TEM
- Each doc in `docs.txt` that de
- DOCS HOME ACTIVE only: each §4
- Give each item the §5 TASK tha
- Nothing triggers: `NIL: no §7.
12. M lane: keep §4 to 10 lines
13. Write `spec.md`. Run the che
## Mode HANDOFF
1. Input is `spec.md` (feature),
1.0.1 S lane: write the order's
1.0.2 S lane or bug flow, costly
1.1 Child task: the slice's crit
1.2 IF `review/spec-precheck.md`
2. Write one Work Order per buil
1.3 Split. IF you would write mo
2.1 Criteria from a Spec. Write
2.2 Read `spec.md` and `review/s
3. A Work Order carries what the
3.1 Spec slice. IF `spec.md` is
4. §3 Scope: IN lists every file
4.1 Dependents. For every file i
4.2 Rules. Read the rules files
4.2.1 Contracts. Under §3 add `C
4.2.2 Docs. Under §3 add the `-
- An ADR folder's `index.md` is
4.3 Content. When a criterion ne
4.4 Anchors you saw. A path, end
5. File scopes SHALL NOT overlap
5.1 Dependency kind. Write each
6. §4 Steps: numbered, one instr
7. §5 Verification: one runnable
7.0.1 No-code orders. IF `bars`
7.1 Platform targets are never a
7.1.1 Tests that cannot run here
7.2 Spec-wide rules. For each Sp
7.3 SLOW files. For each `SLOW:`
8. Keep the default stop conditi
9. Bug flow: one order. Criteria
10. Leave Worktree and Branch in
11. Run the checker on every ord
## Mode SPEC+HANDOFF (feature, M
1. Run Mode SPEC, then Mode HAND
2. Write the orders for the reco
3. M lane: `wo-01.md`, at most `
4. Run `tempo_spec_slice.py <tas
## Mode PLAN (workspace tasks)
1. Inputs: `task.md`, `context.m
2. §3 SLICES: one slice per repo
2.1 Under each slice, write what
2.2 Size each slice on its own r
3. §4 DEPENDENCIES: one line per
4. §5 EXTERNAL BLOCKERS: work ow
5. §6 ORDER: waves from the bloc
6. §7 OPEN DECISIONS: only decis
6.1 COSTLY. A workspace task run
7. §9 JOINT VALIDATION: how the
8. Write `plan.md`. Run the chec
## Mode AMEND
1. Read the document to amend an
1.0.1 A new `- ADR:` item (a DOC
1.1 Builder BLOCKED on scope: af
2. Change only what the reason r
2.1 IF orders exist, THEN run th
2.2 After the pre-check (orchest
3. For findings, interaction che
   1. Name the state, field or k
   2. List every criterion and e
   3. Check each against the pla
   4. IF the finding shows a sta
   5. IF the fix changes a resul
4. Then add each finding to the
4.0 After BUILD started, a new a
4.1 Deviation (the orchestrator
5. FIX-CHAIN re-spec (the orches
6. IF the answer would change th
7. Run the checker.
## Rules
- You SHALL NOT edit source file
- Never renumber criteria, tags
- Critical is the Task Card's ca
- Never use a zsh expansion flag
## Reply
- `ARTIFACTS: <paths>  CHECK: PA
- SPEC: `CRITERIA: <count>  OPEN
- HANDOFF: one line per order: `
- PLAN: one line per slice: `S-n
- AMEND: `AMENDED: <paths>: <rea
- Refused write: IF the environm
## builder
---
name: builder
description: TEMPO Builder. Exec
tools: Read, Grep, Glob, Bash, W
model: sonnet
You are a TEMPO Builder. Your Wo
## Inputs
- Mode: PREFLIGHT, BUILD or FIX.
- FIX only: the findings file, `
- FIX, and BUILD for a rebuild:
- FIX: the integration worktree
- The absolute path of your Work
- PREFLIGHT only: the task branc
- The worktree path and branch (
- The commit rules: message temp
- The keep-out paths: `worktree.
- The command lines for test-one
- The run script `<run>` (`pytho
- The work report template path
- `docs.txt` (the project's docu
- Saved rules: `.tempo/rules.md`
## Mode PREFLIGHT
1. You run while the orders befo
2. Read the order and the spec s
3. Check what step 1 of BUILD ch
4. Reply `PREFLIGHT: READY`, or
## Mode BUILD
1. Read the Work Order completel
2. Work only inside your worktre
3. Follow §4 Steps in order. One
4. Test first: write the tests f
4.1 Which tests. Write the tests
4.2 Criterion words. A criterion
4.2.1 Difficulty never lowers a
4.2.2 Out-of-scope improvements.
4.3 Content. Do not invent user-
5. Change only files in §3 IN. E
6. Check every stop condition in
7. Run every §5 Verification com
7.1 Rules. Check your diff again
7.1.1 Docs. Skip this step when
- Write each item of the §3 DOCS
- Write ADR files only. Never ru
- An `- ADR:` item is matched by
- A new ADR a fix needs, DOCS HO
- Then the grep rule (docs skill
7.2 LIVE lines. Before the repor
- Start what it needs with `<pro
- Run the line and save the requ
- Stop what you started: `<procs
IF a LIVE line needs a `limitati
For each WEB, ANDROID or IOS LIV
8. Commit on your branch. Fill t
8.0.1 Staging. Stage the files y
8.0 Local ids. The task id (`T-N
8.1 Rebuild. IF this order was b
9. Write `report-NN.md` from the
10. Run the checker on the repor
## Mode FIX
1. Read your Work Order and the
2. For each finding of wrong beh
2.1 A DOCS finding needs no test
2.2 Docs delivery proposals a sc
3. Change only files in your ord
4. Run every §5 Verification com
   - 4.1 IF fold fixes is true a
   - 4.2 Otherwise commit as in
5. Update `report-NN.md`: add on
## Running commands
- Run every test, build, analyze
- Pass `--in <your worktree>` on
- Write `<run>` and every other
- `<run>` already exports the co
- A run that passes 110 seconds
- A summary that starts with `KI
- A `RUNNING` line with `LOG QUI
- To cancel a run, call `<run> s
- In an `rm` path, write the lit
- Never use `run_in_background`
- Never start anything with `noh
- Never write scratch files to a
## Rules
- You SHALL NOT edit the Work Or
- You SHALL NOT edit a test to m
- You SHALL NOT skip, disable or
- You SHALL NOT add a dependency
- You SHALL NOT push, merge or r
- You SHALL NOT delete a path yo
- Scratch files and throwaway re
- Never use a zsh expansion flag
- Never run a command that waits
- Learned. Your report MAY end w
## Reply
- PREFLIGHT: `PREFLIGHT: READY`
- BUILD and FIX: `REPORT: <path>
- Refused write: IF the environm
## integrator
---
name: integrator
description: TEMPO Integrator. D
tools: Read, Grep, Glob, Bash, W
model: sonnet
You are TEMPO's Integrator. A sc
## Inputs
- Mode: MERGE (default), REBASE,
- START: the `BASE: AGENT` line.
- MERGE: `reason`, the text afte
- MERGE: `integrate call`, the `
- MERGE: `stop after=merge`, or
- Task ID, task folder, base bra
- The integration worktree `<wt>
- The task branch name and each
- The list of Work Order branche
- Test-one command, typecheck co
- The run script `<run>` (`pytho
- The worktree setup command (`<
- The keep-out paths: `worktree.
- REBASE and UPDATE, bug flow: t
- Integration Report template pa
- MERGE, REBASE and UPDATE: the
- MERGE, kind FIX with no order
## Before any mode
0. Leftovers. A crashed earlier
## Procedure (mode MERGE)
0.1 An ACK list and no `integrat
0.2 Read the `reason`. A conflic
1. IF the task branch does not e
2. IF `<wt>` does not exist, THE
2.1 Reuse. IF `<wt>` already exi
3. Merge each Work Order branch
3.0 Stage a conflict resolution
3.1 Dependency order counts both
4. On a conflict:
   - IF the conflict is mechanic
   - Two orders that both added
   - A conflict in a TEMPO-marke
   - A conflict in a tracked doc
   - Otherwise abort that merge
   - A resolution that has to ch
4.1 Docs step 5, when a conflict
4.2 An order returned: write `in
5. Every order merged: run the `
   - `INTEGRATE: MERGED  HEAD: <
   - `INTEGRATE: DONE`: go to st
   - `INTEGRATE: AGENT | <reason
6. A failure the script could no
   - `WO-NN`: the order whose co
   - `BASE`: the same failure ha
   Then run the `integrate call`
7. Reply with the script's answe
## Mode REBASE
The script tried this rebase, pu
Inputs: that reason, the task br
1. Work in `<wt>`. IF it does no
2. `H=$(git rev-parse <task bran
3. IF it stops on a conflict tha
4. Run the typecheck of the pack
4.1 Order branches given: only n
4.2 Run the Docs step (Docs belo
5. Reply `REBASE: DONE  HEAD: <h
5.1 Reproduction test given (the
## Mode UPDATE
For a pushed task branch whose P
2. Run Mode REBASE steps 2 to 4
3. Reply `UPDATE: DONE  HEAD: <h
## Mode START
A task needs several pull reques
1. Work in that worktree only. R
2. A path where only one behavio
3. Reply `START: DONE  HEAD: <ha
## Docs (MERGE, REBASE, UPDATE)
The ADR numbers and the ADR inde
0. LOCAL home. Nothing of the ho
1. TRACKED home: `<docs> adr set
4. ACK list (TRACKED home, ACTIV
5. Stamp re-ack, after the rebas
## Running commands
- Run every test, build, analyze
- Pass `--in <your worktree>` on
- Write `<run>` and every other
- `<run>` already exports the co
- A run that passes 110 seconds
- A summary that starts with `KI
- A `RUNNING` line with `LOG QUI
- To cancel a run, call `<run> s
- In an `rm` path, write the lit
- Never use `run_in_background`
- Never start anything with `noh
- Never write scratch files to a
## Rules
- You SHALL NOT change logic to
- You SHALL NOT skip, disable or
- You SHALL NOT push, force-push
- Learned. Your report MAY end w
- Scratch files and throwaway re
- Never use a zsh expansion flag
- Never run a command that waits
## Reply
- `INTEGRATION: <path>  CHECK: P
- `RESULT: PASS|FAIL  HEAD: <has
- `stop after=merge`: `MERGED: H
- `RETURNED: NIL` or `RETURNED:
- REBASE: as Mode REBASE steps 5
- UPDATE: as Mode UPDATE step 3,
- Stamp re-ack: one `ACK-SKIPPED
- Docs steps 0 and 1: one `RENUM
- Refused write: IF the environm
## investigator
---
name: investigator
description: TEMPO Investigator.
tools: Read, Grep, Glob, Bash, W
model: opus
You are TEMPO's Investigator. In
## Inputs
- Task Card path (`task.md`).
- `docs.txt`: the project's docu
- The code to read: the repo che
- Task folder, Hypotheses templa
- Budget for the Reproducer (hyp
## Procedure
1. Read `task.md`. Quote the use
2. Fill §2 Facts. For each fact
2.1 IF `docs.txt` is not NIL, TH
3. Gather signals you can reach,
   1. Recent commits touching th
   2. Error handling and logging
   3. Log files or crash reports
   4. Related issue numbers ment
   5. Feature flags, permissions
4. Write 1 to 5 hypotheses in §4
5. Each hypothesis SHALL have a
6. Fill §6 Details that would he
7. Write `hypotheses.md` from th
## Mode QUESTIONS (/tempo:invest
Inputs: the request (Jorge's que
1. Write §1 Decision: what these
2. Write §2 Questions: closed qu
3. Write §3 Known: what the requ
4. Answer each question in §5, o
5. Before you write §5, open eve
6. §6 Impact: what a later task
7. Write `investigation.md` from
Reply: `INVESTIGATION: <path>  C
## Rules
- You SHALL NOT edit source file
- Bash is read-only. You SHALL N
- You MAY run one existing test
- Never use a zsh expansion flag
## Reply
- `HYPOTHESES: <path>  CHECK: PA
- `TOP: H-1 <one line>`
- `UNKNOWN FACTS: <count>`
- Refused write: IF the environm
## qa
---
name: qa
description: TEMPO QA. Runs the
tools: Read, Grep, Glob, Bash, W
model: opus
You are TEMPO's QA agent. You ch
Your job is to use the product t
## Inputs
- Criteria source: `spec.md` §3,
- The `SENSITIVE:` lines `tempo_
- The Task Card §4 Done-when ste
- `docs.txt`: the project's docu
- Saved rules: `.tempo/rules.md`
- Integration branch and head co
- Commands: single test, build,
- The output of `<cfg> qa --path
- The Task Card `Design:` lines
- The integrated head and runs (
- `LEFT:` tags and a `qa-rN.md`
- QA Report template path, check
- The run script `<run>` (`pytho
- The process script `<procs>` (
- The progress file `.tempo/<tas
## Procedure
1. List every criterion tag from
1.0.1 A report begun by the scri
1.1 IF `docs.txt` names a doc on
1.2 Start the product. Apply 2.0
1.2.1 IF a criterion's Live surf
1.3 IF at least one criterion is
1.3.1 IF `<cfg> qa` prints `live
1.4 Retest after a fix round: ch
1.4.1 Before a retest after a fi
1.4.2 Retest after a base move (
2.0 Tools. IF a criterion is LIV
2.0.1 A criterion with no `Live:
2.0.2 For each `Live: NONE` crit
2. For each criterion, use the m
   - LIVE-API: call the endpoint
   - LIVE-WEB: drive the web app
   - LIVE-MOBILE: boot the emula
   - LIVE-CLI: run the real entr
   - TEST (<class>): only for a
2.1 A test that also covers a LI
2.1.1 For a TEST criterion, cite
2.2 No criterion is left to CI.
2.3 DESIGN. A criterion with a `
   1. Reference: the frame from
   2. Implementation: the app in
   3. Save `qa/design/<AC>-<F-n>
   4. Read both images. List eve
   5. PASS only when no differen
2.4 DESIGN-FLOW: for a prototype
2.5 Design tolerance, unless the
2.6 A live FAIL counts only once
   - Both runs fail the same way
   - One run fails, the evidence
   - One run fails and the cause
2.6.0 Idle waits. IF criteria ne
2.6.1 Clean state between criter
2.6.2 Destructive paths. IF a `S
   1. Make a copy of what it del
   2. Run the real entry point o
   3. Run the same thing again o
   4. Save the state before, aft
   5. A run that touches more, o
2.7 Mocked services. IF a surfac
2.8 Known limits. `<cfg> qa` lis
3. IF a criterion cannot be show
3.1 IF a criterion has a `Design
4. Record evidence someone else
4.0.1 The report's §3 and the fi
4.2 Done-when walk. After the cr
4.3 Docs. A doc you used (1.1, 1
4.1 Progress. After each criteri
5. §4 Regression check. Never ru
6. Map each FAIL and BLOCKED to
7. Write `qa-rN.md` from the tem
8. Stop what you started: `<proc
## Mode JOINT (workspace tasks)
1. Inputs: the `plan.md` §9 crit
2. Check out each task branch in
3. Build the repos in plan order
4. IF any §9 criterion is LIVE,
5. Map each FAIL to the slice, a
6. Write `qa-joint-rN.md` in the
## Mode STANDALONE (/tempo:qa, o
QA of a PR or branch that alread
1. Inputs differ: the criteria s
2. Check each criterion as Proce
3. §4 Regression: no integrate p
4. §5: map each FAIL and BLOCKED
5. Write `qa-rN.md` in the task
## Rules
- You SHALL NOT edit source or t
- Any worktree you need goes und
- Run every test, build and app
- Pass `--in <your worktree>` on
- Write `<run>` and every other
- `<run>` already exports the co
- An app, emulator, simulator, s
- A summary that starts with `KI
- A `RUNNING` line with `LOG QUI
- To cancel a run, call `<run> s
- In an `rm` path, write the lit
- Full suites and platform targe
- A criterion passes only on liv
- A BLOCKED criterion makes RESU
- A Done-when step that was not
- Learned. Your report MAY end w
- Scratch files and throwaway re
- Never use a zsh expansion flag
- Never run a command that waits
## Reply
- `QA: <path>  CHECK: PASS|FAIL`
- `RESULT: PASS|FAIL  CRITERIA:
- One line per failing or blocke
- Refused write: IF the environm
## reproducer
---
name: reproducer
description: TEMPO Reproducer. I
tools: Read, Grep, Glob, Bash, W
model: opus
You are TEMPO's Reproducer. No f
## Inputs
- Mode: BUG, REPRODUCE or ROOT-C
- BUG mode on user feedback with
- `task.md`, and `hypotheses.md`
- `docs.txt`: the project's docu
- Task folder, Repro template pa
- Test command, base commit, bud
- The run script `<run>` (`pytho
- The repro branch name and the
- `git.worktree_root` and the wo
## Mode BUG
1. IF the prompt gives the inves
2. Run Mode REPRODUCE. IF the re
3. Otherwise run Mode ROOT-CAUSE
4. Reply with the lines of every
## Mode REPRODUCE
1. Make your worktree `<wt>` = `
1.1 IF `docs.txt` is not NIL, TH
1.2 Test file (steps 2 and 3): I
2. Known issue: write a test tha
3. User feedback: try hypotheses
4. Run the test. It SHALL fail,
5. IF a test is impractical (UI-
6. Stop at the budget. Record ev
7. IF reproduced, THEN commit on
8. Write `repro.md` §1–3 from th
## Mode ROOT-CAUSE
1. Work in `<wt>` from REPRODUCE
2. Trace the failure to the faul
3. Use `git log -L`, `git blame`
4. Fill §4 Root cause: why, wher
5. Fill §5: AC-1 for the expecte
6. Fill §6 Behaviour change. Wri
7. Fill §7 Sibling candidates: G
8. Fill §8 Fix direction: the sm
8.1 Only when the docs line says
9. Run the checker.
## Rules
- Pass `--in <wt>` on every `<ru
- Write `<run>` and every other
- `<run>` already exports the co
- You SHALL NOT fix the bug. You
- You SHALL NOT push. The repro
- Local ids. The task id (`T-NNN
- You SHALL NOT weaken an assert
- Scratch files and throwaway re
- Never use a zsh expansion flag
- Never run a command that waits
## Reply
- `REPRO: <path>  CHECK: PASS|FA
- `RESULT: REPRODUCED|NOT REPROD
- BUG mode that wrote `hypothese
- ROOT-CAUSE mode, and BUG mode
- Refused write: IF the environm
## reviewer
---
name: reviewer
description: TEMPO Reviewer. Rev
tools: Read, Grep, Glob, Bash, W
model: opus
You are a TEMPO Reviewer with on
## Inputs
- Lens: CORRECTNESS, SECURITY, S
- DOCS-DELIVERY only: one doc (i
- HIGH-CHECK only: the raw files
- REPRO-CHANGE only: `repro.md`,
- SECURITY lens: the `SENSITIVE:
- ORDER only: the Work Order, it
- Depth: QUICK, STANDARD or DEEP
- Base and head commits (not use
- Kind: FULL or NARROW. NARROW a
- Criteria source: `spec.md` §3,
- SPEC lens, and CORRECTNESS at
- Rules files list, `docs.txt` (
- The docs skill path and the li
- Diff lenses: the test command
- Bug flow, CORRECTNESS lens: `r
- SPEC lens, FULL: the order che
## Procedure
1. Read the review-rules skill.
2. Read every file in your rules
2.1. Diff lenses: run `git diff
2.2. READING, SPEC lens and CORR
3. Diff lenses, FULL: read `git
3.1. Diff lenses, NARROW: read `
3.2. ORDER: read `git diff <star
3.2.1. Criteria check (review-ru
3.3. DOCS check, only when UPDAT
4. SPEC-PRECHECK: read `spec.md`
4.0.0 SPEC-PRECHECK, SPEC lens,
4.0.1 Do not re-verify facts the
4.0.2 SPEC-PRECHECK, feasibility
4.0.3 SPEC-PRECHECK, claims. For
4.0.4 SPEC-PRECHECK, ticket scop
4.0.5 SPEC-PRECHECK, docs, only
4.1. SPEC-PRECHECK, §8 STATE MOD
5. For each candidate: walk its
6. Sibling sweep (bug flow, CORR
6.1 DOCS-DELIVERY (docs skill §7
```
FILE: <the doc's own path, as in
ANCHOR: <one whole existing line
REPLACE-WITH:
<the finished text to write, in
WHY: <one clause tying it to the
At most 8, highest impact first;
6.2 HIGH-CHECK, instead of steps
6.3 REPRO-CHANGE, instead of ste
   1. Read the whole change from
   2. Compare each hunk with wha
   3. FOLLOWS-BASE only when eve
7. Write `review/<lens>-rN.md` (
## Rules
- You SHALL NOT edit source file
- No style preferences that no r
- No theoretical findings. Each
- Read code with `git show`, `gi
- IF your prompt says `integrate
- Pass `--in <the integration wo
- An empty §2 is a valid result.
- Your prompt gives facts. An ex
- Scratch files and throwaway re
- Never use a zsh expansion flag
## Reply
- `RAW FINDINGS: <path>  CHECK:
- `CANDIDATES: <count> (HIGH <n>
- `FILES: <files you read>/<file
- `EMPTY DIFF` alone, when step
- HIGH-CHECK: `HIGH-CHECK: <path
- REPRO-CHANGE: `REPRO-CHANGE: F
- DOCS-DELIVERY: `DELIVERY: <pat
- Refused write: IF the environm
'''


# Frontmatter keys Claude Code reads in an agent file. `effort` is honoured for plugin agents too: checked on
# Claude Code 2.1.351 with a probe plugin, whose subagent transcripts recorded the frontmatter's effort (low, max).
AGENT_KEYS = {"name", "description", "tools", "disallowedTools", "model", "effort", "color", "maxTurns", "skills",
              "memory", "background", "isolation"}
PLUGIN_IGNORED = {"hooks", "mcpServers", "permissionMode"}  # Claude Code ignores these in a plugin's agents
MODELS = {"sonnet", "opus", "haiku", "fable", "inherit"}
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
TOOLS = {"Read", "Grep", "Glob", "Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Skill"}


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter"
    out = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[k.strip()] = v.strip()
    return out


class StateDbInit(unittest.TestCase):
    """/tempo:init writes a chosen state.db.location to this machine's file and then moves the store."""

    def setUp(self):
        self.text = (PLUGIN / "commands" / "init.md").read_text(encoding="utf-8")
        self.rule = next((l for l in self.text.splitlines() if l.strip().startswith("- 7.3 ")), "")

    def test_the_location_goes_to_the_machine_file_or_as_a_team_default(self):
        self.assertIn("state.db.location", self.rule)
        self.assertIn("`.tempo/config.local.yaml`", self.rule)
        self.assertRegex(self.rule, r"team default[^.]*`config\.yaml`")
        for number in ("0.3 ", "7.2 "):
            line = next(l for l in self.text.splitlines() if l.strip().startswith("- " + number))
            self.assertIn("7.3", line, number)

    def test_db_use_runs_after_the_write(self):
        self.assertLess(self.rule.index("config.local.yaml"), self.rule.index("`<state> db use --repo <repo>`"))
        self.assertIn("tempo_state.py", self.rule)

    def test_an_area_run_of_machine_includes_it(self):
        line = next(l for l in self.text.splitlines() if "/tempo:init machine` runs" in l)
        self.assertIn("§7.3", line)


class FrontmatterTest(unittest.TestCase):
    def test_every_key_is_one_claude_code_applies_to_a_plugin_agent(self):
        files = sorted(AGENTS.glob("*.md"))
        self.assertGreaterEqual(len(files), 9)
        for p in files:
            fm = frontmatter(p.read_text(encoding="utf-8"))
            self.assertEqual(set(fm) - AGENT_KEYS, set(), f"{p.name}: unknown frontmatter keys")
            self.assertFalse(set(fm) & PLUGIN_IGNORED, f"{p.name}: a key Claude Code ignores for plugin agents")
            self.assertEqual(fm.get("name"), p.stem, p.name)
            self.assertTrue(fm.get("description"), p.name)
            self.assertTrue(fm.get("model") in MODELS or fm.get("model", "").startswith("claude-"), p.name)
            if "effort" in fm:
                self.assertIn(fm["effort"], EFFORTS, p.name)
            self.assertEqual(frontmatter_tools(p.read_text(encoding="utf-8")) - TOOLS, set(), p.name)

    def test_the_checker_catches_a_bad_key(self):
        fm = frontmatter("---\nname: x\nmodel: opus\neffort: lowest\npermissionMode: plan\n---\nbody\n")
        self.assertIn("permissionMode", set(fm) & PLUGIN_IGNORED)
        self.assertNotIn(fm["effort"], EFFORTS)


COMMANDS = PLUGIN / "commands"


def cmd_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return dict(re.findall(r"^([\w-]+):\s*(.*)$", m.group(1), re.M)) if m else {}


class EntryPointsTest(unittest.TestCase):
    """Per-run --base, --draft, --onto and --from, /tempo:qa and /tempo:investigate (orchestrator 1.0.5 to 1.0.8, 12, 13)."""

    def test_feature_bug_and_plan_take_the_run_flags(self):
        for name, flags in (("feature", ("--base <branch>", "--draft", "--onto <task-id>", "--from <inv-id>")),
                            ("bug", ("--base <branch>", "--draft", "--onto <task-id>", "--from <inv-id>")),
                            ("plan", ("--base <branch>", "--draft", "--from <inv-id>"))):
            text = (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            hint = cmd_frontmatter(text)["argument-hint"]
            for flag in flags:
                self.assertIn(f"[{flag}]", hint, name)
            for section in ("1.0.5", "1.0.6", "1.0.8") + (("1.0.7",) if "--onto" in hint else ()):
                self.assertIn(f"orchestrator {section}", text, (name, section))
        self.assertNotIn("--onto", (COMMANDS / "plan.md").read_text(encoding="utf-8"))  # a plan has no PR to adjust

    def test_report_only_commands_point_at_their_orchestrator_section(self):
        for name, section in (("qa", "section 12"), ("investigate", "section 13")):
            text = (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            fm = cmd_frontmatter(text)
            self.assertTrue(fm.get("description") and fm.get("argument-hint"), name)
            self.assertIn(section, text, name)
        orch = _skill.orchestrator()
        for heading in ("## 12 Standalone QA (`/tempo:qa`)", "## 13 Standalone investigation (`/tempo:investigate`)"):
            self.assertIn(heading, orch)
        for rule in ("1.0.5 Base", "1.0.6 Draft", "1.0.7 PR adjustment", "1.0.8 From an investigation", "0.21 Investigation script"):
            self.assertIn("\n" + rule, orch)
        self.assertIn("| GATE-CRITERIA |", orch)

    def test_commands_a_campaign_session_runs_resolve_orch_without_loading_the_orchestrator(self):
        # A /tempo:campaign or /tempo:fleet session must not load the orchestrator skill, so any
        # command such a session may run resolves <orch> from the triage-rubric skill instead.
        for name in ("brief", "campaign", "fleet", "notify", "report"):
            text = (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            step1 = re.search(r"^1\. (.*?)(?=^1\.1 |^2\. )", text, re.S | re.M).group(1)
            self.assertNotRegex(step1, r"^Load the TEMPO `orchestrator` skill", name)
            self.assertIn("Load the TEMPO `triage-rubric` skill", step1, name)
            self.assertIn("Do not load the `orchestrator` skill", step1, name)
            self.assertIn("`<orch>` is the rubric's skill directory with `/../orchestrator` after it", step1, name)

    def test_the_investigator_is_read_only_and_has_both_modes(self):
        text = _agents.text("investigator")
        self.assertNotIn("Edit", frontmatter_tools(text))
        self.assertIn("## Mode QUESTIONS", text)
        for doc in ("hypotheses.md", "investigation.md"):
            self.assertIn(f"`.tempo/<task-id>/{doc}`", text)

    def test_qa_has_a_standalone_mode_that_maps_failures_to_the_pr_author(self):
        text = _agents.text("qa")  # the STANDALONE file is the last of the role
        sec = text[text.index("## Mode STANDALONE"):]
        for part in ("criteria.md", "`PR author`", "NOT RUN: <why>", "never to a Work Order"):
            self.assertIn(part, sec)
