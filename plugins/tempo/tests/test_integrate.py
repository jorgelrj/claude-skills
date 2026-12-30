"""Tests for tempo_integrate.py: affected tests only, from the last green commit, and what still needs the agent.

The script runs in this process on a small Python repo; its commands run for real, without tempo_run.py, except in one
end-to-end test that uses the real config and tempo_run.py.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_affected as ta  # noqa: E402
import tempo_baseline  # noqa: E402
import tempo_integrate as ti  # noqa: E402

UNIT = f"{shlex.quote(Path(sys.executable).as_posix())} -B -m unittest"
TEST = "import unittest\nimport {m}\n\n\nclass T(unittest.TestCase):\n    def test_{m}(self):\n        self.assertEqual({m}.VALUE, {v})\n"
IDS = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}


def sh(*args, cwd=None):
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-integrate-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.dict(os.environ, IDS), mock.patch.object(ti.Integrate, "cfg", self.cfg), mock.patch.object(ti.Integrate, "execute", self.execute)):
            p.start()
            self.addCleanup(p.stop)
        state_seed.use(self, self.tmp / "cache")
        self.ran, self.sick, self.targets = [], {}, ""
        self.config = {"commands": {"test_one": f"{UNIT} {{pattern}}", "test": f"{UNIT} discover", "typecheck": "true", "lint": "true"}}
        self.new_repo()

    def new_repo(self, n=[0]):
        n[0] += 1
        self.repo = self.tmp / f"r{n[0]}"
        self.repo.mkdir()
        sh("git", "init", "-q", "-b", "main", str(self.repo))
        (self.repo / ".git/info/exclude").write_text(".tempo/\n")
        files = {"pyproject.toml": "", ".gitattributes": "* -text\n"}
        for i in range(1, 6):
            files.update({f"m{i}.py": "VALUE = 1\n", f"test_m{i}.py": TEST.format(m=f"m{i}", v=1)})
        self.base = self.commit("main", files)
        self.task("T-1")

    def task(self, name):
        self.d, self.wt = self.repo / ".tempo" / name, self.tmp / f"{self.repo.name}-{name}-int"
        state_seed.seed_task(self.d.parent, name, {})

    def git(self, *args):
        return sh("git", "-C", str(self.repo), *args)

    def commit(self, branch, files, start=None):
        """A commit on the branch (made at start, else the task's base)."""
        if subprocess.run(["git", "-C", str(self.repo), "rev-parse", "-q", "--verify", branch], capture_output=True).returncode and branch != "main":
            self.git("branch", branch, start or self.base)
        self.git("symbolic-ref", "HEAD", f"refs/heads/{branch}")
        if branch != "main" or (self.repo / "m1.py").exists():
            self.git("reset", "-q", "--hard")
        for name, text in files.items():
            p = self.repo / name
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach")
        return head

    def order(self, n, *lines):
        (self.d / f"wo-0{n}.md").write_text("# Work Order\n\n## 1 Objective\nPart " + "abcdef"[n] + ".\n\n## 5 Verification\n" + "\n".join(lines) + "\n\n## 6 Stop conditions\n- x\n")

    def cfg(self, *args):
        return {"resolve": json.dumps({"config": self.config}), "targets": self.targets}.get(args[0], "")

    def execute(self, cmd, where=None, heavy=False, again=False):
        where = where or self.wt
        self.ran.append(("base " if where != self.wt else "") + cmd.replace(UNIT, "unittest"))
        r = subprocess.run(cmd, shell=True, cwd=where, capture_output=True, text=True)
        sick = self.sick.get(cmd.replace(UNIT, "unittest"))  # the answers it gives before the real one
        code, text = sick.pop(0) if sick else (r.returncode, r.stdout + r.stderr)
        return SimpleNamespace(code=code, text=text, id=f"r{len(self.ran)}", tree=f"TREE {sh('git', '-C', str(where), 'rev-parse', 'HEAD')} clean AT {where}")

    def go(self, kind="LAST", *extra, orders=(1,), base=None, branch="feat/x"):
        self.ran = []
        argv = [str(self.d), "--kind", kind, "--cfg", "cfg", "--repo", str(self.repo), "--worktree", str(self.wt), "--task-branch", branch,
                "--base", base or self.base, "--base-branch", "main", *[x for n in orders for x in ("--order", f"WO-0{n}=wo-{n}")], *extra]
        r = _inproc.run_main(ti.main, argv)
        self.assertIn(r.returncode, (0, 1, 3), r.stderr)
        return r.stdout

    def report(self):
        return (self.d / "integration.md").read_text()

    def names_run(self):
        return [t for c in self.ran for t in re.findall(r"\btest_m\d\b", c)]


class Affected(Bench):
    def test_five_dependent_tasks_run_no_whole_folder_and_a_lower_test_only_when_affected(self):
        """A stack of five: each task's --base is the head of the one below. Only task 4 touches a lower task's code."""
        below, seen = self.base, []
        for i in range(1, 6):
            self.task(f"T-{i}")
            change = {f"m{i}.py": "VALUE = 2\n", f"test_m{i}.py": TEST.format(m=f"m{i}", v=2)}
            if i == 4:
                change["m2.py"] = "VALUE = 2  # and more\n"
            self.git("branch", "-f", "wo-1", below)
            self.commit("wo-1", change)
            self.order(1, f"- `{UNIT} test_m{i}` passes.", f"- `{UNIT} discover` passes.")
            out = self.go(base=below, branch=f"feat/{i}")
            self.assertIn("RESULT: PASS", out)
            self.assertIn("NOTE: REFUSED: ", out)
            seen.append(sorted(self.names_run()))
            self.assertFalse([c for c in self.ran if ta.whole_run(c.replace("unittest", UNIT, 1), self.config)], self.ran)
            below = self.git("rev-parse", f"feat/{i}")
            self.git("worktree", "remove", "--force", str(self.wt))
        self.assertEqual(seen, [["test_m1"], ["test_m2"], ["test_m3"], ["test_m2", "test_m4"], ["test_m5"]])

    def test_only_what_is_new_since_the_last_green_commit(self):
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.go("WAVE")
        self.assertEqual(self.ran, ["unittest test_m1", "true"])
        self.commit("wo-2", {"m2.py": "VALUE = 1  # b\n"})
        self.go("LAST", orders=(1, 2))
        self.assertEqual(self.names_run(), ["test_m2"])
        self.go("LAST", orders=(1, 2))
        self.assertEqual(self.ran, [])  # the same commit was green
        self.assertIn("unittest test_m2`: exit 0", self.report())

    def test_a_fix_reruns_what_failed_and_what_it_affects(self):
        self.commit("wo-1", {"m1.py": "VALUE = 9\n", "m2.py": "VALUE = 1  # b\n"})
        out = self.go()
        self.assertIn("RESULT: FAIL", out)
        self.assertIn("RETURNED: WO-01 (test_m1.py)", out)
        self.assertIn("test_m1 (test_m1.T", self.report())
        self.commit("wo-1", {"m3.py": "VALUE = 1  # c\n", "m1.py": "VALUE = 1  # a\n"})
        self.assertIn("RESULT: PASS", self.go("FIX"))
        self.assertEqual(sorted(self.names_run()), ["test_m1", "test_m3"])

    def test_a_fix_that_removes_a_failing_test_file_ends_it(self):
        self.commit("wo-1", {"m1.py": "VALUE = 9\n", "m2.py": "VALUE = 9\n"})
        self.order(1, f"- `{UNIT} test_m1 test_m2` passes.")
        self.assertIn("RESULT: FAIL", self.go())
        self.commit("wo-1", {"m2.py": "VALUE = 1  # b\n", "test_m1.py": None, "test_renamed.py": TEST.format(m="m1", v=9)})
        for kind in ("FIX", "LAST"):
            out = self.go(kind)
            self.assertIn("RESULT: PASS", out)
            self.assertNotIn("FAILS ON BASE", out)
            self.assertNotIn("test_m1", " ".join(self.ran))
        self.assertIn("MISSING: test_m1.py (order)", out)

    def test_the_related_command_replaces_only_the_import_tests_of_its_files(self):
        self.base = self.commit("main", {"test_other.py": TEST.format(m="m1", v=1), "test_m1.py": None})
        self.commit("wo-1", {"m1.py": "VALUE = 9\n", "web/a.ts": ""})
        for related, says in (("cd web && : jest {files}", ["cd web && : jest a.ts", "unittest test_other"]), (": pytest {files}", [": pytest m1.py"]),
                              (": related {files}", [": related m1.py web/a.ts", "unittest test_other"])):
            self.config["commands"]["test_related"] = related
            (self.d / "integration.md").unlink(missing_ok=True)
            self.go()
            self.assertEqual([c for c in dict.fromkeys(self.ran) if c in says], says)
            self.assertEqual("unittest test_other" in self.ran, "unittest test_other" in says)
        self.config["commands"]["test_related"], self.sick[": pytest m1.py m2.py"] = ": pytest {files}", [(1, "x"), (1, "FAIL: t (t.T)")]
        self.commit("wo-1", {"m2.py": "VALUE = 1  # b\n", "test_other.py": None})
        (self.d / "integration.md").unlink()
        self.assertIn("RESULT: FAIL", self.go())
        self.commit("wo-1", {"m2.py": None, "test_m2.py": None})
        self.assertIn("RESULT: PASS", self.go("FIX"))
        self.assertIn(": pytest m1.py", self.ran)  # what was red, without the file the fix removed

    def test_a_test_file_of_another_name_counts_as_run(self):
        self.config["commands"]["test_one"], self.config["tests"] = ": {pattern}", {"always": ["flow.cy.txt"]}
        self.base = self.commit("main", {"flow.cy.txt": ""})
        self.commit("wo-1", {"tool.py": ""})
        self.assertIn("RESULT: PASS", self.go())
        self.assertIn(": flow.cy.txt", self.ran)

    def test_a_whole_folder_is_refused_wherever_it_is_asked_for(self):
        self.config["tests"] = {"always": ["sub/"], "when": [{"paths": ["m1.py"], "run": "test_m5.py"}]}
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n", "tool.py": "", "sub/data.txt": ""})
        self.order(1, f"- `{UNIT} discover` passes.")
        out = self.go("LAST", "--extra", f"{UNIT} discover -s .")
        self.assertEqual(self.names_run(), ["test_m1", "test_m5"])
        self.assertEqual(out.count("NOTE: REFUSED: "), 3, out)
        self.assertIn("NOTE: NO-TEST: tool.py", out)
        self.assertNotIn("discover", " ".join(self.ran))

    def test_a_last_wave_of_docs_keeps_a_code_report(self):
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.go("WAVE")
        self.commit("wo-2", {"notes.md": "x"})
        self.assertIn("BARS: AFFECTED", self.go("LAST", orders=(1, 2)))
        self.assertEqual(self.ran, ["true"])  # typecheck and lint, no test
        self.assertIn(f"TREE {self.git('rev-parse', 'feat/x')} clean", self.report())

    def test_a_slow_file_runs_whole_once_at_last(self):
        self.config["tests"] = {"slow": ["test_m1.py"]}
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.order(1, f"- SLOW `{UNIT} test_m1 -k m1` passes.")
        self.go("WAVE")
        self.assertEqual(self.ran, ["unittest test_m1 -k m1", "true"])
        self.go("LAST")
        self.assertIn("unittest test_m1", self.ran)


class HandOver(Bench):
    """What ended with the agent before. Each case returns the script's answer; only the last two need judgement."""

    def one(self, files=None, *extra, kind="LAST", orders=(1,)):
        self.commit("wo-1", files or {"m1.py": "VALUE = 1  # a\n"})
        return self.go(kind, *extra, orders=orders)

    def orders_apart(self):
        self.commit("wo-2", {"m2.py": "VALUE = 1  # b\n"})
        return self.one(orders=(1, 2))

    def an_order_without_a_command(self):
        self.order(1, "- run the tests")
        return self.one()

    def no_order_shows_test_one(self):
        self.order(1, "- LIVE AC-1: CLI x")
        return self.one()

    def a_fix_with_no_order(self):
        self.one()
        self.git("worktree", "remove", "--force", str(self.wt))
        self.commit("feat/x", {"m2.py": "VALUE = 1  # b\n"})
        return self.go("FIX", orders=())

    def a_red_test(self):
        return self.one({"m1.py": "VALUE = 9\n"})

    def a_red_lint(self):
        self.config["commands"]["lint"] = "! grep -n BAD m1.py /dev/null || { echo 'm1.py:1: error: BAD'; false; }"
        return self.one({"m1.py": "VALUE = 1  # BAD\n"})

    def red_on_the_base_too(self):
        self.base = self.commit("main", {"m1.py": "VALUE = 9\n"})
        return self.one({"m1.py": "VALUE = 9  # a\n"})

    def a_flaky_test(self):
        self.sick["unittest test_m1"] = [(1, "FAIL: test_m1 (test_m1.T)")]
        return self.one()

    def a_keep_out_path(self):
        self.config["worktree"] = {"link": ["node_modules"]}
        return self.one({"m1.py": "VALUE = 1  # a\n", "node_modules/x.js": "1"})

    def an_advisory_target(self):
        self.targets = f"e2e\t{UNIT} test_m3"
        self.config["targets"] = [{"name": "e2e", "command": "e2e", "advisory": True}]
        return self.one()

    def a_scoped_typecheck(self):
        self.config["commands"]["typecheck_scoped"] = "test -d {package}"
        return self.one()

    def a_test_only_ci_runs(self):
        self.order(1, "- `no-such-runner test_m1.py` passes.")
        return self.one()

    def a_conflict(self):
        self.commit("wo-2", {"m1.py": "VALUE = 3\n"})
        return self.one({"m1.py": "VALUE = 2\n"}, orders=(1, 2))

    def a_red_test_of_two_orders(self):
        self.commit("wo-2", {"m1.py": "VALUE = 1\nB = 1\nC = 1\nVALUE = 9\n"})
        self.git("branch", "-f", "wo-1", "wo-2")
        return self.one({"m1.py": "VALUE = 1\nB = 1\nC = 2\nVALUE = 9\n"}, orders=(2, 1))

    CASES = ("orders_apart", "an_order_without_a_command", "no_order_shows_test_one", "a_fix_with_no_order", "a_red_test", "a_red_lint",
             "red_on_the_base_too", "a_flaky_test", "a_keep_out_path", "an_advisory_target", "a_scoped_typecheck", "a_test_only_ci_runs",
             "a_conflict", "a_red_test_of_two_orders")

    def test_four_of_five_cases_end_without_the_agent(self):
        got, plain = {}, self.config
        for name in self.CASES:
            self.new_repo()
            self.config, self.sick, self.targets = json.loads(json.dumps(plain)), {}, ""
            got[name] = getattr(self, name)()
        agent = [n for n, out in got.items() if "INTEGRATE: AGENT" in out]
        self.assertEqual(agent, ["a_conflict", "a_red_test_of_two_orders"], json.dumps(got, indent=1))
        self.assertGreaterEqual(1 - len(agent) / len(got), 0.8)
        for name, says in {"a_red_test": "RETURNED: WO-01 (test_m1.py)", "a_red_lint": "RETURNED: WO-01 (", "a_flaky_test": "NOTE: FLAKY: test_m1.py",
                           "red_on_the_base_too": "NOTE: FAILS ON BASE: test_m1.py", "a_test_only_ci_runs": "NOTE: NOT RUN: ",
                           "an_order_without_a_command": "NOTE: NOT RUN: ", "a_conflict": "conflict merging WO-02 in m1.py",
                           "a_red_test_of_two_orders": "more than one order may own it: test_m1.py"}.items():
            self.assertIn(says, got[name], name)
        for name in ("a_flaky_test", "red_on_the_base_too", "orders_apart", "a_fix_with_no_order", "a_keep_out_path"):
            self.assertIn("RESULT: PASS", got[name], name)

    def test_a_missing_test_runner_is_no_pass(self):
        self.config["commands"]["test_one"] = "no-such-runner {pattern}"
        self.assertIn("INTEGRATE: AGENT | cannot start, and no other test ran", self.one({"m1.py": "VALUE = 9\n"}))

    def test_a_leftover_folder_never_moves_the_checkout_around_it(self):
        """In a folder without a .git file, git finds the repo that holds it."""
        self.wt = self.repo / ".tempo" / "worktrees" / "T-1-int"
        (self.wt.parent / "T-1-base" / "build").mkdir(parents=True)
        self.commit("wo-1", {"m1.py": "VALUE = 9\n"})
        self.git("checkout", "-q", "main")
        self.assertIn("RETURNED: WO-01 (test_m1.py)", self.go())
        self.git("worktree", "remove", "--force", str(self.wt))
        (self.wt / "build").mkdir(parents=True)
        self.assertIn("is a folder, not a worktree", self.go())
        self.assertEqual(self.git("symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(sorted(p.name for p in self.wt.parent.iterdir()), ["T-1-base", "T-1-int"])

    def test_a_base_run_that_names_no_failure_hides_nothing(self):
        for _ in (1, 2):  # and no later task trusts it
            self.sick["unittest test_m1"] = [(1, "FAIL: test_m1 (test_m1.T)"), (1, "FAIL: test_m1 (test_m1.T)"), (1, "cannot open generated client")]
            self.assertIn("the base log names no failure", self.one({"m1.py": f"VALUE = 9  # {_}\n"}))

    def test_a_test_name_with_double_braces_can_be_reported(self):
        self.sick["unittest test_m1"] = [(1, "x"), (1, "  ● Button › renders {{value}}")]
        self.assertIn("RESULT: FAIL", self.one())
        self.assertIn("renders { {value} }", self.report())

    def test_the_integrators_ruling_finishes_the_script(self):
        self.assertIn("AGENT", self.a_red_test_of_two_orders())
        self.assertIn("RETURNED: WO-02 (test_m1.py)", self.go("LAST", "--place", "test_m1.py=WO-02", orders=(2, 1)))

    def test_after_a_rebase_the_scope_names_the_owner_and_an_old_branch_is_refused(self):
        self.one()
        old, self.base = self.base, self.commit("main", {"other.py": ""})
        self.assertIn("cut before a rebase", self.go("FIX"))
        self.git("worktree", "remove", "--force", str(self.wt))
        self.git("branch", "-f", "feat/x", self.commit("rebased", {"m1.py": "VALUE = 9\n"}, self.base))
        for n in (1, 2):
            (self.d / f"wo-0{n}.md").write_text(f"# Work Order\n\n## 3 Scope\n- IN: `m{n}.py`, `test_m{n}.py`\n- OUT: `m1.py`\n")
        self.assertIn("RETURNED: WO-01 (test_m1.py)", self.go("FIX", "--fix-path", "m1.py", orders=()))
        self.assertNotEqual(old, self.base)

    def test_a_dirty_worktree_is_left_alone(self):
        self.one()
        (self.wt / "m1.py").write_text("someone's edit")
        self.assertIn("uncommitted changes", self.go())
        self.assertEqual((self.wt / "m1.py").read_text(), "someone's edit")

    def test_a_report_names_the_head_it_printed_with_code_and_without(self):
        printed = re.compile(r"RESULT: PASS  HEAD: ([0-9a-f]{40})")
        self.one()
        self.commit("wo-1", {"m1.py": "VALUE = 2\n", "test_m1.py": TEST.format(m="m1", v=2)})
        head = printed.search(self.go("FIX")).group(1)
        self.assertIn(f"- Base: main at {self.base}\n- Head: {head}\n", self.report())
        self.commit("wo-1", {"notes.md": "x"})
        head = printed.search(self.go("FIX")).group(1)
        self.assertEqual(self.ran, [])
        self.assertIn(f"\n- Head: {head}\n", (self.d / "integration-docs-1.md").read_text())

    def test_no_code_runs_nothing_and_keeps_the_code_report(self):
        self.one()
        before = self.report()
        self.commit("wo-1", {"notes.md": "x"})
        self.assertIn("integration-docs-1.md", self.go("FIX"))
        self.assertEqual((self.ran, self.report()), ([], before))


class Rebase(Bench):
    """#356: a clean rebase needs no agent, and after it only what both sides changed is tested again."""

    def onto(self, new, *extra, orders=()):
        out = self.go("REBASE", "--onto", new, *extra, orders=orders)
        if "REBASE: DONE" in out:
            self.base = self.git("rev-parse", new)
        return out

    def test_only_files_both_sides_changed_are_tested_again(self):
        self.base = self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 1\n"})
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n\n\n\n\nA = 1\n", "m2.py": "VALUE = 1  # a\n"})
        self.assertIn("RESULT: PASS", self.go())
        was = self.git("rev-parse", "feat/x")
        out = self.onto(self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 2\n", "m3.py": "VALUE = 1  # b\n", "notes.md": "x"}))
        self.assertIn(f"FROM: {was}", out)
        self.assertEqual([x for x in out.splitlines() if x.startswith("BOTH")], ["BOTH: m1.py"])  # git merged it without a word
        self.assertEqual(self.ran, ["true"])
        self.commit("wo-2", {"m4.py": "VALUE = 1  # c\n"}, self.git("rev-parse", "feat/x"))
        self.assertIn("RESULT: PASS", self.go("LAST", orders=(2,)))
        self.assertEqual(sorted(self.names_run()), ["test_m1", "test_m4"])
        out = self.onto(self.commit("main", {"m5.py": "VALUE = 1  # d\n"}))
        self.assertIn("BOTH: NIL", out)

    def test_a_rebase_run_again_still_names_what_to_retest(self):
        self.base = self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 1\n"})
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n\n\n\n\nA = 1\n"})
        self.go()
        was, old = self.git("rev-parse", "feat/x"), self.base
        new = self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 2\n"})
        first = self.onto(new)
        self.assertEqual(self.onto(new), first)
        self.base = old
        self.assertEqual(self.onto(new), first)
        (self.d / "base-moves.jsonl").unlink()  # the integrator moved it, and the session died before `moved`
        again = self.onto(new)
        self.assertIn(f"FROM: {was}", again)
        self.assertIn("BOTH: m1.py", again)
        self.assertIn("NOTE: RESOLVED BY HAND in a move not retested yet, so review: m1.py", again)
        self.assertIn("RESULT: PASS", self.go("FIX", orders=()))
        self.assertEqual(self.names_run(), ["test_m1"])
        self.assertIn("BOTH: NIL", self.onto(new))

    def test_a_conflict_resolved_by_hand_is_named_again_after_a_crash(self):
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.go()
        was = self.git("rev-parse", "feat/x")
        new = self.commit("main", {"m2.py": "VALUE = 1  # b\n"})
        head = re.search(r"HEAD: (\w+)", self.onto(new)).group(1)
        for _ in (1, 2):
            r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_base.py"), "moved", "--task", str(self.d), "--repo", str(self.repo),
                                "--from", was, "--to", head, "--base", new, "--resolved", "m1.py"], capture_output=True, text=True)
            self.assertEqual(r.stdout, "BOTH: m1.py\n", r.stderr)
        self.assertEqual(len((self.d / "base-moves.jsonl").read_text().splitlines()), 2)
        out = self.onto(new)
        self.assertIn("NOTE: RESOLVED BY HAND in a move not retested yet, so review: m1.py", out)
        self.assertIn("RESULT: PASS", self.go("FIX", orders=()))
        self.assertNotIn("RESOLVED BY HAND", self.onto(new))

    def test_an_unrecorded_move_is_found_when_the_base_moved_on_since(self):
        self.base = self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 1\n"})
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n\n\n\n\nA = 1\n"})
        self.go()
        old = self.base
        self.onto(self.commit("main", {"m1.py": "VALUE = 1\n\n\n\n\nA = 2\n"}))
        (self.d / "base-moves.jsonl").unlink()  # the session died before the move was written down
        self.base = old
        out = self.onto(self.commit("main", {"m5.py": "VALUE = 1  # b\n"}))
        self.assertIn("BOTH: m1.py", out)
        self.assertIn("NOTE: RESOLVED BY HAND in a move not retested yet, so review: m1.py", out)
        self.assertIn("RESULT: PASS", self.go("FIX", orders=()))
        self.assertEqual(self.names_run(), ["test_m1"])

    def test_work_that_came_into_an_order_meanwhile_is_kept(self):
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.go()
        for n in (2, 3):
            self.commit(f"wo-{n}", {f"m{n}.py": "VALUE = 1  # b\n"}, self.git("rev-parse", "feat/x"))
            self.git("worktree", "add", "-q", str(self.tmp / f"wo{n}"), f"wo-{n}")
        tips = [self.git("rev-parse", b) for b in ("feat/x", "wo-2", "wo-3")]
        edited = self.tmp / "wo3" / "m3.py"
        self.config["commands"]["typecheck"] = f"echo 'VALUE = 5' > {shlex.quote(edited.as_posix())}"  # while the check runs
        out = self.onto(self.commit("main", {"m5.py": "VALUE = 1  # c\n"}), orders=(2, 3))
        self.assertIn("REBASE: AGENT | " + str(edited.parent) + " has uncommitted changes", out)
        self.assertEqual(edited.read_text(), "VALUE = 5\n")
        self.assertEqual([self.git("rev-parse", b) for b in ("feat/x", "wo-2", "wo-3")], tips)

    def test_orders_move_too_and_a_chain_stays_a_chain(self):
        one = self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.commit("wo-2", {"m2.py": "VALUE = 1  # b\n"}, one)
        self.git("worktree", "add", "-q", str(self.tmp / "wo1"), "wo-1")
        out = self.onto(self.commit("main", {"m5.py": "VALUE = 1  # d\n"}), orders=(1, 2))
        self.assertIn("REBASE: DONE", out)
        self.assertEqual(self.git("rev-list", "--count", f"{self.base}..wo-2"), "2")
        self.assertEqual(self.git("rev-parse", "wo-2~1"), self.git("rev-parse", "wo-1"))
        self.assertIn("RESULT: PASS", self.go(orders=(1, 2)))
        self.assertEqual(self.names_run(), ["test_m1", "test_m2"])

    def test_a_conflict_or_a_red_typecheck_puts_every_branch_back(self):
        self.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        self.go()
        self.commit("wo-2", {"m2.py": "VALUE = 1  # b\n"}, self.git("rev-parse", "feat/x"))
        tips = [self.git("rev-parse", b) for b in ("feat/x", "wo-2")]
        new = self.commit("main", {"m2.py": "VALUE = 1  # c\n", "BAD": ""})
        out = self.onto(new, orders=(2,))
        self.assertIn("REBASE: AGENT | conflict in m2.py on wo-2", out)
        self.assertIn(f"OLD-BASE: {self.base}  BASE: {new}", out)
        self.config["commands"]["typecheck"] = "if [ -f BAD ] && grep -q '# a' m1.py; then echo 'm1.py:1: error: x'; false; fi"
        self.assertIn("REBASE: SKIPPED (", self.onto(new))
        self.assertEqual([self.git("rev-parse", b) for b in ("feat/x", "wo-2")], tips)
        self.assertEqual(sh("git", "-C", str(self.wt), "symbolic-ref", "--short", "HEAD"), "feat/x")
        self.assertEqual(sh("git", "-C", str(self.wt), "status", "--porcelain"), "")
        self.assertFalse((self.d / "base-moves.jsonl").exists())

    def test_a_branch_below_that_was_rewritten_gives_none_of_its_commits(self):
        low = self.commit("low", {"m1.py": "VALUE = 1  # low\n"})
        self.commit("feat/x", {"m2.py": "VALUE = 1  # up\n"}, low)
        self.git("branch", "-f", "low", self.base)
        new = self.commit("low", {"m1.py": "VALUE = 1  # amended\n"})
        self.base = low
        self.assertIn("BOTH: NIL", self.onto(new))
        self.assertEqual(self.git("rev-list", "--count", f"{new}..feat/x"), "1")


class Real(unittest.TestCase):
    def test_end_to_end_with_the_real_config_and_runner(self):
        b = Bench()
        b.tmp = Path(tempfile.mkdtemp(prefix="tempo-integrate-")).resolve()
        self.addCleanup(shutil.rmtree, b.tmp, True)
        state_seed.use(self, b.tmp / "cache")
        with mock.patch.dict(os.environ, IDS):
            b.new_repo()
            (b.repo / ".tempo/config.yaml").write_text(f"version: 1\ncommands:\n  test_one: '{UNIT} {{pattern}}'\n  typecheck: 'true'\n")
            b.commit("wo-1", {"m1.py": "VALUE = 9\n"})
        env = {k: v for k, v in os.environ.items() if not k.startswith("TEMPO_")}
        env.update(IDS, TEMPO_CACHE=str(b.tmp / "cache"), TEMPO_LOCK_DIR=str(b.tmp / "locks"), TEMPO_HEAVY_MAX_LOAD="0")
        cfg = SCRIPTS.parents[1] / "config" / "scripts" / "tempo_config.py"
        integrate = lambda kind: subprocess.run([sys.executable, str(SCRIPTS / "tempo_integrate.py"), str(b.d), "--kind", kind, "--cfg", f"{shlex.quote(sys.executable)} {shlex.quote(str(cfg))}",
                            "--repo", str(b.repo), "--worktree", str(b.wt), "--task-branch", "feat/x", "--base", b.base, "--base-branch", "main",
                            "--order", "WO-01=wo-1"], capture_output=True, text=True, env=env, cwd=b.repo)
        r = integrate("LAST")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("RETURNED: WO-01 (test_m1.py)", r.stdout)
        # the builder fixes it and runs the test on that commit: the integrate of the same commit does not (#357)
        with mock.patch.dict(os.environ, IDS):
            b.commit("wo-1", {"m1.py": "VALUE = 1  # a\n"})
        built = b.tmp / "T-1-wo-01"
        b.git("worktree", "add", "-q", str(built), "wo-1")
        subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), "--task", str(b.d), "--in", str(built), "--", f"{UNIT} test_m1"], env=env, check=True, capture_output=True)
        r = integrate("FIX")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex((b.d / "integration.md").read_text(), rf"test_m1`: exit 0, run \S+, TREE \w+ clean AT {re.escape(built.as_posix())}")
        self.assertFalse(b.wt.with_name(f"{b.repo.name}-T-1-base").exists())


class Parts(unittest.TestCase):
    def test_check_output_is_compared_by_count_and_file(self):
        base = "/r/a.ts\n  1:2  error  Unexpected any\n\n✖ 1 problem (1 error, 0 warnings)\nb.ts:1:1 - error TS1: x\nb.ts:9:1 - error TS1: x\nFound 2 errors in 2 files.\n"
        fewer = "/r/a.ts\n  4:2  error  Unexpected any\n\n✖ 1 problem (1 error, 0 warnings)\nb.ts:7:1 - error TS1: x\nFound 1 error in 1 file.\n"
        read = lambda text: tempo_baseline.problems(text, "/r")
        self.assertEqual(read(fewer) - read(base), set())
        self.assertEqual(read(base + "/r/new.ts\n  1:2  error  Unexpected any\n") - read(base), {"/new.ts: #:# error Unexpected any"})
        self.assertEqual(read(base + "b.ts:3:1 - error TS1: x\n") - read(base), {"b.ts:#:# - error TS1: x (3)"})
        for was, now in (("error: could not compile `a` (lib) due to 2 previous errors; 1 warning emitted", "error: could not compile `a` (lib) due to 1 previous error"),
                         ("BUILD FAILED in 1m 12s", "BUILD FAILED in 45s")):
            self.assertEqual(read(now), read(was))

    def test_covers(self):
        self.assertTrue(ti.covers(["lint"], ['export A="1"; lint'], {"a"}))
        self.assertTrue(ti.covers([None, "cd {package} && lint"], ["cd a && lint", "cd . && lint"], {"a", ""}))
        self.assertFalse(ti.covers([None, "cd {package} && lint"], ["cd a && lint"], {"a", "b"}))

    def test_aim(self):
        packages = {"app", "svc"}
        for template, tests, want in (
                ("cd {package} && flutter test {tests}", ["app/test/a_test.dart", "app/test/b_test.dart"], "cd app && flutter test test/a_test.dart test/b_test.dart"),
                ("cd app && npx jest {pattern}", ["app/x.test.ts"], "cd app && npx jest x.test.ts"),
                ("cd app && npx jest {pattern}", ["svc/x.test.ts"], None),
                ("mvn -pl {module} test -Dtest={pattern}", ["svc/src/test/java/p/ATest.java"], "mvn -pl svc test -Dtest=ATest"),
                ("cd {package} && go test ./... -run {pattern}", ["svc/p/a_test.go"], "cd svc && go test ./... -run '^(TestA)$'")):
            self.assertEqual(ti.aim(template, tests, packages, lambda p: "func TestA(t *testing.T) {"), want)


if __name__ == "__main__":
    unittest.main()
