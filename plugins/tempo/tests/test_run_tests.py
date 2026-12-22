"""Tests for run_tests.py: which tests a change picks, and that no failure, crash or hang is lost."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_tests  # noqa: E402


class Pick(unittest.TestCase):
    def picked(self, paths):
        with mock.patch.object(run_tests, "changed_paths", return_value=paths):
            return run_tests.pick("origin/develop")[0]

    def test_prompt_and_doc_changes_pick_the_fast_tests(self):
        for path in ("plugins/tempo/agents/builder.md", "plugins/tempo/commands/fleet.md", "plugins/tempo/README.md",
                     "plugins/tempo/docs/install.md", "plugins/tempo/skills/orchestrator/SKILL.md",
                     "plugins/tempo/CHANGELOG.md"):
            self.assertEqual(self.picked([path]), run_tests.FAST, path)

    def test_anything_else_picks_every_test(self):
        doc = "plugins/tempo/docs/install.md"
        for path in ("plugins/tempo/tests/run_tests.py", "plugins/tempo/hooks/reorient.py",
                     "plugins/tempo/hooks/hooks.json", "plugins/tempo/hooks/notes.md", "plugins/tempo/tests/x.md",
                     "plugins/tempo/.claude-plugin/plugin.json", "plugins/tempo/skills/config/schema/a.json",
                     "plugins/tempo/skills/artifact-templates/templates/repro.md",
                     "plugins/tempo/skills/docs/templates/adr.md", "plugins/tempo/docs/diagram.svg",
                     "plugins/tempo/new.md", "plugins/other/docs/a.md", ".github/workflows/x.yml", "README.md",
                     "plugins/tempo/docs/../hooks/a.md"):
            self.assertIsNone(self.picked([doc, path]), path)

    def test_no_change_or_no_answer_from_git_picks_every_test(self):
        self.assertIsNone(self.picked([]))
        self.assertIsNone(self.picked(None))

    def test_a_base_git_does_not_know_picks_every_test(self):
        self.assertIsNone(run_tests.changed_paths("no-such-ref"))


class Run(unittest.TestCase):
    """The runner copied beside a few made-up test files."""

    def run_on(self, *args, **files):
        root = Path(tempfile.mkdtemp(prefix="tempo-runner-test-")).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        (root / "tests").mkdir()
        shutil.copy(HERE / "run_tests.py", root / "tests")
        for name, body in files.items():
            (root / "tests" / f"{name}.py").write_text(
                "import os, time, unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                f"{body}\n", encoding="utf-8")
        r = subprocess.run([sys.executable, str(root / "tests" / "run_tests.py"), *args], capture_output=True,
                           text=True, timeout=120)
        logs = [x[6:] for x in r.stdout.splitlines() if x.startswith("logs: ")]
        for folder in logs:
            self.addCleanup(shutil.rmtree, folder, True)
        return r.returncode, r.stdout

    def test_every_test_passes(self):
        code, out = self.run_on(test_a="pass", test_b="self.skipTest('no')")
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 2 tests", out)
        self.assertIn("OK, 1 skipped", out)

    def test_every_failure_crash_and_import_error_is_reported(self):
        code, out = self.run_on(test_a="self.fail('first one')", test_b="os._exit(0)", test_c="raise KeyError('two')",
                                test_d="pass\n\nimport no_such_module")
        self.assertEqual(code, 1, out)
        for said in ("first one", "KeyError: 'two'", "test_b: CRASH: exit 0 and no result", "no_such_module",
                     "FAILED (4 problems)"):
            self.assertIn(said, out)

    def test_a_hung_file_times_out(self):
        code, out = self.run_on("--timeout", "3", test_a="time.sleep(60)", test_b="pass")
        self.assertEqual(code, 1, out)
        self.assertIn("test_a: TIMEOUT after 3s", out)
        self.assertIn("ok   test_b", out)


if __name__ == "__main__":
    unittest.main()
