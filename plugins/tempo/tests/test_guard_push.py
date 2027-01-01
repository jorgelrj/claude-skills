"""Tests for hooks/guard_push.py bad_pushes: the push forms it reads, in a repo on a tempo/ branch.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import ast
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # state_seed.py
import state_seed  # noqa: E402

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
            "for b in x; do git push origin tempo/x-wo-01; done",
            "if true; then git push origin HEAD; fi",
            "bash <<'EOF'\ngit push origin tempo/x-wo-01\nEOF",
            "cat <<EOF | sh\ngit push origin HEAD\nEOF",
            "git push --force-with-lease=x:$(git rev-parse HEAD) origin HEAD",
            "echo \"$(git push origin HEAD)\"",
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


class TempoSession(unittest.TestCase):
    """In a TEMPO session (bases is a set): base branches and force pushes are denied too; gh pr merge is not guarded."""
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, True)
        for args in (["init", "-q", "-b", "feat/x"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                     ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], ["branch", "main"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def bad(self, command, bases=frozenset({"develop"})):
        return guard.bad_pushes(command, self.repo, bases=set(bases))

    def test_base_force_merge(self):
        for command, denied in (
            ("git push origin HEAD", False),
            ("git push --force-with-lease=feat/x:abc origin feat/x", False),
            ("git push --force-with-lease origin HEAD", False),
            ("git push origin HEAD:develop", True),  # the task's base_branch
            ("git push origin feat/x:refs/heads/main", True),  # origin's default branch
            ("git push origin main", True),
            ("git push --force origin feat/x", True),
            ("git push -f origin feat/x", True),
            ("git push -uf origin feat/x", True),
            ("git push -o ci.skip origin feat/x", False),
            ("git push -oci.f origin feat/x", False),  # -o takes the rest of its group
            ("git push origin +feat/x", True),
            ("git push --mirror origin", True),
            ("gh pr merge 12 --squash", False),  # Jorge says to merge: the forge and the permission rules decide
            ("gh pr merge --auto --squash 12", False),
            ("gh -R o/r pr merge 12", False),
            ("sh -c 'gh pr merge 12'", False),
            ("gh pr view 12 --json mergeable", False),
            ("git merge origin/develop", False),
            ("git push origin --delete tempo/x-wo-01", True),  # every remote delete is Jorge's call
            ("git push origin :tempo/x-wo-01", True),
            ("git push -d origin tempo/x-wo-01 feat/old", True),
            ("git push origin --delete feat/old", True),
            ("git push origin :feat/old", True),
            ("git push --prune origin 'refs/heads/*:refs/heads/*'", True),
            ("git push origin $BRANCH", True),  # unreadable: fails closed
            ("git push origin \"$(git branch --show-current)\"", True),
            ("git push origin HEAD:`cat b`", True),
            ("git push --delete origin $OLD", True),
            ("echo feat/x | xargs git push origin", True),
            ("git push origin tempo/x-wo-01:feat/x", True),  # a tempo/ source under another name
            ("git push origin refs/heads/tempo/x-wo-01:refs/heads/feat/y", True),
            ("find . -execdir git push origin HEAD:feat/x \\;", True),
            ("echo origin main | xargs git push", True),  # review 1: xargs supplies remote and refspecs
            ("echo x | xargs -n 1 git push origin HEAD:feat/x", True),
            ("echo x | xargs -I {} git push origin feat/x", True),  # any push under xargs
            ("echo main | xargs -I{} git push origin {}", True),
            ("echo main | xargs -i git push origin feat/x:{}", True),
            ("git push $ARGS", True),  # a word the guard cannot read, remote included
            ('git push "$@"', True),
            ("git push $(echo origin main)", True),
            ('git -C "$WT" push origin HEAD', True),  # the directory it runs in
            ("cd $WT && git push origin HEAD", True),
            ("cd `pwd` && sh -c 'git push origin feat/x'", True),
            ("env -C $WT git push origin feat/x", True),
            ("export GIT_DIR=$G; git push origin feat/x", True),
            ("GIT_DIR=$G git push origin feat/x", True),
            ("(cd $WT); git push origin feat/x", False),
            ("git push --all origin", True),  # review 2: a local base branch exists (main)
            ("git push --branches origin", True),
            ("git push origin 'refs/heads/*:refs/heads/*'", True),  # review 5: glob, matching, DWIM
            ("git push origin :", True),
            ("git push origin feat/x:heads/main", True),
            ("git push --dele origin feat/old", True),  # review 6: unique long-option prefixes
            ("git push --mirr origin", True),
            ("git push --prun origin feat/x", True),
            ("git push --set-up origin feat/x", False),
            ("gh pr -R o/r merge 12", False),  # review 7
            ("gh pr --repo o/r merge 12", False),
            ("gh pr -R o/r view 12", False),
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)
                if denied and not command.startswith("gh") and "develop" not in command and "tempo/" not in command:
                    self.assertEqual(guard.bad_pushes(command, self.repo), [])  # outside a session: Jorge's own

    def test_tempo_head_source(self):
        # on a tempo/ branch, HEAD (or @) pushed under another name is that branch's content
        subprocess.run(["git", "checkout", "-q", "-b", "tempo/x-wo-01"], cwd=self.repo, check=True)
        for command, denied in (("git push origin HEAD:feat/x", True), ("git push origin @:feat/x", True),
                                ("git push origin feat/x", False)):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)
                self.assertEqual(guard.bad_pushes(command, self.repo), [])  # outside a session the destination counts

    def test_multiline_bodies(self):
        # PR text quoting commands is not a command; a real push on a later line still is
        body = "Summary\n\ngit push origin main\ngh pr merge --auto is off\ngit push --force origin feat/old\n"
        for command, denied in (
            (f'gh pr create --title t --body "{body}"', False),
            (f"gh pr create --title t --body \"$(cat <<'EOF'\n{body}EOF\n)\"", False),
            (f"gh pr create --title t --body-file - <<'EOF'\n{body}EOF", False),
            (f"cat <<-EOF > b.md\n\t{body}\tEOF\ngh pr create --body-file b.md", False),
            (f'gh pr edit 5 --body "{body}"\ngit push origin main', True),
            (f"gh pr create --body-file - <<'EOF'\n{body}EOF\ngit push origin main", True),
            (f'gh pr create --body "{body}" && git push origin main', True),
            ("echo hi # it's fine\ngit push origin main", True),
            ("git push --force-with-lease=feat/x:$(gh pr view 12 --json headRefOid -q .headRefOid) origin feat/x", False),  # 3.12.1.3
            ("git push --force-with-lease=feat/x:$SHA origin feat/x", False),
            ("git push --force-with-lease=feat/x:$SHA origin $B", True),
            ("git push --force-with-lease=feat/x:$(gh pr view 12 -q .headRefOid) origin main", True),
            ("git push --force-with-lease=feat/x:`git rev-parse HEAD` origin feat/x", True),  # backticks split words: unreadable, use $(...)
            ("git push -o ci.skip=$X origin feat/x", False),
            ("git push -oci.skip=$X origin feat/x", False),
            ("git push origin $(git branch --show-current)", True),
            ("echo $(git push origin main)", True),  # the command inside $(...) is read too
            ("for b in feat/a feat/b; do git push origin --delete $b; done", True),  # shell keywords are read through
            ("for b in feat/a; do git push origin --delete feat/a; done", True),
            ("if true; then git push origin main; fi", True),
            ("if git diff --quiet; then echo ok; else git push --force origin feat/x; fi", True),
            ("while true; do git push origin main; break; done", True),
            ("until false; do git push origin main; done", True),
            ("if git push origin main; then :; fi", True),
            ("if true; then git push origin feat/x; fi", False),
            ("bash <<'EOF'\ngit push origin main\nEOF", True),  # a heredoc a shell reads is a script
            ("cat <<EOF | bash\ngit push origin main\nEOF", True),
            ("sudo sh -s <<-EOF\n\tgit push origin main\n\tEOF", True),
            ("bash <<'EOF'\ngit status\nEOF\necho done", False),
            ("cat <<'EOF' > notes.md\ngit push origin main\nEOF", False),  # other heredocs are data
            ("git commit -F - <<'EOF'\ngit push origin main\nEOF", False),
            ("bash -c 'echo hi' <<'EOF'\ngit push origin main\nEOF", False),
            ("echo hi # it's fine\ngit push origin main\necho 'done'", True),  # a comment's apostrophe opens no quote
            ("git push \\\norigin main", True),  # a backslash-newline continues the line
            ("git push \\\n  --force-with-lease=feat/x:abc \\\n  origin feat/x", False),
            ("echo 'a \\\ngit push origin main'", False),  # inside single quotes it is text
            ("echo x # note \\\ngit push origin main", True),  # a comment's backslash continues nothing
            ("# don't\ngit push origin main\necho it's", True),
            ("echo 'a # b'\ngit push origin main", True),
            ("echo \"it's # x\ngit push origin main\"", False),  # inside quotes # is text
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)

    def test_matching_default(self):
        subprocess.run(["git", "config", "push.default", "matching"], cwd=self.repo, check=True)
        self.assertTrue(self.bad("git push"))
        self.assertTrue(self.bad("git push origin"))
        self.assertEqual(self.bad("git push origin feat/x"), [])

    def test_lookup_lazy_and_failsafe(self):
        # review 3/4: the session lookup runs only for a push or gh pr merge, and its failure keeps the tempo/ rule
        lookup = mock.Mock(return_value={"develop"})
        self.assertEqual(guard.bad_pushes("git merge origin/develop && git status", self.repo, bases=lookup), [])
        lookup.assert_not_called()
        self.assertTrue(guard.bad_pushes("git push origin develop", self.repo, bases=lookup))
        lookup.assert_called()
        out = []
        cmd = json.dumps({"tool_input": {"command": "git push origin HEAD:tempo/y"}, "cwd": self.repo})
        with mock.patch.object(guard, "tempo_bases", side_effect=RuntimeError("no snapshot")), \
                mock.patch.object(guard.sys, "stdin", io.StringIO(cmd)), \
                mock.patch("builtins.print", side_effect=out.append):
            guard.main()
        self.assertIn('"deny"', out[0])

    def test_a_store_that_cannot_be_read_keeps_the_tempo_rule_and_says_it_is_off(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "tempo.db").write_bytes(b"not a database\n" * 300)
        env = {**os.environ, "TEMPO_CACHE": str(d), "TEMPO_OWNER": "4242"}

        def hook(command):
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": self.repo})
            r = subprocess.run([sys.executable, guard.__file__], input=payload, capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout or "{}")

        allowed = hook("git push origin develop")
        self.assertEqual(set(allowed), {"systemMessage"})
        self.assertIn("guard is off", allowed["systemMessage"])
        denied = hook("git push origin HEAD:tempo/y")
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("guard is off", denied["systemMessage"])
        self.assertEqual(hook("git status"), {})

    def test_dropped_task_not_live(self):
        sys.path.insert(0, guard.SCRIPTS)
        import tempo_procs
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        state_seed.use(self, d / "cache")
        for name, st in (("T-1", {"status": "RUNNING", "base_branch": "develop"}),
                         ("T-2", {"status": "DROPPED", "base_branch": "old", "dropped": {"why": "x"}})):
            state_seed.seed_task((d / name).parent, (d / name).name, st)
        state_seed.seed_session(7, [d / "T-1", d / "T-2"])
        with mock.patch.object(tempo_procs, "find_owner", return_value=7):
            self.assertEqual(guard.tempo_bases(), {"develop"})

    def test_session(self):
        # tempo_bases reads the session file of this Claude Code process: open tasks only
        sys.path.insert(0, guard.SCRIPTS)
        import tempo_procs
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        state_seed.use(self, d / "cache")
        for name, st in (("T-1", {"status": "RUNNING", "base_branch": "develop"}), ("T-2", {"status": "DONE", "base_branch": "old"})):
            state_seed.seed_task((d / name).parent, (d / name).name, st)
        state_seed.seed_session(7, [d / "T-1", d / "T-2"])
        with mock.patch.object(tempo_procs, "find_owner", return_value=7):
            self.assertEqual(guard.tempo_bases(), {"develop"})
        with mock.patch.object(tempo_procs, "find_owner", return_value=8):
            self.assertIsNone(guard.tempo_bases())


class GhStack(unittest.TestCase):
    """gh stack push, submit, sync and link push branches (#416); the repo is on feat/x with a local main."""
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, True)
        for args in (["init", "-q", "-b", "feat/x"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                     ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], ["branch", "main"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def bad(self, command, bases=frozenset({"develop"})):
        return guard.bad_pushes(command, self.repo, bases=None if bases is None else set(bases))

    def tempo_branch(self):
        subprocess.run(["git", "branch", "tempo/x-wo-01"], cwd=self.repo, check=True)

    def test_the_safety_row_names_the_gh_stack_pushes(self):
        tree = ast.parse(HOOK.read_text(encoding="utf-8"))
        strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        covered = {s for s in strings if guard.stack_command(["gh", "stack", s])[0] == s}
        self.assertLessEqual({"push", "submit", "sync", "link"}, covered)
        doc = (HOOK.parents[1] / "docs" / "safety.md").read_text(encoding="utf-8")
        row = next(line for line in doc.splitlines() if line.startswith("| `guard_bash.py`: push guard"))
        for sub in sorted(covered):
            with self.subTest(sub=sub):
                self.assertIn(f"`gh stack {sub}`", row)

    def test_gh_stack_in_a_session(self):
        for command in (
            "gh stack push",
            "gh stack submit --auto",
            "gh stack sync --prune",
            "gh stack push --remote upstream",
            "gh stack --remote upstream push",
            "gh -R o/r stack push",
            "gh --repo o/r stack submit",
            "GH_TOKEN=x gh stack sync",
            "timeout 60 gh stack push",
            "/usr/local/bin/gh stack push",
            "sh -c 'gh stack sync'",
            "cd . && gh stack push",
            "echo x | xargs gh stack push",
            "find . -exec gh stack sync \\;",
        ):
            with self.subTest(command=command):
                said = self.bad(command)
                self.assertEqual(len(said), 1, said)
                self.assertIn("git push --force-with-lease origin <branch>", said[0])
        for sub in ("push", "submit", "sync"):
            said = self.bad(f"gh stack {sub}")[0]
            self.assertTrue(said.startswith(f"gh stack {sub} ("), said)
            self.assertEqual("tempo_stack.py link --prs" in said, sub == "submit", said)

    def test_gh_stack_link(self):
        for command, denied in (
            ("gh stack link feat/a develop", True),
            ("gh stack link main feat/a", True),  # origin's default branch
            ("gh stack link feat/a tempo/x", True),
            ("gh stack link feat/a refs/heads/tempo/x", True),
            ("gh stack link $B feat/a", True),
            ("gh stack link `cat b` feat/a", True),
            ("gh stack link --remote $R feat/a", True),
            ("cd $WT && gh stack link feat/a", True),
            ("env -C $WT gh stack link feat/a", True),
            ("export GIT_DIR=$G; gh stack link feat/a", True),
            ("GIT_DIR=$G gh stack link feat/a", True),
            ("echo feat/a | xargs gh stack link", True),
            ("gh stack link --base develop feat/a feat/b", False),
            ("gh stack link --base=develop --open feat/a feat/b", False),
            ("gh stack link --remote origin feat/a feat/b", False),
            ("gh stack link 10 20", False),
            ("gh stack link https://github.com/o/r/pull/10 https://github.com/o/r/pull/20", False),
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)

    def test_gh_stack_outside_a_session(self):
        for command in ("gh stack push", "gh stack submit", "gh stack sync", "gh stack link main feat/a",
                        "find . -exec gh stack push \\;"):
            with self.subTest(command=command, tempo=False):
                self.assertEqual(self.bad(command, None), [])
        self.assertTrue(self.bad("gh stack link tempo/x feat/a", None))
        self.assertEqual(self.bad("find . -execdir gh stack push \\;", None),
                         ["gh stack push under find -execdir (each found directory's tempo/ branches)"])
        self.tempo_branch()
        for sub in ("push", "submit", "sync"):
            with self.subTest(sub=sub, tempo=True):
                said = self.bad(f"gh stack {sub}", None)
                self.assertEqual(len(said), 1, said)
                self.assertIn("tempo/x-wo-01", said[0])
                self.assertIn("git push --force-with-lease origin <branch>", said[0])
        self.assertTrue(self.bad("gh stack link tempo/x feat/a", None))
        self.assertEqual(self.bad("gh stack link main feat/a", None), [])
        other = tempfile.mkdtemp()  # the repo the command runs in counts, not the session's folder
        self.addCleanup(shutil.rmtree, other, True)
        for command in (f"cd {self.repo} && gh stack push", f"GIT_DIR={self.repo}/.git gh stack push",
                        f"env -C {self.repo} gh stack push"):
            with self.subTest(command=command):
                self.assertTrue(guard.bad_pushes(command, other))

    def test_gh_stack_reads_pass(self):
        self.tempo_branch()
        for command in (
            "gh stack view", "gh stack view --json", "gh stack init feat/a", "gh stack add feat/b",
            "gh stack checkout 7", "gh stack rebase", "gh stack modify", "gh stack unstack", "gh stack merge --yes",
            "gh stack push --help", "gh stack submit -h", "gh stack link --help", "gh stack --help",
            "gh stack", "gh pr view 12", "gh stack add push", "echo 'gh stack push'",
        ):
            for bases in (frozenset({"develop"}), None):
                with self.subTest(command=command, bases=bases):
                    self.assertEqual(self.bad(command, bases), [])

    def test_find_blocks_keep_the_push(self):
        for command in (
            "find . -exec gh stack view {} + -exec git push origin develop \\;",
            "find . -exec gh stack link a {} + -exec git push origin develop \\;",
            "find . -exec git push origin develop {} + -exec gh stack push \\;",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bad(command), ["develop, the base branch"])
        self.assertTrue(self.bad("find . -exec echo {} + -exec gh stack push \\;"))


if __name__ == "__main__":
    unittest.main()
