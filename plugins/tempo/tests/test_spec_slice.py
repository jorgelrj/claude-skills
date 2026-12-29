"""Tests for tempo_spec_slice.py: each criterion of the Spec, word for word, in exactly one order."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_spec_slice  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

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
        state_seed.use(self, Path(t.name).resolve() / "cache")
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

    def scoped(self, n, paths, depends="NIL", folder=None):
        p = self.order(n, f"- {{{{AC-{n}}}}}", *(["- {{AC-3}}"] if n == 1 else []), folder=folder)
        p.write_text(f"Lane: L · Depends on: {depends} · Worktree: TBD\n" + p.read_text().replace(
            "- cites [AC-1]", f"- IN: {paths}\n- OUT: `src/a.py` (another order)"), encoding="utf-8")

    def test_one_file_in_two_orders_is_refused(self):
        self.scoped(1, "`src/a.py`, `tests/test_a.py`")
        for paths, depends, file in (("`src/a.py`", "NIL", "src/a.py"), ("src/b.py, src/a.py", "WO-01 (start)", "src/a.py"),
                                     ("`src/`", "NIL", "src/a.py"), ("`tests/**/test_*.py`", "NIL", "tests/test_a.py"),
                                     ("`src/{a,b}.py`", "NIL", "src/a.py")):
            self.scoped(2, paths, depends)
            self.run_it()
            self.assertEqual(self.run_it("--check"), (1, f"SLICE: FAIL | {file} is in WO-01 and WO-02\nSLICE: FAIL\n"), paths)
        self.scoped(2, "`src/b.py` (its caller `src/c.py`), `src/a_b.py`")
        self.run_it()
        self.assertEqual(self.run_it("--check")[0], 0)

    def test_a_doc_may_follow_its_owner_and_slices_may_share(self):
        self.scoped(1, "`src/a.py`, `docs/a.md`")
        self.scoped(2, "`src/b.py`, `docs/a.md`", "WO-01 (order)")
        self.assertIn("SLICE: FAIL | docs/a.md is in WO-01 and WO-02", self.run_it()[1])
        self.scoped(2, "`src/b.py`, `docs/a.md`", "WO-01 (start)")
        self.assertEqual(self.run_it()[0], 0)
        (self.d / "wo-02.md").unlink()
        self.scoped(2, "`src/a.py`", folder=self.d.parent / "T-1-s2")
        self.assertEqual(self.run_it()[0], 0)

    def task(self, **more):
        state = tempo_state.new_state("T-1", "FEATURE", "T", "main", "a" * 40)
        state_seed.seed_task(self.d.parent, self.d.name, {**state, "flow_rules": 2, **more})

    def test_a_file_of_a_built_order_may_go_to_one_that_builds_on_it(self):
        self.scoped(1, "`tests/fake.py`")
        self.scoped(2, "`tests/fake.py`", "WO-01 (start)")
        self.task(work_orders={"WO-01": {"status": "BUILDING"}})
        self.assertEqual(self.run_it()[0], 1)
        self.task(work_orders={"WO-01": {"status": "DONE"}})
        self.assertEqual(self.run_it()[0], 0)
        self.scoped(2, "`tests/fake.py`", "WO-01 (order)")
        self.assertEqual(self.run_it()[0], 1)
        self.task(work_orders={"WO-01": {"status": "DONE"}, "WO-02": {"status": "DONE"}})
        self.assertEqual(self.run_it()[0], 0)

    def test_an_order_that_was_only_blocked_is_not_built(self):
        self.scoped(1, "`tests/fake.py`")
        self.scoped(2, "`tests/fake.py`")
        self.task()
        def move(*steps):
            for wo in ("WO-01", "WO-02"):
                for status in steps:
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(tempo_state.main(["wo", str(self.d), wo, "--status", status]), 0)
        move("ISSUED", "BLOCKED", "ISSUED")
        self.assertEqual(self.run_it()[0], 1)
        move("DONE", "ISSUED")  # a fix after DONE: built stays
        self.assertEqual(self.run_it()[0], 0)

    def test_an_older_plan_keeps_the_rule_it_was_made_under(self):
        self.scoped(1, "`src/a.py`")
        self.scoped(2, "`src/a.py`", "WO-01 (order)")
        self.task(flow_rules=1)
        self.assertEqual(self.run_it()[0], 0)
        self.scoped(2, "`src/a.py`")
        self.assertEqual(self.run_it()[0], 1)

    def test_a_dot_file_and_a_name_with_no_extension_are_paths(self):
        for paths, file in (("`.env.example`", ".env.example"), ("`src/b.py`, `gradlew`", "gradlew"), (".eslintrc.json", ".eslintrc.json"), ("`.env`", ".env")):
            self.scoped(1, paths)
            self.scoped(2, paths)
            self.assertIn(f"SLICE: FAIL | {file} is in WO-01 and WO-02", self.run_it()[1])
        for n in (1, 2):  # a symbol named beside its file is no path
            self.scoped(n, f"`src/{n}.py`: `refund_total` (`Order`), its caller `total`")
        self.assertEqual(self.run_it()[0], 0)
        for note in (": add `load`, `save`", " add `load`, `save`", " - rename `foo` and `bar`", ", new `Cart` type"):
            for n in (1, 2):
                self.scoped(n, f"`src/{n}.py`{note}")
            self.assertEqual(self.run_it()[0], 0, note)
        for n in (1, 2):
            self.scoped(n, f"`load`, `save` in `src/{n}.ts`")
        self.assertEqual(self.run_it()[0], 0)

    def test_no_spec_is_nil(self):
        (self.d / "spec.md").unlink()
        self.assertEqual(self.run_it(), (0, "SLICE: NIL (no spec.md)\n"))
        self.scoped(1, "`src/a.py`")
        self.scoped(2, "`src/a.py`")
        self.assertEqual(self.run_it(), (1, "SLICE: FAIL | src/a.py is in WO-01 and WO-02\n"))


if __name__ == "__main__":
    unittest.main()
