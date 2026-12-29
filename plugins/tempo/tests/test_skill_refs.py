"""The orchestrator skill and its references/: every cited rule exists, every pointer leads to the rule, and the skill stays small.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import tempfile
import unittest
from pathlib import Path

import _skill

PLUGIN = Path(__file__).resolve().parents[1]
ORCH = _skill.ORCH
REFERENCES = ORCH / "references"
# A number after one of these is another document's: `docs skill §7.8`, `triage-rubric 3.11.6`, `resume step 4.2`, `qa 1.4.1`.
OTHERS = re.compile(r"(?:rubric|review-rules|document-standard|skill|config|qa|resume|architect|builder|integrator|reviewer|"
                    r"triage|campaign|fleet|HANDOFF|SPEC|AMEND|PLAN|MERGE|before|TEMPO|older than)(?: step)?s?,? *§? *$")
NUMBER = re.compile(r"(?<![\w.#/-])(\d+(?:\.\d+)+)(?![\w%])")
LIMIT = 215_000


def cited(text):
    """[(number, the words before it)] of the rules a text cites by number; its code and its own line numbers left out."""
    text = re.sub(r"`[^`\n]*`", "`x`", text)
    out = []
    for m in NUMBER.finditer(text):
        before = text[text.rfind("\n", 0, m.start()) + 1:m.start()]
        if not before.strip(" -#"):
            continue  # the line's own number
        out.append((m[1], before))
    return out


class SkillReferences(unittest.TestCase):
    def setUp(self):
        self.numbers = _skill.numbers()
        self.files = [ORCH / "SKILL.md", *sorted(REFERENCES.glob("*.md"))]

    def test_every_cited_rule_exists(self):
        missing, seen = [], 0
        for p in self.files:
            for n, before in cited(p.read_text(encoding="utf-8")):
                if OTHERS.search(before):
                    continue
                seen += 1
                step = re.search(r"(\d+(?:\.\d+)+) steps? (?:[\d.]+(?:,| and| to) )*$", before)
                if n not in self.numbers and not (step and f"{step[1]}.{n}" in self.numbers) and "docs skill" not in before[-40:]:
                    missing.append(f"{p.name}: {before[-50:]}{n}")
        self.assertGreater(seen, 700)
        self.assertEqual(missing, [])

    def test_every_rule_that_other_files_cite_exists(self):
        missing, seen = [], 0
        for folder, kind in (("commands", "*.md"), ("agents", "*.md"), ("hooks", "*.py"), ("skills", "**/*.md"), ("skills", "**/*.py"),
                             ("docs", "*.md")):
            for p in sorted((PLUGIN / folder).glob(kind)):
                for m in re.finditer(r"orchestrator(?: skill)?(?:'s)?(?: section| step)? §?(\d+(?:\.\d+)*)", p.read_text(encoding="utf-8")):
                    seen += 1
                    if m[1] not in self.numbers:
                        missing.append(f"{p.relative_to(PLUGIN)}: {m[0]}")
        self.assertGreater(seen, 60)
        self.assertEqual(missing, [])

    def test_every_pointer_leads_to_the_rule(self):
        """A line of the skill that names a file under references/ stands for the rule of its own number, which that file holds."""
        named, head = set(), ""
        for line in (ORCH / "SKILL.md").read_text(encoding="utf-8").splitlines():
            m = re.match(r"(?:#{2,4} | *- |)(\d+(?:\.\d+)*) ", line)
            if line.startswith("#"):
                head = m[1] if m else ""
            for f in re.findall(r"`references/([\w-]+\.md)`", line):
                named.add(f)
                text = (REFERENCES / f).read_text(encoding="utf-8")
                n = m[1] if m else head
                self.assertRegex(text, rf"(?m)^(?:#{{2,4}} | *- |){re.escape(n)} ", f"{f} does not hold {n}")
        self.assertEqual(named, {p.name for p in REFERENCES.glob("*.md")}, "a file the skill never names is never read")

    def test_the_skill_stays_small(self):
        self.assertLessEqual(len((ORCH / "SKILL.md").read_bytes()), LIMIT)
        for p in REFERENCES.glob("*.md"):
            self.assertLess(len(p.read_bytes()), 20_000, p.name)


class Sections(unittest.TestCase):
    def test_every_reader_takes_a_heading_inside_a_fence_as_quoted_text(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"))
        import tempo_asks, tempo_evidence, tempo_findings, tempo_notify, tempo_search, tempo_spec_slice  # noqa: E401
        check_doc = tempo_findings.check_doc
        text = "# Doc\n\n## 3 Scope\n- one\n```\n## 4 Quoted\n- no\n```\n- two\n\n## 4 Real\n- four\n"
        lines = text.splitlines()
        first, end = tempo_spec_slice.section(lines, 3)
        for body in ("\n".join(lines[first:end]), tempo_asks._section(text, 3), tempo_notify.section(text, 3), tempo_search.section(text, 3)):
            self.assertIn("- two", body)
            self.assertNotIn("- four", body)
        nested = "# Doc\n\n## 2 Found\n````md\n## 3 Quoted\n```sh\nx\n```\n## 6 Answer\na\n````\n- after\n\n## 6 Answer\nNIL\n"  # ```` quotes ```
        self.assertIn("- after", tempo_asks._section(nested, 2))
        with tempfile.TemporaryDirectory() as tmp:
            esc = Path(tmp) / "esc-1.md"
            esc.write_text(nested)
            self.assertFalse(check_doc.answered_by_jorge(esc))
            esc.write_text(nested.replace("NIL", "a, 2026-12-29"))
            self.assertTrue(check_doc.answered_by_jorge(esc))
        label = "# Doc\n\n## 1 One\n- Output: ```\n  x\n  ```\n\n## 2 Two\n- `a` and ``` in words\n- two\n"  # a fence may open after its label
        self.assertIn("- two", tempo_asks._section(label, 2))
        self.assertIsNone(check_doc.tempo_fence.fences(label.splitlines())[1])
        inline = "# Doc\n\n## 1. Question\n  ```cmd```\n- one\n\n## 3 Scope\n  ```cmd```\n- two\n"  # a fence on one line hides nothing
        self.assertIn("- one", tempo_asks._section(inline, 1))
        self.assertIn("- two", tempo_notify.section(inline, 3))
        found = tempo_evidence.sections(text)
        self.assertEqual((found[3][-1], found[4]), ("two", ["four"]))
        self.assertEqual(tempo_asks._section(text.replace("```\n- two", "- two"), 4), "- no\n- two")  # a fence left open quotes nothing


if __name__ == "__main__":
    unittest.main()
