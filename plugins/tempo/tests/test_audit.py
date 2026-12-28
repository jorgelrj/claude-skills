"""Tests for tempo_audit.py: it passes a clean task by itself and sends everything else to the verifier.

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
        lines = r.stdout.strip().splitlines()
        self.assertEqual(r.returncode, 0 if lines[-1] == "AUDIT: PASS" else 3)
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
            f"# Findings: T-001 / R1\nInputs: x · Issued by: verifier\n\n## 1 Scope\n- Round kind: FULL\n- Lenses: CORRECTNESS, SPEC\n"
            f"- Diff: {self.base[:9]}..{self.head[:9]}\n\n## 2 Confirmed findings\n- NIL\n\n## 3 Dropped findings\n- NIL\n\n"
            "## 4 Sibling sweep\n- NIL\n\n## 5 Left open\n- NIL\n\n## 6 Result\n- PASS\n- Introduced findings: 0. Areas: NIL\n")

    def test_a_clean_task_passes_without_the_verifier(self):
        self.reviewed()
        out = self.audit()
        self.assertEqual(out["AUDIT"], "AUDIT: PASS", out)

    def test_a_missing_review_goes_to_the_verifier(self):
        out = self.audit()
        self.assertIn("MISSING", out["6"])
        self.assertEqual(out["AUDIT"], "AUDIT: VERIFIER | check 6")

    def test_an_escalation_or_a_decision_goes_to_the_verifier(self):
        self.reviewed()
        (self.d / "esc-1.md").write_text("x")
        self.assertIn("escalations to judge (esc-1.md)", self.audit()["AUDIT"])
        (self.d / "esc-1.md").unlink()
        s = tempo_state.read(self.d)
        s["decisions"] = [{"kind": "GATE-SPEC"}]
        state_seed.seed_task(self.d.parent, self.d.name, s)
        self.assertIn("decisions to judge", self.audit()["AUDIT"])

    def test_a_split_or_child_task_goes_to_the_verifier(self):
        self.reviewed()
        (self.d.parent / "T-001-s1").mkdir()
        self.assertIn("a split task", self.audit()["AUDIT"])

    def test_qa_that_did_not_pass_or_saw_other_code_is_unclear(self):
        self.qa(result="FAIL")
        self.assertIn("UNCLEAR", self.audit()["3"])
        self.qa(head=self.base)
        self.assertIn("UNCLEAR | the tree moved", self.audit()["3"])

    def test_a_recorded_base_update_keeps_the_qa_pass(self):
        self.qa(head=self.base)
        (self.d / "stamp-moves.txt").write_text(f"{self.base} {self.head}\n")
        self.assertIn("PASS | qa-r1.md PASS, and only base updates", self.audit()["3"])

    def test_a_criterion_with_no_result_is_unclear(self):
        p = self.d / "wo-01.md"
        p.write_text(p.read_text().replace("\n## 3", "- [AC-3] WHEN e, the system shall f. Test: t. Live: API /z\n\n## 3"))
        self.assertIn("no result for AC-3", self.audit()["3"])

    def test_a_planned_adr_on_a_nested_line_is_checked(self):
        self.order(docs="\n  - Update: `app.py` s: x\n  - ADR: `docs/adr/0007-x.md` t")
        self.assertIn("UNCLEAR | docs/adr/0007-x.md was planned", self.audit()["5"])

    def test_a_doc_only_move_is_what_the_config_says(self):
        cfg = self.repo.parent / "cfg.py"
        cfg.write_text("import sys\nprint('BARS: NONE  WHY: docs' if all(x.endswith('.md') for x in sys.argv[sys.argv.index('--paths')+1:]) else 'BARS: NARROW')\n")
        docs = self.commit("docs", **{"README.md": "x\n"})
        self.assertIn("PASS", self.audit("--cfg", f"{sys.executable} {cfg}", head=docs)["3"])
        code = self.commit("code", **{"app.py": "x = 3\n"})
        self.assertIn("UNCLEAR | code moved", self.audit("--cfg", f"{sys.executable} {cfg}", head=code)["3"])

    def test_a_live_criterion_proven_by_a_test_is_unclear(self):
        self.order(live2="API /y · Do: GET")
        self.assertIn("AC-2 is proven by a test", self.audit()["3"])

    def test_planned_docs_must_be_in(self):
        self.order(docs="Update: `docs/a.md` Usage: new flag. Because: 1. TASK: TASK-1")
        self.assertIn("UNCLEAR | docs/a.md was planned", self.audit()["5"])
        self.assertIn("PASS", self.audit("--docs-update", "off")["5"])
        self.head = self.commit("doc", **{"docs/a.md": "x\n"})
        self.assertIn("PASS", self.audit()["5"])
        self.order(docs="something nobody can parse")
        self.assertIn("could not be read", self.audit()["5"])

    def test_an_adr_is_matched_by_its_slug(self):
        self.order(docs="ADR: `docs/adr/0002-use-a-queue.md` Use a queue. Records: D-1. TASK: TASK-1")
        self.assertIn("UNCLEAR", self.audit()["5"])
        self.head = self.commit("adr", **{"docs/adr/0007-use-a-queue.md": "x\n"})
        self.assertIn("PASS", self.audit()["5"])

    def test_the_repro_guard(self):
        self.head = self.commit("t", **{"test_x.py": "def test_x():\n    assert True\n"})
        blob = self.git("rev-parse", f"{self.head}:test_x.py")
        (self.d / "repro.md").write_text("# Repro\n\n## 2 Reproduction\n- Test file: `test_x.py`\n- Test name: test_x\n"
                                         f"- Test blob: {blob}\n- Test source: NIL (x)\n\n## 3 Hypotheses\n")
        self.assertIn("PASS", self.audit()["4"])
        self.head = self.commit("weaken", **{"test_x.py": "def test_x():\n    pass\n"})
        self.assertIn("UNCLEAR | FAIL", self.audit()["4"])


if __name__ == "__main__":
    unittest.main()
