"""The browser profile rule in the agent prompts (#427): a check's throwaway profile is deleted when the check ends.

QA scripts opened Chrome with a new `mkdtemp` profile per page and nothing deleted them: the only rule on scratch
folders ends "or leave it", and none named a browser profile. This reads the prompts only; no folder is touched.

Run: python3 -m unittest discover -s <plugin>/tests -p test_browser_profile_rule_repro.py -v
"""
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
MAY_DRIVE_A_BROWSER = ("qa", "builder", "reproducer", "reviewer", "integrator", "investigator")


def profile_rules(name):
    """The lines on browser profiles in the agent's Rules section, as one lower-case text."""
    text = (PLUGIN / "agents" / f"{name}.md").read_text(encoding="utf-8")
    rules = text.split("\n## Rules", 1)[1].split("\n## ", 1)[0].lower()
    return "\n".join(l for l in rules.splitlines() if re.search(r"browser.*profile|profile.*browser", l))


class BrowserProfileRule(unittest.TestCase):
    def test_a_browser_profile_is_deleted_when_its_check_ends(self):
        for name in MAY_DRIVE_A_BROWSER:
            with self.subTest(agent=name):
                rule = profile_rules(name)
                self.assertTrue(rule, f"{name}: no Rules line says what happens to a browser profile made for a check")
                self.assertRegex(rule, r"\b(one|single)\b", f"{name}: not one profile per check")
                self.assertRegex(rule, r"\b(delete|remove)", f"{name}: the profile is not deleted")
                self.assertRegex(rule, r"\bfail", f"{name}: a check that fails may keep its profile")
                self.assertRegex(rule, r"\b(never|not|no)\b[^.]*\b(leave|left|keep|kept|cover)",
                                 f"{name}: 'or leave it' still covers the profile")
        with self.subTest(agent="qa", when="round"):
            self.assertRegex(profile_rules("qa"), r"\bround\b", "qa: no latest moment, the end of the QA round")


if __name__ == "__main__":
    unittest.main()
