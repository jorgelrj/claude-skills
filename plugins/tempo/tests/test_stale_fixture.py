"""The stale fixture builds the fake machine every stale-task check runs on."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SCRIPTS))
import stale_fixture  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402
import state_seed  # noqa: E402

IDS = ["T-wait", "T-run", "T-done", "T-aborted", "T-merged", "T-closed", "T-old", "T-open", "T-local", "T-dirty",
       "T-live", "T-ws", "T-ws-api", "7", "7-2", "T-new", "T-start", "T-docs"]


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


def state(fx, tid):
    return tempo_state.read(fx["tasks"][tid])


def days_old(path):
    return (time.time() - Path(path).stat().st_mtime) / 86400


class FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp()).resolve()
        cls.fx = stale_fixture.build(cls.root)
        patch = state_seed._in(cls.fx["cache"])  # this process reads the fixture's store
        patch.__enter__()
        cls.addClassCleanup(patch.__exit__, None, None, None)

    @classmethod
    def tearDownClass(cls):
        stale_fixture.stop(cls.root)
        subprocess.run(["rm", "-rf", str(cls.root)])

    def test_builds_every_task(self):
        fx, repo = self.fx, self.fx["repo"]
        self.assertEqual(repo, self.root / "repo")
        self.assertEqual(sorted(fx["tasks"]), sorted(IDS))
        facts = {"T-wait": ("WAITING-ON-JORGE", "SPEC"), "T-run": ("RUNNING", "BUILD"), "T-done": ("DONE", "DONE"),
                 "T-aborted": ("ABORTED", "BUILD"), "T-merged": ("WAITING-ON-JORGE", "CI-WAIT"),
                 "T-closed": ("ABORTED", "REVIEW"), "T-old": ("FAILED", "BUILD"), "T-open": ("ABORTED", "CI-WAIT"),
                 "T-local": ("ABORTED", "BUILD"), "T-dirty": ("ABORTED", "BUILD"), "T-live": ("RUNNING", "BUILD"),
                 "T-ws": ("WAITING-ON-JORGE", "REPOS"), "T-ws-api": ("RUNNING", "BUILD"), "7": ("ABORTED", "BUILD"),
                 "7-2": ("WAITING-ON-JORGE", "SPEC"), "T-new": ("WAITING-ON-JORGE", "SPEC"),
                 "T-start": ("RUNNING", "BUILD"), "T-docs": ("ABORTED", "CI-WAIT")}
        base = fx["base_commit"]
        for tid, (status, stage) in facts.items():
            s = state(fx, tid)
            self.assertEqual((s["status"], s["stage"]), (status, stage), tid)
            self.assertEqual((s["base_branch"], s["base_commit"]), ("main", base), tid)
            self.assertEqual(fx["tasks"][tid], repo / ".tempo" / tid)
            self.assertTrue((fx["tasks"][tid] / ".task").is_file(), tid)
        # PRs: in pr and prs[]
        for tid, n, st in (("T-merged", 11, "MERGED"), ("T-closed", 12, "CLOSED"), ("T-open", 13, "OPEN"),
                           ("T-live", 14, "MERGED"), ("T-docs", 15, "MERGED")):
            s = state(fx, tid)
            url = f"https://github.com/fx/repo/pull/{n}"
            self.assertEqual(s["pr"], url, tid)
            self.assertEqual([e["url"] for e in s["prs"]], [url], tid)
        for tid in ("T-wait", "T-run", "T-done", "T-aborted", "T-old", "T-local", "T-dirty", "T-ws", "7", "7-2", "T-new", "T-start"):
            self.assertIsNone(state(fx, tid)["pr"], tid)
        # wait, claims
        w = state(fx, "T-wait")
        self.assertEqual((w["waiting"], w["wait_seq"]), ("esc-1.md", 1))
        self.assertTrue((fx["tasks"]["T-wait"] / "esc-1.md").is_file())
        self.assertEqual([(f["id"], f["status"]) for f in w["followups"]], [("F-1", "OPEN")])
        for tid in ("T-run", "T-start"):
            holders = [x["pid"] for x in tempo_state.sessions() if str(fx["tasks"][tid]) in x["dirs"]]
            self.assertEqual(len(holders), 1, tid)
            self.assertFalse(tempo_procs.alive(holders[0]), tid)
        # branches
        heads = set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split())
        remote = set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin").stdout.split())
        self.assertTrue({"main", "feat/t-merged", "feat/t-local", "feat/t-start", "tempo/T-dirty-wo-01"} <= heads)
        for gone in ("feat/t-closed", "feat/t-new"):
            self.assertNotIn(gone, heads)
            self.assertNotIn(f"origin/{gone}", remote)
        self.assertEqual(state(fx, "T-closed")["task_branch"], "feat/t-closed")
        self.assertEqual(state(fx, "T-new")["task_branch"], "feat/t-new")
        self.assertIn("origin/feat/t-merged", remote)
        self.assertNotIn("origin/feat/t-local", remote)
        self.assertEqual(git(repo, "rev-parse", "feat/t-start").stdout.strip(), base)
        self.assertEqual(git(repo, "rev-list", "--count", f"{base}..feat/t-local").stdout.strip(), "1")
        self.assertEqual(git(repo, "rev-list", "--count", f"{base}..feat/t-merged").stdout.strip(), "1")
        self.assertEqual(git(repo, "merge-base", "--is-ancestor", "feat/t-merged", "origin/main").returncode, 0)
        self.assertEqual(git(repo, "rev-list", "--merges", "--count", "origin/main").stdout.strip(), "1")
        self.assertEqual(git(repo, "rev-list", "--max-parents=0", "main").stdout.strip(), base)
        # worktrees
        wts = git(repo, "worktree", "list", "--porcelain").stdout
        mw, dw = repo / ".tempo" / "worktrees" / "T-merged", repo / ".tempo" / "worktrees" / "T-dirty"
        self.assertIn(f"worktree {mw}", wts)
        self.assertIn(f"worktree {dw}", wts)
        self.assertEqual(git(mw, "status", "--porcelain").stdout, "")
        self.assertEqual(len(git(dw, "status", "--porcelain").stdout.splitlines()), 1)
        self.assertEqual(git(dw, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "tempo/T-dirty-wo-01")
        # config, ignore
        cfg = (repo / ".tempo" / "config.yaml").read_text()
        self.assertIn("type: github", cfg)
        self.assertIn("(?:#|/issues/)(\\\\d+)", cfg)
        self.assertEqual(git(repo, "show", f"{base}:.gitignore").stdout.split(), [".tempo/"])
        # children
        ws = state(fx, "T-ws")
        self.assertEqual(ws["children"]["api"]["folder"], str(fx["tasks"]["T-ws-api"]))
        self.assertEqual(state(fx, "T-ws-api")["parent"], str(fx["tasks"]["T-ws"]))
        # ages
        for tid in ("T-old", "T-open", "T-local", "T-dirty", "T-ws-api"):
            for f in fx["tasks"][tid].rglob("*"):
                if f.is_file():
                    self.assertGreater(days_old(f), 19.9, f)
            self.assertIn(state(fx, tid)["started"][:4], ("2025", "2026", "2027"))
        for tid in ("T-wait", "T-merged", "T-closed", "T-live", "T-ws", "7", "7-2", "T-new", "T-start", "T-docs", "T-run"):
            self.assertLess((time.time() - tempo_state.touched(fx["tasks"][tid])) / 86400, 1, tid)
        for tid in ("T-old", "T-open", "T-local", "T-dirty", "T-ws-api"):
            self.assertGreater((time.time() - tempo_state.touched(fx["tasks"][tid], procs=True)) / 86400, 19.9, tid)
        self.assertLess(state(fx, "7")["started"], state(fx, "7-2")["started"])
        # staged doc
        d = fx["tasks"]["T-docs"]
        self.assertTrue((d / "docs" / "new" / "guide.md").is_file())
        self.assertFalse((d / "docs" / "applied.json").exists())
        # the store's tasks, the gone one among them until it is pruned
        self.assertEqual(sorted(p.name for p in tempo_state.folders()), sorted(IDS))
        self.assertEqual(fx["gone"], self.root / "gone" / ".tempo" / "T-1")
        self.assertFalse((self.root / "gone").exists())
        self.assertEqual(tempo_state.prune(write=False), [fx["gone"]])
        # live stub
        pid = fx["live_pid"]
        self.assertTrue(tempo_procs.alive(pid))
        self.assertTrue(tempo_procs.is_claude(pid, tempo_procs.snapshot()))
        self.assertEqual(int((self.root / "live.pid").read_text()), pid)
        self.assertEqual([x["dirs"] for x in tempo_state.sessions() if x["pid"] == pid], [[str(fx["tasks"]["T-live"])]])
        self.assertFalse((self.root / "bin" / "claude").exists())
        self.assertEqual(fx["env"], {"TEMPO_CACHE": str(self.root / "cache"),
                                     "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}", "TEMPO_NOTIFY": "0"})
        self.assertEqual(fx["cache"], self.root / "cache")

    def test_cli_prints_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Path(tmp).resolve() / "fx"
            self.addCleanup(stale_fixture.stop, fx)
            r = subprocess.run([sys.executable, str(HERE / "stale_fixture.py"), str(fx)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.splitlines(), [f"export TEMPO_CACHE={fx}/cache", f"export PATH={fx}/bin:$PATH",
                                                     "export TEMPO_NOTIFY=0"])
            pid = int((fx / "live.pid").read_text())
            self.assertTrue(tempo_procs.alive(pid))
            stale_fixture.stop(fx)
            for _ in range(50):
                if not tempo_procs.alive(pid):
                    break
                time.sleep(0.1)
            self.assertFalse(tempo_procs.alive(pid))

    def gh(self, *a, fail=False):
        env = {**os.environ, "PATH": self.fx["env"]["PATH"]}
        if fail:
            env["GH_STUB_FAIL"] = "1"
        return subprocess.run(["gh", *a], capture_output=True, text=True, env=env)

    def test_gh_stub_answers_and_fails(self):
        r = self.gh("pr", "view", "11", "--json", "state,url")
        self.assertEqual(json.loads(r.stdout), {"state": "MERGED", "url": "https://github.com/fx/repo/pull/11"})
        r = self.gh("pr", "view", "https://github.com/fx/repo/pull/13", "--json", "state")
        self.assertEqual(json.loads(r.stdout), {"state": "OPEN"})
        self.assertEqual(json.loads(self.gh("pr", "view", "12", "--json", "state").stdout), {"state": "CLOSED"})
        r = self.gh("pr", "list", "--head", "feat/t-merged", "--state", "all", "--json", "url,state,headRefName")
        self.assertEqual(json.loads(r.stdout), [{"url": "https://github.com/fx/repo/pull/11", "state": "MERGED",
                                                 "headRefName": "feat/t-merged"}])
        self.assertEqual(json.loads(self.gh("pr", "list", "--head", "nope", "--state", "all", "--json", "url").stdout), [])
        self.assertEqual(json.loads(self.gh("pr", "checks", "13", "--json", "name,state,bucket,link,workflow").stdout), [])
        self.assertEqual(json.loads(self.gh("issue", "view", "7", "--json", "state").stdout), {"state": "CLOSED"})
        self.assertEqual(self.gh("pr", "view", "99", "--json", "state").returncode, 1)
        self.assertEqual(self.gh("issue", "view", "99", "--json", "state").returncode, 1)
        r = self.gh("pr", "view", "11", "--json", "state", fail=True)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.strip())
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.gh("issue", "view", "7", "--json", "state", fail=True).returncode, 1)
        # the callers' own readers accept the answers
        sys.path.insert(0, str(SCRIPTS))
        import tempo_ci
        old = os.environ["PATH"]
        os.environ["PATH"] = self.fx["env"]["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", old)
        got = tempo_ci.snapshot_one(str(self.fx["repo"]), 14)
        self.assertEqual((got["state"], got["error"]), ("MERGED", None))

    def test_the_fixture_config_loads_and_ticket_state_reads_it(self):
        cfg = Path(__file__).resolve().parents[1] / "skills" / "config" / "scripts" / "tempo_config.py"
        env = {**os.environ, **self.fx["env"]}
        run = lambda *a: subprocess.run(["uv", "run", "--quiet", str(cfg), *a, "--repo", str(self.fx["repo"])] if a[0] != "ticket-state"
                                        else ["uv", "run", "--quiet", str(cfg), "ticket-state", "--repo", str(self.fx["repo"]), a[1]],
                                        capture_output=True, text=True, env=env)
        r = run("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("ticket-state", "7-2")
        self.assertEqual((r.returncode, r.stdout), (0, "TICKET-STATE: 7 CLOSED CLOSED\n"), r.stderr)


if __name__ == "__main__":
    unittest.main()
