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
            "env -i git push origin HEAD",
            "env -i PATH=/usr/bin git push origin HEAD",
            "env -u FOO -- git push origin HEAD",
            "timeout 60 git push origin HEAD",
            "timeout -k 5 --signal=TERM 60s git push origin HEAD",
            "sudo -E git push origin HEAD",
            "sudo -u bob git push origin HEAD",
            "time git push origin HEAD",
            "time -p git push origin HEAD",
            "nice git push origin HEAD",
            "nice -n 10 git push origin HEAD",
            "nohup timeout 60 git push origin HEAD",
            "{ git push origin HEAD; }",
            "{ git push origin HEAD; } && echo ok",
            "! git push origin HEAD",
            "env -S 'git push origin HEAD'",
            "env --split-string='git push origin HEAD'",
            "echo x | xargs git push origin HEAD",
            "echo x | xargs -n 1 -P 2 git push origin HEAD",
            "echo x | xargs -I {} git push origin HEAD",
            "find . -maxdepth 0 -exec git push origin HEAD \\;",
            "find . -maxdepth 0 -exec git push origin HEAD ';' -print",
            "find . -maxdepth 0 -execdir git push origin HEAD +",
            "find . -name x -print -exec timeout 9 git push origin HEAD \\;",
            "find . -maxdepth 0 -exec true \\; -exec git push origin HEAD \\;",
            "env -iS 'git push origin HEAD'",
            "env -vS'git push origin HEAD'",
            "echo x | xargs -rn 1 git push origin HEAD",
            "echo x | xargs -0rI{} git push origin HEAD",
            "echo x | xargs -0ri git push origin",
            "echo x | xargs --replace git push origin",
            "echo origin | xargs git push",  # stdin may hold only the remote: the current branch goes
            "echo origin feat/x | xargs -r git push",
            "sudo -Eu bob git push origin HEAD",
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
            "timeout 60 git push origin HEAD:feat/x",
            "{ git push origin HEAD:feat/x; }",
            "env -S 'git push origin HEAD:feat/x'",
            "echo x | xargs git push origin HEAD:feat/x",
            "find . -exec git push origin HEAD:feat/x \\;",
            "find . -name push -print",
            "env -iS 'git push origin HEAD:feat/x'",
            "echo feat/x | xargs git push origin",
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

    def test_other_repo(self):
        # cwd is a worktree on feat/x; -C, --git-dir and GIT_DIR point the push at self.repo, on a tempo/ branch
        wt = Path(tempfile.mkdtemp()) / "wt"
        self.addCleanup(shutil.rmtree, wt.parent, True)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feat/x", str(wt)], cwd=self.repo, check=True)
        gd = Path(self.repo) / ".git"
        for command, denied in (
            (f"git -C {self.repo} push origin HEAD", True),
            (f"git --git-dir {gd} push origin HEAD", True),
            (f"git --git-dir={gd} push origin HEAD", True),
            (f"git -C {self.repo} --git-dir .git push origin HEAD", True),
            (f"GIT_DIR={gd} git push origin HEAD", True),
            (f"env -i GIT_DIR={gd} git push origin HEAD", True),
            (f"GIT_DIR={gd} git push origin HEAD:feat/x", False),
            (f"FOO={gd} git push origin HEAD", False),
            (f"git --git-dir {wt}/.git push origin HEAD", False),
            (f"git -C{self.repo} push origin HEAD", True),
            (f"git -C{self.repo} push origin HEAD:feat/x", False),
            (f"env -C {self.repo} git push origin HEAD", True),
            (f"env --chdir={self.repo} git push origin HEAD", True),
            (f"sudo -D {self.repo} git push origin HEAD", True),
            (f"env -C {self.repo} true; git push origin HEAD", False),
            (f"export GIT_DIR={gd}; git push origin HEAD", True),
            (f"export GIT_DIR={gd} && git status && git push origin HEAD", True),
            (f"GIT_DIR={gd}; git push origin HEAD", False),  # a shell variable git never sees
            (f"GIT_DIR={gd}; export GIT_DIR; git push origin HEAD", True),
            (f"GIT_DIR={gd} && export FOO GIT_DIR && git push origin HEAD", True),
            (f"export GIT_DIR={gd}; unset GIT_DIR; git push origin HEAD", False),
            (f"(export GIT_DIR={gd}); git push origin HEAD", False),
            (f"cd {self.repo} && export GIT_DIR=.git && cd {wt} && git -C {self.repo} push origin HEAD", True),
            (f"cd {self.repo}; git push origin HEAD", True),
            (f"echo x | xargs git -C {self.repo} push origin HEAD", True),
            (f"find . -exec git --git-dir {gd} push origin HEAD \\;", True),
            (f"env -iC {self.repo} git push origin HEAD", True),
            (f"env -iC{self.repo} git push origin HEAD", True),
            (f"sudo -ED {self.repo} git push origin HEAD", True),
            (f"env -iC {self.repo} git push origin HEAD:feat/x", False),
            # -execdir/-okdir run in each found directory, which may be another repo: a push there is denied
            (f"find {self.repo} -name .git -execdir git push origin HEAD \\;", True),
            ("find . -okdir sh -c 'git push origin HEAD' \\;", True),
            ("find . -name x -execdir git push origin HEAD:feat/x +", False),
            ("find . -execdir git push origin HEAD:tempo/y \\;", True),
            ("find . -execdir git push \\;", True),
            ("find . -execdir git push origin @ \\;", True),
            ("find . -execdir git push --all origin \\;", True),
            (f"find . -execdir git -C {self.repo} push origin HEAD \\;", True),
            (f"find . -execdir git -C {wt} push origin HEAD \\;", False),
            ("find . -execdir sh -c 'git push origin HEAD:feat/x' \\;", False),
            ("find . -execdir git status \\;", False),
            ("find . -execdir grep -l push {} +", False),
            ("find . -execdir sed -i 's/git push/git pull/' {} \\;", False),
            ("find . -execdir git log --grep push \\;", False),
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(guard.bad_pushes(command, str(wt))), denied)

    def test_shell_var_git_dir(self):
        # cwd is self.repo on tempo/; a bare GIT_DIR= names a repo on feat/x but git never sees it
        wt = Path(tempfile.mkdtemp()) / "wt"
        self.addCleanup(shutil.rmtree, wt.parent, True)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feat/x", str(wt)], cwd=self.repo, check=True)
        other = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=wt, capture_output=True, text=True).stdout.strip()
        for command, denied in (
            (f"GIT_DIR={other}; git push origin HEAD", True),
            (f"GIT_DIR={other}; export GIT_DIR; git push origin HEAD", False),
            (f"export GIT_DIR={other}; git push origin HEAD", False),
            (f"export GIT_DIR={other}; GIT_DIR=.git; git push origin HEAD", True),  # exported, so the new value is seen
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)


if __name__ == "__main__":
    unittest.main()
