"""Tests for tempo_cost.py: what the expensive criteria of a plan cost QA."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
import tempo_cost  # noqa: E402
import tempo_state  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

SPEC = """# Spec: T-9

## 3 Acceptance criteria
- [AC-1] WHEN a, b. Test: t. Live: API GET /x · Evidence: qa/AC-1.http.txt
- [AC-2] WHEN c, d. Test: t. Live: ANDROID /pay · Evidence: qa/AC-2.png. Cost: 3 x 20 = 60 min, the emulator. Design: F-1
- [AC-3] WHEN e, f. Test: t. Live: NONE (guard: x). Cost: 2 x 25 = 40 min, the whole suite
- [AC-4] WHEN g, h. Test: t. Live: IOS /pay · Evidence: qa/AC-4.png
- [AC-5] WHEN i, j. Test: t. Live: WEB /pay · Evidence: qa/AC-5.png. Cost: unknown, no one ran it

## 4 Design
- x
"""


class Cost(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        state_seed.use(self, self.root / "cache")
        self.d = self.root / "T-9"
        self.d.mkdir()
        (self.d / "spec.md").write_text(SPEC, encoding="utf-8")

    def run_it(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tempo_cost.main([str(self.d)])
        return code, out.getvalue().splitlines()

    def test_the_lines_sum_and_a_missing_or_wrong_one_is_named(self):
        code, out = self.run_it()
        self.assertEqual(code, 1)
        self.assertNotIn("AC-1", "\n".join(out))
        self.assertIn("AC-2 | ANDROID | 3 x 20 = 60 min | the emulator.", out)
        self.assertIn("AC-5 | WEB | about 6 min (estimate) | unknown: no one ran it", out)
        self.assertIn("NO COST LINE: AC-4", out)
        self.assertIn("WRONG SUM: AC-3 says 40 min, 2 x 25 is 50", out)
        self.assertEqual(out[-1], "COST: 131 min for QA, 4 expensive criteria")  # 60 + 50 + 15 + 6

    def test_a_cost_line_that_cannot_be_read_is_named(self):
        for said in ("30 runs x 5 min = 150 min, the emulator", "300 x 4 = 1,200 min", "10 x 15 = 2.5 h"):
            (self.d / "spec.md").write_text(f"## 3 Acceptance criteria\n- [AC-1] WHEN a, b. Test: t. Live: ANDROID /a. Cost: {said}\n", encoding="utf-8")
            code, out = self.run_it()
            self.assertEqual(code, 1, said)
            self.assertIn(f"BAD COST LINE: AC-1 says {said}", out)

    def test_a_cost_where_none_counts_is_named_and_an_inch_mark_hides_none(self):
        for text, said in (("Live: WEB x. `Cost: 10 x 15 = 150 min, blocks`", "10 x 15 = 150 min, blocks`"),
                           ("Cost: unknown, slow. Live: API x", "unknown, slow."),
                           ("Cost: 30 runs x 5 min = 150 min, b. Live: API x", "30 runs x 5 min = 150 min, b.")):
            (self.d / "spec.md").write_text(f"## 3 Acceptance criteria\n- [AC-1] WHEN a, b. Test: t. {text}\n", encoding="utf-8")
            code, out = self.run_it()
            self.assertEqual((code, out[-2]), (1, f"BAD COST LINE: AC-1 says {said}"))
            self.assertIn("1 expensive criteria", out[-1])
        (self.d / "spec.md").write_text('## 3 Acceptance criteria\n- [AC-1] WHEN a, b. Test: t. Live: WEB type 5" wide. Cost: 10 x 15 = 150 min, the "q" run\n', encoding="utf-8")
        code, out = self.run_it()
        self.assertEqual((code, out[-1]), (0, "COST: 150 min for QA, 1 expensive criteria"))

    def test_product_text_is_no_cost_line(self):
        (self.d / "spec.md").write_text('## 3 Acceptance criteria\n- [AC-1] WHEN a, show "Cost: 12 EUR". Test: t. Live: WEB /a · Expect: "Cost: 12 EUR"\n'
                                        "- [AC-2] WHEN a, show Cost: 12 EUR. Test: t. Live: IOS /a\n", encoding="utf-8")
        code, out = self.run_it()
        self.assertEqual((code, out[-2:]), (1, ["NO COST LINE: AC-2", "COST: 15 min for QA, 1 expensive criteria"]))

    def test_past_qa_runs_replace_the_default(self):
        for n, minutes in enumerate((40, 60, 50)):  # two criteria each: 20, 30 and 25 minutes
            d = state_seed.seed_task(self.root / "repo" / ".tempo", f"T-{n}", {"task": f"T-{n}"})
            (d / "spec.md").write_text("## 3 Acceptance criteria\n- [AC-1] Live: IOS /a\n- [AC-2] Live: IOS /b\n")
            run = {"role": "qa", "started_at": "2026-12-01T10:00:00.000000Z"}
            tempo_state.keep_agent_runs(d, {f"a{n}": {**run, "ended_at": f"2026-12-01T{10 + minutes // 60}:{minutes % 60:02}:00.000000Z"}})
        out = self.run_it()[1]
        self.assertIn("MINUTES: IOS 25 min (past runs: 3 tasks)", out)
        self.assertIn("MINUTES: ANDROID 15 min (estimate)", out)


if __name__ == "__main__":
    unittest.main()
