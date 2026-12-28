"""Tests for `tempo_base.py moved` and `carry` (#356): what a retest covers after a base update, and when QA is not repeated."""
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_base  # noqa: E402
import tempo_evidence  # noqa: E402

CFG = f"{shlex.quote(Path(sys.executable).as_posix())} {shlex.quote((SCRIPTS.parents[1] / 'config' / 'scripts' / 'tempo_config.py').as_posix())}"


class Moved(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-moved-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp / "cache")
        self.repo = self.tmp / "r"
        self.d = self.repo / ".tempo" / "T-1"
        self.d.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        (self.repo / ".git/info/exclude").write_text(".tempo/\n")
        self.commit(a="1\n\n\n\n\n1\n", b="1\n", **{"d.md": "1\n"})
        self.git("checkout", "-q", "-b", "feat")
        self.old = self.commit(a="2\n\n\n\n\n1\n", **{"d.md": "2\n"})

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def rebased(self, **files):
        """The base gets these files, then the branch goes onto it."""
        self.git("checkout", "-q", "main")
        self.base = self.commit(**files)
        self.git("rebase", "-q", "main", "feat")
        return self.git("rev-parse", "HEAD")

    def call(self, cmd, new, *extra):
        r = _inproc.run_main(tempo_base.main, [cmd, "--task", str(self.d), "--repo", str(self.repo), "--from", self.old, "--to", new, *extra], use_sys_argv=True)
        return r.returncode, r.stdout.splitlines()

    def qa(self, head, result="PASS"):
        (self.d / "qa-r1.md").write_text(f"# QA\n\n## 1 Scope\n- Branch: feat at {head}\n\n## 6 Result\n{result}\n")

    def test_moved_lists_what_both_sides_changed(self):
        new = self.rebased(b="2\n")
        self.assertEqual(self.call("moved", new, "--base", self.base), (0, ["BOTH: NIL"]))
        self.assertEqual(self.call("moved", new, "--base", self.base, "--resolved", "c"), (0, ["BOTH: c"]))

    def test_moved_lists_a_file_git_merged_by_itself(self):
        new = self.rebased(a="1\n\n\n\n\n2\n")
        self.assertEqual(self.call("moved", new, "--base", self.base), (0, ["BOTH: a"]))

    def test_moved_lists_a_file_the_base_renamed_under_both_names(self):
        self.git("checkout", "-q", "main")
        self.git("mv", "a", "z")
        self.base = self.commit()
        self.git("rebase", "-q", "main", "feat")
        self.assertEqual(self.call("moved", self.git("rev-parse", "HEAD"), "--base", self.base), (0, ["BOTH: a", "BOTH: z"]))

    def test_carry_keeps_the_pass_only_when_nothing_else_changed(self):
        new = self.rebased(b="2\n")
        carry = lambda head: self.call("carry", head, "--cfg", CFG)
        self.assertEqual(carry(new), (3, ["CARRY: NO | no qa-rN.md"]))
        self.qa(self.old, "FAIL")
        self.assertIn("is no PASS", carry(new)[1][0])
        self.qa(self.old)
        self.assertIn("run `moved` first", carry(new)[1][0])
        self.call("moved", new, "--base", self.base)
        self.qa(self.git("rev-parse", "main~1"))  # QA saw the code before the task's last commit
        self.assertIn("code changed between", carry(new)[1][0])
        self.qa(self.old)
        fixed = self.commit(a="3\n")
        self.assertIn("code changed after the move", carry(fixed)[1][0])
        self.assertFalse((self.d / "stamp-moves.txt").exists())
        for _ in (1, 2):
            self.assertEqual(carry(new), (0, [f"CARRY: OK qa-r1.md holds at {new}"]))
        self.assertEqual((self.d / "stamp-moves.txt").read_text(), f"{self.old} {new}\n")
        self.assertTrue(tempo_evidence.stamp_moved(str(self.repo), self.d / "stamp-moves.txt", self.old, self.git("rev-parse", f"{new}^{{tree}}")))


if __name__ == "__main__":
    unittest.main()
