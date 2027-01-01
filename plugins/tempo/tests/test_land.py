"""Tests for tempo_land.py: what happens after a merge, with no session open (#354).

A real repo with a bare origin, a stub `gh` that answers from prs.json and the origin, and a fake config.

Run: python3 -m unittest discover -s <plugin>/tests -p test_land.py
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "orchestrator" / "scripts"))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_asks  # noqa: E402
import tempo_dash  # noqa: E402
import tempo_land as L  # noqa: E402
import tempo_notify_install  # noqa: E402
import tempo_state  # noqa: E402

GH = """#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
stub, a = pathlib.Path(os.environ["STUB"]), sys.argv[1:]
prs = json.loads((stub / "prs.json").read_text())
if a[:2] == ["pr", "view"]:
    found = next((p for p in prs if p["url"] == a[2]), None)
    print(json.dumps(found)) if found else sys.exit("could not resolve to a PullRequest")
elif a[:2] == ["pr", "list"]:
    key, name = ("--base", "baseRefName") if "--base" in a else ("--head", "headRefName")
    want = a[a.index("--state") + 1].upper()
    print(json.dumps([p for p in prs if p[name] == a[a.index(key) + 1] and want in ("ALL", p["state"])]))
elif a[0] == "api" and "/compare/" in a[1]:
    base, head = a[1].split("/compare/")[1].replace("%2F", "/").split("...")
    r = subprocess.run(["git", "-C", str(stub / "origin.git"), "merge-base", "--is-ancestor", head, base])
    print("behind" if r.returncode == 0 else "ahead")
elif a[0] == "api":
    print("main")
else:
    sys.exit("gh: unexpected " + " ".join(a))
"""
PR = "https://github.com/o/r/pull/"


@unittest.skipIf(os.name == "nt", "a shebang stub of gh")
class Land(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-land-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp / "cache")
        self.repo, self.origin = self.tmp / "repo", self.tmp / "origin.git"
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "gh").write_text(GH)
        (self.tmp / "bin" / "gh").chmod(0o755)
        env = mock.patch.dict(os.environ, {"STUB": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"})
        env.start(), self.addCleanup(env.stop)
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.commit("base")
        self.git(self.repo, "remote", "add", "origin", str(self.origin))
        self.git(self.repo, "push", "-q", "origin", "main")
        (self.repo / ".git" / "info" / "exclude").write_text(".tempo/\n")
        self.home = self.repo / ".tempo" / "docs"
        self.home.mkdir(parents=True)
        (self.home / "arch.md").write_text("# Arch\n\nold\n")
        self.prs, self.synced, self.tracker = [], [], "SYNC: OK"
        fake = mock.patch.object(L, "cfg", self.cfg)
        fake.start(), self.addCleanup(fake.stop)

    def git(self, cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name):
        (self.repo / f"{name}.txt").write_text(name)
        self.git(self.repo, "add", f"{name}.txt")
        self.git(self.repo, "commit", "-q", "-m", name)
        return self.git(self.repo, "rev-parse", "HEAD")

    def cfg(self, repo, *args):
        if args[0] == "resolve":
            return json.dumps({"config": {"git": {"base_branch": "main", "work_order_branch": "{branch}-wo-{nn}"}, "pr": {}}})
        if args[0] == "docs":
            return json.dumps({"home": ".tempo/docs", "home_local": True, "adr_abs": str(self.home / "adr"), "adr_areas": [],
                               "layers": [{"role": "repo", "home_abs": str(self.home), "active": True}]})
        if args[0] == "ticket":
            return "TICKET: AB-1\nTRACKER: jira\n"
        self.synced.append(args)
        return self.tracker + "\n"

    def task(self, name, branch, number, base="main", start="main", **more):
        """A task with one pushed commit, an open PR and a staged doc."""
        self.git(self.repo, "switch", "-q", "-c", branch, start)
        head = self.commit(name)
        self.git(self.repo, "push", "-q", "origin", branch)
        self.git(self.repo, "switch", "-q", "main")
        self.prs.append({"url": f"{PR}{number}", "state": "OPEN", "headRefName": branch, "headRefOid": head,
                         "baseRefName": base, "mergeCommit": None, "isCrossRepository": False})
        self.save()
        d = state_seed.seed_task(self.repo / ".tempo", name, {
            "task": name, "title": "AB-1 do it", "stage": "DONE", "status": "DONE", "flow": "FEATURE", "task_branch": branch, "base_branch": base,
            "prs": [{"url": f"{PR}{number}", "main": True, "state": "OPEN", "number": number}], 
            "log": [], "counters": {"review": 0, "review_limit": 2, "review_extensions": 0, "qa": 0, "qa_limit": 2, "reissue": 0},
            "agents": {}, "work_orders": {}, "children": {}, "followups": [], **more})
        for sub, text in (("base", "old"), ("new", "new")):
            (d / "docs" / sub).mkdir(parents=True)
            (d / "docs" / sub / "arch.md").write_text(f"# Arch\n\n{text}\n")
        return d

    def save(self):
        (self.tmp / "prs.json").write_text(json.dumps(self.prs))

    def merge(self, number, into):
        """Squash-merge the PR on the origin."""
        pr = next(p for p in self.prs if p["url"] == f"{PR}{number}")
        self.git(self.repo, "switch", "-q", "--detach", f"origin/{into}")
        self.git(self.repo, "merge", "-q", "--squash", pr["headRefName"])
        self.git(self.repo, "commit", "-q", "-m", f"merge {number}")
        self.git(self.repo, "push", "-q", "origin", f"HEAD:{into}")
        pr.update(state="MERGED", baseRefName=into, mergeCommit={"oid": self.git(self.repo, "rev-parse", "HEAD")})
        self.git(self.repo, "switch", "-q", "main")
        self.save()

    def run_land(self, *args):
        r = _inproc.run_main(L.main, ["run", *(args or ("--scheduled",))], cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def due_now(self, d):
        tempo_state.change(d, lambda s: s["landing"].update(next=0))

    def branches(self, where=None):
        return self.git(where or self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def test_a_merge_with_no_session_lands_once(self):
        d = self.task("T-001", "feat/a", 1)
        self.run_land()  # still open: nothing happens
        self.assertEqual((self.synced, self.branches()), ([], ["feat/a", "main"]))
        self.merge(1, "main")
        out = self.run_land()
        self.assertIn(f"LANDED: repo/T-001 {PR}1 in main", out)
        self.assertIn("new", (self.home / "arch.md").read_text())
        self.assertEqual((self.branches(), self.branches(self.origin)), (["main"], ["main"]))
        self.assertEqual(len(self.synced), 1)
        self.assertEqual(L.Landing(d, {**tempo_state.read(d), "task": "AB-2", "title": "Use AB-1"}, [], None, print).title(), "AB-2 Use AB-1")
        state = tempo_state.read(d)
        self.assertTrue(state["landing"]["done"] and state["synced"]["merged"])
        again = self.run_land()
        self.assertEqual((again, len(self.synced), tempo_state.read(d)), ("LAND: 0 landed, 0 open, 0 to retry, 0 left\n", 1, state))
        self.run_land("--repo", str(self.repo))
        self.assertEqual((len(self.synced), tempo_state.read(d)["landing"]), (1, state["landing"]))

    def test_a_merge_into_the_pr_below_waits_for_the_final_base(self):
        self.task("T-001", "feat/a", 1)
        d = self.task("T-002", "feat/b", 2, base="feat/a", start="feat/a")
        self.merge(2, "feat/a")
        self.prs[0]["headRefOid"] = self.git(self.origin, "rev-parse", "feat/a")
        self.save()
        out = self.run_land()
        self.assertIn(f"HOLD: repo/T-002 {PR}2: merged into feat/a, which is not in main yet", out)
        self.assertEqual((self.synced, "feat/a" in self.branches(self.origin), "feat/b" in self.branches()), ([], True, True))
        self.assertIn("old", (self.home / "arch.md").read_text())
        self.git(self.repo, "fetch", "-q", "origin")
        self.git(self.repo, "branch", "-q", "-f", "feat/a", "origin/feat/a")
        self.merge(1, "main")
        self.due_now(d)
        out = self.run_land()
        self.assertIn(f"LANDED: repo/T-002 {PR}2 in main", out)
        self.assertEqual(self.branches(), ["main"])
        self.assertTrue(tempo_state.read(d)["landing"]["done"])

    def test_a_merge_into_a_branch_that_had_merged_already_is_left_to_the_person(self):
        self.task("T-001", "feat/a", 1)
        d = self.task("T-002", "feat/b", 2, base="feat/a", start="feat/a")
        self.merge(1, "main")
        self.git(self.repo, "fetch", "-q", "origin")
        self.merge(2, "feat/a")
        out = self.run_land()
        self.assertIn(f"LEFT: repo/T-002 {PR}2: merged into feat/a, after feat/a itself had merged: its work is not in main. "
                      "Open a new PR from feat/a into main", out)
        self.assertNotIn("HOLD", out)
        self.assertTrue(tempo_state.read(d)["landing"]["left"])
        self.assertTrue([a for a in tempo_state.asks() if a["item"]["where"] == "repo/T-002"])
        self.prs[0]["state"] = "CLOSED"  # the PR below was closed, not merged: as final
        self.save()
        self.due_now(d)
        self.assertIn("merged into feat/a, but the PR of feat/a was closed without a merge", self.run_land())
        self.prs.append({**self.prs[0], "url": f"{PR}3", "state": "OPEN", "mergeCommit": None})
        self.save()
        self.due_now(d)
        self.assertIn(f"HOLD: repo/T-002 {PR}2", self.run_land())
        self.assertFalse([a for a in tempo_state.asks() if a["item"]["where"] == "repo/T-002"])  # the new PR is open: nothing to do but its merge

    def test_a_pr_that_closed_and_was_opened_again_lands(self):
        d = self.task("T-001", "feat/a", 1)
        self.prs[0]["state"] = "CLOSED"
        self.save()
        self.run_land()
        self.assertEqual(tempo_state.read(d)["prs"][0]["state"], "CLOSED")
        again = lambda: tempo_state.change(d, lambda s: s["landing"]["closed"][f"{PR}1"].update(next=0))
        self.prs[0]["state"] = "OPEN"
        self.save()
        self.assertEqual(self.run_land(), "LAND: 0 landed, 0 open, 0 to retry, 0 left\n")  # not due yet
        again()
        self.run_land()
        state = tempo_state.read(d)
        self.assertEqual((state["prs"][0]["state"], state.get("landing")), ("OPEN", None))
        self.merge(1, "main")
        self.assertIn(f"LANDED: repo/T-001 {PR}1 in main", self.run_land())
        self.assertTrue(tempo_state.read(d)["landing"]["done"])
        # one that a session recorded as closed is looked at again too, and merges without being seen open
        e = self.task("T-002", "feat/b", 2)
        self.assertEqual(_inproc.run_main(tempo_state.main, ["pr", str(e), "closed", f"{PR}2"], cwd=self.repo).returncode, 0)
        self.git(self.repo, "fetch", "-q", "origin")
        self.merge(2, "main")
        tempo_state.change(e, lambda s: s["landing"]["closed"][f"{PR}2"].update(next=0))
        self.assertIn(f"LANDED: repo/T-002 {PR}2 in main", self.run_land())

    def test_cleanup_deletes_nothing_of_a_task_merged_only_into_the_pr_below(self):
        self.task("T-001", "feat/a", 1)
        self.task("T-002", "feat/b", 2, base="feat/a", start="feat/a")
        self.merge(2, "feat/a")
        out = self.run_land("--repo", str(self.repo))
        self.assertIn(f"HOLD: repo/T-002 {PR}2", out)
        self.assertEqual(["feat/b" in self.branches(x) for x in (self.repo, self.origin)], [True, True], out)

    def test_a_pr_that_cannot_be_read_holds_up_no_other_task(self):
        a = self.task("T-001", "feat/a", 1)
        b = self.task("T-002", "feat/b", 2)
        self.merge(1, "main")
        self.tracker = "WARN: AB-1 not moved"
        self.run_land()
        self.prs, self.tracker = [p for p in self.prs if not p["url"].endswith("/2")], "MOVED: AB-1 -> In QA"
        self.save()
        self.due_now(a)
        out = self.run_land()
        self.assertIn(f"RETRY: repo/T-002 {PR}2: gh: could not resolve", out)
        self.assertIn("merged", tempo_state.read(a)["synced"])
        self.assertEqual(L.job_seen()["gh"], "ok")
        self.assertNotIn("T-002", self.run_land())  # put off
        self.assertGreater(tempo_state.read(b)["landing"]["unread"][f"{PR}2"]["next"], 0)

    def test_a_merge_that_a_dead_session_recorded_is_landed(self):
        for n, more in ((1, {"stage": "CI-WAIT", "status": "RUNNING", "next": "CI-WAIT: watch PR 1"}), (2, {})):
            d = self.task(f"T-00{n}", f"feat/{n}", n, **more)
            self.git(self.repo, "fetch", "-q", "origin")
            self.merge(n, "main")
            r = _inproc.run_main(tempo_state.main, ["pr", str(d), "merged", f"{PR}{n}"], cwd=self.repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"LANDED: repo/T-00{n}", self.run_land())
            self.assertTrue(tempo_state.read(d)["landing"]["done"])
        self.assertEqual(self.branches(), ["main"])

    def test_a_branch_the_person_has_checked_out_goes_once_it_is_free(self):
        d = self.task("T-001", "feat/a", 1)
        self.merge(1, "main")
        self.git(self.repo, "switch", "-q", "feat/a")
        self.assertIn("RETRY: repo/T-001 KEPT feat/a (checked out in a worktree)", self.run_land())
        self.git(self.repo, "switch", "-q", "main")
        self.due_now(d)
        self.run_land()
        self.assertEqual((self.branches(), bool(tempo_state.read(d)["landing"]["done"])), (["main"], True))

    def test_a_task_that_hangs_is_put_off_and_goes_after_the_others(self):
        for n in (1, 2):
            self.task(f"T-00{n}", f"feat/{n}", n)
            self.git(self.repo, "fetch", "-q", "origin")
            self.merge(n, "main")
        seen, real = [], L.Landing.docs

        def docs(job, d, st, found):
            seen.append(d.name)
            if len(seen) == 1:
                raise KeyboardInterrupt  # the tick killed it
            return real(job, d, st, found)
        with mock.patch.object(L.Landing, "docs", docs):
            with self.assertRaises(KeyboardInterrupt):
                L.main(["run", "--scheduled"])
            self.run_land()
        self.assertNotEqual(seen[0], seen[1])
        self.assertEqual(len(seen), 2)

    def test_a_doc_the_person_changed_is_skipped_and_listed(self):
        d = self.task("T-001", "feat/a", 1)
        (self.home / "arch.md").write_text("# Arch\n\nmine\n")
        self.merge(1, "main")
        self.assertIn("LEFT: repo/T-001 local doc: SKIPPED arch.md changed in your checkout", self.run_land())
        self.assertEqual((self.home / "arch.md").read_text(), "# Arch\n\nmine\n")
        self.assertEqual(json.loads((d / "docs" / "applied.json").read_text())["skipped"], ["arch.md"])
        self.assertEqual(len(tempo_state.read(d)["landing"]["left"]), 1)

    def test_a_task_parked_at_its_merge_ends_and_one_a_session_holds_does_not(self):
        d = self.task("T-001", "feat/a", 1, stage="CI-WAIT", status="RUNNING", next="CI-WAIT: watch PR 1")
        self.merge(1, "main")
        with mock.patch.object(tempo_state, "live_session", return_value=True):
            self.run_land()
        self.assertEqual((tempo_state.read(d)["stage"], self.synced), ("CI-WAIT", []))
        self.assertIn("ENDED: repo/T-001 DONE", self.run_land())
        self.assertEqual((tempo_state.read(d)["stage"], self.branches()), ("DONE", ["main"]))

    def test_work_that_never_shipped_is_kept_and_named(self):
        self.task("T-001", "feat/a", 1)
        self.merge(1, "main")
        self.git(self.repo, "switch", "-q", "feat/a")
        self.commit("late")
        self.git(self.repo, "switch", "-q", "main")
        self.assertRegex(self.run_land(), r"LEFT: repo/T-001 KEPT feat/a \(")
        self.assertIn("feat/a", self.branches())
        # the person hears of it, until a run finds it gone or they take it off the list
        [a] = tempo_state.asks()
        self.assertEqual((a["item"]["where"], a["item"]["answer"]), ("repo/T-001", "/tempo:cleanup"))
        self.assertIn("left after the merge: KEPT feat/a (", a["item"]["what"])
        self.assertIn(a["id"], tempo_dash.waiting_lines(tempo_dash.waiting(check=False))[0])
        self.assertTrue(tempo_asks.close(a["id"], why="keep it")[0])
        self.run_land("--repo", str(self.repo))
        self.assertEqual(tempo_state.asks(), [])
        self.git(self.repo, "switch", "-q", "feat/a")
        self.commit("later")
        self.git(self.repo, "switch", "-q", "main")
        self.run_land("--repo", str(self.repo))
        self.assertEqual(len(tempo_state.asks()), 1)  # something else is left now
        self.git(self.repo, "branch", "-q", "-D", "feat/a")
        self.run_land("--repo", str(self.repo))
        self.assertEqual(tempo_state.asks(), [])

    def test_a_ticket_that_cannot_move_is_tried_again(self):
        d = self.task("T-001", "feat/a", 1)
        self.merge(1, "main")
        self.tracker = "WARN: AB-1 not moved: its status could not be read"
        self.assertIn("RETRY: repo/T-001 ticket", self.run_land())
        self.assertNotIn("merged", tempo_state.read(d).get("synced") or {})
        self.run_land()  # not due yet
        self.assertEqual(len(self.synced), 1)
        self.tracker = "MOVED: AB-1 -> In QA"
        self.due_now(d)
        self.run_land()
        self.assertEqual(tempo_state.read(d)["synced"]["merged"]["result"], "MOVED: AB-1 -> In QA")

    def test_a_no_sync_task_lands_without_a_ticket_move(self):
        d = self.task("T-001", "feat/a", 1, no_sync=True)
        self.merge(1, "main")
        self.run_land()
        state = tempo_state.read(d)
        self.assertEqual((self.synced, state["stage"], state["status"]), ([], "DONE", "DONE"))
        self.assertTrue(state["landing"]["done"])
        self.assertNotIn("merged", state.get("synced") or {})
        self.assertNotIn("feat/a", self.branches())

    def test_a_workspace_task_lands_when_its_last_child_did(self):
        ws = self.tmp / "ws"
        parent = ws / ".tempo" / "W-1"
        kids = [self.task(f"T-00{n}", f"feat/{n}", n, stage="CI-WAIT", status="WAITING-ON-JORGE", waiting="pr.md",
                          parent=str(parent)) for n in (1, 2)]
        state = tempo_state.read(kids[0])
        state_seed.seed_task(ws / ".tempo", "W-1", {
            **state, "task": "W-1", "title": "AB-1 both", "parent": None, "prs": [], "task_branch": None, "status": "RUNNING", "waiting": None,
            "next": "CI-WAIT: children watch their PRs (6.8.1)",
            "children": {f"r{n}": {"folder": str(k), "stage": "CI-WAIT", "status": "RUNNING", "pr": None} for n, k in enumerate(kids)}})
        (parent / "docs-workspace" / "new").mkdir(parents=True)
        (parent / "docs-workspace" / "new" / "all.md").write_text("# All\n")
        self.merge(1, "main")
        said = self.run_land()
        self.assertEqual([tempo_state.read(d)["stage"] for d in (*kids, parent)], ["DONE", "CI-WAIT", "CI-WAIT"])
        self.assertEqual((self.synced, self.branches()), ([], ["feat/2", "main"]), said)
        self.git(self.repo, "fetch", "-q", "origin")
        self.merge(2, "main")
        self.run_land()
        self.assertEqual([tempo_state.read(d)["stage"] for d in (*kids, parent)], ["DONE"] * 3)
        self.assertEqual((len(self.synced), self.branches()), (1, ["main"]))
        self.assertTrue((ws / ".tempo" / "docs" / "all.md").is_file())
        self.assertEqual(self.run_land(), "LAND: 0 landed, 0 open, 0 to retry, 0 left\n")

    def test_the_note_says_who_finishes(self):
        note = lambda: _inproc.run_main(L.main, ["note"], cwd=self.repo).stdout
        now = dt.datetime.now().strftime(tempo_notify_install.STAMP)
        with mock.patch.object(tempo_notify_install, "installed", return_value=[]):
            self.assertRegex(note(), "^LANDING: BY-HAND .*run /tempo:cleanup")
        with mock.patch.object(tempo_notify_install, "installed", return_value=["cron"]), \
                mock.patch.object(tempo_notify_install, "last_tick", return_value=now), \
                mock.patch.object(tempo_notify_install, "settings", return_value={"notify": {}}):
            self.assertRegex(note(), "^LANDING: JOB ")
            with mock.patch.dict(os.environ, {"TEMPO_LAND": "0"}):
                L.main(["run", "--scheduled"])
            self.assertRegex(note(), "^LANDING: BY-HAND .*installed with TEMPO_LAND=0")
            self.run_land()
            self.assertRegex(note(), "^LANDING: JOB ")
            L.job_record("gh: not logged in")
            self.assertRegex(note(), r"^LANDING: BY-HAND .*cannot read GitHub \(gh: not logged in\)")


if __name__ == "__main__":
    unittest.main()
