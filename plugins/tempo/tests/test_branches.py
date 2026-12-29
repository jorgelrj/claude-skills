"""Tests for tempo_branches.py shipped (delete the task branch once its PR merged) against a stub gh.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import json
import re
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import _inproc  # noqa: E402
import tempo_branches  # noqa: E402
import tempo_procs  # noqa: E402
GH = """#!/usr/bin/env python3
import os, sys, pathlib
p = pathlib.Path(os.environ["STUB"]) / "pr.json"
if sys.argv[1:3] == ["pr", "view"] and p.exists():
    sys.stdout.write(p.read_text()); sys.exit(0)
if sys.argv[1:3] == ["pr", "list"]:
    print("[]"); sys.exit(0)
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
            state_seed.seed_task(repo / ".tempo", name, st)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "sweep", "--repo", str(repo)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DELETED tempo/PD-1-s1-wo-01 ", r.stdout)
        self.assertIn("DELETED feat/PD-1-s1 ", r.stdout)
        self.assertNotIn("SKIPPED", r.stdout)
        left = git("for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split()
        self.assertEqual(sorted(left), ["feat/PD-1", "main"])


class Shipped(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-branches-shipped-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._work = cls._cls_tmp / "work"
        cls._snap = cls._cls_tmp / "snap"
        cls._work.mkdir()
        (cls._work / "bin").mkdir()
        (cls._work / "bin" / "gh").write_text(GH)
        (cls._work / "bin" / "gh").chmod(0o755)
        repo, origin = cls._work / "repo", cls._work / "origin.git"
        cls._git_cmd(cls._work, "init", "-q", "--bare", str(origin))
        cls._git_cmd(cls._work, "init", "-q", "-b", "main", str(repo))
        cls._git_cmd(repo, "commit", "-q", "--allow-empty", "-m", "base")
        cls._git_cmd(repo, "remote", "add", "origin", str(origin))
        cls._git_cmd(repo, "push", "-q", "origin", "main")
        cls._git_cmd(repo, "switch", "-q", "-c", "feat/PD-1")
        cls._git_cmd(repo, "commit", "-q", "--allow-empty", "-m", "work")
        cls._head = cls._git_cmd(repo, "rev-parse", "HEAD")
        cls._git_cmd(repo, "push", "-q", "-u", "origin", "feat/PD-1")
        cls._git_cmd(repo, "switch", "-q", "main")
        cls._git_cmd(repo, "push", "-q", "origin", "--delete", "feat/PD-1")
        cls._git_cmd(repo, "fetch", "-q", "--prune", "origin")
        (cls._work / "pr.json").write_text(json.dumps({"state": "MERGED", "headRefOid": cls._head, "headRefName": "feat/PD-1"}))
        shutil.copytree(cls._work, cls._snap, symlinks=True)

    @staticmethod
    def _git_cmd(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        shutil.rmtree(self._work, ignore_errors=True)
        shutil.copytree(self._snap, self._work, symlinks=True)
        self.tmp = self._work
        self.env = {**os.environ, "STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.repo = self.tmp / "repo"
        self.head = self._head

    def git(self, cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", msg)
        return self.git(self.repo, "rev-parse", "HEAD")

    def pr(self, state, head=None):
        (self.tmp / "pr.json").write_text(json.dumps({"state": state, "headRefOid": head or self.head, "headRefName": "feat/PD-1"}))

    def run_shipped(self, *extra):
        r = _inproc.run_main(tempo_branches.main, ["shipped", "--repo", str(self.repo),
                                                   "--branch", "feat/PD-1", "--pr", "7", *extra],
                             env=self.env, use_sys_argv=True)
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


GH_PRS = """#!/usr/bin/env python3
import json, os, sys, pathlib
stub = pathlib.Path(os.environ["STUB"])
if (stub / "gh_fail").exists():
    sys.stderr.write("HTTP 502: Bad Gateway\\n"); sys.exit(1)
prs = json.loads((stub / "prs.json").read_text())
a = sys.argv[1:]
if a[:2] == ["pr", "list"]:
    if "--base" in a:
        print(json.dumps([p for p in prs if p["state"] == "OPEN" and p.get("baseRefName") == a[a.index("--base") + 1]])); sys.exit(0)
    head = a[a.index("--head") + 1]
    print(json.dumps([p for p in prs if p["headRefName"] == head])); sys.exit(0)
if a[:2] == ["pr", "view"]:
    for p in prs:
        if a[2] in (p["url"], p["url"].rsplit("/", 1)[-1]):
            print(json.dumps(p)); sys.exit(0)
sys.stderr.write("no pull requests found\\n"); sys.exit(1)
"""


class Finish(unittest.TestCase):
    """A split task (T-001, slices T-001-s1 and T-001-s2) whose slice PRs closed and whose parent shipped as one
    squash merge into main, the slice branches still on origin (#134)."""

    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-branches-finish-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._work = cls._cls_tmp / "work"
        cls._snap = cls._cls_tmp / "snap"
        cls._work.mkdir()
        (cls._work / "bin").mkdir()
        (cls._work / "bin" / "gh").write_text(GH_PRS)
        (cls._work / "bin" / "gh").chmod(0o755)
        repo, origin = cls._work / "repo", cls._work / "origin.git"
        cls._git_cmd(cls._work, "init", "-q", "--bare", str(origin))
        cls._git_cmd(cls._work, "init", "-q", "-b", "main", str(repo))
        cls._commit_cmd(repo, "base.txt", "base")
        cls._git_cmd(repo, "remote", "add", "origin", str(origin))
        cls._git_cmd(repo, "push", "-q", "origin", "main")
        (repo / ".git" / "info" / "exclude").write_text(".tempo/\nnode_modules\n")
        # slice 1: one work order, fast-forwarded into its task branch
        cls._git_cmd(repo, "switch", "-q", "-c", "feat/PD-1-s1")
        cls._git_cmd(repo, "switch", "-q", "-c", "tempo/PD-1-s1-wo-01")
        cls._commit_cmd(repo, "a.txt", "a1")
        cls._git_cmd(repo, "switch", "-q", "feat/PD-1-s1")
        cls._git_cmd(repo, "merge", "-q", "--ff-only", "tempo/PD-1-s1-wo-01")
        # slice 2 from slice 1, rewriting what slice 1 added, so slice 1 alone does not merge cleanly into main
        cls._git_cmd(repo, "switch", "-q", "-c", "feat/PD-1-s2")
        cls._commit_cmd(repo, "a.txt", "a2")
        cls._commit_cmd(repo, "b.txt", "b")
        cls._git_cmd(repo, "branch", "feat/PD-1")  # the parent fast-forwarded to the last slice (9.6)
        cls._git_cmd(repo, "push", "-q", "origin", "feat/PD-1-s1", "feat/PD-1-s2", "feat/PD-1")
        heads = {b: cls._git_cmd(repo, "rev-parse", b) for b in ("feat/PD-1-s1", "feat/PD-1-s2", "feat/PD-1")}
        # the parent's PR squash-merged on the server, which then deleted the parent branch
        cls._git_cmd(repo, "switch", "-q", "main")
        cls._git_cmd(repo, "merge", "-q", "--squash", "feat/PD-1")
        cls._git_cmd(repo, "commit", "-q", "-m", "PD-1 (#20)")
        cls._git_cmd(repo, "push", "-q", "origin", "main", ":refs/heads/feat/PD-1")
        cls._git_cmd(repo, "reset", "-q", "--hard", "HEAD~1")  # the main checkout is behind: finish reads origin/main
        cls._heads = heads
        cls._prs = [{"url": "https://x/pull/15", "state": "CLOSED", "headRefName": "feat/PD-1-s1", "headRefOid": heads["feat/PD-1-s1"]},
                    {"url": "https://x/pull/16", "state": "CLOSED", "headRefName": "feat/PD-1-s2", "headRefOid": heads["feat/PD-1-s2"]},
                    {"url": "https://x/pull/20", "state": "MERGED", "headRefName": "feat/PD-1", "headRefOid": heads["feat/PD-1"]}]
        for p in cls._prs:
            p["baseRefName"] = "main"
        (cls._work / "prs.json").write_text(json.dumps(cls._prs))
        tempo = repo / ".tempo"
        cache = cls._work / "cache"
        with state_seed._in(cache):
            for name, st in (("T-001", {"stage": "DONE", "task_branch": "feat/PD-1", "base_branch": "main", "pr": "https://x/pull/20",
                                        "children": {"S-1": {"folder": str(tempo / "T-001-s1")}, "S-2": {"folder": str(tempo / "T-001-s2")}}}),
                             ("T-001-s1", {"stage": "DONE", "task_branch": "feat/PD-1-s1", "base_branch": "main",
                                           "work_orders": {"WO-01": {"branch": "tempo/PD-1-s1-wo-01"}}}),
                             ("T-001-s2", {"stage": "DONE", "task_branch": "feat/PD-1-s2", "base_branch": "main"}),
                             ("T-001-2", {"stage": "BUILD", "task_branch": "feat/PD-2", "base_branch": "main"})):
                (tempo / name).mkdir(parents=True)
                state_seed.seed_task(tempo, name, st)
        wt = tempo / "worktrees"
        # another task (T-001-2) shares T-001's prefix: its worktree is never touched
        cls._wt = {"wo": wt / "T-001-s1-wo-01", "int": wt / "T-001-int", "other": wt / "T-001-2-wo-01"}
        cls._git_cmd(repo, "worktree", "add", "-q", str(cls._wt["wo"]), "tempo/PD-1-s1-wo-01")
        cls._git_cmd(repo, "worktree", "add", "-q", str(cls._wt["int"]), "feat/PD-1")
        cls._git_cmd(repo, "worktree", "add", "-q", "-b", "tempo/PD-2-wo-01", str(cls._wt["other"]), "main")
        (cls._wt["int"] / "node_modules").mkdir()  # an ignored link or copy setup made
        (cls._wt["int"] / "node_modules" / "x.js").write_text("x")
        shutil.copytree(cls._work, cls._snap, symlinks=True)

    @staticmethod
    def _git_cmd(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    @classmethod
    def _commit_cmd(cls, cwd, name, text):
        (cwd / name).write_text(text)
        cls._git_cmd(cwd, "add", name)
        cls._git_cmd(cwd, "commit", "-q", "-m", text)
        return cls._git_cmd(cwd, "rev-parse", "HEAD")

    def setUp(self):
        shutil.rmtree(self._work, ignore_errors=True)
        shutil.copytree(self._snap, self._work, symlinks=True)
        self.tmp = self._work
        self.repo, self.origin = self.tmp / "repo", self.tmp / "origin.git"
        cache = self.tmp / "cache"
        state_seed.use(self, cache)
        self.env = {**os.environ, "TEMPO_CACHE": str(cache), "STUB": str(self.tmp),
                    "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        self.heads = dict(self._heads)
        self.prs = [dict(p) for p in self._prs]
        self.wt = dict(self._wt)

    def git(self, cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name, text, cwd=None):
        cwd = Path(cwd or self.repo)
        (cwd / name).write_text(text)
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", text)
        return self.git(cwd, "rev-parse", "HEAD")

    def write_prs(self):
        (self.tmp / "prs.json").write_text(json.dumps(self.prs))

    def finish(self, *extra, repo=None, task=None, code=0):
        r = _inproc.run_main(tempo_branches.main, ["finish", "--repo", str(repo or self.repo),
                                                   "--task", str(task or self.repo / ".tempo" / "T-001"), *extra],
                             env=self.env, patches=((tempo_procs, "HOME_CACHE", Path(self.env["TEMPO_CACHE"])),),
                             use_sys_argv=True)
        self.assertEqual(r.returncode, code, r.stderr)
        return r.stdout + r.stderr

    def test_a_sweep_beside_a_state_that_cannot_be_read_names_no_file(self):
        state_seed.use(self, Path(os.environ["TEMPO_CACHE"]))
        state_seed.break_state(self.repo / ".tempo" / "T-001-2")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "sweep", "--repo", str(self.repo)],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"ERROR {self.repo / '.tempo' / 'T-001-2'}: the task's state cannot be read: ", r.stderr)
        self.assertNotIn("state.json", r.stderr)

    def test_a_sweep_goes_on_beside_a_state_that_is_not_tempos(self):
        state_seed.use(self, Path(os.environ["TEMPO_CACHE"]))
        other = self.repo / ".tempo" / "cache" / "state.json"
        other.parent.mkdir(parents=True)
        other.write_text('{"name": "x"}')
        notes = self.repo / ".tempo" / "notes" / "state.md"
        notes.parent.mkdir()
        notes.write_text("my own notes\n")
        away = self.tmp / "away" / "T-050"
        away.mkdir(parents=True)
        (away / "state.md").write_text("TASK STATE  T-050\n")
        if os.name != "nt":
            (self.repo / ".tempo" / "T-050").symlink_to(away)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "sweep", "--repo", str(self.repo)],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(other.read_text(), '{"name": "x"}')

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_sweep_goes_on_beside_a_neighbour_of_a_linked_tempo(self):
        state_seed.use(self, Path(os.environ["TEMPO_CACHE"]))
        data = self.tmp / "data"
        shutil.move(str(self.repo / ".tempo"), str(data)) if (self.repo / ".tempo").exists() else data.mkdir()
        (self.repo / ".tempo").symlink_to(data)
        (data / "near").mkdir()
        (data / "near" / "state.md").write_text("TASK STATE  T-900\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "sweep", "--repo", str(self.repo)],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"WARN {self.repo / '.tempo' / 'near'}: its .tempo/ is a link that leads outside", r.stderr)
        self.assertTrue((data / "near" / "state.md").is_file())

    def link_tempo(self, to="data"):
        """Make .tempo a link to a data folder, its worktrees moved along."""
        data = self.tmp / to
        data.parent.mkdir(exist_ok=True)
        shutil.move(str(self.repo / ".tempo"), str(data))
        (self.repo / ".tempo").symlink_to(data)
        self.git(self.repo, "worktree", "repair", *(str(data / "worktrees" / p.name) for p in self.wt.values()))
        return data

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_finish_where_tempo_is_a_link(self):
        data = self.link_tempo()
        self.assertIn("WOULD-REMOVE", self.finish("--dry-run"))
        self.finish()
        self.assertEqual(sorted(p.name for p in (data / "worktrees").iterdir()), ["T-001-2-wo-01"])
        self.assertEqual((self.local(), self.remote()), (["main", "tempo/PD-2-wo-01"], ["main"]))

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_finish_where_tempo_links_to_a_folder_of_that_name(self):
        data = self.link_tempo("store/.tempo")
        self.finish()
        self.assertEqual(sorted(p.name for p in (data / "worktrees").iterdir()), ["T-001-2-wo-01"])
        self.assertEqual((self.local(), self.remote()), (["main", "tempo/PD-2-wo-01"], ["main"]))

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_finish_keeps_the_worktrees_of_a_checkout_that_shares_its_tempo(self):
        data = self.link_tempo()
        other = self.tmp / "other"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(other), "main")
        (other / ".tempo").symlink_to(data)
        state_seed.seed_task(other / ".tempo", "T-001-4", {"stage": "BUILD", "base_branch": "main"})
        (data / "T-001-5").mkdir()  # an older TEMPO's task: nothing in the store says whose it is
        (data / "T-001-5" / "state.md").write_text("TASK STATE  T-001-5\n")
        trees = [data / "worktrees" / f"{t}-base-read" for t in ("T-001", "T-001-4", "T-001-5")]
        for t in trees:
            self.git(self.repo, "worktree", "add", "-q", "--detach", str(t), "main")
        self.finish()
        self.assertEqual([t.is_dir() for t in trees], [False, True, True])

    def test_finish_removes_the_worktrees_that_are_kept_beside_the_tasks(self):
        tree = self.repo / ".tempo" / "T-001-qa"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(tree), "main")
        self.finish("--worktree-root", ".tempo")
        self.assertFalse(tree.exists())

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_repo_that_links_to_the_tasks_of_another_keeps_its_branches(self):
        data = self.link_tempo()
        other = self.tmp / "other"
        self.git(self.tmp, "init", "-q", "-b", "main", str(other))
        self.commit("a.txt", "a", cwd=other)
        self.git(other, "branch", "feat/PD-1")
        (other / ".tempo").symlink_to(data)
        o = self.finish(repo=other, task=other / ".tempo" / "T-001", code=1)
        self.assertIn(f"is a task of {self.repo}: name it by its path there", o)
        self.assertIn("feat/PD-1", self.git(other, "branch"))

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_link_out_of_tempo_is_refused(self):
        stray = self.tmp / "stray" / "T-001"
        shutil.move(str(self.repo / ".tempo" / "T-001"), str(stray))
        (self.repo / ".tempo" / "T-001").symlink_to(stray)
        for linked in (False, True):
            if linked:
                self.link_tempo()
            self.assertIn("is not a task folder <checkout>/.tempo/<task-id>", self.finish(code=1))
            self.assertIn("feat/PD-1", self.local())

    def wrap_git(self, body):
        """A git on PATH that runs `body` (sh) first, then the real git."""
        real = shutil.which("git")
        (self.tmp / "bin" / "git").write_text(f"#!/bin/sh\n{body}\nexec \"{real}\" \"$@\"\n")
        (self.tmp / "bin" / "git").chmod(0o755)
        return real

    def local(self):
        return sorted(self.git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def remote(self):
        return sorted(self.git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def test_finish_names_the_ignored_files_a_worktree_takes_with_it(self):
        """keel port: git worktree remove deletes ignored files without asking, so finish names them first."""
        with open(self.repo / ".git" / "info" / "exclude", "a") as f:
            f.write("build/\n.env.local\nsdk\nlocal/\n")
        (self.wt["int"] / "build").mkdir()
        (self.wt["int"] / "build" / "app.bin").write_text("x")
        (self.wt["int"] / ".env.local").write_text("TOKEN=1")
        (self.wt["int"] / "local").mkdir()
        (self.wt["int"] / "local" / "big.db").write_text("x" * 100)
        (self.wt["int"] / "sdk").symlink_to(self.tmp)  # a link setup made: nothing is lost with it
        dry = self.finish("--dry-run")
        line = next(l for l in dry.splitlines() if l.startswith(f"IGNORED {self.wt['int']} "))
        self.assertEqual(line, f"IGNORED {self.wt['int']} (4 git-ignored paths go with it: .env.local, build/, local/, node_modules/)")
        self.assertLess(dry.index(line), dry.index(f"WOULD-REMOVE {self.wt['int']} "))
        self.assertNotIn(f"IGNORED {self.wt['wo']}", dry)  # nothing ignored there
        for n in range(10):
            (self.wt["int"] / "build" / f"f{n}").write_text("x")
            (self.wt["int"] / f"node_modules{n}").mkdir()
        with open(self.repo / ".git" / "info" / "exclude", "a") as f:
            f.write("node_modules*\n")
        self.assertFalse((self.repo / ".tempo" / "T-001" / "worktree-files").exists())
        with mock.patch.object(tempo_branches, "SAVE_BYTES", 50), mock.patch("builtins.print") as said:
            why = tempo_branches.save_ignored(self.repo, self.wt["int"], [".env.local", "build/", "local/"], self.tmp / "x", False)
        self.assertEqual((why, said.called), ("2 git-ignored files that no build made are too many to copy: .env.local, local/big.db", False))
        o = self.finish()
        saved = self.repo / ".tempo" / "T-001" / "worktree-files" / self.wt["int"].name
        self.assertEqual(sorted(p.relative_to(saved).as_posix() for p in saved.rglob("*") if p.is_file()), [".env.local", "local/big.db"])
        self.assertRegex(o, rf"IGNORED {re.escape(str(self.wt['int']))} \(14 git-ignored paths go with it: (?:[^,]+, ){{7}}[^,]+, and 6 more\)")
        self.assertIn(f"REMOVED {self.wt['int']} (feat/PD-1)", o)

    def test_an_ignored_file_with_an_accent_is_saved_and_a_removal_has_no_time_limit(self):
        with open(self.repo / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
            f.write("*.local\nnotas-*/\n")
        (self.wt["int"] / "configuração.local").write_text("x")
        (self.wt["int"] / "notas-ação").mkdir()
        (self.wt["int"] / "notas-ação" / "a.txt").write_text("x")
        limits, real = {}, subprocess.run

        def run(cmd, *a, **k):
            if cmd[0] == "git":
                limits[" ".join(cmd[3:5])] = k.get("timeout")
            return real(cmd, *a, **k)
        with mock.patch.object(tempo_branches, "GIT_MAX", 60), mock.patch.object(tempo_branches.subprocess, "run", run):
            o = self.finish()
        self.assertIn(f"REMOVED {self.wt['int']} (feat/PD-1)", o)
        saved = self.repo / ".tempo" / "T-001" / "worktree-files" / self.wt["int"].name
        self.assertEqual(sum(p.is_file() for p in saved.rglob("*")), 2, o)
        self.assertEqual((limits["worktree remove"], limits["worktree list"]), (None, 60))

    def test_qa_and_inv_tasks_never_delete_the_branch_they_looked_at(self):
        """/tempo:qa records the PR author's head as task_branch (orchestrator 12.4): it is not TEMPO's to delete,
        even when that PR closed with its content in the base and the branch matches the work-order globs."""
        tempo = self.repo / ".tempo"
        self.git(self.repo, "branch", "feat/PD-1-s2-wo-01", "feat/PD-1-s2")
        head = self.git(self.repo, "rev-parse", "feat/PD-1-s2")
        for flow, tid in (("QA", "QA-PD-1"), ("INV", "INV-PD-1")):
            (tempo / tid).mkdir()
            state_seed.seed_task(tempo, tid, {"flow": flow, "stage": "DONE", "task_branch": "feat/PD-1-s2", "base_branch": "main"})
        qa_wt = tempo / "worktrees" / "QA-PD-1"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(qa_wt), head)
        for tid in ("QA-PD-1", "INV-PD-1"):
            o = self.finish("--wo-pattern", "{branch}-wo-*", task=tempo / tid)
            self.assertIn(f"KEPT feat/PD-1-s2 (flow {tid.split('-')[0]} of {tid}: a branch it looked at, not one TEMPO made)", o)
            self.assertNotIn("DELETED", o)
            self.assertNotIn("WOULD-DELETE", o)
        self.assertFalse(qa_wt.exists())   # its own detached worktree still goes: the head is in the branch it read
        self.assertIn("feat/PD-1-s2", self.local())
        self.assertIn("feat/PD-1-s2-wo-01", self.local())
        self.assertIn("feat/PD-1-s2", self.remote())

    def test_dirty_worktree_is_kept(self):
        (self.wt["int"] / "new.txt").write_text("draft")
        o = self.finish()
        self.assertIn(f"KEPT {self.wt['int']} (1 uncommitted or untracked paths)", o)
        self.assertIn("KEPT feat/PD-1 (checked out in a worktree)", o)
        self.assertTrue((self.wt["int"] / "new.txt").is_file())
        self.assertIn("feat/PD-1", self.local())

    def test_work_not_in_base_is_kept(self):
        self.commit("c.txt", "never shipped", cwd=self.wt["wo"])
        o = self.finish()
        self.assertIn(f"REMOVED {self.wt['wo']}", o)  # committed: the branch still holds it
        self.assertRegex(o, r"KEPT tempo/PD-1-s1-wo-01 \(1 commits not in feat/PD-1-s1; \d+ commits not in origin/main, "
                            r"and their content is not there\)")
        self.assertIn("tempo/PD-1-s1-wo-01", self.local())

    def test_a_failing_teardown_line_keeps_the_worktree(self):
        cfg = self.tmp / "cfg.py"
        cfg.write_text("print('exit 3')\n")
        o = self.finish("--cfg", f"{sys.executable} {cfg}")
        self.assertIn(f"KEPT {self.wt['int']} (teardown failed: exit 3 from exit 3)", o)
        self.assertTrue(self.wt["int"].is_dir())

    def test_only_the_tasks_missing_worktree_is_forgotten(self):
        ext = self.tmp / "ext" / "other-wip"  # not the task's, its volume unmounted for now
        self.git(self.repo, "worktree", "add", "-q", "-b", "other/wip", str(ext), "main")
        (self.tmp / "ext").rename(self.tmp / "ext-off")
        shutil.rmtree(self.wt["wo"])
        o = self.finish()
        self.assertIn(f"REMOVED {self.wt['wo']} (tempo/PD-1-s1-wo-01; folder already gone)", o)
        (self.tmp / "ext-off").rename(self.tmp / "ext")
        listed = self.git(self.repo, "worktree", "list", "--porcelain")
        self.assertIn(f"worktree {ext}", listed)
        self.assertNotIn(f"worktree {self.wt['wo']}", listed)

    def test_merged_into_another_base_is_kept(self):
        self.git(self.repo, "push", "-q", "-f", "origin", "main", f"{self.heads['feat/PD-1']}:refs/heads/feat/PD-1")
        self.git(self.repo, "push", "-q", "origin", f"{self.heads['feat/PD-1']}:refs/heads/release/x")
        self.prs[2]["baseRefName"] = "release/x"
        self.write_prs()
        o = self.finish()
        self.assertRegex(o, r"KEPT feat/PD-1 \(3 commits not in origin/main")
        self.assertRegex(o, r"KEPT origin/feat/PD-1 \(PR https://x/pull/20 merged into release/x; 3 commits not in origin/main")
        self.assertRegex(o, r"KEPT origin/feat/PD-1-s1 \(PR https://x/pull/15 closed into main;")
        self.assertEqual(self.remote(), ["feat/PD-1", "feat/PD-1-s1", "feat/PD-1-s2", "main", "release/x"])

    def test_reverted_merge_keeps_the_remote_branches(self):
        self.git(self.repo, "pull", "-q", "--ff-only", "origin", "main")
        self.git(self.repo, "revert", "--no-edit", "HEAD")
        self.git(self.repo, "push", "-q", "origin", "main")
        o = self.finish()
        self.assertRegex(o, r"DELETED feat/PD-1 \w+ \(shipped\)")  # the local branch: its PR keeps the commits
        self.assertRegex(o, r"KEPT origin/feat/PD-1-s1 \(PR https://x/pull/15 closed into main;")
        self.assertRegex(o, r"KEPT origin/feat/PD-1-s2 \(PR https://x/pull/16 closed into main;")
        self.assertEqual(self.remote(), ["feat/PD-1-s1", "feat/PD-1-s2", "main"])

    def test_push_between_check_and_delete_is_kept(self):
        real = self.wrap_git(f'case "$*" in *--delete*feat/PD-1-s2*)\n'
                             f'  c=$("{shutil.which("git")}" -C "{self.origin}" -c user.name=t -c user.email=t@t commit-tree '
                             f'feat/PD-1-s2^{{tree}} -p feat/PD-1-s2 -m race)\n'
                             f'  "{shutil.which("git")}" -C "{self.origin}" update-ref refs/heads/feat/PD-1-s2 $c ;;\nesac')
        self.assertTrue(real)
        o = self.finish()
        self.assertRegex(o, r"KEPT origin/feat/PD-1-s2 \(push --delete failed: ! \[rejected\].*\(stale info\)\)")
        self.assertIn("feat/PD-1-s2", self.remote())

    def test_remote_tip_ahead_of_the_pr_head_is_kept(self):
        tree = self.git(self.repo, "rev-parse", "feat/PD-1-s2^{tree}")
        later = self.git(self.repo, "commit-tree", tree, "-p", "feat/PD-1-s2", "-m", "pushed after the PR closed")
        self.git(self.repo, "push", "-q", "origin", f"{later}:refs/heads/feat/PD-1-s2")
        o = self.finish()
        self.assertRegex(o, r"KEPT origin/feat/PD-1-s2 \(remote tip \w+ is not the head of PR https://x/pull/16: pushed after it\)")
        self.assertIn("feat/PD-1-s2", self.remote())
        self.assertNotIn("feat/PD-1-s1", self.remote())

    def test_open_pr_keeps_the_remote_branch(self):
        self.prs[0]["state"] = "OPEN"
        self.write_prs()
        o = self.finish()
        self.assertIn("KEPT origin/feat/PD-1-s1 (PR https://x/pull/15 is open)", o)
        self.assertIn("feat/PD-1-s1", self.remote())

    # review of PR #135

    def test_worktree_outside_the_worktree_root_is_kept(self):
        self.git(self.repo, "worktree", "remove", str(self.wt["int"]))
        mine = self.tmp / "jorge-review-pd1"  # Jorge's own checkout of the task branch
        self.git(self.repo, "worktree", "add", "-q", str(mine), "feat/PD-1")
        (mine / "node_modules").mkdir()
        (mine / "node_modules" / "only-copy").write_text("x")
        o = self.finish()
        self.assertIn(f"KEPT {mine} (holds feat/PD-1, but is not one of the task's worktrees under {self.repo / '.tempo' / 'worktrees'})", o)
        self.assertIn("KEPT feat/PD-1 (checked out in a worktree)", o)
        self.assertTrue((mine / "node_modules" / "only-copy").is_file())

    def test_worktree_root_option_is_followed(self):
        o = self.finish("--dry-run", "--worktree-root", str(self.tmp / "elsewhere"))
        self.assertNotIn("WOULD-REMOVE", o)
        self.assertIn(f"KEPT {self.wt['int']} (holds feat/PD-1", o)

    def test_shared_absolute_root_keeps_another_checkouts_worktree(self):
        shared = self.tmp / "shared-root"  # an absolute git.worktree_root two checkouts both use
        side = self.tmp / "side"
        self.git(self.tmp, "init", "-q", str(side))  # another checkout: a worktree shares the task of this label
        state_seed.seed_task(side / ".tempo", "T-001", {"stage": "BUILD", "task_branch": "feat/OTHER", "base_branch": "main"})
        theirs = shared / "T-001-wo-01"
        self.git(self.repo, "worktree", "add", "-q", "-b", "tempo/OTHER-wo-01", str(theirs), "main")
        self.commit("o.txt", "other work", cwd=theirs)
        detached = shared / "T-001-int"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(detached), "tempo/OTHER-wo-01")
        mine = shared / "T-001-repro"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(mine), "feat/PD-1-s1")
        o = self.finish("--worktree-root", str(shared))
        self.assertIn(f"KEPT {theirs} (named for T-001, but holds tempo/OTHER-wo-01, not one of the task's branches)", o)
        self.assertRegex(o, rf"KEPT {detached} \(named for T-001, but detached \w+ is neither in the base nor in the task's branches\)")
        self.assertIn(f"REMOVED {mine} (detached ", o)
        self.assertTrue(theirs.is_dir() and detached.is_dir())
        self.assertFalse(mine.exists())

    def test_worktree_root_with_a_tilde_is_expanded(self):
        home = self.tmp / "home"
        home.mkdir()
        self.env["HOME"] = str(home)
        wt = home / "wts" / "T-001-int"
        self.git(self.repo, "worktree", "remove", str(self.wt["int"]))
        self.git(self.repo, "worktree", "add", "-q", str(wt), "feat/PD-1")
        o = self.finish("--dry-run", "--worktree-root", "~/wts")
        self.assertIn(f"WOULD-REMOVE {wt} (feat/PD-1)", o)

    def test_repo_given_as_a_linked_worktree_reads_the_tasks_checkout(self):
        side = self.tmp / "side"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(side), "main")
        o = self.finish(repo=side)
        self.assertIn("# T-001 T-001-s1 T-001-s2", o)
        self.assertNotIn("T-001-2", o)
        self.assertTrue(self.wt["other"].is_dir() and side.is_dir())
        self.assertEqual(self.local(), ["main", "tempo/PD-2-wo-01"])

    def test_a_task_folder_outside_dot_tempo_is_refused(self):
        stray = self.tmp / "stray" / "T-001"
        stray.mkdir(parents=True)
        state_seed.seed_task(stray.parent, stray.name, tempo_state.read(self.repo / ".tempo" / "T-001"))
        o = self.finish(task=stray, code=1)
        self.assertIn("is not a task folder <checkout>/.tempo/<task-id>", o)
        self.assertTrue(self.wt["int"].is_dir())

    def test_a_file_written_during_teardown_keeps_the_worktree(self):
        cfg = self.tmp / "cfg.py"
        cfg.write_text("import sys\nw = sys.argv[sys.argv.index('--worktree') + 1]\nprint(f'echo precious > {w}/new.txt')\n")
        o = self.finish("--cfg", f"{sys.executable} {cfg}")
        self.assertRegex(o, rf"KEPT {self.wt['int']} \(git worktree remove refused: .*modified or untracked files")
        self.assertEqual((self.wt["int"] / "new.txt").read_text().strip(), "precious")

    def test_locked_worktree_is_kept(self):
        self.git(self.repo, "worktree", "lock", str(self.wt["int"]))
        o = self.finish()
        self.assertIn(f"KEPT {self.wt['int']} (locked)", o)
        self.assertTrue(self.wt["int"].is_dir())

    def test_gh_failing_keeps_the_remote_branches(self):
        (self.tmp / "gh_fail").write_text("")
        o = self.finish()
        self.assertIn("KEPT origin/feat/PD-1-s1 (gh failed: HTTP 502: Bad Gateway)", o)
        self.assertIn("KEPT origin/feat/PD-1-s2 (gh failed: HTTP 502: Bad Gateway)", o)
        self.assertEqual(self.remote(), ["feat/PD-1-s1", "feat/PD-1-s2", "main"])

    def test_an_open_pr_or_a_waiting_task_keeps_the_branch(self):  # #354
        up = {"url": "https://x/pull/30", "state": "OPEN", "headRefName": "feat/PD-9", "headRefOid": "0" * 40,
              "baseRefName": "feat/PD-1-s2"}
        (self.tmp / "prs.json").write_text(json.dumps([*self._prs, up]))
        tempo_state.change(self.repo / ".tempo" / "T-001-2", lambda s: s.update(base_branch="feat/PD-1"))
        r = _inproc.run_main(tempo_branches.main, ["finish", "--repo", str(self.repo), "--task",
                                                   str(self.repo / ".tempo" / "T-001")], env=self.env, use_sys_argv=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("KEPT feat/PD-1 (task T-001-2 builds on it)", r.stdout)
        self.assertIn("KEPT feat/PD-1-s2 (PR https://x/pull/30 is open and builds on it)", r.stdout)
        self.assertIn("KEPT origin/feat/PD-1-s2 (PR https://x/pull/30 is open and builds on it)", r.stdout)
        self.assertIn("DELETED feat/PD-1-s1 ", r.stdout)  # nothing builds on this one


class FinishSubmodules(unittest.TestCase):
    """A repo with a submodule: `<cfg> setup` fills it in the task's worktree, and git then refuses a plain
    `git worktree remove` of that worktree. finish removes it all the same, and only when it is clean."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH_PRS)
        (self.tmp / "bin" / "gh").chmod(0o755)
        (self.tmp / "prs.json").write_text("[]")
        self.env = {**os.environ, "STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}
        sub, self.repo, origin = self.tmp / "sub", self.tmp / "repo", self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "-b", "main", str(sub))
        (sub / "lib.txt").write_text("sub\n")
        self.git(sub, "add", "lib.txt")
        self.git(sub, "commit", "-q", "-m", "sub")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.git(self.repo, "submodule", "add", "-q", str(sub), "libs/sub")
        self.git(self.repo, "commit", "-q", "-m", "base")
        self.git(self.repo, "remote", "add", "origin", str(origin))
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "branch", "feat/PD-9")  # its content is in origin/main
        (self.repo / ".tempo" / "T-009").mkdir(parents=True)
        state_seed.seed_task(self.repo / ".tempo", "T-009", {"stage": "DONE", "task_branch": "feat/PD-9", "base_branch": "main"})
        self.wt = self.repo / ".tempo" / "worktrees" / "T-009-int"
        self.git(self.repo, "worktree", "add", "-q", str(self.wt), "feat/PD-9")
        self.cfg = f"{sys.executable} {SCRIPTS.parent.parent / 'config' / 'scripts' / 'tempo_config.py'}"
        setup = subprocess.run([*shlex.split(self.cfg), "--repo", str(self.repo), "setup", "--worktree", str(self.wt)],
                               capture_output=True, text=True, env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        self.assertIn("submodule update --init --recursive", setup.stdout)
        subprocess.run(["bash", "-ec", setup.stdout], check=True, cwd=self.repo, env=self.env, capture_output=True)
        self.assertEqual((self.wt / "libs" / "sub" / "lib.txt").read_text(), "sub\n")
        plain = subprocess.run(["git", "-C", str(self.repo), "worktree", "remove", str(self.wt)], capture_output=True,
                               text=True, env=self.env)
        self.assertNotEqual(plain.returncode, 0)  # what finish works around: git refuses it, clean as it is
        self.assertIn("submodules", plain.stderr)

    def git(self, cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                              capture_output=True, text=True, env=self.env).stdout.strip()

    def finish(self, *extra):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_branches.py"), "finish", "--repo", str(self.repo),
                            "--task", str(self.repo / ".tempo" / "T-009"), "--cfg", self.cfg, *extra],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout + r.stderr

    def commit_in_sub(self, branch="work"):
        s = self.wt / "libs" / "sub"
        self.git(s, "checkout", "-q", "-b", branch)
        (s / "lib.txt").write_text("only copy\n")
        self.git(s, "commit", "-q", "-am", "sub work")
        return s, self.git(s, "rev-parse", "HEAD")

    def test_an_unpushed_submodule_commit_keeps_the_worktree(self):
        s, tip = self.commit_in_sub()
        self.git(self.wt, "commit", "-q", "-am", "bump sub")  # the worktree is clean again
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (1 submodule commits are on no remote and not in the main checkout: "
                      f"libs/sub {tip[:10]} (HEAD, work))", o)
        self.assertTrue(self.wt.is_dir())
        self.assertEqual(self.git(s, "cat-file", "-t", tip), "commit")
        self.assertIn("KEPT feat/PD-9", o)

    def test_dry_run_names_the_unpushed_submodule_commit(self):
        _, tip = self.commit_in_sub()
        self.git(self.wt, "commit", "-q", "-am", "bump sub")
        o = self.finish("--dry-run")
        self.assertIn(f"libs/sub {tip[:10]} (HEAD, work)", o)
        self.assertNotIn(f"WOULD-REMOVE {self.wt}", o)

    def test_an_unpushed_submodule_branch_off_head_keeps_the_worktree(self):
        s, tip = self.commit_in_sub("side")
        self.git(s, "checkout", "-q", "--detach", "HEAD~1")  # HEAD is back on the recorded commit; side is not
        o = self.finish()
        self.assertIn(f"libs/sub {tip[:10]} (side)", o)
        self.assertTrue(self.wt.is_dir())

    def test_an_unpushed_commit_in_a_deinitialized_submodule_keeps_the_worktree(self):
        # `git submodule foreach` no longer lists it, but its git dir (and the commit) still sits in the worktree's
        # own git dir, and --force would delete it
        _, tip = self.commit_in_sub()
        self.git(self.wt, "commit", "-q", "-am", "bump sub")
        self.git(self.wt, "submodule", "deinit", "-q", "-f", "libs/sub")
        self.assertEqual(self.git(self.wt, "submodule", "foreach", "--quiet", "pwd"), "")
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (1 submodule commits are on no remote and not in the main checkout: "
                      f"libs/sub {tip[:10]} (HEAD, work))", o)
        self.assertTrue(self.wt.is_dir())

    def test_a_submodule_git_dir_git_cannot_read_keeps_the_worktree(self):
        own = Path(self.git(self.wt, "rev-parse", "--absolute-git-dir"))
        (own / "modules" / "libs" / "gone").mkdir(parents=True)
        (own / "modules" / "libs" / "gone" / "HEAD").write_text("ref: refs/heads/main\n")
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (1 submodule commits are on no remote and not in the main checkout: "
                      f"libs/gone (git cannot read it))", o)
        self.assertTrue(self.wt.is_dir())

    def test_ignored_files_inside_a_submodule_are_named(self):
        s = self.wt / "libs" / "sub"
        Path(self.git(s, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")).write_text("build/\n")
        (s / "build").mkdir()
        (s / "build" / "out.bin").write_text("x")
        o = self.finish()
        self.assertIn(f"IGNORED {self.wt} (1 git-ignored paths go with it: libs/sub/build/)", o)
        self.assertFalse(self.wt.exists())

    def test_a_change_inside_a_submodule_keeps_the_worktree(self):
        (self.wt / "libs" / "sub" / "new.txt").write_text("precious")
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (1 uncommitted or untracked paths)", o)
        self.assertEqual((self.wt / "libs" / "sub" / "new.txt").read_text(), "precious")

    def test_a_submodule_set_to_ignore_all_still_counts(self):
        self.git(self.wt, "config", "-f", ".gitmodules", "submodule.libs/sub.ignore", "all")
        self.git(self.wt, "commit", "-q", "-am", "ignore all")  # the task branch moves: keep it in origin/main
        self.git(self.repo, "push", "-q", "origin", "feat/PD-9:main")
        self.git(self.repo, "fetch", "-q", "origin")
        (self.wt / "libs" / "sub" / "lib.txt").write_text("edited")
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (1 uncommitted or untracked paths)", o)
        self.assertTrue(self.wt.is_dir())

    def test_a_file_written_into_a_submodule_during_teardown_keeps_the_worktree(self):
        stub = self.tmp / "cfg.py"
        stub.write_text("import sys\nw = sys.argv[sys.argv.index('--worktree') + 1]\n"
                        "print(f'echo precious > {w}/libs/sub/late.txt')\n")
        self.cfg = f"{sys.executable} {stub}"
        o = self.finish()
        self.assertIn(f"KEPT {self.wt} (has submodules, and after teardown 1 uncommitted or untracked paths)", o)
        self.assertEqual((self.wt / "libs" / "sub" / "late.txt").read_text().strip(), "precious")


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
