"""Tests for the agent files' shared rules: the refused-write fallback (document-standard §7,
orchestrator 5.2.3, issue #156) is stated by every agent that writes an artifact, in the same form
the orchestrator reads; and every frontmatter key is one Claude Code applies to a plugin agent.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import unittest
from pathlib import Path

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
        for folder in ("agents", "commands", "skills", "docs"):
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
        self.assertRegex((AGENTS / "architect.md").read_text(encoding="utf-8"), r"(?m)^## Mode SPEC\+HANDOFF ")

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
        self.reviewer = (root / "agents" / "reviewer.md").read_text(encoding="utf-8")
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
        found = [f"{p.relative_to(PLUGIN)}: {m.group(0)}" for folder in ("agents", "commands", "skills")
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
        for p in (AGENTS / "reviewer.md", template):
            self.assertIn("review-rules §3.6.5", p.read_text(encoding="utf-8"), p.name)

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
        text = (AGENTS / "reproducer.md").read_text(encoding="utf-8")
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
        text = (AGENTS / "investigator.md").read_text(encoding="utf-8")
        self.assertNotIn("Edit", frontmatter_tools(text))
        self.assertIn("## Mode QUESTIONS", text)
        for doc in ("hypotheses.md", "investigation.md"):
            self.assertIn(f"`.tempo/<task-id>/{doc}`", text)

    def test_qa_has_a_standalone_mode_that_maps_failures_to_the_pr_author(self):
        text = (AGENTS / "qa.md").read_text(encoding="utf-8")
        sec = text[text.index("## Mode STANDALONE"):text.index("## Rules")]
        for part in ("criteria.md", "`PR author`", "NOT RUN: <why>", "never to a Work Order"):
            self.assertIn(part, sec)
