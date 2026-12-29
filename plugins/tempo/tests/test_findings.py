"""Tests for tempo_findings.py: one findings file from the reviewers' candidates, and what comes next.

Run: python3 -m unittest discover -s <plugin>/tests -p test_findings.py -v
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "document-standard" / "scripts"))
import check_doc  # noqa: E402
import tempo_findings  # noqa: E402

BASE, HEAD, PREV = "a" * 40, "b" * 40, "c" * 40
RAW = """# Raw Findings: T-001 / {lens} / {tag}
Inputs: diff `x` · Issued by: reviewer

## 1 Lens and depth
- Lens: {lens}
- Depth: STANDARD. Kind: {kind}
- Reading: NIL

## 2 Candidate findings
{found}

## 3 Checked and clean
- the parser
{more}
## 4 Set aside
{aside}
"""


def candidate(n, severity="MEDIUM", where="src/app.py:10", problem="The total is wrong", introduced="NIL", blocking=None, kind="LOCAL"):
    blocking = blocking or {"LOW": "no. Breaks: NIL. Can't wait: NIL"}.get(severity, "yes. Breaks: AC-1. Can't wait: ships with AC-1 unmet")
    return (f"### C-{n}: {severity} · `{where}`\n- Problem: {problem}\n- Introduced: {introduced}\n- Area: Cart\n- Fix kind: {kind}\n"
            f"- Failure scenario: two items give 1\n- Blocking: {blocking}\n- Evidence: `x = 1`\n- Fix direction: add them")


class Merge(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name).resolve() / "repo" / ".tempo" / "T-001"
        (self.d / "review").mkdir(parents=True)
        cache = Path(t.name) / "cache"
        state_seed.use(self, cache)
        state_seed.seed_task(self.d.parent, self.d.name, tempo_state.new_state("T-001", "FEATURE", "T", "main", BASE, review_limit=3))
        for n, scope in ((1, "`src/app.py`"), (2, "`src/other/`")):
            (self.d / f"wo-0{n}.md").write_text(f"# Work Order: T-001 / WO-0{n}\n\n## 3 Scope\n- IN: {scope}\n- OUT: `docs/`\n")

    def raw(self, lens, *found, tag="r1", kind="FULL", more="", aside="- NIL"):
        f = self.d / "review" / f"{lens.lower()}-{tag}.md"
        f.write_text(RAW.format(lens=lens, tag=tag, kind=kind, found="\n".join(found) or "- NIL", more=more, aside=aside))
        os.utime(f, (1_000_000_000, 1_000_000_000))
        return f

    def merge(self, *args, tag="r1", code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = tempo_findings.main(["merge", str(self.d), "--round", tag, "--head", HEAD, *args])
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return out.getvalue().strip().splitlines()

    def text(self, name="findings-r1.md"):
        self.assertEqual(check_doc.check_file(str(self.d / name), check_doc.load_templates()), ([], False))
        return (self.d / name).read_text()

    def test_no_candidate_still_gets_its_file(self):
        self.raw("CORRECTNESS", more="- Sibling: `src/b.py:3`: same loop; LISTED ONLY\n")
        self.raw("SPEC", aside="- AC-1: \"items\" means cart lines — instead of pieces — if wrong: the count is off")
        self.assertEqual(self.merge()[-1], "NEXT: PASS")
        text = self.text()
        for words in ("- Lenses: CORRECTNESS, SPEC", f"- Diff: {BASE}..{HEAD}", "- PASS", "- Checked and clean (SPEC): the parser",
                      "## 4 Sibling sweep\n- `src/b.py:3`: same loop", "- SET ASIDE (SPEC): AC-1:"):
            self.assertIn(words, text)

    def test_only_low_and_non_blocking_findings_pass_the_round(self):
        self.raw("CORRECTNESS", candidate(1, "LOW"), candidate(2, where="src/other/x.py:1", problem="Name is unclear", blocking="no. Breaks: NIL. Can't wait: NIL"))
        self.assertEqual(self.merge()[-1], "NEXT: PASS")
        text = self.text()
        self.assertIn("- F-1: MEDIUM, not blocking: Name is unclear", tempo_state.section(text, 5))
        self.assertIn("- F-2: LOW, not blocking", tempo_state.section(text, 5))
        self.assertIn("`src/other/x.py:1` · Lens: CORRECTNESS · Owner: WO-02", text)

    def test_a_blocking_finding_asks_for_a_fix(self):
        self.raw("CORRECTNESS", candidate(1))
        self.assertEqual(self.merge()[-1], "NEXT: FIX")
        self.assertIn("- FAIL", tempo_state.section(self.text(), 6))

    def test_a_blocking_finding_the_last_fix_introduced_goes_back_to_the_plan(self):
        (self.d / "findings-r1.md").write_text(f"# Findings: T-001 / R1\n\n## 1 Scope\n- Diff: {BASE}..{PREV}\n")
        self.raw("CORRECTNESS", candidate(1, introduced="INTRODUCED BY r1 F-1"), tag="r2", kind="NARROW")
        self.assertEqual(self.merge(tag="r2")[-1], "NEXT: PLAN | F-1, Cart")
        self.assertIn(f"- Fix diff: {PREV}..{HEAD}", self.text("findings-r2.md"))
        self.raw("CORRECTNESS", candidate(1, "LOW", introduced="INTRODUCED BY r1 F-1"), tag="r2", kind="NARROW")
        self.assertEqual(self.merge(tag="r2")[-1], "NEXT: PASS")  # it does not block

    def test_two_lenses_on_one_place_are_one_finding(self):
        self.raw("CORRECTNESS", candidate(1))
        self.raw("SPEC", candidate(1, "LOW", where="src/app.py:12", problem="AC-1 is not met", kind="STATE"), candidate(2, "LOW", where="src/app.py:90", problem="A typo"))
        self.merge()
        text = self.text()
        self.assertIn("### F-1: MEDIUM · `src/app.py:10` · Lens: CORRECTNESS, SPEC · Owner: WO-01", text)
        self.assertIn("- Fix kind: STATE", text)
        self.assertIn("- Also (SPEC C-1, `src/app.py:12`): AC-1 is not met", text)
        self.assertIn("- SPEC C-1: DUPLICATE OF F-1.", text)
        self.assertIn("### F-2: LOW", text)

    def test_a_high_candidate_waits_for_its_check(self):
        raw = self.raw("SECURITY", candidate(1, "HIGH"), candidate(2, "HIGH", where="src/other/a.py:3", problem="Anyone reads it"),
                       candidate(3, "HIGH", where="src/x.py:3", problem="Key is logged"))
        self.assertEqual(self.merge(code=3), [f"CHECK: 3 HIGH (SECURITY C-1, SECURITY C-2, SECURITY C-3) | write {self.d / 'review' / 'check-r1.md'}"])
        self.assertFalse((self.d / "findings-r1.md").exists())
        check = self.d / "review" / "check-r1.md"
        check.write_text("- SECURITY C-1: HOLDS: the sum skips the last item, src/app.py:10\n- SECURITY C-2: FALSE POSITIVE: guarded at src/other/a.py:1\n")
        self.assertIn("CHECK: 1 HIGH (SECURITY C-3)", self.merge(code=3)[0])
        check.write_text(check.read_text() + "- SECURITY C-3: MEDIUM: only with debug on\n")
        self.assertEqual(self.merge()[-1], "NEXT: FIX")
        text = self.text()
        self.assertIn("### F-1: HIGH · `src/app.py:10`", text)
        self.assertIn("### F-2: MEDIUM · `src/x.py:3` · Lens: SECURITY · Owner: UNASSIGNED", text)
        self.assertIn("- SECURITY C-2: FALSE POSITIVE. Reason: guarded at src/other/a.py:1", text)
        os.utime(raw)  # the reviewer wrote again after the check: its verdicts are of other candidates
        os.utime(check, (1_000_000_000, 1_000_000_000))
        self.assertIn("CHECK: 3 HIGH", self.merge(code=3)[0])

    def test_an_incomplete_candidate_goes_back_to_its_reviewer(self):
        self.raw("CORRECTNESS", candidate(1).replace("- Blocking: yes. Breaks: AC-1. Can't wait: ships with AC-1 unmet\n", ""))
        self.assertIn("INCOMPLETE:", self.merge(code=2)[0])
        self.assertFalse((self.d / "findings-r1.md").exists())

    def test_a_heading_in_quoted_evidence_does_not_end_the_candidates(self):
        for fence in ("```\n## Usage\nrun it\n```", "````md\n## 3 Context\n```sh\nrun it\n```\n## Usage\n````", None):
            with self.subTest(fence):
                quoted = candidate(1, "LOW").replace("- Evidence: `x = 1`", "- Evidence:\n" + fence if fence else "- Evidence: ```py\n  x = 1\n  ```")
                self.raw("CORRECTNESS", quoted, candidate(20, where="src/other/x.py:1", problem="The list is lost"))
                self.assertEqual(self.merge()[-1], "NEXT: FIX")
                self.assertIn("The list is lost", self.text())

    def test_text_the_merge_would_lose_is_refused(self):
        bullet = "- C-1: HIGH · `a.py:3`: deletes everything"
        for found in ([bullet], [candidate(2), bullet], ["It deletes everything"], [candidate(1, "LOW") + "\n```\nopen"],
                      [candidate(1, "LOW") + "\n## Usage", candidate(2)]):
            f = self.raw("CORRECTNESS", *found)
            if found[-1] == bullet or found[0].startswith("It "):  # its reviewer's own check says so already
                self.assertIn("CANDIDATE: `", "\n".join(check_doc.check_file(str(f), check_doc.load_templates())[0]))
            out = self.merge(code=2)
            self.assertTrue(out[0].startswith(f"INCOMPLETE: {f}: "), out)
            self.assertFalse((self.d / "findings-r1.md").exists())

    def test_a_merged_file_that_fails_its_checker_gives_no_result(self):
        self.raw("CORRECTNESS", candidate(1, "LOW", problem="The hole {{name}} is left"))
        out = self.merge(code=2)
        self.assertIn("PLACEHOLDER", out[0])
        self.assertNotIn("NEXT:", "\n".join(out))
        self.assertFalse((self.d / "findings-r1.md").exists())

    def test_a_docs_finding_goes_to_the_order_that_owns_the_code(self):
        self.raw("SPEC", candidate(1, where="README.md:4", problem="DOCS (a): the flag at `src/other/x.py:2` is gone", blocking="no. Breaks: NIL. Can't wait: NIL"))
        self.assertEqual(self.merge()[-1], "NEXT: PASS")
        self.assertIn("· Owner: WO-02", self.text())

    def test_ci_and_qa_rounds_write_their_own_files(self):
        for tag, name in (("ci2", "findings-ci-2-review.md"), ("qa1", "findings-qa-1.md")):
            self.raw("CORRECTNESS", tag=tag, kind="NARROW")
            self.assertEqual(self.merge("--prev-head", PREV, tag=tag)[-1], "NEXT: PASS")
            self.assertIn("Kind: NARROW", self.text(name))
            self.assertIsNotNone(tempo_state.ROUND_FILE.match(name))

    def test_two_candidates_with_one_number_and_two_verdicts_on_one_are_refused(self):
        f = self.raw("CORRECTNESS", candidate(1, "HIGH"), candidate(1, "HIGH", where="src/other/b.py:9", problem="Anyone reads it"))
        self.assertIn("two candidates are numbered C-1", "\n".join(check_doc.check_file(str(f), check_doc.load_templates())[0]))
        self.assertEqual(self.merge(code=2), [f"INCOMPLETE: {f}: two candidates are numbered C-1: give each its own number"])
        self.raw("CORRECTNESS", candidate(1, "HIGH"))
        check = self.d / "review" / "check-r1.md"
        check.write_text("- CORRECTNESS C-1: HOLDS: src/app.py:10 does it\n- CORRECTNESS C-1: FALSE POSITIVE: guarded\n")
        self.assertIn(f"INCOMPLETE: {check}: CORRECTNESS C-1 has two verdicts", self.merge(code=2)[0])
        self.assertFalse((self.d / "findings-r1.md").exists())

    def test_the_raw_files_of_an_older_round_have_a_way_on(self):
        """0.54.0's candidates lack the fields the merge needs, and the agent that filled them in is gone: resume says who fills them."""
        old = "\n".join(x for x in candidate(1).splitlines() if not x.startswith(("- Blocking", "- Introduced", "- Area", "- Fix kind")))
        f = self.raw("SPEC", old)
        self.assertEqual(self.merge(code=2), [f"INCOMPLETE: {f}: C-1 has no blocking"])
        step = (PLUGIN / "commands" / "resume.md").read_text(encoding="utf-8").split("\n6.2.2 ")[1].split("\n6.3 ")[0]
        self.assertRegex(step, r"take its entry off §8(.|\n)*`INCOMPLETE:` lines, start one fresh `reviewer` per raw file")
        for mode in ("<find> merge", "<audit>", "REPRO-CHANGE"):
            self.assertIn(mode, step)


if __name__ == "__main__":
    unittest.main()
