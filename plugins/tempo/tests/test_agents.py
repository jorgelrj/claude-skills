"""Tests for the agent files' shared rules: the refused-write fallback (document-standard §7,
orchestrator 5.2.3, issue #156) is stated by every agent that writes an artifact, in the same form
the orchestrator reads; and every frontmatter key is one Claude Code applies to a plugin agent.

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


# Frontmatter keys Claude Code reads in an agent file. `effort` is honoured for plugin agents too: checked on
# Claude Code 2.1.351 with a probe plugin, whose subagent transcripts recorded the frontmatter's effort (low, max).
AGENT_KEYS = {"name", "description", "tools", "disallowedTools", "model", "effort", "color", "maxTurns", "skills",
              "memory", "background", "isolation"}
PLUGIN_IGNORED = {"hooks", "mcpServers", "permissionMode"}  # Claude Code ignores these in a plugin's agents
MODELS = {"sonnet", "opus", "haiku", "fable", "inherit"}
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
TOOLS = {"Read", "Grep", "Glob", "Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Skill"}


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter"
    out = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[k.strip()] = v.strip()
    return out


class FrontmatterTest(unittest.TestCase):
    def test_every_key_is_one_claude_code_applies_to_a_plugin_agent(self):
        files = sorted(AGENTS.glob("*.md"))
        self.assertGreaterEqual(len(files), 10)
        for p in files:
            fm = frontmatter(p.read_text(encoding="utf-8"))
            self.assertEqual(set(fm) - AGENT_KEYS, set(), f"{p.name}: unknown frontmatter keys")
            self.assertFalse(set(fm) & PLUGIN_IGNORED, f"{p.name}: a key Claude Code ignores for plugin agents")
            self.assertEqual(fm.get("name"), p.stem, p.name)
            self.assertTrue(fm.get("description"), p.name)
            self.assertTrue(fm.get("model") in MODELS or fm.get("model", "").startswith("claude-"), p.name)
            if "effort" in fm:
                self.assertIn(fm["effort"], EFFORTS, p.name)
            self.assertEqual(frontmatter_tools(p.read_text(encoding="utf-8")) - TOOLS, set(), p.name)

    def test_the_checker_catches_a_bad_key(self):
        fm = frontmatter("---\nname: x\nmodel: opus\neffort: lowest\npermissionMode: plan\n---\nbody\n")
        self.assertIn("permissionMode", set(fm) & PLUGIN_IGNORED)
        self.assertNotIn(fm["effort"], EFFORTS)
