"""#269: the watcher and the control words (`status`, `answer`, `resume`) reach only the workers this session or this
repo started, while `--after`, `stop`, `repair`, the usage limit and campaigns keep their reach.

On the fakes and the temp registry of test_fleet.Base; every side runs from its own folder with its own session id.

Run: python3 -m unittest <plugin>/tests/test_fleet_scope.py
"""
import contextlib
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_campaign  # noqa: E402
import test_fleet  # noqa: E402
import test_fleet_scope_repro as repro  # noqa: E402
import tempo_fleet  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _inproc  # noqa: E402
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

PY, SCRIPTS = test_fleet.PY, test_fleet.SCRIPTS
FLEET = SCRIPTS / "tempo_fleet.py"
CAMPAIGN = SCRIPTS / "tempo_campaign.py"
DISTILL = test_fleet.PLUGIN / "skills" / "distill" / "scripts" / "tempo_distill.py"

# a headless worker that writes down the environment it got
ENV_CLAUDE = r'''#!PY
import json, os
with open(os.path.join(os.environ["FAKE"], "worker-env.tmp"), "w") as f:
    json.dump(dict(os.environ), f)
os.replace(f.name, os.path.join(os.environ["FAKE"], "worker-env.json"))
print(json.dumps({"type": "result", "is_error": False, "num_turns": 1}))
'''


class FleetScope(test_fleet.Base):
    def setUp(self):
        super().setUp()
        self.other = self.git_repo("other-project")
        state_seed.mark_imported()  # an imported machine: no look for old files in every checkout
        # nothing of the session that runs the tests may make two sides look like one session
        for k in list(self.env):
            if k.startswith(("CLAUDE", "HC_", "GIT_")) and k != "CLAUDE_CONFIG_DIR":
                del self.env[k]
        self.env.pop("TEMPO_FLEET_SCOPE", None)

    # ---- helpers
    def git_repo(self, name):
        d = self.tmp / name
        shutil.copytree(self._git_tpl, d)
        return d

    def git(self, repo, *args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *map(str, args)],
                       check=True, capture_output=True)

    def session_env(self, sid, **env):
        e = {**self.env, **env}
        if sid:
            e["CLAUDE_CODE_SESSION_ID"] = sid
        return e

    def run_from(self, folder, script, *args, sid="X", code=0, **env):
        e = self.session_env(sid, **env)
        if script == FLEET and "PYTHONPATH" not in env:
            r = _inproc.run_main(tempo_fleet.main, [*map(str, args)], env=e, cwd=folder,
                                 patches=((test_fleet.tempo_procs, "HOME_CACHE", Path(e["TEMPO_CACHE"])),))
        else:
            r = subprocess.run([PY, str(script), *map(str, args)], capture_output=True, text=True, cwd=folder,
                               timeout=120, env=e)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def fleet_from(self, folder, *args, **kw):
        r = self.run_from(folder, FLEET, *args, **kw)
        return r.stdout + r.stderr

    def worker(self, repo, key, status="RUNNING", **fields):
        """A record with no supervisor and, unless given, none of the new fields (as an older fleet wrote it)."""
        return self.record(key, repo=str(repo), cwd=str(repo), status=status, **{"supervisor_pid": None, **fields})

    def asks(self, repo, key, tid):
        """The worker's session claims a task in `repo` and stops on a question."""
        d = repo / ".tempo" / tid
        self.state("init", d, "--task", tid, "--flow", "FEATURE", "--title", "t", "--base-branch", "main",
                   "--base-commit", "abc", fleet=key)
        (d / "esc-1.md").write_text("# Escalation\n")
        self.state("wait", d, "esc-1.md")
        return d

    def waiting(self, repo, key, tid, **fields):
        d = self.asks(repo, key, tid)
        return self.worker(repo, key, status="WAITING", task=tid, task_dir=str(d), terminal="t9", **fields)

    def audited(self, folder, looked_at, *args, **kw):
        """Run a fleet command in `folder`; also the paths under `looked_at` that it opened or listed."""
        hooks = self.tmp / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "sitecustomize.py").write_text(repro.AUDIT)
        log = self.tmp / f"opened-{time.monotonic_ns()}.txt"
        out = self.fleet_from(folder, *args, PYTHONPATH=str(hooks), WATCHED_DIR=str(looked_at),
                              WATCHED_LOG=str(log), **kw)
        self.assertTrue(log.exists(), "the audit hook did not load")
        return out, sorted(set(log.read_text().splitlines()))

    def watcher(self, folder, sid):
        """A `status --watch` that runs on; returns once it wrote its memory (or ended)."""
        log = self.tmp / f"watch-{time.monotonic_ns()}.txt"
        with open(log, "w") as out:
            p = subprocess.Popen([PY, str(FLEET), "status", "--watch"], cwd=folder, env=self.session_env(sid),
                                 stdout=out, stderr=subprocess.STDOUT)
        self.addCleanup(self.end, p)

        def ready():
            return self.remembered(p.pid) or p.poll() is not None
        self.eventually(ready)
        return p, log

    def remembered(self, pid):
        """Whether the watcher `pid` wrote its memory."""
        kept = state_seed.read_records("watcher", cache=self.tmp / "cache")
        return any(m.get("pid") == pid for m in kept.values())

    def end(self, p):
        if p.poll() is None:
            p.kill()
        p.wait(10)

    def stop_supervisor(self, key):
        """The record stays as stored and nothing else writes it."""
        pid = self.until(key, {"WAITING"})["supervisor_pid"]
        os.killpg(pid, signal.SIGKILL)

    def real_worker(self, repo, key, tid, sid):
        """Started as session `sid` of `repo`, live in a stub hc session, stopped on a question."""
        self.fleet_from(repo, "start", key, "--repo", repo, "--", "add a thing", sid=sid)
        d = self.asks(repo, key, tid)
        term = self.until(key, {"RUNNING", "WAITING"})["terminal"]
        self.set_hc(term, status="idle")
        self.until(key, {"WAITING"})
        return d

    def other_case(self, repo):
        """`repo` spelt in another letter case, or None on a disk that tells the two apart."""
        spelt = repo.with_name(repo.name.swapcase())
        return spelt if spelt.exists() else None

    # ---- the watcher
    def test_wait_without_key_returns_only_for_a_worker_in_scope(self):
        self.waiting(self.other, "THEIR-1", "T-901")
        self.worker(self.repo, "MINE-1")
        out = self.fleet_from(self.repo, "status", "--wait", "--max", "1")
        self.assertNotIn("THEIR-1", out)
        self.assertIn("FLEET: the watcher ends after 1 s", out)
        self.waiting(self.repo, "MINE-1", "T-001")
        out = self.fleet_from(self.repo, "status", "--wait", "--max", "20")
        self.assertIn("MINE-1  WAITING", out)
        self.assertNotIn("THEIR-1", out)

    def test_the_watcher_ends_when_only_other_projects_workers_are_live(self):
        self.worker(self.other, "THEIR-1")
        out = self.fleet_from(self.repo, "status", "--watch", "--max", "20")
        self.assertTrue(out.startswith("FLEET: no worker is live"), out)

    def test_each_scope_has_its_own_watcher_and_memory(self):
        self.worker(self.repo, "MINE-1", started_by="X")
        self.worker(self.other, "THEIR-1", started_by="Y")
        a, a_log = self.watcher(self.repo, "X")
        b, b_log = self.watcher(self.other, "Y")
        self.waiting(self.repo, "MINE-1", "T-001", started_by="X")
        self.waiting(self.other, "THEIR-1", "T-901", started_by="Y")
        self.eventually(lambda: "TEMPO WAITING" in a_log.read_text() and "TEMPO WAITING" in b_log.read_text())
        self.end(a)
        again, again_log = self.watcher(self.repo, "X")
        time.sleep(1)
        self.assertIsNone(again.poll())
        self.assertIsNone(b.poll())
        self.assertEqual(again_log.read_text(), "")
        for log, mine, theirs in ((a_log, "MINE-1", "THEIR-1"), (b_log, "THEIR-1", "MINE-1")):
            text = log.read_text()
            self.assertEqual(text.count(f"{mine}  WAITING"), 1, text)
            self.assertNotIn(theirs, text)
            self.assertNotIn("a newer watcher", text)

    def test_a_newer_watcher_takes_over_in_the_same_scope(self):
        self.worker(self.repo, "MINE-1")
        first, log = self.watcher(self.repo, "X")
        second, _ = self.watcher(self.repo, "X")
        self.assertEqual(first.wait(20), 0)
        self.assertIn(f"FLEET: a newer watcher (pid {second.pid}) took over", log.read_text())
        spelt = self.other_case(self.repo)
        if spelt:
            third, _ = self.watcher(spelt, "X")
            self.assertEqual(second.wait(20), 0)
            self.assertIsNone(third.poll())

    def test_a_sessions_watchers_report_its_workers_once_between_them(self):
        self.worker(self.other, "D-1", status="DONE", started_by="X")
        self.fleet_from(self.repo, "start", "W-1", "--repo", self.other, "--", "add a thing")
        d = self.asks(self.other, "W-1", "T-001")
        term = self.until("W-1", {"RUNNING", "WAITING"})["terminal"]
        self.set_hc(term, status="idle")
        self.until("W-1", {"WAITING"})
        theirs = self.real_worker(self.other, "THEIR-1", "T-901", sid="Y")
        a, a_log = self.watcher(self.repo, "X")
        self.eventually(lambda: "TEMPO WAITING: T-001" in a_log.read_text())

        out = self.fleet_from(self.other, "resume", "W-1", "--", "go")
        self.assertIn(f"NOTIFY: the fleet watcher (pid {a.pid}) reports W-1's next change", out)
        out = self.fleet_from(self.other, "resume", "THEIR-1", "--", "go")
        self.assertIn("NOTIFY: no fleet watcher runs", out)
        b, b_log = self.watcher(self.other, "X")

        for folder, t in ((d, term), (theirs, test_fleet.tempo_fleet.load("THEIR-1")["terminal"])):
            self.state("wait", folder, "--clear")
            (folder / "esc-2.md").write_text("# Escalation\n")
            self.state("wait", folder, "esc-2.md")
            self.set_hc(t, status="idle")
        self.eventually(lambda: "esc-2.md" in a_log.read_text() + b_log.read_text()
                        and "THEIR-1  WAITING" in b_log.read_text(), timeout=30)
        time.sleep(1)
        self.assertIsNone(a.poll())
        self.assertIsNone(b.poll())
        both = a_log.read_text() + b_log.read_text()
        self.assertEqual(both.count("D-1  DONE"), 1, both)
        self.assertEqual(both.count("W-1  WAITING"), 2, both)
        asked = [x for x in both.splitlines() if x.startswith("TEMPO WAITING: T-001")]
        self.assertEqual(len(asked), 2, both)
        self.assertNotIn("THEIR-1", a_log.read_text())
        self.assertIn("THEIR-1  WAITING", b_log.read_text())
        # A's watcher gone: B's is the one NOTIFY names, and it repeats nothing
        self.end(a)
        out = self.fleet_from(self.repo, "resume", "W-1", "--", "and more")
        self.assertIn(f"NOTIFY: the fleet watcher (pid {b.pid}) reports W-1's next change", out)
        self.assertEqual(b_log.read_text().count("D-1  DONE") + a_log.read_text().count("D-1  DONE"), 1)

    def test_a_change_whose_print_failed_is_reported_by_the_next_watcher(self):
        self.worker(self.repo, "K-1", started_by="X")
        err = self.tmp / "watch-err.txt"
        with open(err, "w") as out:
            p = subprocess.Popen([PY, str(FLEET), "status", "--watch"], cwd=self.repo, env=self.session_env("X"),
                                 stdout=subprocess.PIPE, stderr=out)
        self.addCleanup(self.end, p)
        self.eventually(lambda: self.remembered(p.pid))
        p.stdout.close()  # nobody reads the watcher any more
        self.waiting(self.repo, "K-1", "T-001", started_by="X")
        self.assertNotEqual(p.wait(30), 0, err.read_text())
        self.assertIn("BrokenPipeError", err.read_text())
        out = self.watch_once(self.other)
        self.assertIn("K-1  WAITING", out)
        self.assertIn("\nTEMPO WAITING: T-001 TRIAGE ", out)
        out = self.watch_once(self.repo)
        self.assertNotIn("K-1  WAITING", out)
        self.assertNotIn("TEMPO WAITING", out)

    def test_a_late_poll_neither_repeats_nor_drops_a_change(self):
        fleet = test_fleet.tempo_fleet
        real_step = fleet.watch_step

        def poll(folder, **kw):
            os.chdir(folder)
            out = io.StringIO()
            # the fleet's own `time` only: a subprocess wait calls the global `time.sleep` too
            with contextlib.redirect_stdout(out), mock.patch.object(fleet, "time", mock.Mock(wraps=fleet.time, sleep=mock.Mock())):
                self.assertEqual(fleet.watch(**kw), 0)
            return out.getvalue()

        session = mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "X"})
        session.start()
        self.addCleanup(session.stop)
        for key, other_is_first in (("K-1", True), ("K-2", False)):
            self.worker(self.repo, key, status="WAITING", started_by="X")
            seen_by_other = []

            def late(*a, **kw):
                got = real_step(*a, **kw)
                with mock.patch.object(fleet, "watch_step", real_step):  # the change lands after the look
                    fleet.update(key, status="DONE")
                    if other_is_first:
                        seen_by_other.append(poll(self.other, max_s=1e-6))
                        os.chdir(self.repo)
                return got

            steps = [late]
            with mock.patch.object(fleet, "watch_step",
                                   side_effect=lambda *a, **kw: (steps.pop() if steps else real_step)(*a, **kw)):
                # past its --max after one look, and it still looks again before it ends
                first = poll(self.repo, max_s=1e-6)
            second = "".join(seen_by_other) if other_is_first else poll(self.other, max_s=1e-6)
            self.assertNotIn(f"{key}  WAITING", first + second)
            self.assertEqual((first + second).count(f"{key}  DONE"), 1, (first, second))
            self.assertIn(f"{key}  DONE", second if other_is_first else first)

    def test_a_repo_typed_in_another_case_is_the_same_repo(self):
        repo = self.git_repo("CaseRepo")
        spelt = self.other_case(repo)
        if not spelt:
            self.skipTest("the disk tells letter cases apart")
        self.fleet_from(repo, "start", "K-9", "--repo", spelt, "--", "x", sid="Y")
        self.until("K-9", {"RUNNING"})
        for folder in (repo, spelt):
            self.assertIn("K-9  RUNNING", self.fleet_from(folder, "status", sid="Z"), folder)
            self.assertIn("K-9  RUNNING", self.fleet_from(folder, "status", "K-9", sid="Z"), folder)
        self.assertIn("SENT: K-9", self.fleet_from(repo, "resume", "K-9", "--", "go", sid="Z"))
        self.until("K-9", {"RUNNING"})  # with no task folder it is STARTING until a look sees it work (#281)
        self.assertIn("SENT: K-9", self.fleet_from(repo, "answer", "K-9", "--", "go", sid="Z"))
        _, log = self.watcher(spelt, "Z")
        self.fleet_from(repo, "stop", "K-9")
        self.eventually(lambda: "K-9  ABORTED" in log.read_text())

    def watch_once(self, folder, sid="X"):
        return self.fleet_from(folder, "status", "--watch", "--max", "1", sid=sid)

    def test_a_worker_that_ended_before_the_first_watcher_of_its_scope_is_reported_once(self):
        self.worker(self.repo, "OLD-1", status="DONE", created=time.time() - 3600)  # long ended, never watched
        self.worker(self.repo, "K-1", status="FAILED", started_by="X", repo_id=str(self.repo / ".git"))
        self.worker(self.other, "THEIR-1", status="FAILED", started_by="Y", repo_id=str(self.other / ".git"))
        time.sleep(0.05)
        out = self.watch_once(self.repo)
        self.assertIn("K-1  FAILED", out)
        self.assertNotIn("OLD-1", out)
        self.assertNotIn("THEIR-1", out)
        self.assertNotIn("K-1", self.watch_once(self.repo))

    def test_a_new_scope_reports_what_no_watcher_saw_and_nothing_a_watcher_did(self):
        since = time.time() - 600
        fleet = self.tmp / "cache" / "fleet"
        self.worker(self.repo, "BEFORE", status="DONE", created=since - 3600)
        seen = self.worker(self.repo, "SEEN", status="DONE", created=since + 1)
        self.worker(self.repo, "UNSEEN", status="FAILED", created=since + 2)
        # the one machine-wide memory an older fleet left
        state_seed.seed_record("watcher", "fleet",
                               {"since": since, "seen": {"SEEN": test_fleet.tempo_fleet.watch_sig(seen, None, "DONE")}},
                               cache=self.tmp / "cache")
        out = self.watch_once(self.repo, sid="Z")
        self.assertIn("UNSEEN  FAILED", out)
        self.assertNotIn("BEFORE", out)
        self.assertNotIn("SEEN  DONE", out.replace("UNSEEN", ""))
        # the next chat: Z's watcher reported UNSEEN, so only what ended between the two is new
        self.worker(self.repo, "BETWEEN", status="DONE", started_by="Z")
        out = self.watch_once(self.repo, sid="W")
        self.assertIn("BETWEEN  DONE", out)
        for key in ("BEFORE", "SEEN ", "UNSEEN"):
            self.assertNotIn(key, out)

    def test_an_old_git_that_echoes_unknown_options_does_not_merge_repos(self):
        git = self.bin / "git"
        git.write_text(f"""#!{PY}
import subprocess, sys
a = sys.argv[1:]
old = [x for x in a if x.startswith("--path-format")]  # git < 2.31 prints an option it does not know, and exits 0
for x in old:
    print(x, flush=True)
sys.exit(subprocess.call([{shutil.which("git")!r}] + [x for x in a if x not in old]))
""")
        git.chmod(0o755)
        sub = self.repo / "a"
        sub.mkdir()
        self.worker(self.repo, "MINE-1")
        self.worker(self.other, "THEIR-1")
        for folder in (self.repo, sub):
            out = self.fleet_from(folder, "status")
            self.assertEqual([x.split("  ")[0] for x in out.splitlines()], ["MINE-1"], folder)

    # ---- status and the control words
    def test_status_lists_only_workers_in_scope(self):
        self.worker(self.repo, "MINE-1")
        self.waiting(self.other, "THEIR-1", "T-901")
        out, opened = self.audited(self.repo, self.other, "status")
        self.assertEqual([x.split("  ")[0] for x in out.splitlines()], ["MINE-1"])
        self.assertEqual(opened, [])
        out, opened = self.audited(self.repo, self.other, "status", "--json")
        self.assertEqual([r["key"] for r in json.loads(out)], ["MINE-1"])
        self.assertEqual(opened, [])
        state_seed.drop_record("fleet", "MINE-1", cache=self.tmp / "cache")
        self.assertEqual(self.fleet_from(self.repo, "status").strip(), "FLEET: no workers")
        self.assertEqual(json.loads(self.fleet_from(self.repo, "status", "--json")), [])

    def test_control_words_refuse_another_projects_worker(self):
        self.real_worker(self.other, "THEIR-1", "T-901", sid="Y")
        self.stop_supervisor("THEIR-1")
        def rec():
            return state_seed.read_record("fleet", "THEIR-1", cache=self.tmp / "cache")

        before, sent = rec(), self.hc()["sent"]
        for args in (("status", "THEIR-1"), ("status", "THEIR-1", "--json"), ("status", "--wait", "THEIR-1"),
                     ("answer", "THEIR-1", "--", "go"), ("resume", "THEIR-1"), ("resume", "THEIR-1", "--", "go"),
                     ("answer", "THEIR-1")):
            out, opened = self.audited(self.repo, self.other, *args, code=1)
            self.assertEqual(out.strip(), "tempo_fleet: THEIR-1 belongs to another project: run this from "
                             f"{self.other}", args)
            self.assertEqual(opened, [], args)
        self.assertEqual(rec(), before)
        self.assertEqual(self.hc()["sent"], sent)

    def test_control_words_work_on_a_worker_in_scope(self):
        d = self.real_worker(self.repo, "MINE-1", "T-001", sid="Y")
        out = self.fleet_from(self.repo, "status", "MINE-1")
        self.assertIn(f"TEMPO WAITING: T-001 TRIAGE {d.as_posix()}/esc-1.md", out)
        self.assertEqual(json.loads(self.fleet_from(self.repo, "status", "MINE-1", "--json"))["key"], "MINE-1")
        self.assertIn("MINE-1  WAITING", self.fleet_from(self.repo, "status", "--wait", "MINE-1"))
        self.assertIn("SENT: MINE-1", self.fleet_from(self.repo, "answer", "MINE-1", "--", "go"))
        self.assertIn("SENT: MINE-1", self.fleet_from(self.repo, "resume", "MINE-1", "--", "and more"))

    def test_a_worker_started_with_repo_elsewhere_belongs_to_its_session_and_to_its_repo(self):
        self.fleet_from(self.repo, "start", "K-1", "--repo", self.other, "--", "add a thing")
        rec = self.until("K-1", {"RUNNING"})
        self.assertEqual((rec["started_by"], rec["repo_id"]), ("X", str(self.other / ".git")))
        self.asks(self.other, "K-1", "T-901")
        self.set_hc(rec["terminal"], status="idle")
        self.until("K-1", {"WAITING"})
        self.assertIn("K-1  WAITING", self.fleet_from(self.repo, "status", "--watch", "--max", "1"))
        self.assertIn("K-1  WAITING", self.fleet_from(self.repo, "status"))
        self.assertIn("TEMPO WAITING", self.fleet_from(self.repo, "status", "K-1"))
        self.assertEqual(self.fleet_from(self.repo, "status", sid="Z").strip(), "FLEET: no workers")
        self.fleet_from(self.repo, "status", "K-1", sid="Z", code=1)
        self.assertIn("K-1  WAITING", self.fleet_from(self.other, "status", sid="Y"))
        self.assertIn("SENT: K-1", self.fleet_from(self.repo, "answer", "K-1", "--", "go"))
        self.assertIn("SENT: K-1", self.fleet_from(self.repo, "resume", "K-1", "--", "and more"))

    def test_worktrees_and_subfolders_are_the_same_repo(self):
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", "base")
        wt, sub = self.tmp / "linked", self.repo / "a" / "b"
        self.git(self.repo, "worktree", "add", "-q", wt)
        sub.mkdir(parents=True)
        self.worker(self.repo, "ON-MAIN")
        self.worker(wt, "ON-TREE")
        self.worker(sub, "ON-SUB")
        for folder in (self.repo, wt, sub):
            out = self.fleet_from(folder, "status")
            self.assertEqual([x.split("  ")[0] for x in out.splitlines()], ["ON-MAIN", "ON-SUB", "ON-TREE"], folder)
        # an inherited GIT_DIR does not decide which repo a folder belongs to
        out = self.fleet_from(self.repo, "status", GIT_DIR=str(self.other / ".git"), GIT_WORK_TREE=str(self.other))
        self.assertIn("ON-MAIN", out)
        # the repo id stored at start still matches once the worktree is gone
        self.fleet_from(self.repo, "start", "GONE-1", "--repo", wt, "--", "add a thing", sid="Y")
        self.until("GONE-1", {"RUNNING"})
        self.git(self.repo, "worktree", "remove", "--force", wt)
        self.assertIn("GONE-1", self.fleet_from(self.repo, "status"))

    def test_a_workspace_root_and_a_folder_outside_git(self):
        ws, plain = self.tmp / "ws", self.tmp / "plain"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text("version: 1\n")
        (ws / "docs").mkdir()
        plain.mkdir()
        self.worker(ws, "WS-1")
        for folder in (ws, ws / "docs"):
            self.assertIn("WS-1", self.fleet_from(folder, "status"), folder)
        self.assertEqual(self.fleet_from(plain, "status").strip(), "FLEET: no workers")
        self.worker(self.repo, "FROM-PLAIN", started_by="X")
        self.assertEqual([x.split("  ")[0] for x in self.fleet_from(plain, "status").splitlines()], ["FROM-PLAIN"])

    def test_an_old_record_is_matched_by_repo_and_an_unset_session_matches_nothing(self):
        self.worker(self.repo, "MINE-1")
        self.worker(self.other, "THEIR-1")
        self.worker(self.other, "THEIR-2", started_by=None)
        for sid in ("X", None, ""):
            env = {"CLAUDE_CODE_SESSION_ID": ""} if sid == "" else {}
            out = self.fleet_from(self.repo, "status", sid=sid, **env)
            self.assertEqual([x.split("  ")[0] for x in out.splitlines()], ["MINE-1"], repr(sid))

    # ---- NOTIFY and start
    def test_notify_does_not_count_another_scopes_watcher(self):
        self.worker(self.other, "THEIR-1")
        b, _ = self.watcher(self.other, "Y")
        out = self.fleet_from(self.repo, "start", "K-1", "--repo", self.repo, "--", "add a thing")
        self.assertIn(test_fleet.NO_WATCHER, out)
        a, _ = self.watcher(self.repo, "X")
        out = self.fleet_from(self.repo, "resume", "K-1", "--", "go")
        self.assertIn(f"NOTIFY: the fleet watcher (pid {a.pid}) reports K-1's next change", out)
        self.assertIsNone(b.poll())

    def test_notify_for_a_worker_out_of_the_callers_scope_names_its_repo(self):
        out = self.fleet_from(self.repo, "start", "K-1", "--repo", self.other, "--", "add a thing", sid=None)
        line = [x for x in out.splitlines() if x.startswith("NOTIFY:")]
        self.assertEqual(line, [f"NOTIFY: K-1 belongs to {self.other}: run the fleet watcher from there with the "
                                "Monitor tool (timeout_ms at its maximum; arm it again when it expires or exits): "
                                + shlex.join([sys.executable, str(FLEET), "status", "--watch"])])

    def test_start_on_a_key_live_in_another_project_says_to_pick_another(self):
        self.worker(self.other, "THEIR-1")
        out = self.fleet_from(self.repo, "start", "THEIR-1", "--repo", self.repo, "--", "x", code=1)
        self.assertEqual(out.strip(), "tempo_fleet: THEIR-1 is already in the fleet: another project uses that key; "
                         "pick another one")

    def test_a_linked_worktrees_worker_counts_against_the_repos_cap(self):
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")
        wt = self.tmp / "linked"
        self.git(self.repo, "worktree", "add", "-q", wt)
        self.worker(wt, "WT-1", status="PAUSED")
        mine = self.record("MINE-1", status="QUEUED", cap=1)
        self.assertEqual(tempo_fleet.slot_wait(mine), "slot: 1 of 1 tasks running (WT-1), repo limit")

    # ---- what keeps its reach
    def test_other_projects_workers_count_toward_the_limit_and_after_not_the_cap(self):
        self.config("limits:\n  max_parallel_tasks: 1\n")
        self.fleet_from(self.other, "start", "THEIR-1", "--repo", self.other, "--", "theirs", sid="Y")
        self.until("THEIR-1", {"RUNNING"})
        out = self.fleet_from(self.repo, "start", "MINE-1", "--repo", self.repo, "--", "x")
        self.assertNotIn("slot:", out)  # their worker takes no slot of this repo's cap (#309)
        out = self.fleet_from(self.repo, "start", "MINE-2", "--repo", self.repo, "--after", "THEIR-1", "--", "x")
        self.assertIn("after THEIR-1", out)
        self.worker(self.other, "THEIR-2", status="LIMIT", limit_until=time.time() + 3600)
        out = self.fleet_from(self.repo, "start", "MINE-3", "--repo", self.repo, "--", "x")
        self.assertIn("usage limit", out)
        self.fleet_from(self.repo, "stop", "THEIR-1")
        self.assertIn("THEIR-1 ended ABORTED", self.until("MINE-2", {"FAILED"})["reason"])

    def test_stop_and_repair_keep_their_reach(self):
        self.assertEqual(self.fleet_from(self.repo, "status").strip(), "FLEET: no workers")
        self.worker(self.other, "THEIR-1")
        self.assertIn("STOP: THEIR-1 ABORTED", self.fleet_from(self.repo, "stop", "THEIR-1"))
        self.fleet_from(self.other, "start", "THEIR-2", "--repo", self.other, "--", "theirs", sid="Y")
        os.killpg(self.until("THEIR-2", {"RUNNING"})["supervisor_pid"], signal.SIGKILL)
        self.assertIn("REPAIRED: THEIR-2", self.fleet_from(self.repo, "repair"))
        self.assertIn("STOP: THEIR-2 ABORTED", self.fleet_from(self.repo, "stop", "--all"))

    # ---- scripts that act for Jorge
    def test_unscoped_access_does_not_reach_a_worker(self):
        (self.bin / "claude").write_text(ENV_CLAUDE.replace("#!PY", "#!" + PY, 1))
        self.fleet_from(self.repo, "start", "K-1", "--repo", self.repo, "--backend", "headless", "--", "x",
                        TEMPO_FLEET_SCOPE="all")
        f = self.fake / "worker-env.json"
        self.eventually(f.exists)
        env = json.loads(f.read_text())
        self.assertEqual(env["TEMPO_FLEET"], "K-1")
        self.assertNotIn("TEMPO_FLEET_SCOPE", env)

    def test_distill_settles_a_worker_from_any_folder(self):
        d = self.task("K-1", tid="T-001")
        (self.other / ".tempo").mkdir()
        d = Path(shutil.move(d, self.other / ".tempo" / "T-001"))
        s = tempo_state.read(d)
        s.update(status="DROPPED", dropped={"why": "done elsewhere"})
        state_seed.seed_task(d.parent, d.name, s)
        old = time.time() - 20 * 86400
        for f in (d, *d.rglob("*")):
            os.utime(f, (old, old))
        state_seed.set_written(d, old, events=True)
        self.worker(self.other, "K-1", status="WAITING", backend="headless", task="T-001",
                    created=time.time() - 30 * 86400, runs=[{"start": old - 9, "end": old}], fleet={})
        r = self.run_from(self.repo, DISTILL, "apply", "--repo", self.other, "--abandoned", "T-001",
                          "--abandoned-after", "1", "--archive", TEMPO_FLEET_NOTIFY="0")
        self.assertIn("ARCHIVED T-001 -> ", r.stdout)
        rec = state_seed.read_record("fleet", "K-1", cache=self.tmp / "cache")
        self.assertEqual((rec["status"], rec["reason"]), ("ABORTED", "dropped: done elsewhere"))

    def test_a_campaign_reaches_its_nodes_from_any_folder(self):
        machine = self.tmp / "machine.json"
        machine.write_text(json.dumps({"free_pct": 50, "swap_mb": 0, "load_per_cpu": 0.5, "emulators": 0}))
        self.env.update(TEMPO_CAMPAIGN_POLL="0.2", TEMPO_CAMPAIGN_MACHINE=str(machine))
        plain = self.tmp / "plain"
        plain.mkdir()

        def plan(cid):
            f = self.other / ".tempo" / "campaigns" / cid / "plan.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"version": 1, "id": cid, "title": "Camp", "repo": str(self.other),
                                     "source": {"kind": "pasted", "ref": None}, "backend": None,
                                     "nodes": [test_campaign.node("NODE-A")], "edges": []}))
            return f

        def campaign_rec():
            return state_seed.read_record("campaign", "camp-1", cache=self.tmp / "cache")

        def end_campaign():
            pid = campaign_rec().get("supervisor_pid")
            r = subprocess.run(["ps", "-o", "command=", "-p", str(pid or 0)], capture_output=True, text=True)
            if "_supervise camp-1" in r.stdout:
                os.killpg(pid, signal.SIGKILL)

        # no session id and a folder of no repo: only the campaign's own access lets its supervisor see the node
        self.run_from(plain, CAMPAIGN, "start", plan("camp-1"), sid=None)
        self.addCleanup(end_campaign)
        self.eventually(lambda: (test_fleet.tempo_fleet.load("NODE-A") or {}).get("terminal"), timeout=30)
        rec = test_fleet.tempo_fleet.load("NODE-A")
        self.asks(Path(rec["cwd"]), "NODE-A", "T-901")
        self.set_hc(rec["terminal"], status="idle")
        self.eventually(lambda: campaign_rec()["nodes"]["NODE-A"]["status"] == "WAITING", timeout=30)

        r = self.run_from(self.repo, CAMPAIGN, "answer", "camp-1", "NODE-A", "--", "go")
        self.assertIn("SENT: NODE-A", r.stdout)
        self.eventually(lambda: campaign_rec()["nodes"]["NODE-A"]["status"] != "WAITING", timeout=30)
        r = self.run_from(self.repo, CAMPAIGN, "resume", "camp-1", "NODE-A", "--", "and more")
        self.assertIn("SENT: NODE-A", r.stdout)
        r = self.run_from(self.repo, CAMPAIGN, "start", plan("camp-2"), code=1)
        self.assertIn("NODE-A live in the fleet", r.stdout + r.stderr)
        r = self.run_from(self.repo, CAMPAIGN, "stop", "camp-1")
        self.assertIn("STOP: NODE-A ABORTED", r.stdout)

    # ---- docs
    def test_the_fleet_command_states_the_scope(self):
        lines = (test_fleet.PLUGIN / "commands" / "fleet.md").read_text(encoding="utf-8").splitlines()
        start = next(i for i, x in enumerate(lines) if x.startswith("2. Control words."))
        stop = next(i for i, x in enumerate(lines) if x.startswith("3. "))
        step2 = "\n".join(lines[start:stop])
        step9 = next(x for x in lines if x.startswith("9. "))
        for step in (step2, step9):
            self.assertIn("only workers this session or this repo started", step)
            for word in ("`status`", "`answer`", "`resume`", "watcher", "question", "relay", "refused",
                         "do not work around"):
                self.assertIn(word, step)
        self.assertNotIn("it watches every worker", step9)
        self.assertIn("A watcher of another session does not count. This session's watcher in another repo counts "
                      "only for the workers this session started: `NOTIFY:` names it for those, and each of their "
                      "changes is printed once, by one of this session's watchers.", step9)

    def test_onto_reads_a_workspace_worker_from_its_root(self):
        ws = self.tmp / "W"
        (ws / ".tempo").mkdir(parents=True)
        (ws / ".tempo" / "workspace.yaml").write_text("version: 1\n")
        api = self.git_repo("W/api")
        self.worker(ws, "WS-1")
        out = self.fleet_from(api, "status", "WS-1", sid="Z", code=1)
        self.assertEqual(out.strip(), f"tempo_fleet: WS-1 belongs to another project: run this from {ws}")
        self.assertIn("WS-1  RUNNING", self.fleet_from(ws, "status", "WS-1", sid="Z"))
        skill = (test_fleet.PLUGIN / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("IF it exits 1 with `belongs to another project: run this from <folder>`, THEN read it once "
                      "from there, `(cd <folder> && <fleet> status <KEY>)`, and judge that line the same way; IF that "
                      "fails too, THEN stop and tell Jorge that fleet worker <KEY> may still drive the task. This is "
                      "for this check only: never answer or resume the worker that way.", skill)

    def test_campaign_step_10_says_where_to_read_a_node(self):
        text = (test_fleet.PLUGIN / "commands" / "campaign.md").read_text(encoding="utf-8")
        lines = [x for x in text.splitlines() if "<fleet> status <KEY>" in x]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertIn("when it says the KEY belongs to another project, run it from the repo it names, "
                          "`(cd <repo> && <fleet> status <KEY>)`", line)
        self.worker(self.other, "THEIR-1", status="STALLED", reason="quiet for 45 min", started_by="Y")
        self.assertIn(f"run this from {self.other}", self.fleet_from(self.repo, "status", "THEIR-1", code=1))
        out = self.fleet_from(self.other, "status", "THEIR-1")
        self.assertIn("quiet for 45 min", out)
        self.assertIn("attach:", out)


if __name__ == "__main__":
    unittest.main()
