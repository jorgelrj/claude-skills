"""Reproduction for issue #227: the bug flow's repro guard compares the whole test file's blob, so a
correct fix that edits the same file as the reproduction test fails the guard, while the test itself
is byte-identical.

The case is the one from #216: the reproducer added a test class to tests/test_dash.py, and the fix
had to change the helper run_js() in that same file. The guard rule (orchestrator 3.4, AUDIT
check 4, reproducer REPRODUCE step 7, the repro.md template's §2) must compare the reproduction
test's own source (decided for #227: a test source hash, the AST source segment of the function or
class named in §2 Test name), so this fix passes and an edit to the test still fails.

Run: python3 -m unittest discover -s <plugin>/tests -p test_repro_guard.py -v
"""
import ast
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

import _agents

PLUGIN = Path(__file__).resolve().parents[1]
ORCHESTRATOR = PLUGIN / "skills" / "orchestrator" / "references" / "bug.md"
AUDIT = PLUGIN / "skills" / "orchestrator" / "scripts" / "tempo_audit.py"
REPRODUCER = "reproducer"  # the agent, read with its Mode files
TEMPLATE = PLUGIN / "skills" / "artifact-templates" / "templates" / "repro.md"

REPRO_FILE = '''import unittest


def run_js(page, script):
    return page.evaluate(script)


class PageWithAStubEngine(unittest.TestCase):
    def test_reorient_keeps_the_panel(self):
        self.assertEqual(run_js(None, "panel()"), "kept")
'''

# The fix changes only the helper; the reproduction test class stays byte-identical.
FIXED_FILE = REPRO_FILE.replace("    return page.evaluate(script)\n",
                                "    return page.evaluate(script) if page else \"kept\"\n")

# An edit to the reproduction test itself: the assertion is loosened.
EDITED_TEST = FIXED_FILE.replace('self.assertEqual(run_js(None, "panel()"), "kept")',
                                 'self.assertTrue(run_js(None, "panel()"))')


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def source_hash(text, name):
    """The decided test source hash: sha of the AST source segment of the named function or class."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return hashlib.sha256(ast.get_source_segment(text, node).encode()).hexdigest()
    return None


def guard_line(path, start):
    text = _agents.text(path) if isinstance(path, str) else path.read_text(encoding="utf-8")
    lines = [l for l in text.splitlines() if l.startswith(start)]
    assert len(lines) == 1, f"{getattr(path, 'name', path)}: one line starting {start!r}"
    return lines[0]


class ReproGuardSharedFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        self.path = self.repo / "tests" / "test_dash.py"
        self.path.parent.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, text, msg):
        self.path.write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD:tests/test_dash.py")

    def test_a_fix_in_the_reproduction_tests_file_passes_the_guard(self):
        repro_blob = self.commit(REPRO_FILE, "test: repro")
        fix_blob = self.commit(FIXED_FILE, "fix: run_js")
        # The symptom: the whole-file blob the guard compares moves with a correct fix ...
        self.assertNotEqual(repro_blob, fix_blob)
        # ... while the reproduction test's own source is byte-identical,
        name = "PageWithAStubEngine"
        self.assertEqual(source_hash(REPRO_FILE, name), source_hash(FIXED_FILE, name))
        # and an edit to the test itself still moves its source hash.
        self.assertNotEqual(source_hash(REPRO_FILE, name), source_hash(EDITED_TEST, name))

        # So every place that states the guard must compare the test source hash, not only the blob.
        rules = {
            "orchestrator 3.4 Repro guard": guard_line(ORCHESTRATOR, "- Repro guard."),
            "AUDIT check 4": AUDIT.read_text(encoding="utf-8").split("def check_repro")[1].split("\ndef ")[0],
            "reproducer REPRODUCE step 7": guard_line(REPRODUCER, "7. IF reproduced"),
            "repro.md template §2": "\n".join(
                l for l in TEMPLATE.read_text(encoding="utf-8").splitlines() if l.startswith("- Test ")),
        }
        for where, rule in rules.items():
            with self.subTest(where=where):
                self.assertIn("Test source", rule,
                              f"{where} checks the reproduction test by the whole file's blob only, so the "
                              f"fix to run_js() in {self.path.name} fails the guard although "
                              f"{name} is byte-identical: {rule[:160]}")


if __name__ == "__main__":
    unittest.main()
