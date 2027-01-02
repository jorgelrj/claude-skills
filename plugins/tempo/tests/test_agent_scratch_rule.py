"""The shell rules in the agent prompts: scratch folders removed by literal path (five), no zsh expansion flags (all nine).

Claude Code stops `cd ... && rm -rf <glob>` (#235), an rm of a variable set in the same command and `${(f)VAR}`
(#307, #257) with a permission prompt even under bypassPermissions, so an agent that writes one waits on Jorge.

Run: python3 -m unittest discover -s <plugin>/tests -p test_agent_scratch_rule.py -v
"""
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
AGENTS = ["reviewer", "qa", "builder", "reproducer", "integrator"]  # those with a scratch line
ALL = AGENTS + ["architect", "investigator", "scout", "triage"]  # every agent has the Bash tool


class AgentShellRules(unittest.TestCase):
    def rules(self, name):
        text = (PLUGIN / "agents" / f"{name}.md").read_text(encoding="utf-8")
        self.assertIn("\n## Rules", text, name)
        return text, text.split("\n## Rules", 1)[1].split("\n## ", 1)[0].splitlines()

    def test_five_agents_rules_sections_have_the_scratch_rule(self):
        need = ("mktemp -d", "literal absolute path", "later call", "cd X && rm -rf <glob>", "Never")
        for name in AGENTS:
            with self.subTest(agent=name):
                text, lines = self.rules(name)
                self.assertTrue(any(all(n in l for n in need) for l in lines), f"{name}: no Rules line with all of {need}")
                self.assertNotIn("${D:?}", text, name)

    def test_the_investigator_s_browser_profile_lies_in_the_task_folder(self):
        _, lines = self.rules("investigator")  # its Rules let it write nowhere else
        [line] = [l for l in lines if l.startswith("- Browser profiles.")]
        self.assertIn("inside the task folder", line)
        self.assertNotIn("<procs> profile", line)
        self.assertNotIn("scratch folder", line)

    def test_every_agent_rules_section_forbids_zsh_expansion_flags(self):
        self.assertEqual(sorted(ALL), sorted(p.stem for p in (PLUGIN / "agents").glob("*.md")))
        for name in ALL:
            with self.subTest(agent=name):
                _, lines = self.rules(name)
                self.assertTrue(any("${(f)VAR}" in l and "while read -r" in l for l in lines),
                                f"{name}: no Rules line against zsh expansion flags")


if __name__ == "__main__":
    unittest.main()
