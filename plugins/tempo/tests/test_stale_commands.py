"""The /tempo:stale and /tempo:drop command files and the resume words that drop and revive."""
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def read(rel):
    return (PLUGIN / rel).read_text(encoding="utf-8")


def in_order(test, text, needles):
    pos = 0
    for n in needles:
        at = text.find(n, pos)
        test.assertGreaterEqual(at, 0, f"{n!r} missing or out of order")
        pos = at + len(n)


class CommandTest(unittest.TestCase):
    def test_stale_command_steps(self):
        text = read("commands/stale.md")
        self.assertTrue(text.startswith("---\ndescription:"))
        self.assertIn("argument-hint: [--yes] [--root DIR: adds DIR to the machine-wide scan]", text)
        in_order(self, text, ["scan", "finish", "--dry-run", "--guarded", "without `--dry-run`", "<land> run --task <dir> --docs-only", "<stale> archive"])
        in_order(self, text, ["`<stale> scan", "--dry-run", "<stale> drop --task", "--guarded"])
        self.assertIn("never drop, remove, delete or move anything by hand", text.lower())
        self.assertIn("cleanup.md", text)
        self.assertIn("stale_after_days", text)
        self.assertIn("NOT-ARCHIVED", text)
        self.assertIn("PARTIAL", text)
        self.assertIn("REFUSED", text)

    def test_stale_root_adds_to_the_machine_wide_scan(self):
        lines = read("commands/stale.md").splitlines()
        hint = next(l for l in lines if l.startswith("argument-hint:"))
        step3 = next(l for l in lines if l.startswith("3. "))
        step5 = next(l for l in lines if l.startswith("5. "))
        self.assertIn("adds DIR to the machine-wide scan", hint)
        self.assertIn("never narrows", step3)
        self.assertNotIn("or at that root", step3)
        self.assertIn("every project", step5)

    def test_stale_command_finishes_children_in_their_own_checkout(self):
        text = read("commands/stale.md")
        step = text[text.find("\n3.1 "):text.find("\n4. ")]
        self.assertIn("dropped.children", step)
        self.assertIn("--repo <child checkout> --task <child folder>", step)
        self.assertIn("not a git repo", step)
        seven = text[text.find("\n7. "):text.find("\n7.1 ")]
        self.assertIn("dropped.children", seven)
        self.assertIn("--repo <child checkout> --task <child folder>", seven)
        self.assertIn("not a git repo", seven)
        six = text[text.find("\n6. "):text.find("\n7. ")]
        self.assertIn("parent first", six)
        self.assertNotIn("children first", six)

    def test_drop_and_resume_steps(self):
        drop = read("commands/drop.md")
        self.assertIn("argument-hint: <task> <reason>", drop)
        in_order(self, drop, ["<stale> drop --task", "--why", "REFUSED", "--guarded"])
        self.assertIn("by hand", drop)
        resume = read("commands/resume.md")
        self.assertIn("drop <reason>", resume)
        self.assertIn("<stale> revive --task", resume)
        self.assertIn("`revive`", resume)
        self.assertIn("<stale> drop --task", resume)

    def test_resume_reads_drop_and_revive_first(self):
        resume = read("commands/resume.md")
        at = resume.find("\n2.0.1 ")
        self.assertGreater(at, 0, "no step 2.0.1")
        self.assertLess(at, resume.find("\n2.1 "))
        step = resume[at:resume.find("\n2.1 ")]
        self.assertIn("<stale> drop --task", step)
        self.assertIn("<stale> revive --task", step)
        self.assertIn("never an answer", step)
        for later in ("\n4.0.2 ", "\n4.1 ", "\n5. "):
            self.assertLess(at, resume.find(later), later)
        self.assertNotIn("\n5.4 ", resume)


if __name__ == "__main__":
    unittest.main()
