"""Tests for tempo_branches.py shipped (delete the task branch once its PR merged) against a stub gh.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
GH = """#!/usr/bin/env python3
import os, sys, pathlib
p = pathlib.Path(os.environ["STUB"]) / "pr.json"
if sys.argv[1:3] == ["pr", "view"] and p.exists():
    sys.stdout.write(p.read_text()); sys.exit(0)
sys.stderr.write("no pull requests found\\n"); sys.exit(1)
"""


class SweepSlices(unittest.TestCase):
    def test_a_done_split_task_prunes_its_slice_branches(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = tmp / "repo"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                        check=True, capture_output=True, text=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git("commit", "-q", "--allow-empty", "-m", "base")
        for b in ("feat/PD-1-s1", "tempo/PD-1-s1-wo-01"):
            git("branch", b)
        git("switch", "-q", "tempo/PD-1-s1-wo-01")
        git("commit", "-q", "--allow-empty", "-m", "s1 work")
        git("switch", "-q", "feat/PD-1-s1")
        git("merge", "-q", "--ff-only", "tempo/PD-1-s1-wo-01")
        git("switch", "-q", "-c", "feat/PD-1")  # the parent fast-forwarded to the last slice (9.6)
        git("switch", "-q", "main")
        for name, st in (("T-001", {"stage": "DONE", "task_branch": "feat/PD-1", "base_branch": "main",
                                    "children": {"S-1": {"folder": str(repo / ".tempo" / "T-001-s1")}}}),
                         ("T-001-s1", {"stage": "DONE", "task_branch": "feat/PD-1-s1", "base_branch": "main",
                                       "parent": str(repo / ".tempo" / "T-001")})):
            (repo / ".tempo" / name).mkdir(parents=True)
            (repo / ".tempo" / name / "state.json").write_text(json.dumps(st))
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "sweep", "--repo", str(repo)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DELETED tempo/PD-1-s1-wo-01 ", r.stdout)
        self.assertIn("DELETED feat/PD-1-s1 ", r.stdout)
        self.assertNotIn("SKIPPED", r.stdout)
        left = git("for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split()
        self.assertEqual(sorted(left), ["feat/PD-1", "main"])


class Shipped(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.env = {**os.environ, "STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.repo, origin = self.tmp / "repo", self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", str(origin))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.commit("base")
        self.git(self.repo, "remote", "add", "origin", str(origin))
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "switch", "-q", "-c", "feat/PD-1")
        self.head = self.commit("work")
        self.git(self.repo, "push", "-q", "-u", "origin", "feat/PD-1")
        self.git(self.repo, "switch", "-q", "main")
        # squash merge on the server, then the server deletes the branch
        self.git(self.repo, "push", "-q", "origin", "--delete", "feat/PD-1")
        self.git(self.repo, "fetch", "-q", "--prune", "origin")
        self.pr("MERGED")

    def git(self, cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", msg)
        return self.git(self.repo, "rev-parse", "HEAD")

    def pr(self, state, head=None):
        (self.tmp / "pr.json").write_text(json.dumps({"state": state, "headRefOid": head or self.head, "headRefName": "feat/PD-1"}))

    def run_shipped(self, *extra):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "shipped", "--repo", str(self.repo),
                            "--branch", "feat/PD-1", "--pr", "7", *extra], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def exists(self):
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "-q", "refs/heads/feat/PD-1"],
                              capture_output=True).returncode == 0

    def test_squash_merged_remote_deleted_is_deleted(self):
        self.assertTrue(self.run_shipped("--dry-run").startswith("WOULD-DELETE feat/PD-1"))
        self.assertTrue(self.exists())
        self.assertTrue(self.run_shipped().startswith("DELETED feat/PD-1"))
        self.assertFalse(self.exists())

    def test_local_commit_after_pr_head_is_kept(self):
        self.git(self.repo, "switch", "-q", "feat/PD-1")
        self.commit("unpushed")
        self.git(self.repo, "switch", "-q", "main")
        self.assertIn("1 commits not in the PR", self.run_shipped())
        self.assertTrue(self.exists())

    def test_checked_out_in_a_worktree_is_kept(self):
        self.git(self.repo, "worktree", "add", "-q", str(self.tmp / "wt"), "feat/PD-1")
        self.assertIn("checked out in a worktree", self.run_shipped())
        self.assertTrue(self.exists())

    def test_open_or_closed_pr_is_kept(self):
        for state in ("OPEN", "CLOSED"):
            self.pr(state)
            self.assertIn("not merged", self.run_shipped())
        (self.tmp / "pr.json").unlink()
        self.assertIn("gh pr view failed", self.run_shipped())
        self.assertTrue(self.exists())

    def test_remote_copy_elsewhere_is_kept(self):
        self.git(self.repo, "update-ref", "refs/remotes/origin/feat/PD-1", "main")
        self.assertIn("remote copy", self.run_shipped())
        self.assertTrue(self.exists())



class Prune(unittest.TestCase):
    """A work-order branch merged into the task branch, then FOLD, then an UPDATE onto a newer base."""

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.git("init", "-q", "-b", "main")
        self.commit("base.txt", "base")
        self.git("switch", "-q", "-c", "feat/1")
        self.git("switch", "-q", "-c", "tempo/1-wo-01")
        self.commit("a.txt", "a")
        self.commit("a.txt", "fixup! a", text="a2")
        self.git("switch", "-q", "feat/1")
        self.git("merge", "-q", "--no-ff", "tempo/1-wo-01", "-m", "Merge a")

    def git(self, *a, env=None):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, name, msg, text=None):
        (self.repo / name).write_text(text or msg)
        self.git("add", name)
        self.git("commit", "-q", "-m", msg)

    def fold(self):
        self.git("rebase", "-q", "-i", "--autosquash", "--no-rebase-merges", "main",
                 env={**os.environ, "GIT_SEQUENCE_EDITOR": ":"})

    def update(self):
        self.git("switch", "-q", "main")
        self.commit("other.txt", "base moved")
        self.git("switch", "-q", "feat/1")
        self.git("rebase", "-q", "main")

    def prune(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "prune", "--repo", str(self.repo),
                            "--task-branch", "feat/1", "--base-branch", "main", "--branch", "tempo/1-wo-01"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_fold_is_deleted(self):
        self.fold()
        self.assertIn("(folded)", self.prune())

    def test_fold_then_update_is_deleted(self):
        self.fold()
        self.update()
        self.assertIn("(folded)", self.prune())

    def test_work_not_in_task_branch_is_kept(self):
        self.fold()
        self.update()
        self.git("switch", "-q", "tempo/1-wo-01")
        self.commit("b.txt", "b")
        self.git("switch", "-q", "feat/1")
        self.assertRegex(self.prune(), r"KEPT tempo/1-wo-01 \(\d+ commits not in feat/1\)")


if __name__ == "__main__":
    unittest.main()
