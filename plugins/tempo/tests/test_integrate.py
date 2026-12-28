"""Tests for tempo_integrate.py: the simple integrate runs what the agent would, and hands over everything else."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_integrate as ti  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402

CFG = '''import json, os, sys
c = json.load(open(os.path.join(os.path.dirname(__file__), "cfg.json")))
what = sys.argv[1]
if what == "cmd":
    v = c["commands"].get(sys.argv[2])
    print(v) if v else sys.exit("NIL: not set")
elif what == "resolve":
    print(json.dumps({"config": {"worktree": {"link": ["node_modules"]}}}))
else:
    open(os.path.join(os.path.dirname(__file__), "calls.txt"), "a").write(" ".join(sys.argv[1:]) + "\\n")
    print(c.get(what, ""))
'''


class Integrate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cls_tmp = Path(tempfile.mkdtemp(prefix="tempo-integrate-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._cls_tmp, True)
        cls._work = cls._cls_tmp / "work"
        cls._snap = cls._cls_tmp / "snap"
        cls._work.mkdir()
        repo = cls._work / "repo"
        repo.mkdir()
        d = repo / ".tempo" / "T-1"
        with state_seed._in(cls._work / "cache"):
            state_seed.seed_task(d.parent, d.name, {})
        (cls._work / "cfg.py").write_text(CFG)
        (cls._work / "cfg.json").write_text(json.dumps({
            "commands": {"test_one": "grep -rq ok {pattern}", "build": "test -f src/a.txt", "lint": "true",
                         "test": "grep -rq ok tests"},
            "bars": "BARS: NARROW  WHY: routine change"}))
        cls._git_cmd(repo, "init", "-q", "-b", "main")
        cls._git_cmd(repo, "config", "user.email", "t@example.test")
        cls._git_cmd(repo, "config", "user.name", "t")
        (repo / ".git/info/exclude").write_text(".tempo/\n")
        cls._base = cls._commit_cmd(repo, {"package.json": "{}", "src/a.txt": "1", "tests/a.test.txt": "ok", "tests/b.test.txt": "ok"})
        cls._git_cmd(repo, "checkout", "-q", "-b", "wo-1")
        cls._tip = cls._commit_cmd(repo, {"src/a.txt": "2"})
        cls._git_cmd(repo, "checkout", "-q", "main")
        d.mkdir(parents=True, exist_ok=True)
        (d / "wo-01.md").write_text("# Work Order\n\n## 5 Verification\n- `grep -rq ok tests/a.test.txt` passes.\n- LIVE AC-1: CLI x\n\n## 6 Stop conditions\n- x\n")
        shutil.copytree(cls._work, cls._snap, symlinks=True)

    @staticmethod
    def _git_cmd(repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    @classmethod
    def _commit_cmd(cls, repo, files):
        for name, text in files.items():
            p = repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            cls._git_cmd(repo, "add", name)
        cls._git_cmd(repo, "commit", "-q", "-m", "x")
        return cls._git_cmd(repo, "rev-parse", "HEAD")

    def setUp(self):
        shutil.rmtree(self._work, ignore_errors=True)
        shutil.copytree(self._snap, self._work, symlinks=True)
        self.tmp = self._work
        self.repo, self.wt = self.tmp / "repo", self.tmp / "T-1-int"
        self.d = self.repo / ".tempo" / "T-1"
        state_seed.use(self, self.tmp / "cache")
        self.base = self._base
        self.tip = self._tip

    def config(self, commands=None, **printed):
        base = {"test_one": "grep -rq ok {pattern}", "build": "test -f src/a.txt", "lint": "true", "test": "grep -rq ok tests"}
        (self.tmp / "cfg.json").write_text(json.dumps({"commands": {**base, **(commands or {})}, **printed}))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            self.git("add", name)
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def order(self, n, *lines):
        (self.d / f"wo-0{n}.md").write_text("# Work Order\n\n## 5 Verification\n" + "\n".join(lines) + "\n\n## 6 Stop conditions\n- x\n")

    def run_it(self, kind, *extra, orders=("WO-01=wo-1",), code=0):
        env = {k: v for k, v in os.environ.items() if not k.startswith("TEMPO_")}
        env.update(TEMPO_CACHE=str(self.tmp / "cache"), TEMPO_LOCK_DIR=str(self.tmp / "locks"), TEMPO_HEAVY_MAX_LOAD="0")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_integrate.py"), str(self.d), "--kind", kind, "--cfg", f"{sys.executable} {self.tmp / 'cfg.py'}",
                            "--repo", str(self.repo), "--worktree", str(self.wt), "--task-branch", "feat/x", "--base", self.base, "--base-branch", "main",
                            *[x for o in orders for x in ("--order", o)], *extra], capture_output=True, text=True, env=env, cwd=self.repo)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def report(self, name="integration.md"):
        return (self.d / name).read_text()

    def test_last_takes_the_order_in_and_runs_the_whole_ladder(self):
        out = self.run_it("LAST")
        self.assertIn(f"RESULT: PASS  HEAD: {self.tip}  BARS: NARROW", out)
        self.assertEqual(self.git("rev-parse", "feat/x"), self.tip)
        text = self.report()
        got = [x.split("`")[1] for x in text.splitlines() if ": exit 0, run " in x]
        self.assertEqual(got, ["grep -rq ok tests/a.test.txt", "true", "grep -rq ok tests", "test -f src/a.txt"])
        self.assertIn(f"TREE {self.tip} clean AT {self.wt}", text)
        self.assertIn("- WO-01: wo-1 merged at " + self.tip, text)
        self.assertIn("--final", (self.tmp / "calls.txt").read_text())

    def test_a_fix_runs_the_order_and_the_tests_it_leaves_out(self):
        self.config(bars="BARS: NARROW  WHY: routine change\nALWAYS: tests/b.test.txt", targets="web\t# DEFERRED whole suite")
        text = self.report() if self.run_it("FIX", "--full-done") else ""
        self.assertIn("- Bars: NARROW (fix: targeted): .", text)
        self.assertIn("`grep -rq ok tests/b.test.txt`: exit 0", text)
        self.assertNotIn("`grep -rq ok tests`", text)
        self.assertIn("- web: # DEFERRED whole suite", text)
        self.assertNotIn("--final", (self.tmp / "calls.txt").read_text())

    def test_full_runs_the_whole_suite_build_and_lint_only(self):
        self.config(bars="BARS: FULL  WHY: critical change")
        self.run_it("LAST", "--critical")
        got = [x.split("`")[1] for x in self.report().splitlines() if ": exit 0, run " in x]
        self.assertEqual(got, ["grep -rq ok tests", "test -f src/a.txt", "true"])

    def test_no_code_writes_its_own_report_in_a_fix(self):
        self.config(bars="BARS: NONE  WHY: no code paths (docs only)")
        (self.d / "integration.md").write_text("the code one")
        self.run_it("FIX")
        self.assertIn("- NIL: no command runs on a diff with no code", self.report("integration-docs-1.md"))
        self.assertEqual(self.report(), "the code one")

    def test_a_chain_is_one_integrate(self):
        self.git("checkout", "-q", "-b", "wo-2", "wo-1")
        tip = self.commit({"src/c.txt": "1"})
        self.order(2, "- `test -f src/c.txt` passes.")
        self.assertIn(f"HEAD: {tip}", self.run_it("WAVE", orders=("WO-01=wo-1", "WO-02=wo-2")))
        self.assertIn("`test -f src/c.txt`", self.report())

    def test_merge_only_takes_the_order_in_and_runs_nothing(self):
        self.config(bars="BARS: NARROW  WHY: routine change", targets="web\ttrue\nslow\t# DEFERRED whole suite")
        out = self.run_it("LAST", "--merge-only")
        self.assertEqual(out, f"INTEGRATE: MERGED  HEAD: {self.tip}  BARS: NARROW  TARGETS: web\n")
        self.assertEqual(self.git("rev-parse", "feat/x"), self.tip)
        self.assertFalse((self.d / "integration.md").exists())
        self.assertIn(f"RESULT: PASS  HEAD: {self.tip}", self.run_it("LAST"))  # the second call finds the order merged

    def test_everything_else_goes_to_the_agent_and_writes_no_report(self):
        self.git("checkout", "-q", "-b", "wo-2", "main")
        self.commit({"src/d.txt": "1"})
        cases = [("is no fast-forward", dict(orders=("WO-01=wo-1", "WO-02=wo-2")), None),
                 ("an ADR folder changed", dict(extra=("--adr", "src")), None),
                 ("advisory target web", {}, dict(bars="BARS: NARROW  WHY: x", targets="web\ttrue\tadvisory")),
                 ("no order's command shows how", {}, dict(bars="BARS: NARROW  WHY: x\nALWAYS: tests/b.test.txt", commands={"test_one": "run {pattern}"})),
                 ("a scoped build", {}, dict(bars="BARS: NARROW  WHY: x", commands={"build_scoped": "true"})),
                 ("exit 1: false", {}, dict(bars="BARS: NARROW  WHY: x", commands={"build": "false"}))]
        for reason, call, config in cases:
            self.config(**(config or dict(bars="BARS: NARROW  WHY: x")))
            out = self.run_it("LAST", *call.get("extra", ()), orders=call.get("orders", ("WO-01=wo-1",)), code=3)
            self.assertIn("INTEGRATE: AGENT | ", out)
            self.assertIn(reason, out)
            self.assertFalse((self.d / "integration.md").exists(), reason)

    def test_a_namesake_in_another_package_does_not_count_as_run(self):
        self.git("checkout", "-q", "wo-1")
        self.commit({"b/package.json": "{}", "b/tests/a.test.txt": "red"})
        self.config(bars="BARS: NARROW  WHY: x\nALWAYS: b/tests/a.test.txt")
        self.assertIn("exit 1: grep -rq ok b/tests/a.test.txt", self.run_it("WAVE", code=3))

    def test_a_root_file_is_not_run_by_a_package_command_naming_the_same_path(self):
        self.git("checkout", "-q", "wo-1")
        self.commit({"b/package.json": "{}", "b/tests/r.test.txt": "ok", "tests/r.test.txt": "red"})
        self.config(bars="BARS: NARROW  WHY: x\nALWAYS: tests/r.test.txt")
        for folder in ("b", "./b"):
            self.order(1, "- `grep -rq ok tests/a.test.txt` passes.", f"- `cd {folder} && grep -rq ok tests/r.test.txt` passes.")
            self.assertIn("exit 1: grep -rq ok tests/r.test.txt", self.run_it("WAVE", code=3))

    def test_no_build_command_leaves_the_typecheck_in(self):
        self.config(bars="BARS: NARROW  WHY: x", commands={"typecheck": "false", "build": None})
        self.assertIn("exit 1: false", self.run_it("LAST", code=3))

    def test_a_doc_in_the_diff_asks_for_no_typecheck_of_its_folder(self):
        self.git("checkout", "-q", "wo-1")
        self.commit({"b/package.json": "{}", "b/x.txt": "1"})
        self.base = self.git("rev-parse", "HEAD")
        self.commit({"b/x.txt": "2", "README.md": "x"})
        self.order(1, "- `test -d b` passes.")
        self.config(bars="BARS: LOCAL  WHY: x", commands={"typecheck": "test -d {package}"})
        self.run_it("WAVE")

    def test_a_code_diff_with_nothing_run_is_no_pass(self):
        self.order(1, "- CI: tests/a.test.txt (x)")
        self.config(bars="BARS: LOCAL  WHY: x", commands={"lint": None})
        self.assertIn("no command ran on a code diff", self.run_it("WAVE", code=3))

    def test_lint_and_typecheck_run_when_no_order_runs_them(self):
        self.config(bars="BARS: LOCAL  WHY: x", commands={"typecheck": "false"})
        self.assertIn("exit 1: false", self.run_it("WAVE", code=3))
        self.config(bars="BARS: LOCAL  WHY: x", commands={"typecheck": "check {package}"})
        self.assertIn("no order runs typecheck", self.run_it("WAVE", code=3))

    def test_a_manifest_the_chain_already_brought_in_runs_the_setup(self):
        self.git("checkout", "-q", "wo-1")
        tip = self.commit({"package.json": "{ }"})
        self.git("checkout", "-q", "main")
        self.git("branch", "feat/x", self.base)
        self.git("worktree", "add", "-q", str(self.wt), "feat/x")
        subprocess.run(["git", "-C", str(self.wt), "merge", "-q", "--ff-only", tip], check=True)
        self.config(bars="BARS: NARROW  WHY: x", setup=f"touch {self.tmp / 'set-up'}")
        self.run_it("WAVE")
        self.assertTrue((self.tmp / "set-up").exists())

    def test_a_refused_chain_changes_nothing(self):
        self.git("checkout", "-q", "-b", "wo-2", "main")
        self.commit({"src/d.txt": "1"})
        self.run_it("LAST", orders=("WO-01=wo-1", "WO-02=wo-2"), code=3)
        self.assertEqual(self.git("branch", "--list", "feat/x"), "")
        self.assertFalse(self.wt.exists())

    def test_a_dirty_worktree_is_left_alone(self):
        self.run_it("LAST")
        (self.wt / "src/a.txt").write_text("someone's edit")
        self.assertIn("uncommitted changes", self.run_it("LAST", code=3))
        self.assertEqual((self.wt / "src/a.txt").read_text(), "someone's edit")


class Parts(unittest.TestCase):
    def test_mirrors(self):
        files = ["app/package.json", "app/src/foo.ts", "app/src/foo_bar.ts", "app/test/foo.test.ts", "app/test/foo_bar_test.ts",
                 "app/test/foo_list_test.ts", "app/test/test_foo.py", "lib/test/foo.test.ts"]
        self.assertEqual(ti.mirrors("app/src/foo.ts", files), ["app/test/foo.test.ts", "app/test/foo_list_test.ts", "app/test/test_foo.py"])

    def test_order_lines(self):
        cmds, ci = ti.order_commands("## 5 Verification\n- `a b` passes.\n- SLOW `c` passes.\n- CI: x_test (y)\n- LIVE AC-1: z\n## 6 S\n- `no`\n")
        self.assertEqual((cmds, ci), (["a b", "c"], ["x_test (y)"]))
        self.assertEqual(ti.order_commands("## 5 V\n- LIVE AC-1: z\n  more `x`\n- `a`\n")[0], ["a"])
        for bad in ("## 5 V\n- run the tests\n", "## 5 V\n- `a` and `b` pass.\n", "## 5 V\n1. `a`\n", "## 5 V\n```\na\n```\n", "## 6 S\n"):
            with self.assertRaises(ti.Agent, msg=bad):
                ti.order_commands(bad)

    def test_covers(self):
        self.assertTrue(ti.covers(["lint"], ['export A="1"; lint'], {"a"}))
        self.assertTrue(ti.covers([None, "cd {package} && lint"], ["cd a && lint", "cd . && lint"], {"a", ""}))
        self.assertFalse(ti.covers([None, "cd {package} && lint"], ["cd a && lint"], {"a", "b"}))

    def test_the_name_lists_are_the_configs(self):
        src = (SCRIPTS.parents[1] / "config" / "scripts" / "tempo_config.py").read_text()
        for name, mine in (("TEST_GLOBS", ti.TEST_NAMES), ("PACKAGE_MARKERS", ti.MARKERS)):
            self.assertIn(f"{name} = {json.dumps(mine)}", src)


if __name__ == "__main__":
    unittest.main()
