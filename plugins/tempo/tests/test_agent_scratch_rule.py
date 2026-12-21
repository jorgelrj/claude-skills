"""The scratch rule in six agent prompts: a fresh `mktemp -d` folder, removed by absolute path, never `cd X && rm -rf <glob>` (#235).

Claude Code stops `cd ... && rm -rf <glob>` with a permission prompt even under bypassPermissions, so an agent that
resets a throwaway repo that way waits on Jorge.

Run: python3 -m unittest discover -s <plugin>/tests -p test_agent_scratch_rule.py -v
"""
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
AGENTS = ["reviewer", "qa", "builder", "reproducer", "verifier", "integrator"]


class AgentScratchRule(unittest.TestCase):
    def test_each_agent_rules_section_has_the_scratch_rule(self):
        for name in AGENTS:
            with self.subTest(agent=name):
                text = (PLUGIN / "agents" / f"{name}.md").read_text(encoding="utf-8")
                self.assertIn("\n## Rules", text, name)
                rules = text.split("\n## Rules", 1)[1].split("\n## ", 1)[0]
                lines = [l for l in rules.splitlines() if "mktemp -d" in l]
                self.assertTrue(lines, f"{name}: no mktemp -d line in Rules")
                ok = [l for l in lines if "${D:?}" in l and "cd X && rm -rf <glob>" in l and "Never" in l]
                self.assertTrue(ok, f"{name}: no Rules line with mktemp -d, ${{D:?}} and the forbidden cd + rm -rf <glob>")


if __name__ == "__main__":
    unittest.main()
