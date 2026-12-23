"""The workflow that runs the suite on pull requests, and the SQLite check it runs first.

The workflow is read as text, so no package is needed and nothing here skips.
"""
import contextlib
import io
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import check_sqlite

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "tempo-tests.yml"
SUITE = "uv run --with pyyaml --with jsonschema python plugins/tempo/tests/run_tests.py --part ${{ matrix.part }}/3"
CHECK = "uv run python plugins/tempo/tests/check_sqlite.py"


class SqliteVersions(unittest.TestCase):
    def test_versions_with_the_wal_reset_fix_are_accepted(self):
        for version in ((3, 51, 3), (3, 54, 1), (3, 50, 7), (3, 44, 6)):
            self.assertTrue(check_sqlite.accepts(version), version)

    def test_versions_without_the_wal_reset_fix_are_refused(self):
        for version in ((3, 51, 0), (3, 51, 2), (3, 50, 4), (3, 45, 1), (3, 44, 5)):
            self.assertFalse(check_sqlite.accepts(version), version)

    def test_the_rule_is_the_one_the_store_uses(self):
        for version in ((3, 44, 6), (3, 45, 0)):
            with mock.patch.object(check_sqlite.tempo_python, "affected", return_value=True) as rule:
                self.assertFalse(check_sqlite.accepts(version))
            rule.assert_called_once_with(version)

    def run_main(self, version):
        out = io.StringIO()
        with mock.patch.object(check_sqlite.sqlite3, "sqlite_version_info", version), contextlib.redirect_stdout(out):
            code = check_sqlite.main()
        return code, out.getvalue()

    def test_it_prints_both_versions_and_fails_on_a_refused_one(self):
        python = "%d.%d.%d" % sys.version_info[:3]
        for version, code in (((3, 51, 3), 0), ((3, 51, 2), 1)):
            got, out = self.run_main(version)
            self.assertEqual(got, code, version)
            self.assertIn("python %s sqlite %d.%d.%d" % (python, *version), out)


class Workflow(unittest.TestCase):
    def setUp(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    def test_every_pull_request_into_develop_starts_it(self):
        on = re.search(r"^on:\n((?:[ ].*\n|\n)+)", self.text, re.M).group(1)
        self.assertRegex(on, r"(?m)^  pull_request:\n    branches: \[develop\]$")
        self.assertNotRegex(on, r"paths|types|branches-ignore")

    def test_it_runs_on_linux_and_macos_and_one_failure_does_not_cancel_the_other(self):
        self.assertIn("os: [ubuntu-latest, macos-latest]", self.text)
        self.assertIn("runs-on: ${{ matrix.os }}", self.text)
        self.assertIn("fail-fast: false", self.text)

    def test_each_runner_runs_every_part_of_the_suite(self):
        total = int(re.search(r"run_tests\.py --part \$\{\{ matrix\.part \}\}/(\d+)$", self.text, re.M).group(1))
        parts = re.search(r"(?m)^\s*part: \[(.*)\]$", self.text).group(1)
        self.assertEqual(total, 3)
        self.assertEqual([int(p) for p in parts.split(",")], list(range(1, total + 1)))

    def test_it_checks_sqlite_and_then_runs_the_whole_suite(self):
        runs = re.findall(r"(?m)^\s*(?:- )?run: (.+)$", self.text)
        self.assertIn(SUITE, runs)
        self.assertIn(CHECK, runs)
        self.assertLess(runs.index(CHECK), runs.index(SUITE))

    def test_no_failure_is_ignored(self):
        self.assertNotIn("continue-on-error", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*(?:- )?if:")


if __name__ == "__main__":
    unittest.main()
