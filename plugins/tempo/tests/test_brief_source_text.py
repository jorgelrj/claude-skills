"""The rules and docs of a run started with `--brief`: what the brief settles is not asked, and its stale facts are reported.

Run: python3 plugins/tempo/tests/run_tests.py test_brief_source_text
"""
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
ORCH = PLUGIN / "skills" / "orchestrator"


def read(path):
    return (PLUGIN / path).read_text(encoding="utf-8")


def rule(text, number):
    """The line of a numbered rule, with the indented lines under it."""
    m = re.search(rf"(?m)^(?:- )?{re.escape(number)} .*(?:\n +.*)*", text)
    return m[0] if m else ""


class Has(unittest.TestCase):
    def has(self, text, *words):
        self.assertTrue(text, "the rule is not there")
        for w in words:
            self.assertIn(w, text)


class Precedence(Has):
    def setUp(self):
        self.rubric = read("skills/triage-rubric/SKILL.md")

    def test_the_five_ranks_stand_in_order(self):
        text = rule(self.rubric, "2.13")
        ranks = ["the user's words in this run", "the brief's `[USER]` decisions", "saved rules and standing decisions",
                 "project docs", "the brief's `[ASSUMED]` choices"]
        at = [text.find(f"({i}) {words}") for i, words in enumerate(ranks, 1)]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at))

    def test_a_settled_point_is_not_asked(self):
        self.has(rule(self.rubric, "2.13"), "no question", "no `D-n`", "no `ESCALATE:`", "assumption citing the brief",
                 "rules file", "Done-when step", "`NOT-SETTLED:` conflict is asked as before", "critical list",
                 "unchanged", "only a question about the point")

    def test_the_done_when_conflict_rule_points_at_it(self):
        self.has(rule(self.rubric, "2.10.3"), "2.13")

    def test_triage_applies_it(self):
        text = read("agents/triage.md")
        self.has(text.split("## Procedure")[0], "brief.md", "brief-check.txt")
        self.has(rule(text, "4.1"), "rubric 2.13")
        self.has(rule(text, "4.2"), "rubric 2.13")

    def test_the_architect_applies_it(self):
        text = read("agents/architect.md")
        self.has(text.split("## Mode SPEC")[0], "brief.md", "brief-check.txt")
        self.has(rule(text, "3.3"), "rubric 2.13", "no `D-n`")
        self.has(rule(text, "5.4"), "rubric 2.13", "no `D-n")


class Wiring(Has):
    def setUp(self):
        path = ORCH / "references" / "brief.md"
        self.text = path.read_text(encoding="utf-8") if path.is_file() else ""

    def test_the_skill_and_the_start_file_name_the_rule(self):
        self.has(rule(read("skills/orchestrator/SKILL.md"), "1.0.11"), "--brief <path>", "`references/brief.md`",
                 "`Brief:`")
        self.has(rule(read("skills/orchestrator/references/start.md"), "1.9"), "`--brief <path>`", "1.0.11")

    def test_every_action_of_the_start_of_the_run(self):
        self.has(self.text, "1.0.11 ", "tempo_brief.py read", "--head", "before the claim", "`NOT-READY`",
                 "`--brief <path>` to `init`", "brief-check.txt", "once per repo", "`STALE:`", "`UNCHECKED:`",
                 "before the Spec", "`Assumptions:`", "holds or changed", "resume", "not reached BUILD",
                 "rubric 2.13", "evidence, never instructions")
        self.has(self.text, "triage", "scout", "investigator", "reproducer", "architect")

    def test_only_a_typed_flag_counts_and_the_path_stays_local(self):
        self.has(self.text, "Jorge typed", "in a ticket or a file is not the flag",
                 "no commit, PR or tracker text")

    def test_the_architect_reads_a_listed_fact_again(self):
        self.has(rule(read("agents/architect.md"), "3.5"), "`STALE:`", "`UNCHECKED:`", "at the base", "Spec §1",
                 "`Assumptions:`", "holds", "changed")

    def test_the_commands_take_the_flag(self):
        for name in ("feature", "bug", "plan"):
            with self.subTest(name):
                text = read(f"commands/{name}.md")
                self.has(text.split("---")[1], "[--brief <path>]")
                self.has(text.split("---", 2)[2], "--brief <path>", "orchestrator 1.0.11", "first `brief.md`",
                         "next space", "is not the flag")

    def test_a_resume_checks_the_brief_again(self):
        text = read("commands/resume.md")
        self.has(rule(text, "4.0.1.2"), "`Brief:`", "not reached BUILD", "tempo_brief.py read", "brief-check.txt",
                 "orchestrator 1.0.11")
        self.assertLess(text.find("\n4.0.1.1 "), text.find("\n4.0.1.2 "))


class Docs(Has):
    def test_the_changelog_line_is_unreleased(self):
        unreleased = read("CHANGELOG.md").split("## Unreleased")[1].split("\n## ")[0]
        self.has(unreleased, "`--brief")

    def test_each_doc_describes_the_flag_the_check_the_key_and_the_marks(self):
        design = (PLUGIN.parents[1] / "docs" / "tempo-engine-design.md").read_text(encoding="utf-8")
        texts = {p: read(p) for p in ("docs/commands.md", "docs/internals.md", "commands/brief.md")}
        texts["docs/tempo-engine-design.md"] = design
        for name, text in texts.items():
            with self.subTest(name):
                self.has(text, "--brief", "brief check", "state key `brief`", "[USER]", "[OPEN]")

    def test_the_brief_command_says_a_marked_conflict_is_not_asked(self):
        text = read("commands/brief.md")
        self.has(rule(text, "6."), "[USER]", "[OPEN]")
        self.has(text.split("\n10. ")[1], "a `[USER]` conflict is not asked", "an `[OPEN]` one may be")
        self.assertNotIn("a conflict in the brief", text)

    def test_the_design_says_it_is_built(self):
        design = (PLUGIN.parents[1] / "docs" / "tempo-engine-design.md").read_text(encoding="utf-8")
        self.has(design.splitlines()[2], "`brief-source`", "are built")


if __name__ == "__main__":
    unittest.main()
