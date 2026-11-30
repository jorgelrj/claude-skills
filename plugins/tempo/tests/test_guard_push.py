"""Tests for hooks/guard_push.py bad_pushes: the push forms it reads, in a repo on a tempo/ branch.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "guard_push.py"
spec = importlib.util.spec_from_file_location("guard_push", HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class BadPushes(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, True)
        for args in (["init", "-q", "-b", "tempo/x-wo-01"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def bad(self, command):
        return guard.bad_pushes(command, self.repo)

    def test_denied_forms(self):
        for command in (
            "git push -u origin HEAD",
            "GIT_TERMINAL_PROMPT=0 git push -u origin HEAD",
            "env GIT_TRACE=1 git push origin HEAD",
            "git --git-dir .git push origin HEAD",
            "git --work-tree . --namespace n push origin HEAD",
            "git push origin @",
            "git push origin HEAD:tempo/y",
            "sh -c 'git push origin HEAD'",
            "bash -c \"cd . && git push origin HEAD\"",
            "sh -c 'git push origin HEAD && echo ok'",
            "sh -c 'git push -u origin HEAD; echo ok'",
            "sh -c \"git push origin HEAD || true\"",
            "bash -lc 'git push origin HEAD'",
            "sh -ec 'git push origin tempo/x-wo-01'",
            "git push origin HEAD 2>&1 | tail -3",
            "git commit -m fix#12 && git push origin HEAD",
            "echo a#b; git push -u origin HEAD",
            "echo hi # c\ngit push origin HEAD",
            "# push it\ngit push origin HEAD",
            "echo hi # it's fine\ngit push origin HEAD",
            "(git push origin HEAD)",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.bad(command))

    def test_allowed_forms(self):
        for command in (
            "git push origin tempo/x-wo-01:feat/x",
            "git push origin @:feat/x",
            "git push origin --delete tempo/x-wo-01",
            "sh -c 'git push origin HEAD:feat/x'",
            "FOO=1 git push origin $BRANCH",
            "echo 'git push origin HEAD; x'",
            "bash -lc 'git push origin HEAD:feat/x && echo ok'",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bad(command), [])

    def test_cd_inside_sh_c(self):
        # cwd is a worktree on feat/x; the tempo/ branch is checked out in self.repo
        wt = Path(tempfile.mkdtemp()) / "wt"
        self.addCleanup(shutil.rmtree, wt.parent, True)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feat/x", str(wt)], cwd=self.repo, check=True)
        for command, denied in (
            (f"git push origin HEAD", False),
            (f"sh -c 'cd {self.repo} && git push origin HEAD'", True),
            (f"bash -c \"cd {self.repo}; git push origin HEAD\"", True),
            (f"sh -c 'cd {self.repo}' && git push origin HEAD", False),
            (f"( cd {self.repo} ); git push origin HEAD", False),
            (f"(cd {self.repo} && git push origin HEAD)", True),
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(guard.bad_pushes(command, str(wt))), denied)


if __name__ == "__main__":
    unittest.main()
