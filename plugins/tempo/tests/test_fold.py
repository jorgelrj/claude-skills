"""Tests for `tempo_branches.py fold`: same tree, every commit green, or the branch is left where it was.

Run: python3 -m unittest discover -s <plugin>/tests -p test_fold.py -v
"""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts" / "tempo_branches.py"
REPORT = "# Integration Report: T-1\n\n## 4 Verification\n- Bars: NARROW: .\n\n## 5 Result\nPASS\n"


class Fold(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.wt = self.tmp / "wt"
        self.git("init", "-q", "-b", "main", str(self.wt), at=self.tmp)
        self.git("config", "user.email", "t@example.test")
        self.git("config", "user.name", "t")
        self.base = self.commit("base", a="1\n")
        self.git("checkout", "-q", "-b", "feat/x")

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", str(at or self.wt), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg, **files):
        for name, text in files.items():
            (self.wt / name).write_text(text)
            self.git("add", name)
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def fixed_branch(self):
        self.commit("feat: b", b="1\n")
        self.commit("feat: c", c="1\n")
        return self.commit("fixup! feat: b", b="2\n")

    def fold(self, *extra, code=0):
        r = subprocess.run([sys.executable, str(SCRIPT), "fold", "--worktree", str(self.wt), "--task-branch", "feat/x",
                            "--base", self.base, *extra], capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def unchanged(self, head):
        self.assertEqual(self.git("rev-parse", "feat/x"), head)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "feat/x")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_done_keeps_the_tree_and_writes_the_report_line(self):
        head = self.fixed_branch()
        tree = self.git("rev-parse", "HEAD^{tree}")
        report = self.tmp / "integration.md"
        report.write_text(REPORT)
        out = self.fold("--check", "test -f b", "--report", str(report))
        self.assertIn(f"FROM: {head}  COMMITS: 2\nfeat: b\nfeat: c", out)
        self.assertEqual(self.git("rev-parse", "feat/x^{tree}"), tree)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "feat/x")
        section = report.read_text().split("## 5")[0]
        self.assertIn(f"- FOLD: {head} -> {self.git('rev-parse', 'feat/x')}, 2 commits, same tree, each green on `test -f b`", section)
        self.assertTrue(report.read_text().endswith("\n\n## 5 Result\nPASS\n"))

    def test_merge_commits_drop_out(self):
        self.commit("feat: b", b="1\n")
        self.git("checkout", "-q", "-b", "wo", "feat/x")
        self.commit("feat: c", c="1\n")
        self.git("checkout", "-q", "feat/x")
        self.git("merge", "-q", "--no-ff", "wo", "-m", "Merge c")
        self.commit("fixup! feat: c", c="2\n")
        self.assertIn("COMMITS: 2\nfeat: b\nfeat: c", self.fold())

    def test_no_fixup_is_none(self):
        head = self.commit("feat: b", b="1\n")
        self.assertEqual(self.fold().strip(), "FOLD: NONE")
        self.unchanged(head)

    def test_a_commit_that_fails_the_check_puts_the_branch_back(self):
        head = self.fixed_branch()
        self.assertIn("FOLD: SKIPPED (feat: b fails test -f c)", self.fold("--check", "test -f c"))
        self.unchanged(head)

    def test_a_conflict_puts_the_branch_back(self):
        self.commit("feat: b", b="1\n")
        self.commit("feat: b again", b="2\n")
        head = self.commit("fixup! feat: b", b="3\n")
        self.assertIn("FOLD: SKIPPED (conflict in b)", self.fold())
        self.unchanged(head)

    def test_a_fixup_whose_commit_is_not_in_the_branch_puts_it_back(self):
        head = self.commit("fixup! feat: gone", b="1\n")
        self.assertIn("SKIPPED (a fixup! commit is left", self.fold())
        self.unchanged(head)

    def test_a_pushed_branch_and_an_unreadable_remote_are_refused(self):
        head = self.fixed_branch()
        self.git("remote", "add", "origin", str(self.tmp / "none"))
        self.assertIn("FOLD: SKIPPED (cannot read origin)", self.fold())
        self.git("init", "-q", "--bare", str(self.tmp / "o.git"), at=self.tmp)
        self.git("remote", "set-url", "origin", str(self.tmp / "o.git"))
        self.git("push", "-q", "origin", "feat/x")
        self.assertIn("FOLD: SKIPPED (pushed)", self.fold())
        self.unchanged(head)

    def test_uncommitted_work_is_never_thrown_away(self):
        self.fixed_branch()
        (self.wt / "c").write_text("mine\n")
        self.assertIn("SKIPPED (uncommitted changes", self.fold())
        self.assertEqual((self.wt / "c").read_text(), "mine\n")

    def test_a_run_killed_during_its_checks_never_moved_the_branch(self):
        head = self.fixed_branch()
        p = subprocess.Popen([sys.executable, str(SCRIPT), "fold", "--worktree", str(self.wt), "--task-branch", "feat/x", "--base", self.base,
                              "--check", "touch .git/started; exec sleep 5"], stdout=subprocess.DEVNULL)
        for _ in range(100):
            if (self.wt / ".git/started").exists():
                break
            time.sleep(0.1)
        p.kill()
        p.wait()
        self.assertEqual(self.git("rev-parse", "feat/x"), head)
        self.assertIn("FOLD: SKIPPED (feat: b fails false)", self.fold("--check", "false"))
        self.unchanged(head)

    def test_a_missing_report_and_other_branches_stay_as_they_are(self):
        self.commit("feat: b", b="1\n")
        self.git("branch", "wo-1")
        other = self.git("rev-parse", "wo-1")
        head = self.commit("fixup! feat: b", b="2\n")
        self.fold("--report", str(self.tmp / "none.md"), code=1)
        self.unchanged(head)
        self.git("config", "rebase.updateRefs", "true")
        self.assertIn("FOLD: DONE", self.fold())
        self.assertEqual(self.git("rev-parse", "wo-1"), other)

    def test_a_killed_run_is_cleaned_up_first(self):
        self.fixed_branch()
        self.git("checkout", "-q", "--detach", self.base)
        self.assertIn("FOLD: DONE", self.fold())


if __name__ == "__main__":
    unittest.main()
