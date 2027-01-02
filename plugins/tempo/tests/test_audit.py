"""Tests for tempo_audit.py: the whole audit by script. It passes a clean task and names every mismatch of another.

Run: python3 -m unittest discover -s <plugin>/tests -p test_audit.py -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_audit  # noqa: E402
import tempo_state  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
QA = """# QA Report: T-001 / R1
Inputs: spec.md, integration.md · Issued by: qa

## 1 Scope
- Branch: feat/x at {head} (tree abc)
- Criteria source: spec.md §3

## 2 Environment
- Stack started: NIL

## 3 Criteria results
- AC-1: PASS. Method: LIVE-API. Steps: curl. Observed: 200. Evidence: qa/AC-1.http.txt. Supporting: NIL
- AC-2: PASS. Method: TEST (guard). Steps: run. Observed: ok. Evidence: qa/AC-2.txt. Supporting: test_b

## 4 Regression check
- Integrate at {head}, bars NARROW: PASS. NIL

## 5 Failures returned to build
- NIL

## 6 Result
{result}

## 7 Docs
- NIL
"""
ORDER = """# Work Order: T-001 / WO-01

## 2 Criteria
- [AC-1] WHEN a, the system shall b. Test: t. Live: API /x · Do: GET
- [AC-2] WHEN c, the system shall d. Test: t. Live: {live2}

## 3 Scope
- DOCS: {docs}
- RULES: NIL
"""


class Audit(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.repo = Path(t.name).resolve() / "repo"
        self.d = self.repo / ".tempo" / "T-001"
        (self.d / "qa").mkdir(parents=True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.repo.parent / "cache"), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0",
                    "TEMPO_SUBAGENTS": str(self.repo.parent / "none")}
        state_seed.use(self, self.repo.parent / "cache")
        self.git("init", "-q", "-b", "main")
        self.base = self.commit("base", **{"app.py": "x = 1\n"})
        self.head = self.commit("change", **{"app.py": "x = 2\n"})
        self.state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "T", "--base-branch", "main", "--base-commit", self.base)
        self.state("set", "--lane", "S")
        for f in ("AC-1.http.txt", "AC-2.txt"):
            (self.d / "qa" / f).write_text("x\n")
        self.order()
        self.qa()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.test", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg, **files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git("add", "-A", "--", ":!.tempo")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def state(self, cmd, *args):
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_state.py"), cmd, str(self.d), *args], check=True,
                       capture_output=True, env=self.env)

    def order(self, live2="NONE (guard: a refusal)", docs="NIL"):
        (self.d / "wo-01.md").write_text(ORDER.format(live2=live2, docs=docs))

    def qa(self, result="PASS", head=None):
        (self.d / "qa-r1.md").write_text(QA.format(head=head or self.head, result=result))

    def audit(self, *extra, head=None):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_audit.py"), str(self.d), "--head", head or self.head,
                            "--base", self.base, *extra], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.stderr, "")
        lines = self.lines = r.stdout.strip().splitlines()
        self.assertEqual(r.returncode, {"AUDIT: PASS": 0, "AUDIT: FAIL": 3, "AUDIT: FORM": 4}[lines[-1]])
        return {x.split(":")[0].split()[-1]: x for x in lines}

    def reviewed(self):
        """Stand-in review evidence: the real check has its own tests (test_state.py ReviewAudit)."""
        real = SCRIPTS / "tempo_state.py"
        self.assertTrue(real.exists())
        for lens in ("correctness", "spec"):
            (self.d / "review").mkdir(exist_ok=True)
            (self.d / "review" / f"{lens}-r1.md").write_text(f"# Raw Findings: T-001 / {lens.upper()} / r1\n")
            self.state("agent", "start", f"a{lens}", "--label", f"reviewer-{lens}-r1", "--output", f".tempo/T-001/review/{lens}-r1.md")
        (self.d / "findings-r1.md").write_text(
            f"# Findings: T-001 / R1\nInputs: x · Issued by: tempo_findings.py\n\n## 1 Scope\n- Round kind: FULL\n- Lenses: CORRECTNESS, SPEC\n"
            f"- Diff: {self.base[:9]}..{self.head[:9]}\n\n## 2 Confirmed findings\n- NIL\n\n## 3 Dropped findings\n- NIL\n\n"
            "## 4 Sibling sweep\n- NIL\n\n## 5 Left open\n- NIL\n\n## 6 Result\n- PASS\n- Introduced findings: 0. Areas: NIL\n")

    ESC = ("# Escalation: T-001 / ESC-1\nRaised by: x · From: y\n\n## 1 Question\nWhich list order?\n\n## 2 Kind\n{kind}\nCritical: {mark}\n\n"
           "## 3 Context\n- x\n\n## 4 Options\n- (a) newest first: it sorts\n- (b) oldest first: it does not\n\n"
           "## 5 Recommendation\na, because users look for new ones.\n\n## 6 Answer\n{answer}\n")

    def esc(self, answer="b, 2026-12-01", kind="ASK", mark="NO"):
        (self.d / "esc-1.md").write_text(self.ESC.format(answer=answer, kind=kind, mark=mark))

    def decided(self, **more):
        s = tempo_state.read(self.d)
        s["decisions"] = [{"at": "2026-12-01 10:00", "kind": "ASK", "question": "Which list order?", "choice": "(a) newest first",
                           "why": "users look for new ones", "from": "esc-1.md", **more}]
        state_seed.seed_task(self.d.parent, self.d.name, s)

    def test_a_clean_task_passes_and_needs_no_agent(self):
        self.reviewed()
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")

    def test_a_missing_review_is_a_mismatch(self):
        out = self.audit()
        self.assertIn("FAIL | MISSING", out["6"])
        self.assertIn("MISMATCH: 6 | MISSING r1 correctness", out["MISMATCH"])
        self.assertIn("ASK (a review lens is missing)", out["AUTOPILOT"])

    def test_an_escalation_needs_its_answer(self):
        self.reviewed()
        self.esc()
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")
        self.esc("NIL")
        self.assertEqual(self.audit()["MISMATCH"], f"MISMATCH: 2 | its §6 Answer is empty | {self.d / 'esc-1.md'}")
        self.esc("Autopilot: accepted (a), 2026-12-01")
        self.assertIn("no decision records that", self.audit()["2"])

    def test_only_a_costly_stop_is_resumed_without_words(self):
        self.reviewed()
        self.esc("resumed without words, 2026-12-01")
        self.assertIn("FAIL | ASK was resumed without words", self.audit()["2"])
        self.esc("resumed without words, 2026-12-01", kind="COSTLY", mark="DATA")
        p = self.d / "wo-01.md"
        p.write_text(p.read_text().replace("\n## 3", "- Sort by date — instead of by name — if wrong: the order changes (COSTLY CONTRACT, taken without words)\n\n## 3"))
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")  # before the PR text is written
        (self.d / "pr.md").write_text("# PR Summary: T-001\n\n## 2 Assumptions\n- NIL\n\n## 5 Findings left open\n- NIL\n")
        out = self.audit()
        self.assertIn("lacks the assumption esc-1.md took: Sort by date", out["FORM"])
        self.assertEqual(out["AUDIT"], "AUDIT: FORM")

    def test_a_decision_is_judged_by_its_source(self):
        self.reviewed()
        self.esc("Autopilot: accepted (a), 2026-12-01")
        self.decided()
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")
        self.decided(choice="(b) oldest first")
        self.assertIn("D-1: it is not the recommendation of esc-1.md", self.audit()["MISMATCH"])
        self.assertIn("a mismatch other than an unreviewed file", self.audit()["AUTOPILOT"])
        self.esc("Autopilot: accepted (a), 2026-12-01", mark="DATA")
        self.decided()
        self.assertIn("D-1: only Jorge answers esc-1.md", self.audit()["MISMATCH"])
        self.decided(superseded={"at": "2026-12-02 10:00", "gate": "ok"})
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")

    def test_a_gate_decision_may_name_the_document_the_gate_approves(self):
        self.reviewed()
        (self.d / "spec.md").write_text("# Spec: T-001\n\n## 1 Assumptions and open decisions\n- D-1: Which list order? Options: (a) newest first (b) oldest first. "
                                        "Recommended: a, users look for new ones. Critical: NO\n")
        self.esc("Autopilot: accepted (a), 2026-12-01", kind="GATE-SPEC")
        self.decided(kind="GATE-SPEC", **{"from": "spec.md §1"})
        self.assertIn("CHECK 2: PASS", self.audit()["2"])
        self.decided(kind="ASK", **{"from": "spec.md §1"})
        self.assertIn("no decision records that", self.audit()["2"])

    def test_a_decision_written_by_hand_is_a_mismatch(self):
        self.reviewed()
        (self.d / "decisions.md").write_text("# Autopilot decisions: T-001\n\n## 1 Decisions\n- D-1 | now | ASK | x | Chose: y | Why: z\n")
        self.assertIn("D-1 is not in the task state", self.audit()["1"])

    def test_a_workspace_is_audited_per_child(self):
        self.reviewed()
        ws = self.repo.parent / "ws" / ".tempo" / "T-009"
        ws.mkdir(parents=True)
        s = {**tempo_state.read(self.d), "task": "T-009", "flow": "WORKSPACE"}
        state_seed.seed_task(ws.parent, ws.name, s)
        (ws / "plan.md").write_text("# Plan: T-009\n\n## 3 Slices\n### S-1\n- [AC-3] a slice's own. Live: API /y\n\n## 9 Joint checks\n- [AC-1] a. Live: API /x\n- [AC-2] b. Live: NONE (guard: x)\n")
        (ws / "qa").mkdir()
        for f in ("AC-1.http.txt", "AC-2.txt"):
            (ws / "qa" / f).write_text("x\n")
        (ws / "qa-joint-r1.md").write_text(QA.format(head=self.head, result="PASS").replace("- Branch:", "- repo: Branch:"))

        def audit(head):
            r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_audit.py"), str(ws), "--child", f"{self.d}={head}"], capture_output=True, text=True, env=self.env)
            return r.returncode, r.stdout
        self.assertEqual(audit(self.head)[0], 0, audit(self.head))
        code, out = audit(self.commit("later", **{"app.py": "x = 3\n"}))
        self.assertEqual(code, 3)
        self.assertIn("MISMATCH: 3 | code moved since QA saw", out)
        self.assertNotIn("AUTOPILOT", out)

    def older(self):
        s = tempo_state.read(self.d)
        s.pop("flow_rules")
        state_seed.seed_task(self.d.parent, self.d.name, s)

    def test_a_decision_from_before_the_critical_line_is_judged_without_it(self):
        self.reviewed()
        self.esc("Autopilot: accepted (a), 2026-12-01", kind="FIX-CHAIN")
        p = self.d / "esc-1.md"
        p.write_text(p.read_text().replace("Critical: NO\n", ""))
        self.decided(kind="FIX-CHAIN")
        self.assertIn("it has no `Critical:` line", self.audit()["MISMATCH"])
        self.older()
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")
        self.decided(kind="FIX-CHAIN", choice="(b) oldest first")
        self.assertIn("not the recommendation", self.audit()["MISMATCH"])
        p.write_text(p.read_text().replace("## 3 Context\n", "## 3 Context\n- NEEDS-JORGE\n"))
        self.decided(kind="FIX-CHAIN")
        self.assertIn("only Jorge answers esc-1.md", self.audit()["MISMATCH"])
        (self.d / "spec.md").write_text("# Spec: T-001\n\n## 1 Assumptions and open decisions\n- D-1: Which list order? Options: (a) newest first (b) oldest first. Recommended: a, users look for new ones.\n")
        self.decided(kind="GATE-SPEC", **{"from": "spec.md §1"})
        self.assertIn("CHECK 1: PASS", self.audit()["1"])

    def test_a_criterion_dropped_by_an_answer_is_not_owed(self):
        self.reviewed()
        p = self.d / "wo-01.md"
        p.write_text(p.read_text().replace("\n## 3", "- [AC-3] WHEN e, the system shall f. Test: t. Live: API /z\n\n## 3"))
        (self.d / "repro.md").write_text("# Repro\n\n## 5 Acceptance criteria\n- [AC-3] DROPPED (esc-1.md, 2026-12-01). Was: WHEN e, the system shall f.\n")
        self.esc("NIL", kind="LOOP-LIMIT")
        self.assertIn("no result for AC-3", self.audit()["3"])
        self.esc("c, 2026-12-01", kind="LOOP-LIMIT")
        self.assertIn("CHECK 3: PASS", self.audit()["3"])

    def high(self, name="findings-r1.md", folder=None):
        """A findings file with one open HIGH, from the clean one of round 1."""
        text = (self.d / "findings-r1.md").read_text()
        f = (folder or self.d) / name
        f.write_text(text.replace("## 2 Confirmed findings\n- NIL", "## 2 Confirmed findings\n### F-1: HIGH \u00b7 `app.py:1`\n- Problem: x").replace("- PASS", "- FAIL"))
        return f

    def test_an_open_high_finding_needs_jorges_answer(self):
        self.reviewed()
        clean = (self.d / "findings-r1.md").read_text()
        self.high()
        out = self.audit()
        self.assertIn("MISMATCH: 6 | F-1 of findings-r1.md is HIGH and open", out["MISMATCH"])
        self.assertIn("ASK | a HIGH finding is open", out["AUTOPILOT"])
        self.esc("a, open it, 2026-12-01", kind="GATE-PR", mark="HIGH")
        self.assertEqual(self.audit()["AUDIT"], "AUDIT: PASS")
        self.esc("b, 2026-12-01", kind="GATE-PR", mark="HIGH")
        self.assertIn("FAIL", self.audit()["6"])  # he asked for another round
        for line, want in (("F-1 of findings-r1.md, HIGH (Jorge's answer, 2026-12-01)", "PASS"), ("F-1 of findings-qa-1.md, HIGH (Jorge's answer, 2026-12-01)", "FAIL"),
                           ("F-1 of findings-r1.md (Jorge's answer, esc-1.md)", "FAIL"), ("F-1 of findings-r1.md (Jorge's answer, esc-9.md)", "FAIL")):
            (self.d / "pr.md").write_text(f"# PR Summary: T-001\n\n## 5 Findings left open\n- {line}\n")
            with self.subTest(line):
                self.assertIn(f"CHECK 6: {want}", self.audit()["6"])
        (self.d / "pr.md").unlink()
        self.state("decide", "--accept-audit", "6", "--hash", self.head, "--gate", "ship it")
        self.assertIn("CHECK 6: PASS", self.audit()["6"])
        s = tempo_state.read(self.d)
        s.pop("audit_accepts")
        state_seed.seed_task(self.d.parent, self.d.name, s)
        for name, fixes, want in (("findings-qa-1.md", "", 1), ("findings-ci-1-review.md", "", 1), ("findings-qa-0.md", "- Fixes: findings-r1.md\n", 0), ("findings-r2.md", "", 0)):
            (self.d / name).write_text(clean.replace("\n## 2 ", f"{fixes}\n## 2 ", 1))  # only a round that read the fix shows that it is gone
            with self.subTest(name):
                self.assertEqual("F-1 of findings-r1.md is HIGH and open" in self.audit()["6"], bool(want))
            (self.d / name).unlink()
        self.older()
        self.assertIn("CHECK 6: PASS", self.audit()["6"])

    def test_a_high_that_the_round_on_its_fix_found_again_stays_open(self):
        self.reviewed()
        clean = (self.d / "findings-r1.md").read_text()
        r1 = self.high()
        again = self.d / "findings-qa-0.md"
        again.write_text(r1.read_text().replace("\n## 2 ", "- Fixes: findings-r1.md\n\n## 2 ", 1))
        later = self.d / "findings-qa-1.md"
        later.write_text(clean)
        for n, p in enumerate((r1, again, later)):
            os.utime(p, (1_800_000_000 + n, 1_800_000_000 + n))
        self.assertIn("F-1 of findings-qa-0.md is HIGH and open", self.audit()["6"])
        r1.write_text(clean)
        for name, fixes, want in (("findings-qa-2.md", "", True), ("findings-qa-2.md", "- Fixes: findings-qa-0.md\n", False)):
            p = self.d / name  # a HIGH of a QA or CI round, too, stays open until the round that read its fix
            p.write_text(clean.replace("\n## 2 ", f"{fixes}\n## 2 ", 1))
            again.write_text(again.read_text().replace("- Fixes: findings-r1.md\n", ""))
            for n, q in enumerate((r1, again, later, p)):
                os.utime(q, (1_800_000_000 + n, 1_800_000_000 + n))
            with self.subTest(fixes):
                self.assertEqual("F-1 of findings-qa-0.md is HIGH and open" in self.audit()["6"], want)

    def test_only_a_plain_yes_to_option_a_ships_a_high_finding(self):
        def picked(answer, best="a, because it is small"):
            return tempo_audit.pick(self.ESC.format(answer=answer, kind="GATE-PR", mark="HIGH").replace(self.ESC.split("## 5 Recommendation\n")[1].split("\n")[0], best + '. Reply "yes" to accept.'))
        for answer in ("a 2026-12-29", "a\n2026-12-29", "a - open it", "a (open the PR), 2026-12-29", "**a**, 2026-12-29", '"a", 2026-12-29', "Option a", "option (a)", "Answer: (a)", "yes, 2026-12-29", "Yes", "(a), Jorge via /tempo:resume, 2026-12-29", "a, 2026-12-29 10:32 -0300", "(a), 29 Dec 2026", "a, 29/12/2026", "a (esc-1)", "Jorge: a", "2026-12-28: a",
                       'Jorge, 2026-12-24, in the question dialog: "Open the PR (Recommended)", option (a)', '"/tempo:resume T-020 a", 2026-12-21: (a)'):
            self.assertEqual(picked(answer), "a", answer)
        for answer in ("yes, b", "yes, but fix it first", "a, b", "a fix first", "No, fix it first", "stop here", "Autopilot: accepted (a), 2026-12-29", "a, session pick, 2026-12-29", "(b)", "(a) once F-2 is fixed", "(a) after F-2 is fixed", "a, when F-2 is fixed",
                       "(a) provided F-2 is gone", "yes, after another review", "yes, fixing F-1 beforehand", "a?", "open the PR", "NIL"):
            self.assertNotEqual(picked(answer), "a", answer)
        self.assertEqual(picked("yes, 2026-12-29", best="b, because one round can fix it"), "b")

    def test_a_slices_open_high_finding_stops_the_parents_pr(self):
        self.reviewed()
        s = tempo_state.read(self.d)
        state_seed.seed_task(self.d.parent, self.d.name + "-s1", {**s, "task": self.d.name + "-s1", "parent": self.d.name})
        part = self.d.parent / (self.d.name + "-s1")
        part.mkdir(exist_ok=True)
        self.high(folder=part)
        self.assertIn(f"F-1 of {part.name}/findings-r1.md is HIGH and open", self.audit()["6"])
        for where, want in (("findings-r1.md", "FAIL"), (f"{part.name}/findings-r1.md", "PASS")):
            (self.d / "spec.md").write_text(f"# Spec\n\n## 1 Goal\n- F-1 of {where}, HIGH (Jorge's answer, 2026-12-01)\n")
            self.assertEqual("is HIGH and open" in self.audit()["6"], want == "FAIL", where)

    def test_autopilot_accepts_a_base_line_beside_the_tasks_only_with_a_green_integrate_on_that_head(self):
        self.base = self.commit("base", **{"app.py": "one = 1\n"})
        self.git("checkout", "-q", "-b", "task")
        self.head = self.commit("change", **{"app.py": "one = 1\ntask = 1\n"})
        self.reviewed()
        self.git("checkout", "-q", "main")
        self.base = self.commit("base moved", **{"app.py": "one = 1\nbase = 1\n"})
        self.git("checkout", "-q", "-B", "task", "main")
        self.head = self.commit("change", **{"app.py": "one = 1\ntask = 1\nbase = 1\n"})
        self.state("set", "--base-commit", self.base)
        self.qa()
        out = self.audit()
        self.assertIn("UNREVIEWED ADDS-ONLY", out["MISMATCH"])
        self.assertEqual(out["AUTOPILOT"], "AUTOPILOT: ASK | no integration report")
        report = "# Integration Report: T-001\n\n## 4 Verification\n- `t`: exit 0, run 1, TREE {} clean AT /x\n\n## 5 Result\nPASS\n"
        (self.d / "integration.md").write_text(report.format(self.base))
        self.assertIn("not at this head", self.audit()["AUTOPILOT"])
        (self.d / "integration.md").write_text(report.format(self.head))
        self.assertIn("AUTOPILOT: ACCEPT-6", self.lines if self.audit() else [])
        self.head = self.commit("rewrite", **{"app.py": "one = 2\n"})
        self.qa()
        self.assertIn("not ADDS-ONLY or BOOKKEEPING", self.audit()["AUTOPILOT"])

    def test_qa_that_did_not_pass_or_saw_other_code_is_a_mismatch(self):
        self.qa(result="FAIL")
        self.assertIn("FAIL |", self.audit()["3"])
        self.qa(head=self.base)
        self.assertIn("FAIL | code moved since QA saw", self.audit()["3"])

    def test_a_report_that_only_reads_badly_is_a_form_fault(self):
        self.reviewed()
        p = self.d / "qa-r1.md"
        p.write_text(p.read_text() + "\n## 9 Extra\n- x\n")
        out = self.audit()
        self.assertEqual(out["AUDIT"], "AUDIT: FORM")
        self.assertIn(f"FORM: {p} | SECTION", out["FORM"])

    def test_a_recorded_base_update_keeps_the_qa_pass(self):
        self.qa(head=self.base)
        (self.d / "stamp-moves.txt").write_text(f"{self.base} {self.head}\n")
        self.assertIn("PASS | qa-r1.md PASS, and only base updates", self.audit()["3"])

    def test_qa_miss_gives_why_check_3_does_not_pass(self):
        self.assertIsNone(tempo_audit.qa_miss(self.d, self.repo, self.head))
        self.assertIn("code moved since", tempo_audit.qa_miss(self.d, self.repo, self.base))
        self.assertIn("git rev-parse", tempo_audit.qa_miss(self.d, self.repo, "nothing"))
        self.qa(result="FAIL")
        self.assertIn("Result is not PASS", tempo_audit.qa_miss(self.d, self.repo, self.head))
        (self.d / "qa-r1.md").write_bytes(b"\xff\xfe\x00")
        self.assertIn("could not run", tempo_audit.qa_miss(self.d, self.repo, self.head))

    def test_a_task_of_flow_rules_3_is_held_to_the_rules_of_2(self):
        self.assertEqual(tempo_state.read(self.d)["flow_rules"], 3)
        self.assertFalse(tempo_audit.older(tempo_state.read(self.d)))
        self.assertTrue(tempo_audit.older({"flow_rules": 1}))

    def test_a_criterion_with_no_result_is_a_mismatch(self):
        p = self.d / "wo-01.md"
        p.write_text(p.read_text().replace("\n## 3", "- [AC-3] WHEN e, the system shall f. Test: t. Live: API /z\n\n## 3"))
        self.assertIn("no result for AC-3", self.audit()["3"])

    def test_a_planned_adr_on_a_nested_line_is_checked(self):
        self.order(docs="\n  - Update: `app.py` s: x\n  - ADR: `docs/adr/0007-x.md` t")
        self.assertIn("FAIL | docs/adr/0007-x.md was planned", self.audit()["5"])

    def test_a_doc_only_move_is_what_the_config_says(self):
        cfg = self.repo.parent / "cfg.py"
        cfg.write_text("import sys\nprint('BARS: NONE  WHY: docs' if all(x.endswith('.md') for x in sys.argv[sys.argv.index('--paths')+1:]) else 'BARS: NARROW')\n")
        docs = self.commit("docs", **{"README.md": "x\n"})
        self.assertIn("PASS", self.audit("--cfg", f"{sys.executable} {cfg}", head=docs)["3"])
        code = self.commit("code", **{"app.py": "x = 3\n"})
        self.assertIn("FAIL | code moved", self.audit("--cfg", f"{sys.executable} {cfg}", head=code)["3"])

    def test_a_live_criterion_proven_by_a_test_is_a_mismatch(self):
        self.order(live2="API /y · Do: GET")
        self.assertIn("AC-2 is proven by a test", self.audit()["3"])

    def test_planned_docs_must_be_in(self):
        self.order(docs="Update: `docs/a.md` Usage: new flag. Because: 1. TASK: TASK-1")
        self.assertIn("FAIL | docs/a.md was planned", self.audit()["5"])
        self.assertIn("PASS", self.audit("--docs-update", "off")["5"])
        self.head = self.commit("doc", **{"docs/a.md": "x\n"})
        self.assertIn("PASS", self.audit()["5"])
        self.order(docs="something nobody can parse")
        self.assertIn("could not be read", self.audit()["5"])

    def test_an_adr_is_matched_by_its_slug(self):
        self.order(docs="ADR: `docs/adr/0002-use-a-queue.md` Use a queue. Records: D-1. TASK: TASK-1")
        self.assertIn("FAIL", self.audit()["5"])
        self.head = self.commit("adr", **{"docs/adr/0007-use-a-queue.md": "x\n"})
        self.assertIn("PASS", self.audit()["5"])

    def test_the_repro_guard(self):
        self.head = self.commit("t", **{"test_x.py": "def test_x():\n    assert True\n"})
        blob = self.git("rev-parse", f"{self.head}:test_x.py")
        (self.d / "repro.md").write_text("# Repro\n\n## 2 Reproduction\n- Test file: `test_x.py`\n- Test name: test_x\n"
                                         f"- Test blob: {blob}\n- Test source: NIL (x)\n\n## 3 Hypotheses\n")
        self.assertIn("PASS", self.audit()["4"])
        self.head = self.commit("weaken", **{"test_x.py": "def test_x():\n    pass\n"})
        self.assertIn("FAIL | FAIL", self.audit()["4"])


if __name__ == "__main__":
    unittest.main()
