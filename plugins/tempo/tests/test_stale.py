"""Tests for tempo_stale.py: the scan, drop, archive and revive of stale task folders, each on a fresh stale fixture.

tempo_procs reads TEMPO_CACHE once at import, so every run is a subprocess with the fixture's env. A test that must
let another writer act between two tempo_state.py calls, or change what git reports, runs the script through DRIVER.

Run: python3 -m unittest plugins/tempo/tests/test_stale.py -v
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills" / "orchestrator" / "scripts"
DOCS = HERE.parent / "skills" / "docs" / "scripts" / "tempo_docs.py"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SCRIPTS))
import _inproc  # noqa: E402
import stale_fixture  # noqa: E402
import state_seed  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_stale  # noqa: E402
import tempo_state  # noqa: E402

STALE = SCRIPTS / "tempo_stale.py"
STATE = SCRIPTS / "tempo_state.py"

DRIVER = f'''
import json, os, sys
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(HERE)!r})
import state_seed
import tempo_stale
cfg = json.loads(os.environ["STALE_HOOK"])
orig, calls = tempo_stale.call_state, []
if cfg.get("git_version"):
    tempo_stale.tempo_branches.git_version = lambda repo: tuple(cfg["git_version"])


def wrapped(args):
    args = [str(a) for a in args]
    calls.append(args)
    for h in cfg.get("before_drop", []):
        if args[:1] == ["drop"] and Path(args[1]).name == h["task"] and not h.get("done"):
            h["done"] = True
            for act in h["do"]:
                if act["kind"] == "session":
                    state_seed.seed_session(act["pid"], act["folders"], cache=os.environ["TEMPO_CACHE"])
                else:
                    orig(act["args"])
    return orig(args)


tempo_stale.call_state = wrapped
if cfg.get("keep"):  # the move of this folder fails
    move = tempo_stale.tempo_distill.shutil.move
    def refuse(src, dst):
        if Path(src).name == cfg["keep"]:
            raise OSError("disk full")
        return move(src, dst)
    tempo_stale.tempo_distill.shutil.move = refuse
if cfg.get("move_fails"):
    def busy(*a):
        raise tempo_stale.tempo_state.StoreError("the database is busy")
    tempo_stale.tempo_state._move = busy
try:
    rc = tempo_stale.main(sys.argv[1:])
finally:
    Path(cfg["log"]).write_text(json.dumps(calls))
sys.exit(rc)
'''


def sh(*a, **kw):
    return subprocess.run(list(map(str, a)), capture_output=True, text=True, **kw)


def git(repo, *a):
    return sh("git", "-C", repo, *a)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._class_tmp = Path(tempfile.mkdtemp(prefix="tempo-stale-cls-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls._class_tmp, True)
        cls._fx_root = cls._class_tmp / "fx"
        cls._fx_snap = cls._class_tmp / "snap"
        cls._fx_template = stale_fixture.build(cls._fx_root)
        cls.addClassCleanup(stale_fixture.stop, cls._fx_root)
        shutil.copytree(cls._fx_root, cls._fx_snap, symlinks=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self._fx_root
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.copytree(self._fx_snap, self.root, symlinks=True)
        self.fx = {
            **self._fx_template,
            "env": dict(self._fx_template["env"]),
            "tasks": dict(self._fx_template["tasks"]),
        }
        state_seed.use(self, self.fx["cache"])
        self.repo = self.fx["repo"]
        self.env = {**os.environ, **self.fx["env"]}
        self.tasks = self.fx["tasks"]

    # ----- helpers -----
    def _call_state_inproc(self, args):
        r = _inproc.run_main(tempo_state.main, args, env=self.env,
                             patches=((tempo_procs, "HOME_CACHE", Path(self.fx["cache"])),))
        return subprocess.CompletedProcess([sys.executable, str(STATE), *map(str, args)], r.returncode, r.stdout, r.stderr)

    def run_cli(self, *args, env=None):
        e = {**self.env, **(env or {})}
        return _inproc.run_main(tempo_stale.main, args, env=e,
                                patches=((tempo_procs, "HOME_CACHE", Path(self.fx["cache"])),
                                         (tempo_stale, "call_state", lambda a: self._call_state_inproc(a))))

    def run_driven(self, hook, *args):
        (self.tmp / "driver.py").write_text(DRIVER, encoding="utf-8")
        log = self.tmp / "calls.json"
        r = subprocess.run([sys.executable, str(self.tmp / "driver.py"), *map(str, args)], capture_output=True, text=True,
                           env={**self.env, "STALE_HOOK": json.dumps({**hook, "log": str(log)})})
        return r, json.loads(log.read_text()) if log.exists() else []

    def state_cli(self, *args):
        return _inproc.run_main(tempo_state.main, args, env=self.env,
                                patches=((tempo_procs, "HOME_CACHE", Path(self.fx["cache"])),))

    def state(self, tid):
        return tempo_state.read(self.tasks[tid])

    def stored(self, tid):
        """The state and when it was last written: what a refused command leaves as it was."""
        st = self.state(tid)
        return dict(st), st.written

    def tdir(self, tid):
        return str(self.tasks[tid])

    def rows(self, out):
        """{id: (kind, rest)} of the STALE and GUARDED lines of a scan."""
        found = {}
        for line in out.splitlines():
            kind, _, rest = line.partition(" ")
            if kind in ("STALE", "GUARDED"):
                head, _, tail = rest.partition(" | ")
                found[head.split(" ")[0].split("/", 1)[1]] = (kind, tail)
        return found

    def registry(self):
        return sorted(map(str, tempo_state.folders()))

    def stub_session(self, name):
        """A second running `claude`-named process; returns its pid."""
        d = self.tmp / name
        d.mkdir()
        (d / "claude").write_text(stale_fixture.LIVE, encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(d / "claude")], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.terminate)
        time.sleep(0.3)
        return p.pid

    def session_file(self, pid, folders):
        state_seed.seed_session(pid, folders, cache=self.fx["cache"])

    def drop_stale(self, *ids, extra=()):
        r = self.run_cli("drop", *[a for i in ids for a in ("--task", self.tdir(i))], *extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def end_child_with_open_pr(self):
        """T-ws-api ended FAILED with T-open's PR (#13, OPEN), idle 20 days as the fixture's tasks are."""
        d = self.tasks["T-ws-api"]
        st = self.state("T-ws-api")
        st["status"], st["pr"] = "FAILED", self.state("T-open")["pr"]
        state_seed.seed_task(d.parent, d.name, st)
        old = time.time() - 20 * 86400
        for f in [*d.rglob("*"), d]:
            os.utime(f, (old, old))
        state_seed.set_written(d, old, events=True)

    def git_state_tree(self):
        h = hashlib.sha1()
        for f in sorted(p for p in (self.repo / ".tempo").rglob("*") if p.is_file()):
            h.update(str(f).encode() + f.read_bytes())
        return h.hexdigest(), git(self.repo, "for-each-ref").stdout


class ScanTest(Base):
    def test_pruned_lines(self):
        before = self.registry()
        self.assertEqual(tempo_state.prune(write=False), [self.fx["gone"]])
        r = self.run_cli("scan", "--root", self.repo, "--offline")
        self.assertEqual(r.returncode, 0, r.stderr)
        gone = f"PRUNED: {self.fx['gone']}"
        self.assertEqual(r.stdout.splitlines()[0], gone)
        self.assertEqual(r.stdout.count("PRUNED:"), 1)
        self.assertEqual(self.registry(), before)
        self.assertEqual(tempo_state.prune(write=False), [])
        self.assertTrue(r.stdout.splitlines()[-1].endswith("1 pruned"))

    def test_each_evidence_class(self):
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = self.rows(r.stdout)
        wt = f"{self.repo}/.tempo/worktrees/T-dirty"
        self.assertEqual(rows, {
            "T-merged": ("STALE", "pr merged #11; work in base feat/t-merged (merged)"),
            "T-closed": ("STALE", "pr closed #12; branch gone feat/t-closed"),
            "T-old": ("STALE", "idle 20 days"),
            "T-ws": ("STALE", "child api: idle 20 days"),
            "7": ("STALE", "ticket closed 7 (CLOSED); newer task 7-2"),
            "7-2": ("STALE", "ticket closed 7 (CLOSED)"),
            "T-docs": ("STALE", "pr merged #15"),
            "T-open": ("GUARDED", "idle 20 days | guard: PR open #13"),
            "T-local": ("GUARDED", "idle 20 days | guard: unpushed work feat/t-local (1 commits)"),
            "T-dirty": ("GUARDED", f"idle 20 days | guard: uncommitted {wt}"),
            "T-live": ("GUARDED", "pr merged #14 | guard: session running"),
        })
        lines = r.stdout.splitlines()
        self.assertIn(f"PROJECT: {self.repo} (7 stale, 4 guarded)", lines)
        self.assertEqual(lines[-1], "TOTAL: 7 stale, 4 guarded, 18 read, 1 pruned")
        self.assertIn("STALE repo/T-merged WAITING-ON-JORGE/CI-WAIT | pr merged #11; work in base feat/t-merged (merged)", lines)

    def test_not_listed(self):
        rows = self.rows(self.run_cli("scan", "--root", self.repo, "--days", 14).stdout)
        for tid in ("T-wait", "T-run", "T-done", "T-aborted", "T-ws-api", "T-new", "T-start"):
            self.assertNotIn(tid, rows)
        self.assertIn("child api:", rows["T-ws"][1])

    def test_guards(self):
        rows = self.rows(self.run_cli("scan", "--root", self.repo, "--days", 14).stdout)
        guarded = {k: v[1].split(" | guard: ")[1] for k, v in rows.items() if v[0] == "GUARDED"}
        self.assertEqual(sorted(guarded), ["T-dirty", "T-live", "T-local", "T-open"])
        self.assertEqual(guarded["T-open"], "PR open #13")
        self.assertEqual(guarded["T-live"], "session running")
        self.assertTrue(guarded["T-dirty"].startswith("uncommitted ") and guarded["T-dirty"].endswith("T-dirty"))
        self.assertEqual(guarded["T-local"], "unpushed work feat/t-local (1 commits)")

    def test_child_guard_has_prefix(self):
        self.session_file(self.fx["live_pid"], [self.tasks["T-live"], self.tasks["T-ws-api"]])
        ws = self.state("T-ws")  # the live child hides its idle evidence: give the parent a closed PR
        ws["pr"] = "https://github.com/fx/repo/pull/12"
        state_seed.seed_task(self.tasks["T-ws"].parent, self.tasks["T-ws"].name, ws)
        rows = self.rows(self.run_cli("scan", "--root", self.repo, "--days", 14).stdout)
        self.assertEqual(rows["T-ws"][0], "GUARDED")
        self.assertIn("guard: child api: session running", rows["T-ws"][1])

    def test_gh_failure_unverified(self):
        r = self.run_cli("scan", "--root", self.repo, "--days", 0, env={"GH_STUB_FAIL": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = self.rows(r.stdout)
        self.assertEqual(set(rows), {"T-merged", "T-closed", "7"})
        self.assertEqual(rows["7"], ("STALE", "newer task 7-2"))
        self.assertEqual(rows["T-merged"][0], "GUARDED")
        self.assertTrue(rows["T-merged"][1].startswith("work in base feat/t-merged (merged) | guard: PR state unknown #11 ("))
        self.assertTrue(rows["T-closed"][1].startswith("branch gone feat/t-closed | guard: PR state unknown #12 ("))
        unv = [x for x in r.stdout.splitlines() if x.startswith("UNVERIFIED ")]
        for what in ("T-merged pr #11", "T-closed pr #12", "T-open pr #13", "T-live pr #14", "T-docs pr #15",
                     "7 ticket 7", "7-2 ticket 7"):
            self.assertTrue(any(x.startswith(f"UNVERIFIED repo/{what}: ") for x in unv), what)

    def test_offline_marks_every_read_unverified(self):
        r = self.run_cli("scan", "--root", self.repo, "--days", 0, "--offline")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("UNVERIFIED repo/T-merged pr #11: offline", r.stdout)
        self.assertIn("UNVERIFIED repo/7 ticket: offline", r.stdout)
        self.assertNotIn("pr merged", r.stdout)

    def test_old_git_landed_unverified(self):
        repo = self.repo
        git(repo, "switch", "-q", "-c", "feat/t-squash", self.fx["base_commit"])
        (repo / "squash.txt").write_text("squashed\n")
        git(repo, "add", "squash.txt")
        git(repo, "commit", "-q", "-m", "work of t-squash")
        git(repo, "switch", "-q", "main")
        (repo / "squash.txt").write_text("squashed\n")  # the same content lands on main as one other commit
        git(repo, "add", "squash.txt")
        git(repo, "commit", "-q", "-m", "squash of t-squash")
        git(repo, "push", "-q", "origin", "main")
        git(repo, "push", "-q", "origin", "feat/t-squash")
        s = self.state("T-old")
        s["task_branch"] = "feat/t-squash"
        state_seed.seed_task(self.tasks["T-old"].parent, self.tasks["T-old"].name, s)
        state_seed.set_written(self.tasks["T-old"], time.time() - 20 * 86400)
        r = self.run_cli("scan", "--root", repo, "--days", 14)
        self.assertEqual(self.rows(r.stdout)["T-old"], ("STALE", "work in base feat/t-squash (landed); idle 20 days"))
        r, _ = self.run_driven({"git_version": [2, 37]}, "scan", "--root", repo, "--days", 14)
        self.assertEqual(self.rows(r.stdout)["T-old"], ("STALE", "idle 20 days"))
        self.assertRegex(r.stdout, r"UNVERIFIED repo/T-old work in base feat/t-squash: .*cannot run")
        self.assertEqual(r.returncode, 0)

    def test_a_show_leaves_no_write(self):
        self.assertEqual(self.state_cli("show", self.tdir("T-old"), "--json").returncode, 0)  # leaves .state.lock behind
        self.assertEqual(self.rows(self.run_cli("scan", "--root", self.repo, "--days", 14).stdout)["T-old"], ("STALE", "idle 20 days"))

    def finish_newer_task(self):
        s = self.state("7-2")
        s["status"], s["stage"] = "DONE", "DONE"  # the retry is done: it is no candidate, yet it is the newer task
        state_seed.seed_task(self.tasks["7-2"].parent, self.tasks["7-2"].name, s)

    def test_newer_task_that_is_not_a_candidate(self):
        self.finish_newer_task()
        r = self.run_cli("scan", "--root", self.repo, "--days", 14, env={"GH_STUB_FAIL": "1"})
        self.assertEqual(self.rows(r.stdout)["7"], ("STALE", "newer task 7-2"))

    def test_drop_rescan_reads_the_newer_task_that_is_not_a_candidate(self):
        self.finish_newer_task()
        r = self.run_cli("drop", "--task", self.tdir("7"), env={"GH_STUB_FAIL": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DROPPED repo/7: newer task 7-2", r.stdout)

    def test_read_only(self):
        before = self.git_state_tree()
        records = self.registry()
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git_state_tree(), before)
        self.assertEqual(self.registry(), records)
        self.assertEqual(tempo_state.prune(write=False), [])  # only the gone folder's row was marked

    def test_days_zero_no_idle(self):
        r = self.run_cli("scan", "--root", self.repo, "--days", 0)
        self.assertNotIn("idle", r.stdout)
        self.assertIn("pr merged #11", r.stdout)

    def test_branch_evidence_needs_own_commits(self):
        rows = self.rows(self.run_cli("scan", "--root", self.repo, "--days", 14).stdout)
        self.assertNotIn("T-new", rows)
        self.assertNotIn("T-start", rows)
        self.assertEqual(rows["T-merged"][1], "pr merged #11; work in base feat/t-merged (merged)")
        self.assertEqual(rows["T-old"][1], "idle 20 days")

    def age(self, d, days=20):
        old = time.time() - days * 86400
        for f in [*d.rglob("*"), d]:
            os.utime(f, (old, old))
        state_seed.set_written(d, old, events=True)

    def set_child(self, **changes):
        st = self.state("T-ws-api")
        for k, v in changes.items():
            if v is None:
                st.pop(k, None)
            else:
                st[k] = v
        state_seed.seed_task(self.tasks["T-ws-api"].parent, self.tasks["T-ws-api"].name, st)
        self.age(self.tasks["T-ws-api"])

    def test_ended_child_guards_reach_the_parent(self):
        self.end_child_with_open_pr()
        self.age(self.tasks["T-ws"])  # the parent has evidence of its own
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        kind, tail = self.rows(r.stdout)["T-ws"]
        self.assertEqual(kind, "GUARDED")
        self.assertEqual(tail.split(" | ")[0], "idle 20 days")
        self.assertNotIn("child api: idle", tail)
        self.assertIn("guard: child api: PR open #13", tail)
        self.assertNotIn("STALE repo/T-ws ", r.stdout)
        r = self.run_cli("drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-ws: guard: child api: PR open #13", r.stdout)
        self.assertIn("Nothing was changed.", r.stdout)
        self.assertEqual(self.state("T-ws")["status"], "WAITING-ON-JORGE")
        r, calls = self.run_driven({}, "drop", "--guarded", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ws = self.state("T-ws")
        self.assertEqual(ws["status"], "DROPPED")
        self.assertEqual(ws["dropped"]["children"], [])
        self.assertIn("child api: PR open #13", ws["dropped"]["guards"])
        self.assertEqual(ws["dropped"]["evidence"], ["idle 20 days"])
        self.assertEqual(self.state("T-ws-api")["status"], "FAILED")
        self.assertEqual([c[1] for c in calls if c[:1] == ["drop"]], [self.tdir("T-ws")])

    def assert_no_ws_row(self, why):
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        self.assertNotIn("STALE repo/T-ws ", r.stdout, why)
        self.assertNotIn("GUARDED repo/T-ws ", r.stdout, why)
        r = self.run_cli("drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1, why)
        self.assertIn("REFUSED repo/T-ws: no evidence", r.stdout, why)
        self.assertIn("Nothing was changed.", r.stdout, why)
        self.assertEqual(self.state("T-ws")["status"], "WAITING-ON-JORGE", why)

    def test_ended_child_evidence_does_not_count(self):
        self.set_child(status="FAILED", pr=self.state("T-closed")["pr"])
        self.assert_no_ws_row("failed child with a closed pr")
        self.set_child(status="ABORTED", pr=None)
        self.assert_no_ws_row("aborted idle child")
        self.set_child(status="RUNNING", pr=None)
        ws = self.state("T-ws")
        ws["children"]["api"]["dropped"] = True
        state_seed.seed_task(self.tasks["T-ws"].parent, self.tasks["T-ws"].name, ws)
        self.assert_no_ws_row("child dropped from the plan")

    def test_running_child_evidence_still_counts(self):
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        kind, tail = self.rows(r.stdout)["T-ws"]
        self.assertEqual(kind, "STALE")
        self.assertEqual(tail.split(" | ")[0], "child api: idle 20 days")

    def test_failed_fetch_warns_once_and_reads_the_last_fetch(self):
        git(self.repo, "remote", "set-url", "origin", str(self.tmp / "nowhere.git"))
        r = self.run_cli("scan", "--root", self.repo, "--days", 14)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sum(x.startswith(f"WARN fetch {self.repo}:") for x in r.stdout.splitlines()), 1)
        self.assertEqual(self.rows(r.stdout)["T-merged"][1], "pr merged #11; work in base feat/t-merged (merged)")


class DropTest(Base):
    def test_drop_stale_and_children(self):
        r = self.drop_stale("T-merged", "T-ws")
        lines = r.stdout.splitlines()
        self.assertEqual(sum(x.startswith("DROPPED ") for x in lines), 2)
        self.assertIn("DROPPED repo/T-merged: pr merged #11; work in base feat/t-merged (merged)", lines)
        for tid in ("T-merged", "T-ws", "T-ws-api"):
            s = self.state(tid)
            self.assertEqual((s["status"], s["dropped"]["by"]), ("DROPPED", "sweep"), tid)
        self.assertEqual(self.state("T-merged")["dropped"]["evidence"],
                         ["pr merged #11", "work in base feat/t-merged (merged)"])
        self.assertEqual(self.state("T-ws")["dropped"]["children"], [self.tdir("T-ws-api")])
        self.assertEqual(self.state("T-ws")["dropped"]["evidence"], ["child api: idle 20 days"])

    def test_parent_drops_before_its_children(self):
        r, calls = self.run_driven({}, "drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        drops = [c for c in calls if c[0] == "drop"]
        self.assertEqual([Path(c[1]).name for c in drops], ["T-ws", "T-ws-api"])
        self.assertEqual(drops[0][drops[0].index("--child") + 1], self.tdir("T-ws-api"))
        self.assertEqual(drops[0][drops[0].index("--expect") + 1], "WAITING-ON-JORGE")
        self.assertEqual(drops[1][drops[1].index("--expect") + 1], "RUNNING")

    def test_refused_parent_leaves_children_unchanged(self):
        hook = {"before_drop": [{"task": "T-ws", "do": [{"kind": "state", "args": ["set", self.tdir("T-ws"), "--status", "ABORTED"]}]}]}
        api = self.stored("T-ws-api")
        r, calls = self.run_driven(hook, "drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-ws: status changed to ABORTED", r.stdout)
        self.assertEqual([Path(c[1]).name for c in calls if c[0] == "drop"], ["T-ws"])
        self.assertEqual(self.stored("T-ws-api"), api)
        self.assertEqual(self.state("T-ws")["status"], "ABORTED")

    def test_drop_with_why(self):
        r = self.run_cli("drop", "--task", self.tdir("T-run"), "--why", "my own reason")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DROPPED repo/T-run: my own reason", r.stdout)
        d = self.state("T-run")["dropped"]
        self.assertEqual((d["why"], d["by"], d["evidence"]), ("my own reason", "jorge", []))

    def test_refusals_change_nothing(self):
        names = ["T-open", "T-closed", "T-done", "T-wait", "T-ws-api"]
        before = {t: self.stored(t) for t in names}
        r = self.run_cli("drop", *[a for t in names for a in ("--task", self.tdir(t))], "--task", self.repo / ".tempo" / "nope")
        self.assertEqual(r.returncode, 1)
        out = r.stdout.splitlines()
        self.assertTrue(any(x.startswith("REFUSED repo/T-open: guard: PR open #13") for x in out), r.stdout)
        self.assertIn("REFUSED repo/T-done: status DONE", out)
        self.assertIn("REFUSED repo/T-wait: no evidence", out)
        self.assertIn("REFUSED repo/T-ws-api: child of T-ws", out)
        self.assertIn("REFUSED repo/nope: not a task", out)
        self.assertNotIn("REFUSED repo/T-closed", r.stdout)  # fine by itself, dropped with none of the others
        self.assertEqual(out[-1], "Nothing was changed.")
        self.assertEqual(before, {t: self.stored(t) for t in names})

    def test_guarded_needs_by_name(self):
        r = self.run_cli("drop", "--guarded", self.tdir("T-open"), "--guarded", self.tdir("T-live"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state("T-open")["dropped"]["guards"], ["PR open #13"])
        self.assertEqual(self.state("T-live")["dropped"]["guards"], ["session running"])
        self.assertEqual(self.state("T-live")["status"], "DROPPED")

    def test_resume_races_drop(self):
        # the task resumes after the re-scan: drop refuses
        t = self.tdir("T-merged")
        hook = {"before_drop": [{"task": "T-merged", "do": [{"kind": "state", "args": ["set", t, "--status", "RUNNING"]}]}]}
        r, _ = self.run_driven(hook, "drop", "--task", t)
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-merged: status changed to RUNNING", r.stdout)
        self.assertEqual(self.state("T-merged")["status"], "RUNNING")
        self.assertNotIn("dropped", self.state("T-merged"))
        # the drop lands first: the resume revives
        self.drop_stale("T-closed")
        self.assertEqual(self.state("T-closed")["status"], "DROPPED")
        self.assertEqual(self.state_cli("set", self.tdir("T-closed"), "--status", "RUNNING").returncode, 0)
        self.assertEqual(self.state("T-closed")["status"], "RUNNING")
        self.assertNotIn("dropped", self.state("T-closed"))
        # a session registers the folder after the re-scan, the status unchanged
        hook = {"before_drop": [{"task": "T-docs", "do": [{"kind": "session", "pid": self.fx["live_pid"],
                                                          "folders": [self.tdir("T-live"), self.tdir("T-docs")]}]}]}
        r, _ = self.run_driven(hook, "drop", "--task", self.tdir("T-docs"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-docs: guard: session running", r.stdout)
        self.assertEqual(self.state("T-docs")["status"], "ABORTED")

    def test_child_refused_after_parent(self):
        live = self.fx["live_pid"]
        hook = {"before_drop": [{"task": "T-ws-api", "do": [{"kind": "session", "pid": live,
                                                            "folders": [self.tdir("T-live"), self.tdir("T-ws-api")]}]}]}
        r, calls = self.run_driven(hook, "drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("DROPPED repo/T-ws:", r.stdout)
        self.assertIn("REFUSED repo/T-ws/T-ws-api: guard: session running", r.stdout)
        self.assertIn("PARTIAL repo/T-ws: child T-ws-api still RUNNING", r.stdout)
        self.assertEqual((self.state("T-ws")["status"], self.state("T-ws-api")["status"]), ("DROPPED", "RUNNING"))
        a = self.run_cli("archive", "--task", self.tdir("T-ws"))
        self.assertEqual(a.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-ws: child T-ws-api RUNNING", a.stdout)

    def test_child_status_changes_after_parent(self):
        hook = {"before_drop": [{"task": "T-ws-api", "do": [{"kind": "state", "args": ["set", self.tdir("T-ws-api"), "--status", "ABORTED"]}]}]}
        r, _ = self.run_driven(hook, "drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-ws/T-ws-api: status changed to ABORTED", r.stdout)
        self.assertIn("PARTIAL repo/T-ws: child T-ws-api still ABORTED", r.stdout)

    def test_child_session_races_parent_drop(self):
        live = self.fx["live_pid"]
        both = lambda *f: [self.tdir("T-live"), *map(self.tdir, f)]
        api, ws = self.stored("T-ws-api"), self.stored("T-ws")
        # a session lists the child between the re-scan and the parent's write
        hook = {"before_drop": [{"task": "T-ws", "do": [{"kind": "session", "pid": live, "folders": both("T-ws-api")}]}]}
        r, calls = self.run_driven(hook, "drop", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-ws: guard: session running", r.stdout)
        self.assertEqual([Path(c[1]).name for c in calls if c[0] == "drop"], ["T-ws"])
        self.assertEqual(self.stored("T-ws-api"), api)
        self.assertEqual(self.stored("T-ws"), ws)
        # the child's session is live at the re-scan and named --guarded; a second session lists the parent's own folder
        self.session_file(live, [self.tasks["T-live"], self.tasks["T-ws-api"]])
        pid2 = self.stub_session("live2")
        hook = {"before_drop": [{"task": "T-ws", "do": [{"kind": "session", "pid": pid2,
                                                        "folders": [self.tdir("T-ws")]}]}]}
        r, calls = self.run_driven(hook, "drop", "--guarded", self.tdir("T-ws"), "--why", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-ws: guard: session running", r.stdout)
        self.assertEqual([Path(c[1]).name for c in calls if c[0] == "drop"], ["T-ws"])
        guard_args = [c for c in calls if c[0] == "drop"][0]
        self.assertIn("child api: session running", guard_args)
        self.assertEqual(self.stored("T-ws-api"), api)
        self.assertEqual(self.stored("T-ws"), ws)


class ArchiveTest(Base):
    def finish(self, tid):
        r = sh(sys.executable, SCRIPTS / "tempo_branches.py", "finish", "--repo", self.repo, "--task", self.tasks[tid], env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_archive_after_finish(self):
        self.drop_stale("T-merged")
        self.finish("T-merged")
        self.assertNotIn("T-merged", git(self.repo, "worktree", "list").stdout)
        before = self.registry()
        r = self.run_cli("archive", "--task", self.tdir("T-merged"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        dest = self.repo / ".tempo" / "archive" / "T-merged"
        self.assertIn(f"ARCHIVED repo/T-merged -> {dest}", r.stdout)
        self.assertTrue((dest / ".archived").is_file())
        self.assertEqual(tempo_state.read(dest)["status"], "DROPPED")
        self.assertTrue(tempo_state.events(dest))
        self.assertFalse(self.tasks["T-merged"].exists())
        self.assertEqual(len(self.registry()), len(before) - 1)

    def test_archive_takes_children_with_the_parent(self):
        self.drop_stale("T-ws")
        r = self.run_cli("archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARCHIVED repo/T-ws/T-ws-api -> ", r.stdout)
        self.assertIn("ARCHIVED repo/T-ws -> ", r.stdout)
        self.assertLess(r.stdout.index("T-ws/T-ws-api"), r.stdout.index("ARCHIVED repo/T-ws -> "))
        for tid in ("T-ws", "T-ws-api"):
            self.assertFalse(self.tasks[tid].exists())
            self.assertTrue((self.repo / ".tempo" / "archive" / tid / ".archived").is_file())
        self.assertFalse({self.tdir("T-ws"), self.tdir("T-ws-api")} & set(self.registry()))

    def test_a_busy_store_leaves_no_child_archived_without_its_parent(self):
        self.drop_stale("T-ws")
        r, _ = self.run_driven({"move_fails": True}, "archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        for tid in ("T-ws", "T-ws-api"):
            dest = self.repo / ".tempo" / "archive" / tid
            self.assertIn(f"ARCHIVED repo/{'T-ws/' if tid != 'T-ws' else ''}{tid} -> {dest}", r.stdout)
            self.assertTrue((dest / ".archived").is_file())
        self.assertEqual(r.stdout.count("could not record the new place yet"), 2)

    def assert_one_archive(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((self.repo / ".tempo" / ".tempo").exists(), r.stdout)
        for tid in ("T-ws", "T-ws-api"):
            self.assertTrue((self.repo / ".tempo" / "archive" / tid).is_dir(), tid)
        self.assertNotIn("ARCHIVED repo/T-ws/T-ws-api", r.stdout)

    def test_a_child_archived_before_its_parent_is_not_archived_again(self):
        self.drop_stale("T-ws")
        self.assertEqual(self.run_cli("archive", "--task", self.tdir("T-ws-api")).returncode, 0)
        self.assert_one_archive(self.run_cli("archive", "--task", self.tdir("T-ws")))

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_nor_where_the_tempo_folder_is_a_link(self):
        data = self.repo.parent / "tempo-data"
        (self.repo / ".tempo").rename(data)
        (self.repo / ".tempo").symlink_to(data)
        self.drop_stale("T-ws")
        child = self.repo / ".tempo" / "archive" / "T-ws-api"  # put away as the checkout spells it
        child.parent.mkdir(exist_ok=True)
        self.tasks["T-ws-api"].rename(child)
        self.assertEqual(tempo_state.read(child)["status"], "DROPPED")
        r = self.run_cli("archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([x.split(" -> ")[0].rsplit("/", 1)[1] for x in r.stdout.splitlines()
                          if x.startswith("ARCHIVED ")], ["T-ws"])
        self.assertTrue(child.is_dir())

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_an_archive_stays_in_the_checkout_whose_tempo_folder_is_a_link(self):
        self.drop_stale("T-merged")
        self.finish("T-merged")
        data = self.repo.parent / "tempo-data"
        (self.repo / ".tempo").rename(data)
        (self.repo / ".tempo").symlink_to(data)
        self.drop_stale("T-ws")
        for named in (data / "T-ws", self.tasks["T-merged"]):  # as a scan prints it, and as the checkout spells it
            r = self.run_cli("archive", "--task", named)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(f" -> {self.repo / '.tempo' / 'archive' / named.name}", r.stdout)
        self.assertFalse((self.repo.parent / ".tempo").exists(), r.stdout)
        for tid in ("T-ws", "T-ws-api", "T-merged"):
            self.assertTrue((data / "archive" / tid / ".archived").is_file(), r.stdout)
            self.assertEqual(tempo_state.read(self.repo / ".tempo" / "archive" / tid)["status"], "DROPPED")
        r = self.run_cli("revive", "--task", self.repo / ".tempo" / "archive" / "T-ws")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_a_task_folder_that_is_a_link_is_not_archived(self):
        self.drop_stale("T-merged")
        self.finish("T-merged")
        kept = self.repo.parent / "disk" / "T-merged"
        kept.parent.mkdir()
        self.tasks["T-merged"].rename(kept)
        self.tasks["T-merged"].symlink_to(kept)
        r = self.run_cli("archive", "--task", self.tdir("T-merged"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NOT-ARCHIVED repo/T-merged: it is a link to ", r.stdout)
        self.assertTrue(kept.is_dir() and self.tasks["T-merged"].is_symlink())

    def test_an_archived_folder_is_not_archived_again(self):
        self.drop_stale("T-ws")
        self.assertEqual(self.run_cli("archive", "--task", self.tdir("T-ws")).returncode, 0)
        r = self.run_cli("archive", "--task", self.repo / ".tempo" / "archive" / "T-ws")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("in the archive already", r.stdout)
        self.assertFalse((self.repo / ".tempo" / ".tempo").exists())

    def test_a_second_run_after_the_parent_s_move_failed(self):
        self.drop_stale("T-ws")
        r, _ = self.run_driven({"keep": "T-ws"}, "archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAILED T-ws: disk full", r.stdout)
        self.assert_one_archive(self.run_cli("archive", "--task", self.tdir("T-ws")))

    def test_a_revive_after_a_child_was_archived_leaves_the_child_in_the_archive(self):
        self.drop_stale("T-ws")
        self.assertEqual(self.run_cli("archive", "--task", self.tdir("T-ws-api")).returncode, 0)
        r = self.run_cli("revive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([x for x in r.stdout.splitlines() if x.startswith("REVIVED ")], ["REVIVED repo/T-ws"])
        self.assertEqual(tempo_state.read(self.repo / ".tempo" / "archive" / "T-ws-api")["status"], "DROPPED")

    def test_an_archive_of_a_folder_with_no_task_names_no_file(self):
        (self.repo / ".tempo" / "empty").mkdir()
        r = self.run_cli("archive", "--task", self.repo / ".tempo" / "empty")
        self.assertIn("NOT-ARCHIVED repo/empty: no readable task state", r.stdout)

    def test_not_archived(self):
        self.run_cli("drop", "--guarded", self.tdir("T-dirty"))
        self.assertEqual(self.state_cli("drop", self.tdir("T-ws"), "--why", "x").returncode, 0)
        r = self.run_cli("archive", "--task", self.tdir("T-dirty"), "--task", self.tdir("T-run"), "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        out = r.stdout
        self.assertRegex(out, r"NOT-ARCHIVED repo/T-dirty: worktree still there .*T-dirty")
        self.assertIn("NOT-ARCHIVED repo/T-run: status RUNNING", out)
        self.assertIn("NOT-ARCHIVED repo/T-ws: child T-ws-api RUNNING", out)
        for tid in ("T-dirty", "T-run", "T-ws"):
            self.assertTrue(self.tasks[tid].exists(), tid)
        self.assertEqual(len(self.registry()), 18)

    def test_not_archived_does_not_stop_the_others(self):
        self.drop_stale("T-closed")
        r = self.run_cli("archive", "--task", self.tdir("T-run"), "--task", self.tdir("T-closed"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-run: status RUNNING", r.stdout)
        self.assertIn("ARCHIVED repo/T-closed -> ", r.stdout)

    def park(self, status):
        """A parked fleet worker record K-1 and `fleet: K-1` in T-merged's state, T-merged dropped and finished."""
        self.env["TEMPO_FLEET_NOTIFY"] = "0"
        self.drop_stale("T-merged", extra=("--why", "x"))
        self.finish("T-merged")
        now = time.time()
        fleet = self.fx["cache"] / "fleet"
        fleet.mkdir(exist_ok=True)
        rec = {"key": "K-1", "cwd": str(self.repo), "repo": str(self.repo), "created": now - 3600, "status": status,
               "reason": "a question", "task": "T-merged", "flow": "FEATURE", "backend": "headless", "supervisor_pid": None,
               "runs": [{"start": now - 9, "end": now - 5}], "fleet": {}}
        state_seed.seed_record("fleet", "K-1", rec, cache=self.fx["cache"])
        s = self.state("T-merged")
        s["fleet"] = "K-1"
        state_seed.seed_task(self.tasks["T-merged"].parent, self.tasks["T-merged"].name, s)
        return fleet

    def test_archive_keeps_a_folder_whose_fleet_record_cannot_be_read(self):
        fleet = self.park("WAITING")
        state_seed.break_record("fleet", "K-1", cache=self.fx["cache"])
        r = self.run_cli("archive", "--task", self.tdir("T-merged"))
        self.assertIn("NOT-ARCHIVED repo/T-merged: fleet worker record unreadable:", r.stdout, r.stderr)

    def test_archive_settles_the_fleet_worker_first(self):
        fleet = self.park("WAITING")
        r = self.run_cli("archive", "--task", self.tdir("T-merged"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARCHIVED repo/T-merged", r.stdout)
        rec = state_seed.read_record("fleet", "K-1", cache=self.fx["cache"])
        self.assertEqual((rec["status"], rec["reason"]), ("ABORTED", "dropped: x"))
        self.assertTrue(rec.get("ended"))
        ledger = state_seed.read_records("ledger", cache=self.fx["cache"])
        self.assertEqual([r["key"] for r in ledger.values()], ["K-1"])

    def test_archive_keeps_a_folder_whose_fleet_worker_is_not_ended(self):
        fleet = self.park("RELAUNCH")
        records = self.registry()
        r = self.run_cli("archive", "--task", self.tdir("T-merged"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-merged: fleet worker K-1 RELAUNCH", r.stdout)
        self.assertTrue(self.tasks["T-merged"].exists())
        self.assertEqual(self.registry(), records)
        rec = state_seed.read_record("fleet", "K-1", cache=self.fx["cache"])  # settle_dropped may cache task_dir; nothing else moves
        self.assertEqual((rec["status"], rec["reason"], rec.get("ended")), ("RELAUNCH", "a question", None))
        self.assertEqual(state_seed.read_records("ledger", cache=self.fx["cache"]), {})

    def apply_docs(self):
        home = self.repo / ".tempo" / "docs"
        return sh(sys.executable, DOCS, "apply", "--task-dir", self.tasks["T-docs"], "--sha", "origin/main", "--repo", self.repo,
                  "--home", home, "--adr", home / "adr", env=self.env)

    def test_staged_docs_block_archive(self):
        self.assertEqual(self.state_cli("drop", self.tdir("T-docs"), "--why", "x").returncode, 0)
        r = self.run_cli("archive", "--task", self.tdir("T-docs"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-docs: staged docs not applied (PR #15 merged)", r.stdout)
        self.assertTrue(self.tasks["T-docs"].exists())
        r = self.run_cli("archive", "--task", self.tdir("T-docs"), env={"GH_STUB_FAIL": "1"})
        self.assertIn("NOT-ARCHIVED repo/T-docs: PR state unknown #15", r.stdout)
        a = self.apply_docs()
        self.assertEqual(a.returncode, 0, a.stdout + a.stderr)
        self.assertIn("APPLY:", a.stdout)
        r = self.run_cli("archive", "--task", self.tdir("T-docs"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARCHIVED repo/T-docs -> ", r.stdout)

    def test_staged_docs_of_a_closed_pr_go_with_the_folder(self):
        gh = self.root / "gh.json"
        data = json.loads(gh.read_text())
        data["pr"]["15"]["state"] = "CLOSED"
        gh.write_text(json.dumps(data))
        self.assertEqual(self.state_cli("drop", self.tdir("T-docs"), "--why", "x").returncode, 0)
        r = self.run_cli("archive", "--task", self.tdir("T-docs"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.repo / ".tempo" / "archive" / "T-docs" / "docs" / "new" / "guide.md").is_file())

    def test_archive_keeps_a_parent_whose_ended_child_has_an_open_pr(self):
        self.end_child_with_open_pr()
        self.assertEqual(self.state_cli("drop", self.tdir("T-ws"), "--why", "x").returncode, 0)
        records = self.registry()
        r = self.run_cli("archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-ws: child T-ws-api PR open #13", r.stdout)
        r = self.run_cli("archive", "--task", self.tdir("T-ws"), env={"GH_STUB_FAIL": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-ws: child T-ws-api PR state unknown #13", r.stdout)
        for tid in ("T-ws", "T-ws-api"):
            self.assertTrue(self.tasks[tid].exists())
        self.assertEqual(self.registry(), records)
        st = self.state("T-ws-api")
        st["pr"] = self.state("T-closed")["pr"]
        state_seed.seed_task(self.tasks["T-ws-api"].parent, self.tasks["T-ws-api"].name, st)
        r = self.run_cli("archive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ARCHIVED repo/T-ws/T-ws-api -> ", r.stdout)
        self.assertIn("ARCHIVED repo/T-ws -> ", r.stdout)

    def test_staged_docs_of_an_open_pr_stay(self):
        gh = self.root / "gh.json"
        data = json.loads(gh.read_text())
        data["pr"]["15"]["state"] = "OPEN"
        gh.write_text(json.dumps(data))
        self.assertEqual(self.state_cli("drop", self.tdir("T-docs"), "--why", "x").returncode, 0)
        records = self.registry()
        r = self.run_cli("archive", "--task", self.tdir("T-docs"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT-ARCHIVED repo/T-docs: staged docs not applied (PR #15 open)", r.stdout)
        self.assertTrue(self.tasks["T-docs"].exists())
        self.assertEqual(self.registry(), records)


class ReviveTest(Base):
    def test_revive_parent_and_children(self):
        self.drop_stale("T-ws")
        r = self.run_cli("revive", "--task", self.tdir("T-ws"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sum(x.startswith("REVIVED ") for x in r.stdout.splitlines()), 2)
        self.assertIn("REVIVED repo/T-ws", r.stdout)
        self.assertIn("REVIVED repo/T-ws-api", r.stdout)
        for tid in ("T-ws", "T-ws-api"):
            s = self.state(tid)
            self.assertEqual(s["status"], "RUNNING", tid)
            self.assertNotIn("dropped", s)

    def test_revive_refusal(self):
        before = self.stored("T-run")
        r = self.run_cli("revive", "--task", self.tdir("T-run"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED repo/T-run: status RUNNING", r.stdout)
        self.assertEqual(self.stored("T-run"), before)


if __name__ == "__main__":
    unittest.main()
