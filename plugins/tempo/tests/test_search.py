"""Tests for tempo_search.py: the files a Task Card's words lead to, read at the base commit."""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
sys.path.insert(0, str(PLUGIN / "skills" / "document-standard" / "scripts"))
import check_doc  # noqa: E402
import tempo_search  # noqa: E402

FILES = {
    "shop/__init__.py": "", "shop/refund.py": "from shop import money\n\n\ndef refund_total(order):\n    return order.total\n",
    "shop/invoice.py": "def invoice(order):\n    pass\n", "shop/money.py": "CENTS = 100\n",
    "shop/desk.py": "from shop.refund import refund_total as total  # see ./refund.py\n",
    "tests/test_refund.py": "from shop.refund import refund_total\n", "docs/refunds.md": "Uses `refund_total`.\n",
}
CARD = """# Task Card: T-1
Lane: M · Issued by: triage

## 1 Request
> Round it

## 2 Terms
- NIL

## 3 Classification
- Size: M

## 4 Clarity
- Target: {target}. Status: PRESENT
- Outcome: the total is rounded. Status: PRESENT
- Anchor: NIL. Status: EXPLORE WILL FIND

## 5 Assumptions
- NIL
"""


class Search(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="tempo-search-")
        self.addCleanup(t.cleanup)
        self.repo, self.d = Path(t.name).resolve() / "repo", Path(t.name).resolve() / "T-1"
        self.d.mkdir()
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        for name, text in FILES.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.base = self.commit("base")
        # the checkout stands on another branch, where the function is gone and another file names it
        self.git("checkout", "-q", "-b", "other")
        (self.repo / "shop/refund.py").unlink()
        (self.repo / "shop/later.py").write_text("def refund_total():\n    pass\n")
        self.commit("other work")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.test", "-c",
                               "commit.gpgsign=false", *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run_it(self, target):
        (self.d / "task.md").write_text(CARD.format(target=target), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tempo_search.main([str(self.d), "--repo", str(self.repo), "--ref", self.base])
        return code, out.getvalue(), (self.d / "context.md").read_text(encoding="utf-8")

    def test_it_finds_the_target_its_test_and_its_importer_at_the_given_commit(self):
        for target in ("`refund_total`", "the refund total of an order"):  # a symbol, and plain words
            code, out, text = self.run_it(target)
            self.assertEqual(code, 0, out)
            self.assertIn("\n## 2 Files\n- `shop/refund.py:4` | READ | defines ", text)
            self.assertIn("- `tests/test_refund.py` | TEST | named after `shop/refund.py`", text)
            self.assertIn("`shop/desk.py", text)
            self.assertIn("doc: uses", text)
            self.assertIn("- Beside `shop/refund.py`: `shop/", text)
            self.assertIn(" base\n", text)
            self.assertNotIn("shop/later.py", text)
            self.assertIn("not a reading", text)
            self.assertNotIn("CHANGE", text)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(check_doc.main(["check_doc", str(self.d / "context.md")]), 0, said.getvalue())

    def test_an_importer_that_does_not_name_the_target_is_listed(self):
        self.assertIn("- `shop/refund.py` | READ | imports `shop/money.py`", self.run_it("`CENTS`")[2])

    def test_a_word_found_everywhere_does_not_hide_the_target(self):
        with mock.patch.object(tempo_search, "HITS", 2):  # `total` alone fills what one git grep may print
            code, _, text = self.run_it("`total` and `CENTS`")
        self.assertEqual(code, 0)
        self.assertIn("- `shop/money.py:1` | READ | defines `CENTS`", text)

    def test_a_missing_path_is_not_found_by_its_file_name(self):
        code, out, text = self.run_it("`billing/refund.py`")
        self.assertEqual((code, out), (3, "SEARCH: THIN | billing/refund.py\n"))
        self.assertIn("- Nothing in the commit matches `billing/refund.py`", text)
        self.assertIn("- `shop/desk.py:1` | READ | names `refund.py`", text)

    def test_an_unknown_target_is_thin(self):
        code, out, _ = self.run_it("the `zorblax_sync` job")
        self.assertEqual((code, out), (3, "SEARCH: THIN | zorblax_sync\n"))


if __name__ == "__main__":
    unittest.main()
