"""The orchestrator skill and its references/: every cited rule exists, every pointer leads to the rule, and the skill stays small.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import unittest
from pathlib import Path

import _skill

PLUGIN = Path(__file__).resolve().parents[1]
ORCH = _skill.ORCH
REFERENCES = ORCH / "references"
# A number after one of these is another document's: `docs skill §7.8`, `triage-rubric 3.11.6`, `resume step 4.2`, `qa 1.4.1`.
OTHERS = re.compile(r"(?:rubric|review-rules|document-standard|skill|config|qa|resume|architect|builder|integrator|verifier|reviewer|"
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


if __name__ == "__main__":
    unittest.main()
