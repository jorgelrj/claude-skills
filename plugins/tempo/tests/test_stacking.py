"""Tests for tempo_base.py pick, below and link (#338, #356): where a task that needs unmerged work starts, how it moves when
that work moves, and which PRs go into one GitHub stack. Real git on a bare origin; what gh would say of each PR is stubbed.
"""
import json
import os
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
import tempo_base  # noqa: E402
import tempo_branches  # noqa: E402
import tempo_integrate  # noqa: E402
import tempo_state  # noqa: E402

IDS = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}
URL = "https://github.com/o/r/pull/"
CONFIG = {"git": {"base_branch": "main", "worktree_root": ".tempo/worktrees"}, "commands": {"typecheck": "true"}}


class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-stacking-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.prs, self.config = {}, json.loads(json.dumps(CONFIG))
        for p in (mock.patch.dict(os.environ, IDS), mock.patch.object(tempo_base, "config_of", lambda *a: self.config),
                  mock.patch.object(tempo_base.Below, "ask", lambda _, b: self.prs.get(b, {}))):
            p.start()
            self.addCleanup(p.stop)
        state_seed.use(self, self.tmp / "cache")
        self.repo, self.origin = self.tmp / "r", self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / ".git/info/exclude").write_text(".tempo/\n")
        self.git("remote", "add", "origin", str(self.origin))
        self.commit("main", "base", **{"shared.txt": "1\n2\n3\n4\n5\n", "CHANGELOG.md": "## Unreleased\n\n- old\n"})
        self.d = self.repo / ".tempo" / "T-1"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, branch, subject, start=None, push=True, **files):
        """One commit on the branch (cut from start), pushed. The checkout ends on no branch."""
        if start:
            self.git("checkout", "-q", "-b", branch, start)
        elif subprocess.run(["git", "-C", str(self.repo), "rev-parse", "-q", "--verify", "HEAD"], capture_output=True).returncode == 0:
            self.git("checkout", "-q", branch)
        for name, text in files.items():
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)
        head = self.git("rev-parse", "HEAD")
        if push:
            self.git("push", "-q", "-f", "origin", branch)
        self.git("checkout", "-q", "--detach")
        return head

    def open_pr(self, n, branch, base="main"):
        self.prs[branch] = {"number": n, "url": f"{URL}{n}", "state": "OPEN", "baseRefName": base}

    def squash(self, branch, into="main", delete=True):
        """What GitHub does on a squash merge."""
        head = self.git("rev-parse", branch)
        self.git("checkout", "-q", into)
        self.git("merge", "-q", "--squash", branch)
        self.git("commit", "-q", "-m", f"squash of {branch}")
        self.git("push", "-q", "origin", into)
        self.prs[branch].update(state="MERGED", headRefOid=head, mergeCommit={"oid": self.git("rev-parse", "HEAD")})
        self.git("checkout", "-q", "--detach")
        if delete:
            self.git("push", "-q", "origin", "--delete", branch)
        return self.prs[branch]["mergeCommit"]["oid"]

    def base(self, *argv, code=0):
        r = _inproc.run_main(tempo_base.main, [argv[0], "--repo", self.repo, "--cfg", "cfg", *argv[1:]], use_sys_argv=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.said = r.stdout
        return {k: v for k, _, v in (x.partition(": ") for x in r.stdout.splitlines())}

    def pick(self, *needs, code=0):
        return self.base("pick", "--needs", ",".join(needs), code=code)

    def init(self, picked, branch="feat/me", d=None):
        """The task's state, from the options `pick` printed."""
        r = _inproc.run_main(tempo_state.main, ["init", d or self.d, "--task", (d or self.d).name, "--flow", "FEATURE", "--title", "t",
                                                "--task-branch", branch, *shlex.split(picked["INIT"])])
        self.assertEqual(r.returncode, 0, r.stderr)

    def state(self):
        return tempo_state.read(self.d)

    def subjects(self, a, b):
        return self.git("log", "--reverse", "--format=%s", f"{a}..{b}").splitlines()


class Pick(Bench):
    def test_nothing_open_starts_on_the_base(self):
        self.commit("feat/a", "a1", "main", a="a")
        self.open_pr(1, "feat/a")
        self.squash("feat/a")
        got = self.pick("feat/a")
        self.assertEqual((got["HEAD"], got["INIT"].split()[:2]), (self.git("rev-parse", "origin/main"), ["--base-branch", "main"]))
        self.init(got)
        self.assertEqual(self.state()["below"] if "below" in self.state() else [], [])

    def test_one_open_pr_starts_on_its_branch_and_the_state_keeps_it(self):
        a = self.commit("feat/a", "a1", "main", a="a")
        self.open_pr(1, "feat/a")
        self.init(self.pick("feat/a"))
        st = self.state()
        self.assertEqual((st["base_branch"], st["pr_base"], st["base_commit"]), ("feat/a", "feat/a", a))
        self.assertEqual(st["below"], [{"branch": "feat/a", "head": a, "url": f"{URL}1"}])

    def test_several_in_one_stack_start_on_the_highest_even_when_the_lower_one_moved_on(self):
        self.commit("feat/a", "a1", "main", a="a")
        b = self.commit("feat/b", "b1", "feat/a", b="b")
        self.commit("feat/c", "c1", "feat/b", c="c")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b", "feat/a")
        self.open_pr(3, "feat/c", "feat/b")
        self.commit("feat/a", "a2", a="aa")  # b does not hold it yet
        got = self.pick("feat/a", "feat/b")
        self.assertEqual((got["HEAD"], "MERGED-IN" in got), (b, False))
        self.assertIn("--base-branch feat/b", got["INIT"])

    def test_separate_prs_start_on_the_first_with_the_others_merged_in(self):
        a = self.commit("feat/a", "a1", "main", a="a", **{"CHANGELOG.md": "## Unreleased\n\n- a\n- old\n"})
        b = self.commit("feat/b", "b1", "main", b="b", **{"CHANGELOG.md": "## Unreleased\n\n- b\n- old\n"})
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        got = self.pick("feat/a", "feat/b")
        self.assertIn("--base-branch feat/a", got["INIT"])
        for head in (a, b):
            self.git("merge-base", "--is-ancestor", head, got["HEAD"])
        self.assertEqual(self.git("show", f"{got['HEAD']}:CHANGELOG.md"), "## Unreleased\n\n- a\n- b\n- old")
        self.assertEqual(self.pick("feat/a", "feat/b")["HEAD"], got["HEAD"])  # a session that died before init finds it again
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)
        # nothing of the lower PRs is the task's own, and none of their branches may go
        self.init(got)
        self.assertEqual(tempo_branches.builds_on(self.repo, "feat/b"), "task T-1 builds on it")

    def test_a_merged_need_that_the_open_one_lacks_starts_on_the_base(self):
        self.commit("feat/a", "a1", "main", a="a")
        b = self.commit("feat/b", "b1", "main", b="b")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        merge = self.squash("feat/a")
        got = self.pick("feat/a", "feat/b")
        self.assertIn("--base-branch main", got["INIT"])
        for head in (merge, b):
            self.git("merge-base", "--is-ancestor", head, got["HEAD"])
        self.init(got)
        self.assertEqual(self.base("below", "--task", self.d), {"BELOW": "SAME"})
        self.commit("feat/b", "b2", b="bb")
        self.base("below", "--task", self.d)
        self.assertIn("PR-BASE: main", self.said)  # it still needs what only main holds

    def test_a_conflict_between_them_goes_to_an_agent_and_the_next_call_goes_on(self):
        self.commit("feat/a", "a1", "main", **{"shared.txt": "a\n"})
        self.commit("feat/b", "b1", "main", **{"shared.txt": "b\n"})
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        said = self.pick("feat/a", "feat/b", code=3)["BASE"]
        self.assertIn("AGENT feat/b conflicts in shared.txt", said)
        wt = said.partition("WORKTREE: ")[2]
        self.assertIn("AGENT", self.pick("feat/a", "feat/b", code=3)["BASE"])
        Path(wt, "shared.txt").write_text("a and b\n")
        subprocess.run(["git", "-C", wt, "commit", "-qam", "both"], check=True)
        self.assertEqual(self.git("show", f"{self.pick('feat/a', 'feat/b')['HEAD']}:shared.txt"), "a and b")

    def test_two_tasks_that_start_at_once_on_the_same_prs_do_not_share_a_worktree(self):
        self.commit("feat/a", "a1", "main", a="a", **{"shared.txt": "a\n"})
        self.commit("feat/b", "b1", "main", b="b")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        first, merge, inner = tempo_base.Below(self.repo, self.config), tempo_base.Below.merge, []

        def between(me, wt, *args):  # the second one runs from start to end while the first has its worktree
            if me is first:
                with mock.patch.object(tempo_base.os, "getpid", return_value=1):
                    inner.append(self.pick("feat/a", "feat/b")["HEAD"])
            return merge(me, wt, *args)
        with mock.patch.object(tempo_base.Below, "merge", between):
            onto, holds, *_ = first.settle(["feat/a", "feat/b"])
            self.assertEqual([first.start(onto, holds)], inner)
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)

    def test_a_conflict_is_resolved_by_each_task_in_its_own_worktree(self):
        self.commit("feat/a", "a1", "main", **{"shared.txt": "a\n"})
        self.commit("feat/b", "b1", "main", **{"shared.txt": "b\n"})
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        said = []
        for n, key in enumerate(("C", "D", "C"), 1):
            with mock.patch.dict(os.environ, {"TEMPO_FLEET": key}), mock.patch.object(tempo_base.os, "getpid", return_value=n):
                said.append(self.pick("feat/a", "feat/b", code=3)["BASE"])
        self.assertNotEqual(said[0], said[1])
        self.assertEqual(said[0], said[2])

    def test_a_lower_pr_that_changed_after_the_upper_was_cut_and_merged_keeps_the_line(self):
        self.commit("feat/a", "a1", "main", **{"shared.txt": "a\n"})
        b = self.commit("feat/b", "b1", "feat/a", b="b")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b", "feat/a")
        self.commit("feat/a", "a2", **{"shared.txt": "a2\n"})
        self.squash("feat/a")
        for base in ("feat/a", "main"):  # GitHub moved it to the base, or did not
            self.prs["feat/b"]["baseRefName"] = base
            got = self.pick("feat/a", "feat/b")
            self.assertEqual((got["HEAD"], got["INIT"].split()[1]), (b, "feat/b"))

    def test_two_prs_on_the_same_lower_one_are_no_line(self):
        self.commit("feat/x", "x1", "main", x="x")
        self.commit("feat/a", "a1", "feat/x", a="a")
        self.commit("feat/b", "b1", "feat/x", b="b")
        self.open_pr(1, "feat/x")
        self.open_pr(2, "feat/a", "feat/x")
        self.open_pr(3, "feat/b", "feat/x")
        self.squash("feat/x")
        self.prs["feat/a"]["baseRefName"] = self.prs["feat/b"]["baseRefName"] = "main"
        self.squash("feat/a")
        got = self.pick("feat/a", "feat/b")  # b shares x with a, and lacks a
        self.assertEqual(got["INIT"].split()[1], "main")
        self.assertEqual([self.git("show", f"{got['HEAD']}:{f}") for f in "ab"], ["a", "b"])

    def test_work_merged_into_another_final_branch_is_taken_from_there(self):
        self.config["pr"] = {"base": "release"}
        self.commit("release", "r1", "main", r="r")
        self.commit("feat/a", "a1", "main", a="a")
        self.open_pr(1, "feat/a", "release")
        self.init(self.pick("feat/a"))
        merge = self.squash("feat/a", "release")
        self.base("below", "--task", self.d)
        self.assertIn(f"ONTO: {merge}  PR-BASE: release", self.said)
        self.assertIn("SET: --base-branch release", self.said)

    def test_a_merge_the_fetched_base_does_not_hold_is_no_answer(self):
        self.commit("feat/a", "a1", "main", a="a")
        self.open_pr(1, "feat/a")
        self.init(self.pick("feat/a"))
        stray = self.commit("stray", "s1", "main", push=False, s="s")
        self.prs["feat/a"].update(state="MERGED", mergeCommit={"oid": stray})
        self.assertIn("does not hold its merge commit", self.base("below", "--task", self.d)["BELOW"])

        def ask(_, b):  # it merges while gh is asked: the base is fetched after that
            self.squash("feat/a")
            return self.prs[b]
        self.prs["feat/a"].update(state="OPEN")
        with mock.patch.object(tempo_base.Below, "ask", ask):
            self.base("below", "--task", self.d)
        self.assertIn(f"ONTO: {self.git('rev-parse', 'main')}  PR-BASE: main", self.said)

    def test_a_closed_pr_and_a_missing_branch_stop(self):
        self.commit("feat/a", "a1", "main", a="a")
        self.open_pr(1, "feat/a")
        self.prs["feat/a"]["state"] = "CLOSED"
        self.assertEqual(self.pick("feat/a", code=2)["BASE"], f"STOP feat/a its PR {URL}1 was closed without a merge")
        self.assertIn("no branch feat/z", self.pick("feat/z", code=2)["BASE"])


class Moves(Bench):
    def upper(self):
        """The task on feat/a's head, with two commits of its own."""
        self.commit("feat/a", "a1", "main", **{"a": "a\n", "shared.txt": "A\n2\n3\n4\n5\n"})
        self.commit("feat/a", "a2", **{"a": "aa\n"})
        self.open_pr(1, "feat/a")
        self.init(self.pick("feat/a"))
        self.commit("feat/me", "m1", "feat/a", push=False, me="1\n")
        return self.commit("feat/me", "m2", push=False, **{"shared.txt": "A\n2\n3\n4\nM\n"})

    def move(self):
        """What the orchestrator does with a `below` that says MOVED."""
        got = self.base("below", "--task", self.d)
        onto = got["ONTO"].split()[0]
        run = lambda _, cmd, where=None, heavy=False, again=False: SimpleNamespace(code=0, text="", id="r1", tree="")  # noqa: E731
        cfg = lambda _, *args: json.dumps({"config": self.config}) if args[0] == "resolve" else ""  # noqa: E731
        with mock.patch.object(tempo_integrate.Integrate, "cfg", cfg), mock.patch.object(tempo_integrate.Integrate, "execute", run):
            r = _inproc.run_main(tempo_integrate.main, [
                self.d, "--kind", "REBASE", "--onto", onto, "--cfg", "cfg", "--repo", self.repo, "--worktree", self.tmp / "int",
                "--task-branch", "feat/me", "--base", self.state()["base_commit"], "--base-branch", self.state()["base_branch"]])
        self.assertIn("REBASE: DONE", r.stdout, r.stderr)
        self.assertEqual(_inproc.run_main(tempo_state.main, ["set", self.d, *shlex.split(got["SET"])]).returncode, 0)
        return onto

    def test_a_squash_merge_of_the_lower_pr_while_the_upper_task_runs_loses_and_repeats_no_commit(self):
        self.upper()
        self.commit("feat/a", "a3", a="aaa\n")  # and the review of the lower PR added one
        self.squash("feat/a")
        self.assertEqual(self.move(), self.git("rev-parse", "origin/main"))
        self.assertEqual(self.subjects("main", "feat/me"), ["m1", "m2"])
        self.assertEqual(self.git("show", "feat/me:shared.txt"), "A\n2\n3\n4\nM")
        self.assertEqual(self.git("show", "feat/me:a"), "aaa")
        self.assertEqual(self.git("diff", "--name-only", "main", "feat/me").split(), ["me", "shared.txt"])
        st = self.state()
        self.assertEqual((st["base_branch"], st["pr_base"], st["below"]), ("main", None, []))
        self.assertEqual(self.base("below", "--task", self.d), {"BELOW": "NONE"})

    def stacked(self):
        """The task's PR on feat/a, pushed and linked, and then the lower one merges."""
        self.upper()
        self.git("push", "-q", "origin", "feat/me")
        self.open_pr(2, "feat/me", "feat/a")
        self.assertEqual(_inproc.run_main(tempo_state.main, ["set", self.d, "--pr", f"{URL}2", "--linked", "on"]).returncode, 0)
        self.squash("feat/a", delete=False)

    def github_rebases(self, **files):
        """What GitHub does with the rest of a stack after a merge below: the head is rewritten on the new base."""
        self.git("checkout", "-q", "-B", "gh", "feat/me")
        self.git("rebase", "-q", "--onto", "origin/main", self.state()["base_commit"], "gh")
        for name, text in files.items():
            (self.repo / name).write_text(text)
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "more")
        self.git("push", "-q", "-f", "origin", "gh:feat/me")
        head = self.git("rev-parse", "gh")
        self.git("checkout", "-q", "--detach")
        return head

    def test_a_pr_github_rebased_after_a_partial_merge_is_taken_over(self):
        self.stacked()
        head = self.github_rebases()
        got = self.base("below", "--task", self.d)
        self.assertEqual(got["BELOW"], f"REBASED feat/me to {head} by GitHub")
        self.assertNotIn("ONTO", got)
        self.assertEqual(_inproc.run_main(tempo_state.main, ["set", self.d, *shlex.split(got["SET"])]).returncode, 0)
        self.assertEqual((self.state()["base_commit"], self.state()["below"]), (self.git("rev-parse", "origin/main"), []))

    def test_a_branch_with_other_changes_on_github_is_not_taken_over(self):
        self.stacked()
        self.github_rebases(other="x\n")
        self.assertIn("ONTO", self.base("below", "--task", self.d))

    def test_an_unpushed_change_of_indentation_is_not_lost_to_a_rebase_by_github(self):
        self.stacked()
        self.commit("feat/me", "m3", push=False, me="  1\n")
        self.git("checkout", "-q", "--detach")
        self.git("checkout", "-q", "-B", "gh", "feat/me~1")
        self.git("rebase", "-q", "--onto", "origin/main", self.state()["base_commit"], "gh")
        self.git("push", "-q", "-f", "origin", "gh:feat/me")
        self.git("checkout", "-q", "--detach")
        self.assertIn("ONTO", self.base("below", "--task", self.d))

    def test_a_later_push_to_the_lower_pr_puts_the_ended_stack_out_of_line(self):
        self.upper()
        self.git("push", "-q", "origin", "feat/me")
        set_ = lambda d, **kw: tempo_state.change(d, lambda s: s.update(kw))  # noqa: E731
        low = self.d.with_name("T-0")
        self.init({"INIT": f"--base-branch main --base-commit {self.git('rev-parse', 'main')}"}, "feat/a", low)
        for d, n in ((low, 1), (self.d, 2)):
            self.assertEqual(_inproc.run_main(tempo_state.main, ["set", d, "--pr", f"{URL}{n}"]).returncode, 0)
            set_(d, status="DONE")
        set_(self.d, linked=True)
        look = lambda: [(b, u) for _, _, b, u in tempo_base.out_of_line([(str(d), tempo_state.read(d)) for d in (low, self.d)])]  # noqa: E731
        self.assertEqual(look(), [])
        self.commit("feat/a", "a3", a="aaa\n")
        self.assertEqual(look(), [("feat/a", f"{URL}1")])
        set_(low, status="RUNNING")  # still being changed: not judged yet
        self.assertEqual(look(), [])

    def test_a_lower_branch_that_was_rewritten_brings_none_of_its_old_commits(self):
        self.upper()
        self.assertEqual(self.base("below", "--task", self.d), {"BELOW": "SAME"})
        self.git("checkout", "-q", "feat/a")
        self.git("commit", "-q", "--amend", "-m", "a2 again")
        self.git("push", "-q", "-f", "origin", "feat/a")
        self.git("checkout", "-q", "--detach")
        self.move()
        self.assertEqual(self.subjects("main", "feat/me"), ["a1", "a2 again", "m1", "m2"])
        self.assertEqual(self.state()["base_branch"], "feat/a")
        self.assertEqual(self.base("below", "--task", self.d), {"BELOW": "SAME"})

    def test_separate_prs_merge_one_by_one(self):
        self.commit("feat/a", "a1", "main", a="a\n")
        self.commit("feat/b", "b1", "main", b="b\n")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        got = self.pick("feat/a", "feat/b")
        self.init(got)
        self.commit("feat/me", "m1", got["HEAD"], push=False, me="1\n")
        self.squash("feat/a")
        self.move()
        self.assertEqual(self.subjects(self.state()["base_commit"], "feat/me"), ["m1"])
        self.assertEqual(self.git("show", "feat/me:a") + self.git("show", "feat/me:b"), "ab")
        self.squash("feat/b")
        self.move()
        self.assertEqual(self.subjects("main", "feat/me"), ["m1"])

    def test_a_closed_pr_does_not_hide_that_another_one_merged(self):
        self.commit("feat/a", "a1", "main", a="a\n")
        b = self.commit("feat/b", "b1", "main", b="b\n")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b")
        got = self.pick("feat/a", "feat/b")
        self.init(got)
        self.commit("feat/me", "m1", got["HEAD"], push=False, me="1\n")
        self.squash("feat/a")
        self.prs["feat/b"]["state"] = "CLOSED"
        self.git("push", "-q", "origin", "--delete", "feat/b")
        self.move()
        self.assertIn(f"BELOW: CLOSED feat/b {URL}2", self.said)
        st = self.state()
        self.assertEqual((st["base_branch"], st["pr_base"], [x["head"] for x in st["below"]]), ("main", None, [b]))
        self.assertEqual(self.git("show", "feat/me:b"), "b")

    def test_a_closed_pr_below_leaves_the_task_where_it_is(self):
        self.upper()
        self.prs["feat/a"]["state"] = "CLOSED"
        self.assertEqual(self.base("below", "--task", self.d), {"BELOW": f"CLOSED feat/a {URL}1"})
        with mock.patch.object(tempo_base.Below, "ask", side_effect=tempo_base.Unknown("gh is away")):
            self.assertEqual(self.base("below", "--task", self.d), {"BELOW": "UNKNOWN gh is away"})


class Links(Bench):
    def setUp(self):
        super().setUp()
        self.commit("feat/a", "a1", "main", a="a")
        self.commit("feat/b", "b1", "feat/a", b="b")
        self.open_pr(1, "feat/a")
        self.open_pr(2, "feat/b", "feat/a")
        self.asked, self.answer, real = [], (0, "LINKED: stack 7  PRS: #1 #2 #3\n"), subprocess.run

        def run(argv, **kw):
            if str(argv[1]).endswith("tempo_stack.py"):
                self.asked.append(argv[argv.index("--prs") + 1])
                return SimpleNamespace(returncode=self.answer[0], stdout=self.answer[1], stderr="")
            return real(argv, **kw)
        p = mock.patch.object(tempo_base.subprocess, "run", run)
        p.start()
        self.addCleanup(p.stop)

    def link(self, *needs):
        self.init(self.pick(*needs))
        self.assertEqual(_inproc.run_main(tempo_state.main, ["set", self.d, "--pr", f"{URL}3"]).returncode, 0)
        return self.base("link", "--task", self.d)["LINK"]

    def test_the_whole_line_is_linked_bottom_to_top(self):
        self.assertEqual(self.link("feat/a", "feat/b"), "OK stack 7  PRS: #1 #2 #3")
        self.assertEqual(self.asked, [f"{URL}1,{URL}2,{URL}3"])
        self.assertIs(self.state()["linked"], True)

    def test_a_repo_that_cannot_link_and_per_node_delivery_keep_chained_prs(self):
        self.answer = (9, "STACK: OFF the repository o/r does not offer stacked pull requests\n")
        self.assertIn("NO | STACK: OFF", self.link("feat/b"))
        self.assertIs(self.state()["linked"], False)
        self.config["campaign"] = {"delivery": "per-node"}
        self.assertIn("NO | campaign.delivery is per-node", self.base("link", "--task", self.d)["LINK"])
        # the plan's own choice wins over the repo's
        state_seed.seed_record("campaign", "c", {"plan": {"delivery": "stack"}, "settings": {}, "nodes": {"N": {"task_dir": str(self.d)}}},
                               cache=self.tmp / "cache")
        self.assertIn("NO | STACK: OFF", self.base("link", "--task", self.d)["LINK"])
        self.assertEqual(len(self.asked), 2)

    def test_a_pr_built_on_separate_ones_is_not_linked_nor_is_one_on_top_of_it(self):
        self.commit("feat/x", "x1", "main", x="x")
        self.open_pr(4, "feat/x")
        self.assertIn(f"NO | it is built on separate PRs; merge {URL}2, {URL}4 first", self.link("feat/b", "feat/x"))
        self.git("push", "-q", "origin", f"{self.state()['base_commit']}:refs/heads/feat/me")
        self.open_pr(3, "feat/me", "feat/b")
        top = self.repo / ".tempo" / "T-2"
        self.init(self.pick("feat/me"), "feat/top", top)
        _inproc.run_main(tempo_state.main, ["set", top, "--pr", f"{URL}5"])
        self.assertIn(f"NO | {URL}3 below it is built on separate PRs", self.base("link", "--task", top)["LINK"])
        self.assertEqual(self.asked, [])


class Ask(unittest.TestCase):
    def test_the_open_pr_of_the_repos_own_branch_counts(self):
        found = [{"number": 9, "url": "u9", "state": "OPEN", "isCrossRepository": True}, {"number": 3, "url": "u3", "state": "MERGED"},
                 {"number": 5, "url": "u5", "state": "CLOSED"}]
        below = tempo_base.Below.__new__(tempo_base.Below)
        below.repo, below.offline, below.timeout, below.prs = ".", False, 5, {}
        with mock.patch("tempo_os.which", return_value="gh"), mock.patch.object(tempo_base.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(found), stderr="")
            self.assertEqual(below.ask("feat/a")["url"], "u5")
            found[1]["state"] = "OPEN"
            run.return_value.stdout = json.dumps(found)
            self.assertEqual(below.ask("feat/a")["url"], "u3")
            run.return_value = SimpleNamespace(returncode=1, stdout="", stderr="HTTP 502")
            self.assertRaises(tempo_base.Unknown, below.ask, "feat/a")


if __name__ == "__main__":
    unittest.main()
