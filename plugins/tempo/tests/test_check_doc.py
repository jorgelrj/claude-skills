"""Tests for check_doc.py's QA Report rules: METHOD (result and Method on each criterion line),
EVIDENCE (a PASS cites its own qa/ file that exists next to the report), MISSING, RESULT, REPRO and DONEWHEN.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "document-standard" / "scripts"))
import check_doc  # noqa: E402

QA = """\
# QA Report: T-1 / R1
Inputs: spec.md, integration.md · Issued by: qa

## 1 Scope
- Branch: tempo/T-1 at abc123
- Criteria source: spec.md §3

## 2 Environment
- Stack started: api `npm run dev` ready "listening"
- Devices and browsers: NIL
- Data: seed `npm run seed`
- Design reference: NIL

## 3 Criteria results
{line}

## 4 Regression check
- Integrate at abc123, bars FULL: PASS. NIL

## 5 Failures returned to build
- NIL

## 6 Result
{result}

## 7 Docs
- NIL
"""


class Critical(unittest.TestCase):
    def test_an_open_escalation_needs_a_plain_critical_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "esc-1.md"
            for line, answer, ok in (("Critical: NO", "NIL", True), ("Critical: DATA: rows", "NIL", True), ("", "NIL", False), ("Critical: data", "NIL", False),
                                     ("**Critical:** DATA", "NIL", False), ("Critical: NO | DATA", "NIL", False), ("", "(a), 2026-01-01", True)):
                p.write_text(f"# Escalation: T-1 / ESC-1\n\n## 1 Question\nq\n\n## 2 Kind\nASK\n{line}\n\n## 3 Context\n- x\n\n## 4 Options\n- (a) x\n\n"
                             f"## 5 Recommendation\na, because x.\n\n## 6 Answer\n{answer}\n", encoding="utf-8")
                findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
                self.assertEqual(not findings, ok, (line, findings))


class QaRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "qa").mkdir()
        self.templates = check_doc.load_templates()

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, line, result="PASS"):
        p = self.dir / "qa-r1.md"
        p.write_text(QA.format(line=line, result=result), encoding="utf-8")
        findings, _ = check_doc.check_file(str(p), self.templates)
        return findings

    def test_old_method_fails(self):
        f = self.check("- AC-1: PASS. Method: COMMAND. Evidence: npm test exit 0. Supporting: NIL")
        self.assertTrue(any("METHOD" in x for x in f), f)

    def test_ci_result_fails(self):
        f = self.check("- AC-1: CI. Method: TEST. Evidence: widget_test. Supporting: NIL")
        self.assertTrue(any("METHOD" in x for x in f), f)

    def test_missing_evidence_fails(self):
        f = self.check("- AC-1: PASS. Method: LIVE-API. Steps: curl. Observed: 200. "
                       "Evidence: qa/AC-1.http.txt. Supporting: NIL")
        self.assertTrue(any("EVIDENCE" in x for x in f), f)

    def test_test_criterion_may_cite_a_clean_run(self):
        f = self.check("- AC-1: PASS. Method: TEST (additive). Steps: NIL. Observed: field asserted. "
                       "Evidence: run tempo-run-ab12 TREE e44ad6b5 clean. Supporting: NIL")
        self.assertEqual([x for x in f if "EVIDENCE" in x], [], f)

    def test_live_criterion_cannot_cite_a_run(self):
        f = self.check("- AC-1: PASS. Method: LIVE-API. Steps: curl. Observed: 200. "
                       "Evidence: run tempo-run-ab12 TREE e44ad6b5 clean. Supporting: NIL")
        self.assertTrue(any("EVIDENCE" in x for x in f), f)

    def test_test_needs_its_class(self):
        f = self.check("- AC-1: PASS. Method: TEST. Steps: NIL. Observed: asserted. "
                       "Evidence: run tempo-run-ab12 TREE e44ad6b5 clean. Supporting: NIL")
        self.assertTrue(any("METHOD" in x for x in f), f)

    def test_live_api_with_file_passes(self):
        (self.dir / "qa" / "AC-1.http.txt").write_text("HTTP/1.1 200 OK\n")
        f = self.check("- AC-1: PASS. Method: LIVE-API. Steps: `curl -sS -i localhost:3000/x`. Observed: 200. "
                       "Evidence: qa/AC-1.http.txt. Supporting: api.test.ts")
        self.assertEqual(f, [])

    def test_design_line_passes(self):
        (self.dir / "qa" / "design").mkdir()
        for n in ("design", "app", "side"):
            (self.dir / "qa" / "design" / f"AC-2-F-1-{n}.png").write_bytes(b"png")
        f = self.check("- AC-2: PASS. Method: LIVE-WEB + DESIGN. Steps: open /home. Observed: list shown. "
                       "Evidence: qa/design/AC-2-F-1-design.png, qa/design/AC-2-F-1-app.png, "
                       "qa/design/AC-2-F-1-side.png. Supporting: NIL")
        self.assertEqual(f, [])

    def test_blocked_needs_no_file(self):
        f = self.check("- AC-3: BLOCKED. Method: LIVE-MOBILE. Steps: NIL. Observed: no simulator. "
                       "Evidence: MISSING-SOURCE F-2 | prototype at another commit. Supporting: NIL", result="FAIL")
        self.assertEqual(f, [])

    def test_blocked_under_pass_result_fails(self):
        f = self.check("- AC-3: BLOCKED. Method: LIVE-MOBILE. Steps: NIL. Observed: no simulator. "
                       "Evidence: NIL. Supporting: NIL")
        self.assertTrue(any("RESULT" in x for x in f), f)

    def test_star_bullet_is_checked(self):
        (self.dir / "qa" / "x.txt").write_text("x")
        f = self.check("* AC-1: PASS. Method: LIVE-API. Evidence: qa/x.txt")
        self.assertTrue(any("METHOD" in x for x in f), f)

    def test_other_files_are_not_evidence(self):
        for n in ("build-AC-1.http.txt", "progress.md", "AC-2.png"):
            (self.dir / "qa" / n).write_text("x")
        f = self.check("- AC-1: PASS. Method: LIVE-API. Steps: curl. Observed: 200. "
                       "Evidence: qa/build-AC-1.http.txt, qa/progress.md, qa/AC-2.png. Supporting: NIL")
        self.assertTrue(any("EVIDENCE" in x for x in f), f)

    def test_older_round_is_not_evidence(self):
        (self.dir / "qa" / "r1").mkdir()
        (self.dir / "qa" / "r1" / "AC-1.png").write_bytes(b"png")
        f = self.check("- AC-1: PASS. Method: LIVE-WEB. Steps: open /. Observed: ok. "
                       "Evidence: qa/r1/AC-1.png. Supporting: NIL")
        self.assertTrue(any("EVIDENCE" in x for x in f), f)

    def test_design_needs_design_file(self):
        (self.dir / "qa" / "AC-2.png").write_bytes(b"png")
        f = self.check("- AC-2: PASS. Method: LIVE-WEB + DESIGN. Steps: open /home. Observed: list shown. "
                       "Evidence: qa/AC-2.png. Supporting: NIL")
        self.assertTrue(any("DESIGN" in x and "EVIDENCE" in x for x in f), f)

    def test_no_criterion_line_fails(self):
        f = self.check("NIL")
        self.assertTrue(any("MISSING" in x for x in f), f)

    def repro(self, line, method="LIVE-API"):
        f = self.check(f"- AC-1: FAIL. Method: {method}. Steps: curl. Observed: 500. "
                       f"Evidence: qa/AC-1.run1.http.txt. Supporting: NIL{line}", result="FAIL")
        return [x for x in f if "REPRO" in x]

    def test_live_fail_needs_its_reproduction(self):
        self.assertTrue(self.repro(""))
        self.assertEqual(self.repro(". Reproduced: 2/2"), [])
        self.assertEqual(self.repro(". Reproduced: 1/2 INTERMITTENT"), [])
        self.assertEqual(self.repro(". Reproduced: 2/3 INTERMITTENT"), [])

    def test_mixed_runs_say_intermittent(self):
        self.assertTrue(any("INTERMITTENT" in x for x in self.repro(". Reproduced: 1/2")))

    def test_one_run_or_no_failure_is_not_a_reproduction(self):
        self.assertTrue(self.repro(". Reproduced: 1/1"))
        self.assertTrue(self.repro(". Reproduced: 0/2 INTERMITTENT"))

    def test_test_and_design_fails_need_no_rerun(self):
        self.assertEqual(self.repro("", method="TEST (additive)"), [])
        self.assertEqual(self.repro("", method="LIVE-WEB + DESIGN"), [])

    def test_blocked_flaky_and_known_limit_need_no_count(self):
        for why in ("FLAKY: the list order varies between runs", "KNOWN-LIMIT payments-sandbox", "MOCKED: billing"):
            f = self.check(f"- AC-1: BLOCKED. Method: LIVE-WEB. Steps: open /pay. Observed: {why}. "
                           "Evidence: NIL. Supporting: NIL", result="FAIL")
            self.assertEqual(f, [], why)



class DoneWhenRules(unittest.TestCase):
    """Rule DONEWHEN: every Task Card Done-when step is walked in the QA Report, and a step nobody did never passes."""

    AC1 = ("- AC-1: PASS. Method: LIVE-CLI. Steps: `gh issue view 92 --comments`. Observed: table posted. "
           "Evidence: qa/AC-1.txt. Supporting: NIL")

    tearDown, check = QaRules.tearDown, QaRules.check

    def setUp(self):
        QaRules.setUp(self)
        (self.dir / "qa" / "AC-1.txt").write_text("comment posted\n")
        (self.dir / "task.md").write_text("## 4 Clarity\n- DW-1: a table per card is posted on #92\n"
                                          "- DW-2: the PR closes #93\n", encoding="utf-8")

    def dw(self, *lines, result="PASS"):
        return [x for x in self.check("\n".join((self.AC1,) + lines), result=result) if "DONEWHEN" in x or "RESULT" in x]

    def test_every_step_walked_passes(self):
        self.assertEqual(self.dw("- DW-1: PASS. By: AC-1. Observed: the comment is on #92.",
                                 "- DW-2: STAGE. By: Ship (PR body `Closes #93`)."), [])

    def test_missing_step_fails(self):
        f = self.dw("- DW-1: PASS. By: AC-1.")
        self.assertTrue(any("DW-2" in x and "no line" in x for x in f), f)

    def test_left_to_the_owner_is_never_a_pass(self):
        f = self.dw("- DW-1: PASS. By: AC-1. Posting to #92 is outside the sandbox and is left to the owner.",
                    "- DW-2: STAGE. By: Ship.")
        self.assertTrue(any("DW-1" in x and "hands the step" in x for x in f), f)

    def test_stage_cannot_hand_off_either(self):
        f = self.dw("- DW-1: PASS. By: AC-1.", "- DW-2: STAGE. By: Ship. Jorge will close #93 by hand.")
        self.assertTrue(any("DW-2" in x and "hands the step" in x for x in f), f)

    def test_pass_needs_a_passing_criterion(self):
        f = self.dw("- DW-1: PASS. By: a local Markdown file.", "- DW-2: STAGE. By: Ship.")
        self.assertTrue(any("DW-1" in x and "names no criterion" in x for x in f), f)
        f = self.dw("- DW-1: PASS. By: AC-1, AC-4.", "- DW-2: STAGE. By: Ship.")
        self.assertTrue(any("AC-4 is not in Criteria results" in x for x in f), f)

    def test_failed_step_under_pass_result_fails(self):
        f = self.dw("- DW-1: FAIL. By: AC-1. Observed: nothing on #92.", "- DW-2: STAGE. By: Ship.")
        self.assertTrue(any("RESULT" in x and "DW-1" in x for x in f), f)
        self.assertEqual(self.dw("- DW-1: FAIL. By: AC-1. Observed: nothing on #92.", "- DW-2: STAGE. By: Ship.",
                                 result="FAIL"), [])

    def test_bad_shape_fails(self):
        f = self.dw("- DW-1: DONE (owner posts it).", "- DW-2: STAGE. By: Ship.")
        self.assertTrue(any("must read '- DW-n:" in x for x in f), f)

    def test_no_task_card_needs_no_steps(self):
        (self.dir / "task.md").unlink()
        self.assertEqual(self.dw(), [])

    def test_a_step_jorge_chose_not_to_build_is_walked_not_built(self):
        # #199: a ticket's line Jorge set aside (rubric 2.10.3) is NOT BUILT, not PASS, and does not fail the report.
        (self.dir / "task.md").write_text("## 4 Clarity\n- DW-1: a table per card is posted on #92\n"
                                          "- DW-2: An ADR records the model. NOT BUILT: the project writes no ADR "
                                          "for a feature's own tables (Jorge, Q-1)\n", encoding="utf-8")
        self.assertEqual(self.dw("- DW-1: PASS. By: AC-1.", "- DW-2: NOT BUILT. By: Jorge's answer Q-1. "
                                 "Observed: no ADR file."), [])
        f = self.dw("- DW-1: PASS. By: AC-1.", "- DW-2: PASS. By: AC-1. Observed: held per A-1.")
        self.assertTrue(any("DW-2" in x and "walk it as" in x for x in f), f)

    def test_not_built_needs_jorges_mark_on_the_task_card(self):
        # The #199 run: an assumption set the step aside, so it is walked like any other step.
        f = self.dw("- DW-1: PASS. By: AC-1.", "- DW-2: NOT BUILT. By: A-1. Observed: no PR body line.")
        self.assertTrue(any("DW-2" in x and "not marked" in x for x in f), f)
        self.assertTrue(any("RESULT" in x and "DW-2" in x for x in f), f)


FINDINGS = """\
# Findings: T-1 / R1
Inputs: review/raw-correctness-r1.md · Issued by: tempo_findings.py
Severity: as in the Raw Findings template.

## 1 Scope
- Round: 1 of 3. Kind: FULL
- Lenses: CORRECTNESS
- Diff: abc123..def456
- Fix diff: NIL

## 2 Confirmed findings
### F-1: {severity} · `tests/cli.test.ts:9` · Lens: SPEC · Owner: WO-01
- Problem: the CLI tests read .wclite.json from the real working directory. NIL
- Area: tests/cli.test.ts
- Fix kind: LOCAL
{extra}
- Evidence: `readFileSync('.wclite.json')` at tests/cli.test.ts:9
- Fix direction: run each test in a temp directory

## 3 Dropped findings
- NIL

## 4 Sibling sweep
- NIL

## 5 Left open
- NIL

## 6 Result
- FAIL. PASS means no confirmed HIGH or MEDIUM finding remains.
- Introduced findings: 0. Areas: NIL
"""

SCENARIO = "- Failure scenario: a developer with a .wclite.json in the repo root runs the tests; they read and overwrite it."
YES = "- Blocking: yes. Breaks: AC-3 (no test touches the real working directory). Can't wait: the PR ships the exact gap AC-3 forbids."
NO = "- Blocking: no. Breaks: NIL. Can't wait: NIL"


class FindingsRules(unittest.TestCase):
    """Rule BLOCKING: a confirmed MEDIUM says whether it blocks the board's default bar, and how it fails."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.templates = check_doc.load_templates()

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, extra, severity="MEDIUM"):
        p = Path(self.tmp.name) / "findings-r1.md"
        p.write_text(FINDINGS.format(severity=severity, extra=extra), encoding="utf-8")
        findings, _ = check_doc.check_file(str(p), self.templates)
        return findings

    def test_blocking_medium_that_breaks_a_criterion_passes(self):
        self.assertEqual(self.check(f"{SCENARIO}\n{YES}"), [])

    def test_non_blocking_medium_passes(self):
        self.assertEqual(self.check(f"{SCENARIO}\n{NO}"), [])

    def test_medium_without_either_field_fails(self):
        f = self.check("- Note: NIL")
        self.assertEqual(sum("BLOCKING" in x for x in f), 2, f)

    def test_medium_without_blocking_fails(self):
        f = self.check(SCENARIO)
        self.assertTrue(any("Blocking: yes|no" in x for x in f), f)

    def test_a_translated_severity_fails(self):
        f = self.check(f"- Failure scenario: NIL\n{NO}", severity="MÉDIA")
        self.assertTrue(any("SEVERITY" in x and "HIGH, MEDIUM or LOW" in x for x in f), f)

    def test_medium_with_nil_scenario_fails(self):
        f = self.check(f"- Failure scenario: NIL\n{NO}")
        self.assertTrue(any("Failure scenario" in x for x in f), f)

    def test_blocking_yes_needs_a_criterion_and_a_reason(self):
        f = self.check(f"{SCENARIO}\n- Blocking: yes. Breaks: NIL. Can't wait: NIL")
        self.assertTrue(any("'Breaks:'" in x for x in f), f)
        self.assertTrue(any("'Can't wait:'" in x for x in f), f)

    def test_code_defect_may_block(self):
        self.assertEqual(self.check(f"{SCENARIO}\n- Blocking: yes. Breaks: CODE. Can't wait: it loses the user's config."), [])

    def test_docs_b_item_may_block(self):
        line = "- Blocking: yes. Breaks: Spec §10 Update docs/api.md. Can't wait: the planned doc change ships missing."
        self.assertEqual(self.check(f"{SCENARIO}\n{line}"), [])

    def test_blocking_message_names_the_docs_b_item(self):
        f = self.check(f"{SCENARIO}\n- Blocking: yes. Breaks: NIL. Can't wait: the doc ships stale.")
        self.assertTrue(any("Spec §10 item (DOCS (b))" in x for x in f), f)

    def test_high_and_low_need_no_blocking_line(self):
        self.assertEqual(self.check("- Note: NIL", severity="HIGH"), [])
        self.assertEqual(self.check("- Note: NIL", severity="LOW"), [])



INTEGRATION_NONE = """\
# Integration Report: T-2
Inputs: report-01.md · Issued by: integrator

## 1 Branch
- Integration branch: docs/fix-wording
- Base: main at abc123

## 2 Merged orders
- WO-01: tempo/fix-wording-wo-01 merged at def456

## 3 Conflicts
- NIL

## 4 Verification
- Bars: NONE: no code paths (docs only)
- NIL: no command runs on a diff with no code

## 5 Result
PASS

## 6 Returned to build
- NIL
"""


class IntegrationRules(unittest.TestCase):
    def test_a_doc_only_integrate_with_no_command_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "integration.md"
            p.write_text(INTEGRATION_NONE, encoding="utf-8")
            findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
            self.assertEqual(findings, [])

    def test_a_doc_only_fix_report_under_its_own_name_with_an_adr_ref_passes(self):
        # A FIX under NONE writes integration-docs-<n>.md (integrator step 7); the title picks the template.
        text = INTEGRATION_NONE.replace(
            "## 4 Verification",
            "- ADR-REF `docs/architecture.md:12` ADR-0007: left as it is, it may mean either ADR.\n\n## 4 Verification")
        self.assertIn("ADR-REF", text)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "integration-docs-1.md"
            p.write_text(text, encoding="utf-8")
            findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
            self.assertEqual(findings, [])


class LearnedSection(unittest.TestCase):
    """An optional, unnumbered ## Learned at the end of a Work Report, Integration Report or QA Report."""

    def check(self, text, name="integration.md"):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / name
            p.write_text(text, encoding="utf-8")
            return check_doc.check_file(str(p), check_doc.load_templates())[0]

    def test_learned_at_the_end_passes_and_is_optional(self):
        self.assertEqual(self.check(INTEGRATION_NONE), [])
        self.assertEqual(self.check(INTEGRATION_NONE.rstrip("\n") + "\n\n## Learned\n- `pnpm build` needs NODE_OPTIONS=--max-old-space-size=4096 here.\n"), [])

    def test_learned_twice_early_or_empty_fails(self):
        two = INTEGRATION_NONE + "\n## Learned\n- a\n\n## Learned\n- b\n"
        self.assertTrue(any("more than once" in f for f in self.check(two)))
        early = INTEGRATION_NONE.replace("## 4 Verification", "## Learned\n- a\n\n## 4 Verification")
        self.assertTrue(any("after the numbered sections" in f for f in self.check(early)))
        self.assertTrue(any("EMPTY" in f for f in self.check(INTEGRATION_NONE + "\n## Learned\n\n")))

    def test_only_templates_that_have_it_allow_it(self):
        spec = check_doc.load_templates()["findings"]
        self.assertFalse(spec["learned"])
        for kind in ("work report", "integration report", "qa report"):
            self.assertTrue(check_doc.load_templates()[kind]["learned"], kind)


class DocsSections(unittest.TestCase):
    """The docs sections are template sections: a filled template passes, one without the section fails."""

    CASES = {"spec.md": "10 Docs impact", "pr-summary.md": "10 Docs",
             "context.md": "9 Docs that disagree with the code", "qa.md": "7 Docs"}

    def check(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "doc.md"
            p.write_text(text, encoding="utf-8")
            findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
        return [x for x in findings if "SECTION" in x or "ORDER" in x]

    def test_section_present_passes_and_missing_fails(self):
        for name, heading in self.CASES.items():
            with self.subTest(template=name):
                text = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / name).read_text(encoding="utf-8"))
                self.assertEqual(self.check(text), [])
                head, sep, _ = text.partition(f"\n## {heading}\n")
                self.assertTrue(sep, heading)
                f = self.check(head + "\n")
                self.assertTrue(any(f"missing section '## {heading}'" in x for x in f), f)


RAW_OLD = """\
# Raw Findings: T-3 / SPEC / R1
Inputs: integration.md, spec.md · Issued by: reviewer

## 1 Scope
- Lens: SPEC
- Diff: abc123..def456
- Depth: STANDARD. Kind: FULL

## 2 Candidate findings
- NIL

## 3 Checked and clean
- AC-1 to AC-3 map to code and tests
"""

RAW_NEW = RAW_OLD.replace("- Depth: STANDARD. Kind: FULL\n", "- Depth: STANDARD. Kind: FULL\n{reading}\n") + """
## 4 Set aside
{aside}
"""


def check_text(text, name="doc.md"):
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / name
        p.write_text(text, encoding="utf-8")
        findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
    return findings


class RawFindingsRules(unittest.TestCase):
    """READING and SETASIDE (review-rules §3.6, raw-findings §4); a raw file from before them still passes."""

    READ = "- Reading: Wanted: the export lists every member. Delivered: the export lists active members only."

    def test_an_old_raw_findings_file_still_passes(self):
        self.assertEqual(check_text(RAW_OLD), [])

    def test_the_new_form_passes(self):
        text = RAW_NEW.format(reading=self.READ, aside="- AC-2: read as 'members' meaning active members — instead of "
                              "every member, suspended included — if wrong: suspended members are missing from the file")
        self.assertEqual(check_text(text), [])
        self.assertEqual(check_text(RAW_NEW.format(reading=self.READ, aside="- NIL")), [])

    def test_an_evidence_line_may_hold_only_a_fence(self):
        raw = ("# Raw Findings: T-1 / SPEC / R1\nInputs: integration.md, spec.md · Issued by: reviewer\n\n## 1 Scope\n- Lens: SECURITY\n- Diff: a..b\n- Depth: STANDARD. Kind: FULL\n- Reading: NIL\n\n"
               "## 2 Candidate findings\n### C-1: MEDIUM · `README.md:3`\n- Problem: the flag is gone\n- Introduced: NIL\n- Area: README.md\n- Fix kind: LOCAL\n- Failure scenario: a reader runs the old flag and it fails\n"
               "- Blocking: no. Breaks: NIL. Can't wait: NIL\n- Evidence:\n{quote}- Fix direction: drop it\n\n## 3 Checked and clean\n- all\n\n## 4 Set aside\n- NIL\n")
        for quote in ("```\n## Usage\nrun --old\n```\n", "  ```\n  ## Usage\n  ```\n"):
            self.assertEqual(check_text(raw.format(quote=quote)), [])
        for quote in ("", "```\n\n```\n"):
            self.assertTrue(any("needs a '- Evidence:'" in x for x in check_text(raw.format(quote=quote))), quote)

    def test_the_spec_lens_needs_its_reading(self):
        f = check_text(RAW_NEW.format(reading="- Reading: NIL", aside="- NIL"))
        self.assertTrue(any("READING" in x and "fill the Reading line" in x for x in f), f)
        f = check_text(RAW_NEW.format(reading="", aside="- NIL"))
        self.assertTrue(any("READING" in x and "needs a '- Reading:" in x for x in f), f)
        f = check_text(RAW_NEW.format(reading="- Reading: the diff does what was asked", aside="- NIL"))
        self.assertTrue(any("READING" in x and "Wanted:" in x for x in f), f)
        narrow = RAW_NEW.format(reading="- Reading: NIL", aside="- NIL").replace("Kind: FULL", "Kind: NARROW")
        self.assertEqual(check_text(narrow), [])  # a NARROW round does not read the request again

    def test_correctness_owes_the_reading_only_at_quick_or_slice(self):
        text = RAW_NEW.format(reading="- Reading: NIL", aside="- NIL").replace("Lens: SPEC", "Lens: CORRECTNESS")
        self.assertEqual(check_text(text), [])
        f = check_text(text.replace("Depth: STANDARD", "Depth: QUICK"))
        self.assertTrue(any("READING" in x for x in f), f)

    def test_a_set_aside_line_needs_the_three_parts(self):
        f = check_text(RAW_NEW.format(reading=self.READ, aside="- AC-2: I read it loosely"))
        self.assertTrue(any("SETASIDE" in x for x in f), f)


class AssumptionRules(unittest.TestCase):
    """ASSUMPTION: the three-part form, once started, is finished; the older one-part form passes."""

    def card(self, line):
        text = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "task.md").read_text(encoding="utf-8"))
        head, sep, tail = text.partition("## 5 Assumptions\n")
        rest = tail.split("\n", 1)[1]
        return head + sep + line + "\n" + rest

    def test_old_and_new_forms_pass_and_a_half_form_fails(self):
        self.assertEqual(check_text(self.card("- The export runs from the members screen.")), [])
        self.assertEqual(check_text(self.card("- Use the Save label instead of Store because the screen says Save.")), [])
        self.assertEqual(check_text(self.card("- Export active members — instead of every member — if wrong: "
                                              "suspended members go missing")), [])
        f = check_text(self.card("- Export active members — instead of every member"))
        self.assertTrue(any("ASSUMPTION" in x for x in f), f)

    def test_spec_and_pr_summary_assumptions(self):
        spec = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "spec.md").read_text(encoding="utf-8")).replace("Critical: x", "Critical: NO")
        self.assertEqual(check_text(spec), [])
        bad = spec.replace("- Assumption: x", "- Assumption: active members -- instead of all of them")
        self.assertTrue(any("ASSUMPTION" in x for x in check_text(bad)))
        old = spec.replace("- Assumption: x", "- Assumption: the export stays CSV.").replace("- Derived: x\n", "")
        self.assertEqual(check_text(old), [])  # a Spec from before the Derived line
        pr = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "pr-summary.md").read_text(encoding="utf-8"))
        self.assertTrue(any("ASSUMPTION" in x for x in check_text(pr.replace("## 2 Assumptions\n- x", "## 2 Assumptions\n- a — instead of b"))))

    def test_a_costly_reading_taken_without_words(self):
        # orchestrator 4.5.1 COSTLY: a bare resume turns the COSTLY D-n into a tagged three-part assumption.
        spec = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "spec.md").read_text(encoding="utf-8")).replace("Critical: x", "Critical: NO")
        taken = spec.replace("- Assumption: x", "- Assumption: admins only export — instead of every member — if wrong: "
                                                "AC-3 and the role check change. (COSTLY ACCESS, taken without words)")
        self.assertEqual(check_text(taken), [])


class NotBuiltRules(unittest.TestCase):
    """NOTBUILT (#199): only Jorge sets aside a ticket's Done-when line; the Spec and the PR Summary carry it."""

    MARKED = ("- DW-2: An ADR records the sync model. NOT BUILT: the project writes no ADR for a "
              "feature's own tables (Jorge, Q-1)")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def filled(self, name):
        return check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / name).read_text(encoding="utf-8"))

    def card(self, *dw):
        return re.sub(r"^- DW-x:.*$", "\n".join(dw), self.filled("task.md"), flags=re.M)

    def write(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
        return [x for x in findings if "NOTBUILT" in x]

    def test_task_card_marks_only_with_jorges_answer(self):
        self.assertEqual(self.write("task.md", self.card("- DW-1: sessions are created", self.MARKED)), [])
        for bad in ('- DW-2: T-9 "An ADR records the sync model" is not built as written; '
                    "see assumption A-1 (standing decision 2 wins).",
                    "- DW-2: An ADR records the model, see A-1.",
                    "- DW-2: An ADR records the model. NOT BUILT: the project writes none."):
            with self.subTest(line=bad):
                f = self.write("task.md", self.card("- DW-1: sessions are created", bad))
                self.assertTrue(any("DW-2" in x for x in f), f)

    def test_ordinary_ticket_wording_is_not_a_set_aside(self):
        # Review of #199: a ticket's own words that say "not built" of something else, or use a value an assumption
        # fixed, are no set-aside; the forms triage writes when it sets a line aside still fail.
        for line in ("- DW-1: The search page reads 'Index not built yet' until the first sync finishes",
                     "- DW-1: A preview that is not built from main is never deployed",
                     "- DW-1: Exports use the delimiter per A-1 and include every row",
                     "- DW-1: Exports follow the format, per A-1 and the spec, and include every row",
                     "- DW-1: Exports use a semicolon delimiter (per A-1).",
                     "- DW-2: Weekend runs are skipped per A-2's calendar"):
            with self.subTest(line=line):
                self.assertEqual(self.write("task.md", self.card(line)), [])
        for line in ("- DW-1: An ADR records the model; see A-1.",
                     "- DW-1: An ADR records the model, see assumption A-1 (standing decision 2 wins).",
                     "- DW-1: An ADR records the model is not built as stated."):
            with self.subTest(line=line):
                self.assertTrue(self.write("task.md", self.card(line)))

    def test_a_criterion_whose_value_an_assumption_sets_still_meets_its_step(self):
        (self.dir / "task.md").write_text(self.card("- DW-1: sessions are created"), encoding="utf-8")
        spec = self.filled("spec.md").replace("- Done-when map: x", "- Done-when map: DW-1 \u2192 AC-1, AC-2 "
                                              "(covered by the retry test; the 30s timeout is set by A-1).")
        self.assertEqual(self.write("spec.md", spec), [])

    def test_a_pr_summary_from_before_the_new_lines_still_passes(self):
        # pr.md written before `- Not built:` and `- Review rounds:` were in the template (a resumed task)
        pr = re.sub(r"^- (?:Not built|Review rounds):.*\n", "", self.filled("pr-summary.md"), flags=re.M)
        p = self.dir / "pr.md"
        p.write_text(pr, encoding="utf-8")
        self.assertEqual(check_doc.check_file(str(p), check_doc.load_templates())[0], [])

    def test_spec_map_follows_the_task_card(self):
        (self.dir / "task.md").write_text(self.card("- DW-1: sessions are created", self.MARKED), encoding="utf-8")
        spec = self.filled("spec.md")

        def mapped(m):
            return self.write("spec.md", spec.replace("- Done-when map: x", "- Done-when map: " + m))
        self.assertEqual(mapped("DW-1 \u2192 AC-1, AC-2. DW-2 \u2192 NOT BUILT: no ADR for a feature's own tables (Jorge, Q-1)."), [])
        f = mapped("DW-1 \u2192 AC-1. DW-2 \u2192 AC-25 (an import writes no row), held in code and tests per A-1.")
        self.assertTrue(any("DW-2" in x and "NOT BUILT in the Task Card" in x for x in f), f)
        f = mapped("DW-1 -> NOT BUILT: too hard. DW-2 -> NOT BUILT: no ADR (Jorge, Q-1).")
        self.assertTrue(any("DW-1 maps to NOT BUILT" in x for x in f), f)
        f = mapped("DW-1 \u2192 AC-1.")
        self.assertTrue(any("no entry for DW-2" in x for x in f), f)

    def test_spec_never_meets_a_step_per_an_assumption(self):
        # The #199 run's Spec, with a Task Card that did not mark the step.
        (self.dir / "task.md").write_text(self.card("- DW-6: An ADR records the sync model"), encoding="utf-8")
        spec = self.filled("spec.md").replace(
            "- Done-when map: x", "- Done-when map: DW-6 \u2192 AC-25 (an import writes no audit row), "
            "held in code and tests per A-1.")
        f = self.write("spec.md", spec)
        self.assertTrue(any("DW-6" in x and "per' an assumption" in x for x in f), f)

    def test_pr_summary_names_every_step_not_built(self):
        (self.dir / "task.md").write_text(self.card("- DW-1: sessions are created", self.MARKED), encoding="utf-8")
        pr = self.filled("pr-summary.md")
        f = self.write("pr.md", pr.replace("- Not built: x", "- Not built: NIL"))
        self.assertTrue(any("DW-2" in x for x in f), f)
        self.assertEqual(self.write("pr.md", pr.replace(
            "- Not built: x", '- Not built: DW-2 "An ADR records the sync model", because the project '
            "writes no ADR for a feature's own tables (Jorge's answer)")), [])
        (self.dir / "task.md").write_text(self.card("- DW-1: sessions are created"), encoding="utf-8")
        self.assertEqual(self.write("pr.md", pr.replace("- Not built: x", "- Not built: NIL")), [])


class CostlyRules(unittest.TestCase):
    """COSTLY: on a D-n or Q-n question with a recommendation, one of three classes, at most 3 per document."""

    OK = ("- D-{n}: Who may export? Options: (a) admins (b) every member. Recommended: a, because the role table says so. Critical: NO. "
          "COSTLY: ACCESS: two readings, no source decides, and a wrong one exposes member data.")

    def spec(self, lines):
        text = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "spec.md").read_text(encoding="utf-8"))
        return text.replace("- D-1: x Options: (a) x (b) x. Recommended: x, because x. Critical: x. x", "\n".join(lines))

    def test_a_well_formed_marker_passes(self):
        self.assertEqual(check_text(self.spec([self.OK.format(n=1)])), [])

    def test_a_bad_class_or_no_recommendation_fails(self):
        for bad in (self.OK.format(n=1).replace("ACCESS", "MONEY"),
                    self.OK.format(n=1).replace("Recommended: a, because the role table says so.", "Recommended: NIL."),
                    "- Assumption: the export is admin only. COSTLY: ACCESS"):
            with self.subTest(line=bad):
                f = check_text(self.spec([bad]))
                self.assertTrue(any("COSTLY" in x for x in f), f)

    def test_each_decision_says_whether_it_is_critical(self):
        ok = "- D-1: Which? Options: (a) x (b) y. Recommended: a, because z. Critical: NO."
        self.assertEqual(check_text(self.spec([ok])), [])
        for bad in ("", " Critical: maybe.", " Critical: NO | DATA."):
            f = check_text(self.spec([ok.replace(" Critical: NO.", bad), ok.replace("D-1", "D-2")]))
            self.assertEqual([("CRITICAL" in x, "D-1" in x) for x in f], [(True, True)], (bad, f))
        self.assertEqual(check_text(self.spec(["- D-1: Which?", "  - (a) x", "  - (b) y", "  Recommended: a, because z. Critical: DATA."])), [])

    def test_at_most_three(self):
        self.assertEqual(check_text(self.spec([self.OK.format(n=k) for k in (1, 2, 3)])), [])
        f = check_text(self.spec([self.OK.format(n=k) for k in (1, 2, 3, 4)]))
        self.assertTrue(any("at most 3" in x for x in f), f)

    def test_a_task_card_question_may_carry_it(self):
        text = check_doc.PLACEHOLDER_RE.sub("x", (Path(check_doc.TEMPLATE_DIR) / "task.md").read_text(encoding="utf-8"))
        text = re.sub(r"^- Q-x:.*$", "- Q-1: Delete or archive old rows? Options: (a) archive (b) delete. Recommended: a, "
                      "because nothing reads them. COSTLY: DATA: a delete cannot be undone.", text, flags=re.M)
        self.assertEqual(check_text(text), [])

INVESTIGATION = """\
# Investigation: INV-AV-1
Inputs: AV-1 · Base: main at abc123 · Issued by: investigator

## 1 Decision
- Whether the export needs a new endpoint. Jorge decides.

## 2 Questions
{questions}

## 3 Known
- NIL

## 4 Out of scope
- NIL

## 5 Answers
{answers}

## 6 Impact
- Scope: NIL
- Lane: S
- Criteria: NIL

## 7 Questions for people
- NIL
"""


class InvestigationRules(unittest.TestCase):
    """/tempo:investigate: closed questions, each answered once, a FACT a reader can re-check (rule ANSWERS)."""

    def check(self, questions, answers):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "investigation.md"
            p.write_text(INVESTIGATION.format(questions=questions, answers=answers), encoding="utf-8")
            findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
        return findings

    def test_answered_questions_pass(self):
        self.assertEqual(self.check("- Q-1: Does it export CSV?\n- Q-2: Who may call it?\n- Q-3: Is it paged?",
                                    "- Q-1: FACT. Yes. Evidence: src/api/export.py:12\n"
                                    "- Q-2: INFERENCE. Admins, from the route guard. Evidence: Q-1's handler and the guard list\n"
                                    "- Q-3: NOT FOUND. No paging. Evidence: searched `rg -n page src/api`"), [])

    def test_a_question_left_unanswered_or_answered_twice_fails(self):
        f = self.check("- Q-1: Does it export?\n- Q-2: Who calls it?", "- Q-1: FACT. Yes. Evidence: a.py:1\n- Q-1: FACT. Yes. Evidence: a.py:2")
        self.assertTrue(any("Q-2 has no answer" in x for x in f), f)
        self.assertTrue(any("Q-1 is answered twice" in x for x in f), f)

    def test_a_fact_needs_a_path_line_or_a_command(self):
        f = self.check("- Q-1: Does it export?", "- Q-1: FACT. Yes. Evidence: the export module")
        self.assertTrue(any("cites no path:line" in x for x in f), f)
        f = self.check("- Q-1: Does it export?", "- Q-1: FACT. Yes. Evidence: NIL")
        self.assertTrue(any("has no Evidence" in x for x in f), f)

    def test_a_fact_may_cite_an_extensionless_or_absolute_path(self):
        for ev in ("Makefile:3", "src/Makefile:3", "/tmp/w/AV-1-base-read/Dockerfile:7", "src/auth.py:12"):
            self.assertEqual(self.check("- Q-1: Does it build?", f"- Q-1: FACT. Yes. Evidence: {ev}"), [], ev)
        f = self.check("- Q-1: When does it run?", "- Q-1: FACT. Nightly. Evidence: at 10:30")
        self.assertTrue(any("cites no path:line" in x for x in f), f)

    def test_the_answer_kind_and_the_question_count(self):
        f = self.check("- Q-1: Does it export?", "- Q-1: PROBABLY. Yes. Evidence: a.py:1")
        self.assertTrue(any("answer line must read" in x for x in f), f)
        f = self.check("\n".join(f"- Q-{n}: q{n}?" for n in range(1, 8)),
                       "\n".join(f"- Q-{n}: NOT FOUND. No. Evidence: searched src" for n in range(1, 8)))
        self.assertTrue(any("7 questions: at most 6" in x for x in f), f)
        f = self.check("- Q-1: Does it export?", "- Q-1: FACT. Yes. Evidence: a.py:1\n- Q-9: FACT. Yes. Evidence: a.py:1")
        self.assertTrue(any("Q-9 answers a question" in x for x in f), f)
        f = self.check("NIL", "NIL")
        self.assertTrue(any("Questions holds no" in x for x in f), f)


CRITERIA = """\
# QA Criteria: QA-AV-1
Inputs: https://github.com/o/r/pull/7 · Issued by: orchestrator (/tempo:qa)

## 1 Target
- PR: https://github.com/o/r/pull/7
- Branch: feat/AV-1 at abc123, base main
- Author: someone

## 2 Source
- PR body. The test plan lists two checks.

## 3 Criteria
{criteria}

## 4 Focus
- NIL

## 5 Approval
- WAITING
"""


class StandaloneQa(unittest.TestCase):
    """/tempo:qa: the criteria list Jorge approves, and a report whose failures go to the PR author."""

    def check(self, name, text):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "qa").mkdir()
            (Path(tmp) / "qa" / "AC-1.http.txt").write_text("HTTP/1.1 200 OK\n")
            p = Path(tmp) / name
            p.write_text(text, encoding="utf-8")
            findings, _ = check_doc.check_file(str(p), check_doc.load_templates())
        return findings

    def test_criteria_need_a_live_line(self):
        ok = "- [AC-1] The export returns CSV. Live: API GET /export\n- [AC-2] The header is bold. Live: NONE (cosmetic: style only)"
        self.assertEqual(self.check("criteria.md", CRITERIA.format(criteria=ok)), [])
        f = self.check("criteria.md", CRITERIA.format(criteria="- [AC-1] The export returns CSV."))
        self.assertTrue(any("CRITERIA" in x and "Live:" in x for x in f), f)
        f = self.check("criteria.md", CRITERIA.format(criteria="NIL"))
        self.assertTrue(any("holds no '- [AC-n]" in x for x in f), f)

    def standalone(self, failure, result="FAIL"):
        line = ("- AC-1: PASS. Method: LIVE-API. Steps: curl. Observed: 200. Evidence: qa/AC-1.http.txt. Supporting: NIL\n"
                "- AC-2: FAIL. Method: LIVE-API. Steps: curl. Observed: 500. Evidence: qa/AC-2.http.txt. Supporting: NIL. Reproduced: 2/2")
        text = QA.format(line=line, result=result)
        text = text.replace("Inputs: spec.md, integration.md", "Inputs: criteria.md").replace(
            "- Criteria source: spec.md §3", "- Criteria source: criteria.md §3").replace(
            "- Integrate at abc123, bars FULL: PASS. NIL", "- NOT RUN: no test maps to the change").replace(
            "## 5 Failures returned to build\n- NIL", f"## 5 Failures returned to build\n{failure}")
        return self.check("qa-r1.md", text)

    def test_a_standalone_report_sends_failures_to_the_pr_author(self):
        self.assertEqual(self.standalone("- AC-2 to PR author: 500 on export, qa/AC-2.http.txt"), [])
        f = self.standalone("- AC-2 to WO-01: 500 on export")
        self.assertTrue(any("STANDALONE" in x for x in f), f)

    def test_a_task_report_may_still_name_its_order(self):
        line = "- AC-1: FAIL. Method: LIVE-API. Steps: curl. Observed: 500. Evidence: qa/AC-1.http.txt. Supporting: NIL. Reproduced: 2/2"
        text = QA.format(line=line, result="FAIL").replace("## 5 Failures returned to build\n- NIL",
                                                           "## 5 Failures returned to build\n- AC-1 to WO-01: 500")
        self.assertEqual(self.check("qa-r1.md", text), [])


class WorkOrderRules(unittest.TestCase):
    def rules(self, *lines):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wo-01.md"
            p.write_text("# Work Order: T-1 / WO-01\n\n## 5 Verification\n" + "\n".join(lines) + "\n\n## 6 Stop conditions\n- x\n", encoding="utf-8")
            return [x.split(": ", 1)[1] for x in check_doc.check_file(str(p), check_doc.load_templates())[0] if ": RUNNABLE: " in x]

    def test_every_verification_line_is_one_command_that_runs_as_written(self):
        self.assertEqual(self.rules("- `cd app && flutter test test/a_test.dart` passes.", "- SLOW `pytest tests/test_a.py -k slow` passes.",
                                    "- `npm run typecheck` passes.", "- `! grep -n 'old words' README.md`", "- CI: test/web_test.dart (the page)",
                                    "- LIVE AC-1: `curl` the export", "- NIL"), [])
        self.assertEqual(self.rules("NIL"), [])
        for line, says in (("- run the tests", "one runnable command"), ("- `a` and `b` pass.", "one runnable command"),
                           ("- `flutter test {tests}` passes.", "placeholder {tests}"), ("- `echo 'a` passes.", "cannot read it"),
                           ("- `npm test` passes.", "no test file"), ("- `cd app && flutter test test/` passes.", "the whole folder test/")):
            got = self.rules(line)
            self.assertEqual(len(got), 1, line)
            self.assertIn(says, got[0])


if __name__ == "__main__":
    unittest.main()
