"""Rule text of the repro guard's test source hash (issue #227): every place that states it."""
import unittest
from pathlib import Path

import _agents

PLUGIN = Path(__file__).resolve().parents[1]
ORCH = PLUGIN / "skills" / "orchestrator" / "references" / "bug.md"
INTEGRATE = PLUGIN / "skills" / "orchestrator" / "references" / "integrate.md"
STATE = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_state.py"
REVIEWER, REPRODUCER, INTEGRATOR = "reviewer", "reproducer", "integrator"  # agents: read with their Mode files
TEMPLATE = PLUGIN / "skills" / "artifact-templates" / "templates" / "repro.md"


def text(p):
    return _agents.text(p) if isinstance(p, str) else p.read_text(encoding="utf-8")


def line(p, start):
    ls = [l for l in text(p).splitlines() if l.startswith(start)]
    assert len(ls) == 1, f"{p}: one line starting {start!r}, got {len(ls)}"
    return ls[0]


class ReproRulesTest(unittest.TestCase):
    def test_orchestrator_guard_runs_the_helper_and_keeps_the_blob_fallback(self):
        g = line(ORCH, "- Repro guard.")
        for w in ("tempo_repro.py", "Test source", "Test blob", "fallback"):
            self.assertIn(w, g)
        self.assertIn("- Old repro tests.", text(ORCH))

    def test_ac5_old_repro_files_keep_the_blob_and_from_commit_rules(self):
        g = line(ORCH, "- Repro guard.")
        self.assertIn("(from Commit)", g)
        self.assertIn("no Test source", g)
        self.assertIn("without its mark", g)
        old = line(ORCH, "- Old repro tests.")
        self.assertIn("which hash failed", old)
        self.assertIn("(from Commit)", old)

    def test_f3_guard_line_states_the_condition_and_the_script_case(self):
        g = line(ORCH, "- Repro guard.")
        self.assertIn("When §2 Test blob or Test source is not NIL", g)
        self.assertIn("a script repro (Test blob and Test source NIL) has no guard", g)

    def test_orchestrator_baseline_update_moves_both_hashes(self):
        t = text(INTEGRATE)
        self.assertIn("set §2 Test source and Test blob to its SOURCE and BLOB", t)

    def test_reproducer_step_7_records_the_source_hash(self):
        s = line(REPRODUCER, "7. IF reproduced")
        for w in ("Test source", "tempo_repro.py", "Test blob", "NIL"):
            self.assertIn(w, s)

    def test_template_has_a_test_source_line(self):
        t = text(TEMPLATE)
        self.assertIn("- Test source:", t)
        self.assertIn("recorded in §2 Test source and Test blob", t)

    def test_the_repro_change_lens_replies_source_next_to_blob(self):
        reply = line(REVIEWER, "- REPRO-CHANGE: `REPRO-CHANGE: FOLLOWS-BASE")
        self.assertIn("SOURCE:", reply)
        self.assertIn("BLOB:", reply)
        self.assertIn("6.3 REPRO-CHANGE, instead of steps 2 to 7. Write nothing", text(REVIEWER))
        self.assertIn("only the hunks inside the named test", text(REVIEWER))

    def test_integrator_reports_the_source_hash(self):
        i = line(INTEGRATOR, "5.1 Reproduction test given")
        self.assertIn("SOURCE", i)
        self.assertIn("tempo_repro.py", i)

    def test_state_usage_and_hash_help_name_the_test_source_hash(self):
        t = text(STATE)
        self.assertIn("the head's test source hash", t)
        self.assertIn("the test source hash (4, or its blob", t)

    def test_ac7_reproducer_prefers_a_new_test_file(self):
        t = text(REPRODUCER)
        lines = [l for l in t.splitlines() if "test_<area>_repro.py" in l]
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("1.2"), lines[0])
        self.assertIn("steps 2 and 3", lines[0])
        self.assertIn("new test file of its own", lines[0])
        known = [l for l in t.splitlines() if l.startswith("2. Known issue")]
        self.assertEqual(len(known), 1)
        self.assertNotIn("test_<area>_repro.py", known[0])


if __name__ == "__main__":
    unittest.main()
