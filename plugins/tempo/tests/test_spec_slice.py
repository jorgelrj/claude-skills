"""Tests for tempo_spec_slice.py: each criterion of the Spec, word for word, in exactly one order."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_spec_slice  # noqa: E402

SPEC = """# Spec: T-1

## 1 Assumptions and open decisions
- [AC-9] is only mentioned here

## 3 Acceptance criteria
- [AC-1] WHEN a, the system shall b. Test: t. Live: API /x
- [AC-2] WHEN c, the system shall d.
  Test: t2. Live: NONE (guard: x)

- [AC-3] third

## 4 Design
- x
"""


class Slice(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name).resolve() / "T-1"
        self.d.mkdir()
        (self.d / "spec.md").write_text(SPEC)

    def order(self, n, *lines, folder=None):
        p = (folder or self.d) / f"wo-0{n}.md"
        p.parent.mkdir(exist_ok=True)
        p.write_text("# Work Order: T-1\n\n## 2 Criteria\n" + "\n".join(lines) + "\n\n## 3 Scope\n- cites [AC-1]\n")
        return p

    def run_it(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tempo_spec_slice.main([str(self.d), *extra])
        return code, out.getvalue()

    def test_placeholders_are_filled_word_for_word(self):
        one = self.order(1, "- Assumptions: A-1", "- {{AC-1}}", "- {{AC-2}}")
        two = self.order(2, "{{AC-3}}")
        self.assertEqual(self.run_it(), (0, "FILLED wo-01.md: AC-1 AC-2\nFILLED wo-02.md: AC-3\nSLICE: OK 3 criteria in 2 orders\n"))
        self.assertIn("- Assumptions: A-1\n- [AC-1] WHEN a, the system shall b. Test: t. Live: API /x\n"
                      "- [AC-2] WHEN c, the system shall d.\n  Test: t2. Live: NONE (guard: x)\n\n## 3 Scope", one.read_text())
        self.assertIn("- [AC-3] third\n", two.read_text())
        self.assertEqual(self.run_it("--check")[0], 0)

    def test_an_amended_spec_reaches_the_orders(self):
        one = self.order(1, "- {{AC-1}}", "- {{AC-2}}", "- {{AC-3}}")
        self.run_it()
        (self.d / "spec.md").write_text(SPEC.replace("  Test: t2.", "  Test: t2b.\n  More."))
        before = one.read_text()
        self.assertEqual(self.run_it("--check"), (1, "STALE AC-2: wo-01.md\nSLICE: FAIL\n"))
        self.assertEqual(one.read_text(), before)
        self.assertIn("UPDATED wo-01.md: AC-2\n", self.run_it()[1])
        self.assertIn("  Test: t2b.\n  More. Live: NONE (guard: x)\n- [AC-3] third", one.read_text())

    def test_missing_twice_and_unknown_fail(self):
        self.order(1, "- {{AC-1}}", "- {{AC-2}}", "- {{AC-8}}")
        self.order(2, "- {{AC-2}}")
        code, out = self.run_it()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines()[-4:], ["UNKNOWN AC-8: wo-01.md", "TWICE AC-2: wo-01.md wo-02.md", "MISSING AC-3", "SLICE: FAIL"])

    def test_the_orders_of_a_split_task_count(self):
        self.order(1, "- {{AC-1}}", "- {{AC-2}}", folder=self.d.parent / "T-1-s1")
        self.order(1, "- {{AC-3}}", folder=self.d.parent / "T-1-s2")
        self.assertIn("SLICE: OK 3 criteria in 2 orders", self.run_it()[1])

    def test_no_spec_is_nil(self):
        (self.d / "spec.md").unlink()
        self.assertEqual(self.run_it(), (0, "SLICE: NIL (no spec.md)\n"))


if __name__ == "__main__":
    unittest.main()
