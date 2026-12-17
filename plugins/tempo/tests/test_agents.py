"""Tests for the agent files' shared rules: the refused-write fallback (document-standard §7,
orchestrator 5.2.3, issue #156) is stated by every agent that writes an artifact, in the same form
the orchestrator reads.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
AGENTS = PLUGIN / "agents"
STANDARD = PLUGIN / "skills" / "document-standard" / "SKILL.md"
ORCHESTRATOR = PLUGIN / "skills" / "orchestrator" / "SKILL.md"

MARKERS = ("WRITE-REFUSED: <absolute path>", "=== FILE <absolute path> ===", "=== END FILE ===")


def frontmatter_tools(text):
    m = re.search(r"^tools:\s*(.+)$", text, re.M)
    return {t.strip() for t in m.group(1).split(",")} if m else set()


class RefusedWriteTest(unittest.TestCase):
    def test_every_writing_agent_states_the_fallback(self):
        writers = []
        for p in sorted(AGENTS.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if not frontmatter_tools(text) & {"Write", "Edit"}:
                self.assertNotIn("WRITE-REFUSED", text, p.name)
                continue
            writers.append(p.stem)
            lines = [l for l in text.splitlines() if l.startswith("- Refused write:")]
            self.assertEqual(len(lines), 1, f"{p.name}: one Refused write rule")
            for marker in MARKERS:
                self.assertIn(marker, lines[0], p.name)
            self.assertIn("document-standard §7", lines[0], p.name)
            self.assertIn("TEMPO guard:", lines[0], p.name)
        self.assertGreaterEqual(len(writers), 9, writers)

    def test_standard_and_orchestrator_use_the_same_form(self):
        std = STANDARD.read_text(encoding="utf-8")
        sec = std[std.index("## 7 Refused write"):]
        for marker in MARKERS:
            self.assertIn(marker, sec)
        orch = ORCHESTRATOR.read_text(encoding="utf-8")
        rule = next(l for l in orch.splitlines() if l.startswith("5.2.3 "))
        for marker in ("WRITE-REFUSED: <path>", "=== FILE <path> ===", "=== END FILE ==="):
            self.assertIn(marker, rule)
        self.assertIn("document-standard §7", rule)


if __name__ == "__main__":
    unittest.main()


class RunInTest(unittest.TestCase):
    def test_every_agent_that_runs_code_passes_in(self):
        """Review of PR 160: the reviewer ran `<run>` with no `--in` rule; the reproducer's rule had a backtick typo."""
        runners = []
        for p in sorted(AGENTS.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if "<run>" not in text:
                continue
            runners.append(p.stem)
            rules = [l for l in text.splitlines() if l.startswith("- Pass `--in <") and "on every `<run>` call" in l]
            self.assertEqual(len(rules), 1, f"{p.name}: one --in rule")
            self.assertRegex(rules[0], r"^- Pass `--in <[^`<>]+>` on every", p.name)
            for part in ("your Bash folder can reset to the main checkout", "AT: <the tree it ran in>", "`WRONG TREE` (exit 2)"):
                self.assertIn(part, rules[0], p.name)
        self.assertTrue({"builder", "integrator", "qa", "reproducer", "reviewer"} <= set(runners), runners)


COMMANDS = PLUGIN / "commands"


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return dict(re.findall(r"^([\w-]+):\s*(.*)$", m.group(1), re.M)) if m else {}


class EntryPointsTest(unittest.TestCase):
    """Per-run --base, --draft, --onto and --from, /tempo:qa and /tempo:investigate (orchestrator 1.0.5 to 1.0.8, 12, 13)."""

    def test_feature_bug_and_plan_take_the_run_flags(self):
        for name, flags in (("feature", ("--base <branch>", "--draft", "--onto <task-id>", "--from <inv-id>")),
                            ("bug", ("--base <branch>", "--draft", "--onto <task-id>", "--from <inv-id>")),
                            ("plan", ("--base <branch>", "--draft", "--from <inv-id>"))):
            text = (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            hint = frontmatter(text)["argument-hint"]
            for flag in flags:
                self.assertIn(f"[{flag}]", hint, name)
            for section in ("1.0.5", "1.0.6", "1.0.8") + (("1.0.7",) if "--onto" in hint else ()):
                self.assertIn(f"orchestrator {section}", text, (name, section))
        self.assertNotIn("--onto", (COMMANDS / "plan.md").read_text(encoding="utf-8"))  # a plan has no PR to adjust

    def test_report_only_commands_point_at_their_orchestrator_section(self):
        for name, section in (("qa", "section 12"), ("investigate", "section 13")):
            text = (COMMANDS / f"{name}.md").read_text(encoding="utf-8")
            fm = frontmatter(text)
            self.assertTrue(fm.get("description") and fm.get("argument-hint"), name)
            self.assertIn(section, text, name)
        orch = ORCHESTRATOR.read_text(encoding="utf-8")
        for heading in ("## 12 Standalone QA (`/tempo:qa`)", "## 13 Standalone investigation (`/tempo:investigate`)"):
            self.assertIn(heading, orch)
        for rule in ("1.0.5 Base", "1.0.6 Draft", "1.0.7 PR adjustment", "1.0.8 From an investigation", "0.21 Investigation script"):
            self.assertIn("\n" + rule, orch)
        self.assertIn("| GATE-CRITERIA |", orch)

    def test_the_investigator_is_read_only_and_has_both_modes(self):
        text = (AGENTS / "investigator.md").read_text(encoding="utf-8")
        self.assertNotIn("Edit", frontmatter_tools(text))
        self.assertIn("## Mode QUESTIONS", text)
        for doc in ("hypotheses.md", "investigation.md"):
            self.assertIn(f"`.tempo/<task-id>/{doc}`", text)

    def test_qa_has_a_standalone_mode_that_maps_failures_to_the_pr_author(self):
        text = (AGENTS / "qa.md").read_text(encoding="utf-8")
        sec = text[text.index("## Mode STANDALONE"):text.index("## Rules")]
        for part in ("criteria.md", "`PR author`", "NOT RUN: <why>", "never to a Work Order"):
            self.assertIn(part, sec)
