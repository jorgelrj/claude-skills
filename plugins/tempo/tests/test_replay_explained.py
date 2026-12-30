"""Tests for tempo_replay_explained.py: each mismatch of the replay that is explained names its class, its rule and its reason.

Run: python3 plugins/tempo/tests/run_tests.py test_replay_explained
"""
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import _skill  # noqa: E402
import tempo_flow  # noqa: E402
import tempo_replay  # noqa: E402
import tempo_replay_explained  # noqa: E402


class Rows(unittest.TestCase):
    def test_each_row_has_a_shape_a_class_a_rule_that_exists_and_a_reason(self):
        rules = set(tempo_flow.RULES) | _skill.numbers()
        self.assertTrue(tempo_replay_explained.EXPLAINED)
        for shape, row in tempo_replay_explained.EXPLAINED.items():
            with self.subTest(shape):
                stage, code, event = shape
                self.assertIn(stage, tempo_replay.MOVED)
                self.assertTrue(code and event)
                kind, rule, reason = row
                self.assertIn(kind, ("OLD-FLOW", "DEPARTED", "MISSING-INPUT"))
                self.assertIn(rule, rules)
                self.assertGreater(len(reason.split()), 3)

    def test_the_replay_reads_the_table(self):
        self.assertIs(tempo_replay.EXPLAINED, tempo_replay_explained.EXPLAINED)


if __name__ == "__main__":
    unittest.main()
