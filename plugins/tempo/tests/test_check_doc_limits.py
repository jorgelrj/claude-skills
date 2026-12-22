"""Tests for check_doc.py --limit: a LIVE criterion that names something QA here cannot reach gets a warning, never a FAIL."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "skills" / "document-standard" / "scripts" / "check_doc.py"

CRITERIA = """# QA Criteria: T-1
Inputs: request · Issued by: orchestrator

## Criteria
- [AC-1] WHEN a member pays, the system shall book it. Live: API /pay · Setup: Payments Sandbox account · Do: POST
- [AC-2] WHEN the sandbox refuses, it shall say so. Test: t. Live: NONE (external: payments-sandbox: no account)
- [AC-3] WHEN a member opens the list, it shall load.
  Live: WEB /list · Setup: needs payments_sandbox data
- [AC-4] WHEN a member opens the page, it shall load. Live: WEB /page · Setup: the payments-sandboxed flag

The payments-sandbox is out of reach.
"""


class Limits(unittest.TestCase):
    def run_check(self, *args):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "criteria.md"
            p.write_text(CRITERIA, encoding="utf-8")
            r = subprocess.run([sys.executable, str(CHECK), *args, str(p)], capture_output=True, text=True)
            return r.returncode, r.stdout

    def test_only_live_criteria_that_name_the_limit_are_warned(self):
        code, out = self.run_check("--limit", "payments-sandbox")
        warned = [x.split("WARN LIMIT: ")[1].split()[0] for x in out.splitlines() if "WARN LIMIT" in x]
        self.assertEqual(warned, ["AC-1", "AC-3"])

    def test_a_warning_changes_neither_the_result_nor_the_exit_code(self):
        plain, warned = self.run_check(), self.run_check("--limit=payments-sandbox")
        self.assertEqual(plain[0], warned[0])
        self.assertEqual(plain[1].splitlines()[-1], warned[1].splitlines()[-1])
        self.assertNotIn("WARN", plain[1])

    def test_no_file_is_a_usage_error(self):
        r = subprocess.run([sys.executable, str(CHECK), "--limit", "x"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
