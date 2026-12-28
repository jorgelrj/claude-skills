"""Tests for the dashboard server (tempo_dash.py) and the event log tempo_state.py and tempo_run.py feed it.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders; TEMPO_CACHE points at one, so the real ~/.cache/tempo is never touched.
"""
import contextlib
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import _inproc  # noqa: E402
import notify_standin
import state_seed
import tempo_state  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
CACHE = tempfile.mkdtemp(prefix="tempo-dash-test-")
os.environ["TEMPO_CACHE"] = CACHE  # before the import: tempo_procs reads it once
sys.path.insert(0, str(SCRIPTS))
import tempo_dash  # noqa: E402
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402

KEYS = {"tag", "task", "dir", "checkout", "mtime", "alive", "state", "agents", "runs", "procs",
        "waiting_text", "qa_progress", "results", "files", "criteria", "section", "reason", "issues", "pr_live", "owners"}


def tearDownModule():
    shutil.rmtree(CACHE, ignore_errors=True)


def script(name, *args, cache, **env):
    """Run one of the scripts on a temp cache and with no owning session."""
    e = {**os.environ, "TEMPO_CACHE": str(cache), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0", **env}
    if name == "tempo_state.py":
        return _inproc.run_main(tempo_state.main, [*map(str, args)], env=e,
                                patches=((tempo_procs, "HOME_CACHE", Path(cache)),))
    return subprocess.run([sys.executable, str(SCRIPTS / name), *map(str, args)], capture_output=True, text=True,
                          env=e)


def make_task(d, status="RUNNING", **extra):
    state = {"version": 1, "task": d.name, "stage": "BUILD", "status": status, "waiting": None,
             "agents": {}, "children": {}, **extra}
    state_seed.seed_task(d.parent, d.name, state)
    return d


def end_with(case, cache):
    """Register the forced end of the server dash.json names now: a `stop` that the code under test gets wrong ends
    nothing. Call it right after the command that may have started one."""
    try:
        pid = int(json.loads((cache / "dash.json").read_text())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return

    def end():
        if "tempo_dash.py" in (tempo_procs.snapshot().get(pid) or {}).get("command", ""):  # not another's by now
            tempo_os.kill(pid, force=True)
    case.addCleanup(end)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-dash-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        tempo_dash.OWNED[0] = 0.0
        self.root = self.tmp / "root"
        self.root.mkdir()
        home = mock.patch.object(Path, "home", return_value=self.tmp / "home")  # no read of the real ~/.claude
        home.start()
        self.addCleanup(home.stop)
        env = mock.patch.dict(os.environ)  # nor of the config folder the caller's shell names
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        live = mock.patch.object(tempo_dash, "LIVE_FILE", self.tmp / "cache" / "pr-live.json")
        live.start()
        self.addCleanup(live.stop)
        tempo_dash.META.clear()
        tempo_dash.MODELS.clear()
        tempo_dash.SCANNED[0] = 0.0

    def serve(self, *roots):
        srv = tempo_dash.server(0, roots or [self.root])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]

    def get(self, path, method="GET", host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, headers={"Host": host} if host else {})
        r = c.getresponse()
        body = r.read().decode("utf-8")
        c.close()
        return r.status, body, r

    def tasks(self, query=""):
        status, body, _ = self.get("/api/tasks" + query)
        self.assertEqual(status, 200)
        return {t["task"]: t for t in json.loads(body)["tasks"]}


class HomeFolder(Base):
    def test_a_folder_that_holds_only_the_store_lists_nothing(self):
        home = self.tmp / "home"
        (home / ".tempo").mkdir(parents=True)
        (home / ".tempo" / "tempo.db").write_bytes(b"")
        bad = []
        self.assertEqual(tempo_dash.tasks([str(home)], 0, unreadable=bad, registered=False), [])
        self.assertEqual(bad, [])


class ArchivedChildren(Base):
    def test_a_child_in_the_archive_is_not_listed_and_lifts_no_parent(self):
        child = self.root / ".tempo" / "archive" / "T-002"
        parent = make_task(self.root / ".tempo" / "T-001", children={"api": {"folder": str(child)}})
        make_task(child, status="WAITING-ON-JORGE", waiting="esc-1.md", parent=str(parent))
        found = tempo_dash.tasks([str(self.root)], 0, registered=False)
        self.assertEqual([t["task"] for t in found], ["T-001"])
        self.assertNotEqual(found[0]["section"], "needs")

    @unittest.skipIf(os.name == "nt", "a symlink needs a right")
    def test_the_same_where_the_tempo_folder_is_a_link(self):
        (self.root / "data").mkdir()
        (self.root / ".tempo").symlink_to(self.root / "data")
        self.test_a_child_in_the_archive_is_not_listed_and_lifts_no_parent()


class StateEvents(Base):
    def test_state_commands_write_events(self):
        d, cache = self.tmp / "repo" / ".tempo" / "T-001", self.tmp / "cache"

        def state(*args, code=0):
            r = script("tempo_state.py", args[0], d, *args[1:], cache=cache)
            self.assertEqual(r.returncode, code, r.stderr)
            return r

        state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "Title", "--base-branch", "main",
              "--base-commit", "abc", "--review-limit", "1")
        state("agent", "start", "a1", "--label", "builder-wo-01", "--output", ".tempo/T-001/report-01.md",
              "--prompt", ".tempo/T-001/prompts/builder-wo-01.md")
        state("agent", "start", "a2", "--label", "scout-CODE", "--output", ".tempo/T-001/explore/CODE.md")
        state("show")
        state("tracker")
        state("log", "TRIAGE", "report-01.md", "PASS")
        state("bump", "review")
        (d / "review").mkdir()
        (d / "review" / "correctness-r1.md").write_text("x")  # round 1 ran: the next bump counts round 2
        state("bump", "review", code=1)
        state("bump", "review")  # HELD: the extension round takes the count exit 1 held
        state("wait", "esc-1.md")
        self.assertIn("CLEARED: 1 agent(s)", state("set", "--status", "ABORTED").stdout)

        ev = tempo_state.events(d)
        self.assertEqual([e["ev"] for e in ev],
                         ["init", "agent", "agent", "log", "bump", "bump", "bump", "wait", "set"])
        for e in ev:
            self.assertEqual(list(e)[0], "at")
            self.assertRegex(e["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
            self.assertFalse({"dir", "cmd"} & set(e))
        self.assertEqual({k: v for k, v in ev[1].items() if k != "at"},
                         {"ev": "agent", "action": "start", "id": "a1", "label": "builder-wo-01",
                          "output": ".tempo/T-001/report-01.md", "prompt": ".tempo/T-001/prompts/builder-wo-01.md",
                          "state": "TRIAGE/RUNNING"})
        self.assertEqual(ev[0]["task"], "T-001")
        self.assertEqual({k: v for k, v in ev[3].items() if k != "at"},
                         {"ev": "log", "stage": "TRIAGE", "artifact": "report-01.md", "result": "PASS",
                          "closed": ["a1"], "state": "TRIAGE/RUNNING"})
        self.assertNotIn("closed", ev[4])
        self.assertEqual(ev[7]["state"], "TRIAGE/WAITING-ON-JORGE")
        self.assertEqual((ev[8]["closed"], ev[8]["state"]), (["a2"], "TRIAGE/ABORTED"))

        st = tempo_state.read(d)
        self.assertEqual((st["status"], st["agents"], st["counters"]["review"]), ("ABORTED", {}, 2))  # the HELD bump counts nothing
        self.assertIn("# Task State: T-001", tempo_state.render(tempo_state.read(d)))
        self.assertEqual([p.name for p in d.iterdir() if p.name.endswith(".tmp")], [])

    def test_the_other_commands_write_events_too(self):
        d, cache = self.tmp / "repo" / ".tempo" / "T-001", self.tmp / "cache"

        def state(*args):
            r = script("tempo_state.py", args[0], d, *args[1:], cache=cache)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

        state("init", "--task", "T-001", "--flow", "FEATURE", "--title", "T", "--base-branch", "main", "--base-commit", "abc")
        for aid, out in (("s1", "explore/A.md"), ("s2", "explore/B.md"), ("r1", "review/correctness-r1.md"),
                         ("r2", "review/security-r2.md"), ("b1", "report-01.md")):
            state("agent", "start", aid, "--label", "x-" + aid, "--output", out)
        state("agent", "done", "b1")
        state("log", "EXPLORE", "context.md", "PASS")
        state("log", "REVIEW", "findings-r1.md", "PASS")
        state("wo", "WO-01", "--status", "BUILDING")
        state("child", "api", "--folder", self.tmp / "child")
        state("decide", "SCOPE", "--question", "q", "--choice", "c", "--why", "w")
        state("wait", "esc-1.md")
        self.assertEqual(state("wait", "--clear"), f"STATE: {d.as_posix()}  STAGE: TRIAGE  STATUS: RUNNING\n")
        ev = tempo_state.events(d)[6:]
        for e in ev:
            e.pop("at")
            e["state"] = e["state"].split("/")[1]
        self.assertEqual(ev, [
            {"ev": "agent", "action": "done", "id": "b1", "state": "RUNNING"},
            {"ev": "log", "stage": "EXPLORE", "artifact": "context.md", "result": "PASS", "closed": ["s1", "s2"],
             "state": "RUNNING"},
            {"ev": "log", "stage": "REVIEW", "artifact": "findings-r1.md", "result": "PASS", "closed": ["r1"],
             "state": "RUNNING"},
            {"ev": "wo", "wo": "WO-01", "status": "BUILDING", "state": "RUNNING"},
            {"ev": "child", "repo": "api", "folder": str(self.tmp / "child"), "state": "RUNNING"},
            {"ev": "decide", "kind": "SCOPE", "question": "q", "choice": "c", "why": "w", "state": "RUNNING"},
            {"ev": "wait", "file": "esc-1.md", "state": "WAITING-ON-JORGE"},
            {"ev": "wait", "clear": True, "state": "RUNNING"}])

    def test_run_survives_a_missing_task_folder(self):
        gone = self.tmp / "repo" / ".tempo" / "T-404"
        r = script("tempo_run.py", "--task", gone, "--label", "unit", "--", "true", cache=self.tmp / "cache",
                   TMPDIR=str(self.tmp), TEMPO_LOCK_DIR=str(self.tmp / "locks"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(gone.exists())

    def test_run_writes_a_run_event(self):
        d = make_task(self.tmp / "repo" / ".tempo" / "T-002")
        r = script("tempo_run.py", "--task", d, "--label", "unit", "--", "true", cache=self.tmp / "cache",
                   TMPDIR=str(self.tmp), TEMPO_LOCK_DIR=str(self.tmp / "locks"))
        self.assertEqual(r.returncode, 0, r.stderr)
        e, end = tempo_state.events(d)
        self.assertEqual((end["ev"], end["id"], end["exit"]), ("run-end", e["id"], 0))
        self.assertEqual((e["ev"], e["label"], e["heavy"], Path(e["dir"]).name), ("run", "unit", False, e["id"]))
        self.assertTrue(Path(e["dir"]).is_absolute() and e["id"].startswith("tempo-run-"))
        self.serve(self.tmp / "repo")
        self.assertEqual([(x["id"], x["state"], x["result"][:9]) for x in self.tasks()["T-002"]["runs"]],
                         [(e["id"], "done", "RUN: unit")])

    def test_event_never_raises(self):
        tempo_procs.event(self.tmp / "no-such-folder", ev="x")
        self.assertFalse((self.tmp / "no-such-folder").exists())
        tempo_procs.event(self.tmp, ev="x", bad=object())  # not JSON: dropped, no exception
        self.assertFalse((self.tmp / "events.jsonl").exists())


class Api(Base):
    def test_lists_tasks_of_a_root(self):
        make_task(self.root / ".tempo" / "T-001")
        child = make_task(self.tmp / "elsewhere" / "S-1", status="DONE")
        old = make_task(self.root / "repo" / ".tempo" / "T-002", status="DONE")
        parent = make_task(self.root / "repo" / ".tempo" / "T-003", children={"s1": {"folder": str(child)}})
        state_seed.break_state(make_task(self.root / "repo" / ".tempo" / "broken"))
        for p in (old, child):
            state_seed.set_written(p, time.time() - 3 * 86400)
        self.serve()

        status, body, r = self.get("/api/tasks")
        data = json.loads(body)
        self.assertEqual((status, r.getheader("Content-Type"), r.getheader("Cache-Control")),
                         (200, "application/json", "no-store"))
        self.assertEqual(set(data), {"now", "host", "tasks", "unreadable"})
        [broken] = data["unreadable"]
        self.assertEqual(broken["dir"], str(self.root / "repo" / ".tempo" / "broken"))
        self.assertIn("a stored value cannot be read", broken["why"])
        got = {t["task"]: t for t in data["tasks"]}
        self.assertEqual(set(got), {"T-001", "T-003", "S-1"})  # the old DONE task is out, the child is always in
        for t in got.values():
            self.assertEqual(set(t), KEYS)
        t = got["T-003"]
        self.assertEqual((t["dir"], t["checkout"], t["tag"], t["alive"]),
                         (str(parent), "repo", tempo_procs.tag(parent), None))
        self.assertEqual(t["state"], tempo_state.read(parent))
        self.assertEqual(set(self.tasks("?hours=0")), {"T-001", "T-002", "T-003", "S-1"})

    def test_details_of_a_task(self):
        d = make_task(self.root / ".tempo" / "T-001", waiting="esc-1.md")
        gone = make_task(self.root / ".tempo" / "T-002")
        state_seed.seed_session(999999999, [gone])  # the session that worked on it does not run any more
        state_seed.seed_session(os.getpid(), [d])  # the session that resumed it
        claude = mock.patch.object(tempo_procs, "is_claude", lambda pid, table: pid == os.getpid())
        claude.start()
        self.addCleanup(claude.stop)
        (d / "esc-1.md").write_text("\n".join(f"line {n}" for n in range(40)))
        (d / "qa").mkdir()
        (d / "qa" / "progress.md").write_text("09:20 AC-1 PASS (1 of 2)\n09:21 AC-2 BLOCKED (1 of 2)\n\n")
        (d / "qa-r1.md").write_text("# QA Report\n\n## 5 Result\nFAIL\n")
        (d / "findings-r1.md").write_text("## 6 Result\n- PASS. PASS means no confirmed HIGH finding remains.\n")
        (d / "report-01.md").write_text("## 1 Summary\n- Result: BLOCKED\n- What changed\n")
        (d / "repro.md").write_text("## 2 Reproduction\n- Result: NOT REPRODUCED\n")
        (d / "task.md").write_text("# Task Card\n## 1 Request\n")
        (d / "worktrees" / "wo-01").mkdir(parents=True)
        (d / "worktrees" / "wo-01" / "README.md").write_text("x")
        (d / "a" / "b" / "c").mkdir(parents=True)
        (d / "a" / "b" / "ok.txt").write_text("x")
        (d / "a" / "b" / "c" / "deep.txt").write_text("x")
        (d / "shot.png").write_text("x")
        self.serve()
        self.assertIs(self.tasks()["T-002"]["alive"], False)
        t = self.tasks()["T-001"]
        self.assertIs(t["alive"], True)
        self.assertEqual(t["waiting_text"].splitlines()[-1], "line 29")
        self.assertEqual(t["qa_progress"], "09:21 AC-2 BLOCKED (1 of 2)")
        self.assertEqual(t["results"], {"qa-r1.md": "FAIL", "findings-r1.md": "PASS", "report-01.md": "BLOCKED",
                                        "repro.md": "NOT REPRODUCED"})
        self.assertEqual(t["files"], sorted(["a/b/ok.txt", "esc-1.md", "findings-r1.md", "qa-r1.md", "qa/progress.md",
                                             "report-01.md", "repro.md", "task.md"]))

    def test_procs_never_carry_the_command(self):
        d = make_task(self.root / ".tempo" / "T-001")
        tempo_procs.save_ledger(d, [
            {"label": "db", "pid": os.getpid(), "pgid": 1, "started_at": 5.0, "log": "/x/db.log", "cwd": "/x",
             "command": "psql postgres://app:hunter2@db/prod", "stop": "docker compose down --secret hunter2"},
            {"label": "old", "pid": 1, "started_at": 1.0, "stopped": 2.0, "command": "hunter2"}])
        self.serve()
        status, body, _ = self.get("/api/tasks")
        self.assertNotIn("hunter2", body)
        t = json.loads(body)["tasks"][0]
        self.assertEqual(t["procs"], [
            {"label": "db", "pid": os.getpid(), "alive": True, "started": 5.0, "stopped": None, "log": "/x/db.log"},
            {"label": "old", "pid": 1, "alive": False, "started": 1.0, "stopped": 2.0, "log": None}])
        self.assertNotIn("procs.json", t["files"])

    def test_process_logs_are_never_served(self):
        d = make_task(self.root / ".tempo" / "T-001")
        (d / "procs.json").write_text('[{"command": "hunter2"}]')
        (d / "procs.log").write_text("RAN: db stop: docker compose down --secret hunter2\n")
        (d / "procs").mkdir()
        (d / "procs" / "db.log").write_text("--- start: psql postgres://app:hunter2@db/prod\n")
        (d / "alias.log").symlink_to(d / "procs.log")
        (d / "lnk").symlink_to(d / "procs")
        (d / "qa").mkdir()
        (d / "qa" / "procs.log").write_text("a QA note, not the teardown log\n")
        self.serve()
        t = self.tasks()["T-001"]
        self.assertEqual([f for f in t["files"] if "procs" in f.lower()], ["qa/procs.log"])
        # "proc\u017f.json": a case-insensitive volume folds the long s and opens procs.json
        for bad in ("procs.json", "procs.log", "procs/db.log", "PROCS/DB.LOG", "Procs.Log", "alias.log", "lnk/db.log",
                    "proc%C5%BF.json", "proc%C5%BF.log", "proc%C5%BF/db.log"):
            status, body, _ = self.get(f"/api/file?tag={t['tag']}&path={bad}")
            self.assertEqual(status, 404, bad)
            self.assertNotIn("hunter2", body)
        self.assertEqual(self.get(f"/api/file?tag={t['tag']}&path=qa/procs.log")[0], 200)

    @unittest.skipIf(sys.platform == "win32", "no FIFOs on Windows")
    def test_a_fifo_or_an_outside_symlink_never_stalls_or_leaks(self):
        d = make_task(self.root / ".tempo" / "T-001")
        os.mkfifo(d / "report.md")  # read_text on a FIFO blocks forever
        outside = self.tmp / "outside.md"
        outside.write_text("## 1 Result\nhunter2\n09:00 hunter2\n")
        (d / "qa").mkdir()
        (d / "qa" / "progress.md").symlink_to(outside)
        (d / "findings-r1.md").symlink_to(outside)
        make_task(self.root / ".tempo" / "T-002")
        os.mkfifo(self.root / ".tempo" / "T-002" / "events.jsonl")
        self.serve()
        status, body, _ = self.get("/api/tasks")
        self.assertNotIn("hunter2", body)
        got = {t["task"]: t for t in json.loads(body)["tasks"]}
        self.assertEqual(set(got), {"T-001", "T-002"})
        self.assertEqual((got["T-001"]["qa_progress"], got["T-001"]["results"]), (None, {}))

    def test_agents_without_and_with_events(self):
        d = make_task(self.root / ".tempo" / "T-001", agents={
            "old1": {"label": "scout-A", "output": "explore/A.md", "prompt": None, "started": "2026-11-11 10:00"}})
        meta = self.tmp / "home" / ".claude" / "projects" / "p" / "session" / "subagents"
        meta.mkdir(parents=True)
        (meta / "agent-n1.meta.json").write_text(json.dumps({"agentType": "tempo:builder", "model": "sonnet"}))
        (meta / "agent-n2.meta.json").write_text(json.dumps({"agentType": "tempo:reviewer"}))
        self.serve()
        self.assertEqual(self.tasks()["T-001"]["agents"], [
            {"id": "old1", "label": "scout-A", "output": "explore/A.md", "prompt": None,
             "started": "2026-11-11 10:00", "ended": None, "model": None}])

        at = "2026-11-11T10:0%d:00-03:00"
        state_seed.set_events(d, [
            {"at": at % 1, "ev": "agent", "action": "start", "id": "n1", "label": "builder", "output": "report-01.md"},
            {"at": at % 2, "ev": "agent", "action": "start", "id": "n2", "label": "rev", "output": "review/c-r1.md"},
            {"at": at % 3, "ev": "agent", "action": "start", "id": "n3", "label": "qa", "output": "qa-r1.md"},
            {"at": at % 4, "ev": "agent", "action": "done", "id": "n1", "state": "BUILD/RUNNING"},
            {"at": at % 5, "ev": "log", "stage": "REVIEW", "artifact": "findings-r1.md", "closed": ["n2"]},
        ])
        got = self.tasks()["T-001"]["agents"]
        self.assertEqual([(a["id"], a["ended"]) for a in got],
                         [("old1", None), ("n1", at % 4), ("n2", at % 5), ("n3", None)])
        self.assertEqual(got[1]["started"], at % 1)
        self.assertEqual([a["model"] for a in got], [None, "sonnet", None, None])

    def test_an_agents_model_is_read_under_claude_config_dir(self):
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.tmp / "claude")
        meta = self.tmp / "claude" / "projects" / "p" / "session" / "subagents"
        meta.mkdir(parents=True)
        (meta / "agent-n1.meta.json").write_text(json.dumps({"model": "sonnet"}))
        d = make_task(self.root / ".tempo" / "T-001")
        state_seed.set_events(d, [
            {"at": "2026-11-11T10:00:00-03:00", "ev": "agent", "action": "start", "id": "n1", "label": "builder"}])
        self.serve()
        self.assertEqual([a["model"] for a in self.tasks()["T-001"]["agents"] if a["id"] == "n1"], ["sonnet"])

    def test_file_is_confined_to_the_task_folder(self):
        d = make_task(self.root / ".tempo" / "T-001")
        (d / "spec.md").write_bytes("# Spec ✓\n".encode())  # bytes: no CRLF on Windows
        (d / "qa").mkdir()
        (d / "qa" / "progress.md").write_bytes(b"ok\n")
        tempo_procs.save_ledger(d, [{"command": "hunter2"}])
        (d / "procs.json").write_text('[{"command": "hunter2"}]')  # an old file beside the rows is never served
        (d / "secret.env").write_text("hunter2")
        outside = self.tmp / "outside.md"
        outside.write_text("hunter2")
        (d / "link.md").symlink_to(outside)
        (d / "ledger.md").symlink_to(d / "procs.json")
        (d / "big.log").write_bytes(b"a" * 100 + b"b" * 512 * 1024)
        self.serve()
        tag = self.tasks()["T-001"]["tag"]

        def file(path, tag=tag):
            return self.get(f"/api/file?tag={tag}&path={path}")

        status, body, r = file("spec.md")
        self.assertEqual((status, body, r.getheader("Content-Type")), (200, "# Spec ✓\n", "text/plain; charset=utf-8"))
        self.assertEqual(file("qa/progress.md")[:2], (200, "ok\n"))
        status, body, _ = file("big.log")
        self.assertEqual((status, len(body), body[0]), (200, 512 * 1024, "b"))
        for bad in ("../T-001/spec.md", "qa/../spec.md", "../../../outside.md", "%2e%2e/T-001/spec.md", str(d / "spec.md"),
                    str(outside), "link.md", "ledger.md", "procs.json", "PROCS.JSON", "secret.env", "qa", "",
                    "missing.md", "spec.md%00"):
            status, body, _ = file(bad)
            self.assertEqual(status, 404, bad)
            self.assertNotIn("hunter2", body)
        self.assertEqual(file("spec.md", tag="0" * 12)[0], 404)

    def test_refuses_foreign_hosts_and_other_methods(self):
        make_task(self.root / ".tempo" / "T-001")
        self.serve()
        for path in ("/", "/api/tasks", "/api/file?tag=x&path=y"):
            self.assertEqual(self.get(path, host="evil.example")[0], 403)
            self.assertEqual(self.get(path, host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/api/tasks", host=f"localhost:{self.port}")[0], 200)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(self.get("/api/tasks", method=method)[0], 405)
        self.assertEqual(self.get("/nope")[0], 404)

    def test_allow_host_admits_only_that_name(self):
        make_task(self.root / ".tempo" / "T-001")
        srv = tempo_dash.server(0, [self.root], ["mac.tail1.ts.net"])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]
        for ok in ("mac.tail1.ts.net", "MAC.tail1.ts.net:443", f"localhost:{self.port}"):
            self.assertEqual(self.get("/api/tasks", host=ok)[0], 200, ok)
        for bad in ("evil.example", "evil.mac.tail1.ts.net", "mac.tail1.ts.net.evil.example"):
            self.assertEqual(self.get("/api/tasks", host=bad)[0], 403, bad)

    def test_missing_page_is_a_404(self):
        here = tempo_dash.HERE
        tempo_dash.HERE = self.tmp  # another agent writes dashboard.html: look where there is none
        self.addCleanup(setattr, tempo_dash, "HERE", here)
        self.serve()
        status, body, _ = self.get("/")
        self.assertEqual((status, body.count("\n")), (404, 1))
        (self.tmp / "dashboard.html").write_text("<!doctype html><title>x</title>")
        status, body, r = self.get("/")
        self.assertEqual((status, r.getheader("Content-Type")), (200, "text/html; charset=utf-8"))


QA3 = """# QA Report: T-001 / R{n}

## 1 Scope
- AC-9: PASS. Not a result: §1 is not §3.

## 3 Criteria results
- AC-1: PASS. Method: LIVE-API. Steps: curl.
- AC-2: {ac2}. Method: LIVE-WEB. Steps: open.
- [AC-3]: BLOCKED. Method: LIVE-CLI.
- DW-1: STAGE. By: Ship.

## 4 Regression check
- AC-7: FAIL. A line outside §3 never counts.
"""
URL = "https://github.com/o/app/pull/{}"


def old(path):
    state_seed.set_written(path, time.time() - 3 * 86400)
    return path


class Visibility(Base):
    """Plan WP7: what a finished task left, the tasks a PR keeps listed, unreadable folders, the terminal list."""

    def test_criteria_come_from_the_newest_qa_report_section_3(self):
        d = make_task(self.root / ".tempo" / "T-001", status="DONE", stage="DONE", flow="FEATURE", pr=URL.format(1))
        (d / "qa-r1.md").write_text(QA3.format(n=1, ac2="FAIL"))
        (d / "qa").mkdir()
        (d / "qa" / "qa-r2.md").write_text(QA3.format(n=2, ac2="PASS"))
        t = tempo_dash.tasks([str(self.root)], 24)[0]
        self.assertEqual(t["criteria"], {"file": "qa/qa-r2.md", "round": 2, "met": 3, "total": 4, "unmet": ["AC-3 BLOCKED"]})
        self.assertEqual((t["section"], t["reason"]), ("needs", "done, with criteria 3/4: AC-3 BLOCKED"))
        # #199: a Done-when step Jorge chose not to build is not met
        (d / "qa" / "qa-r2.md").write_text(QA3.format(n=2, ac2="PASS").replace("- DW-1: STAGE. By: Ship.",
                                                                          "- DW-1: NOT BUILT. By: Jorge's answer Q-1."))
        self.assertEqual(tempo_dash.tasks([str(self.root)], 24)[0]["criteria"]["unmet"], ["AC-3 BLOCKED", "DW-1 NOT BUILT"])
        (d / "qa" / "qa-r2.md").write_text(QA3.format(n=2, ac2="PASS"))
        (d / "qa-joint-r3.md").write_text("## 3 Criteria results\n- AC-1: PASS. ok\n")
        t = tempo_dash.tasks([str(self.root)], 24)[0]
        self.assertEqual((t["criteria"]["met"], t["criteria"]["total"], t["section"]), (1, 1, "done"))
        self.assertEqual(t["reason"], "done, 1 PR open")
        (d / "qa-r4.md").write_text("## 3 Criteria results\nnothing tagged\n")  # no tagged row: the round before counts
        self.assertEqual(tempo_dash.criteria(d)["file"], "qa-joint-r3.md")
        self.assertIsNone(tempo_dash.criteria(make_task(self.tmp / "none")))

    def test_an_old_task_stays_while_a_pr_is_not_recorded_merged_or_closed(self):
        tempo = self.root / ".tempo"
        old(make_task(tempo / "NO-STATE", status="DONE", stage="DONE", prs=[{"url": URL.format(1)}]))  # recorded before states
        old(make_task(tempo / "LEGACY", status="DONE", stage="DONE", pr=URL.format(2)))  # before `prs`
        old(make_task(tempo / "OPEN", status="DONE", stage="DONE",
                      prs=[{"url": URL.format(3), "state": "MERGED"}, {"url": URL.format(4), "state": "OPEN"}]))
        old(make_task(tempo / "MERGED", status="DONE", stage="DONE", prs=[{"url": URL.format(5), "state": "MERGED"}]))
        old(make_task(tempo / "CLOSED", status="DONE", stage="DONE", prs=[{"url": URL.format(6), "state": "CLOSED"}]))
        old(make_task(tempo / "NONE", status="DONE", stage="DONE"))
        self.assertEqual({t["task"] for t in tempo_dash.tasks([str(self.root)], 24)}, {"NO-STATE", "LEGACY", "OPEN"})
        # GitHub's last look said merged: the record lags, the list does not (and nothing is written)
        tempo_dash.LIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tempo_dash.LIVE_FILE.write_text(json.dumps({URL.format(2): {"state": "MERGED", "at": time.time(), "error": None},
                                                    URL.format(1): {"state": "OPEN", "at": time.time(), "error": None}}))
        self.assertEqual({t["task"] for t in tempo_dash.tasks([str(self.root)], 24)}, {"NO-STATE", "OPEN"})
        # a later look gh did not answer keeps the last good answer (live): MERGED stays merged, and a look that
        # never had a good answer leaves the PR open
        old(make_task(tempo / "ERR", status="DONE", stage="DONE", prs=[{"url": URL.format(8), "state": "OPEN"}]))
        tempo_dash.LIVE_FILE.write_text(json.dumps({
            URL.format(2): {"state": "MERGED", "at": time.time(), "ok_at": time.time() - 600, "error": "gh: network"},
            URL.format(1): {"state": "MERGED", "at": time.time(), "ok_at": time.time() - 600, "error": "HTTP 502"},
            URL.format(8): {"at": time.time(), "error": "gh: auth"}}))
        self.assertEqual({t["task"] for t in tempo_dash.tasks([str(self.root)], 24)}, {"ERR", "OPEN"})
        st = {"prs": [{"url": URL.format(3), "state": "OPEN"}]}
        failed = {URL.format(3): {"state": "MERGED", "error": "gh: network", "ok_at": 1}}
        self.assertEqual(tempo_dash.still_open(st, failed), [])

    def test_a_qa_or_investigation_run_without_a_pr_is_finished(self):
        tempo = self.root / ".tempo"
        for name, flow in (("Q", "QA"), ("I", "INV"), ("F", "FEATURE")):
            make_task(tempo / name, status="DONE", stage="DONE", flow=flow)
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 24)}
        for name in ("Q", "I"):
            self.assertEqual((got[name]["section"], got[name]["reason"], got[name]["issues"]), ("done", "done", []))
        self.assertEqual(got["F"]["section"], "done")
        self.assertEqual(got["F"]["issues"], [{"text": "ended without a PR", "needs": False}])

    def test_a_dropped_parent_stays_done_whatever_its_child_needs(self):
        tempo = self.root / ".tempo"
        child = make_task(tempo / "C-1", status="FAILED")
        make_task(tempo / "W-1", status="DROPPED", dropped={"why": "gave up"}, children={"api": {"folder": str(child)}})
        make_task(tempo / "W-2", status="RUNNING", children={"api": {"folder": str(child)}})
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 0)}
        self.assertEqual((got["W-1"]["section"], got["W-1"]["reason"]), ("done", "dropped: gave up"))
        self.assertEqual(got["W-2"]["section"], "needs")  # a live parent still follows its child

    def test_a_waiting_slice_puts_its_split_parent_under_needs_you(self):
        tempo = self.root / ".tempo"
        piece = make_task(tempo / "T-001-s1", status="WAITING-ON-JORGE", waiting="esc-3.md", flow="FEATURE")
        make_task(tempo / "T-001", stage="SLICES", flow="FEATURE", children={"S-1": {"folder": str(piece)}})
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 0)}
        self.assertEqual((got["T-001"]["section"], got["T-001"]["reason"]),
                         ("needs", "child S-1: waiting on you: esc-3.md"))
        lines = tempo_dash.list_lines({"tasks": list(got.values()), "unreadable": []})
        self.assertEqual(lines[0], "NEEDS YOU")
        self.assertTrue(lines[1].startswith("  T-001  "), lines)

    def test_a_waiting_slice_of_a_split_child_puts_the_workspace_under_needs_you(self):
        tempo = self.root / ".tempo"
        piece = make_task(tempo / "T-001-s1", status="WAITING-ON-JORGE", waiting="esc-3.md", flow="FEATURE")
        child = make_task(self.tmp / "lib" / ".tempo" / "T-001", stage="SLICES", flow="FEATURE",
                          children={"S-1": {"folder": str(piece)}})
        make_task(tempo / "W-1", flow="WORKSPACE", children={"lib": {"folder": str(child)}})
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 0)}
        self.assertEqual((got["W-1"]["section"], got["W-1"]["reason"]),
                         ("needs", "child lib: child S-1: waiting on you: esc-3.md"))
        lines = tempo_dash.list_lines({"tasks": list(got.values()), "unreadable": []})
        self.assertEqual(lines[0], "NEEDS YOU")
        self.assertTrue(lines[1].startswith("  W-1  "), lines)

    def test_sections(self):
        tempo = self.root / ".tempo"
        child = make_task(self.tmp / "ws" / "app" / ".tempo" / "C-1", status="WAITING-ON-JORGE", waiting=".tempo/C-1/esc-1.md")
        make_task(tempo / "P", flow="WORKSPACE", children={"app": {"folder": str(child)}})
        make_task(tempo / "R")
        make_task(tempo / "F", status="FAILED", next="the build broke")
        make_task(tempo / "D", status="DONE", stage="DONE", flow="BUG", pr=URL.format(1),
                  followups=[{"id": "F-1", "status": "OPEN", "after": [], "text": "pin"}])
        make_task(tempo / "D2", status="DONE", stage="DONE", flow="BUG",
                  prs=[{"url": URL.format(2), "state": "OPEN"}], audit_accepts=[{"check": "3"}],
                  followups=[{"id": "F-1", "status": "OPEN", "after": [URL.format(2)], "text": "pin"}])
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 24)}
        want = {"C-1": ("needs", "waiting on you: esc-1.md"), "P": ("needs", "child app: waiting on you: esc-1.md"),
                "R": ("running", "BUILD"), "F": ("needs", "failed: the build broke"),
                "D": ("needs", "done, with follow-up F-1 ready"), "D2": ("done", "done, 1 PR open")}
        self.assertEqual({k: (v["section"], v["reason"]) for k, v in got.items()}, want)
        self.assertEqual([i["text"] for i in got["D2"]["issues"]], ["follow-up F-1 open", "audit mismatch accepted"])
        lines = tempo_dash.list_lines({"tasks": list(got.values()), "unreadable": [{"dir": "/x", "why": "y"}]})
        self.assertEqual(lines[0], "NEEDS YOU")
        self.assertIn("RUNNING", lines)
        self.assertIn("DONE", lines)
        p = next(i for i, x in enumerate(lines) if x.startswith("  P  "))
        self.assertTrue(lines[p + 1].startswith("      C-1  app  BUILD/WAITING-ON-JORGE"))  # nested under its parent, not on its own
        self.assertEqual(sum(1 for x in lines if "C-1" in x), 1)
        self.assertEqual(lines[-1], "UNREADABLE: /x  (y)")
        self.assertEqual(tempo_dash.list_lines({"tasks": [], "unreadable": []}), ["TASKS: none"])

    def test_a_pr_that_needs_work_puts_a_done_task_under_needs_you(self):
        d = make_task(self.root / ".tempo" / "T-1", status="DONE", stage="DONE", flow="FEATURE", pr=URL.format(7))
        tempo_dash.LIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
        look = {"state": "OPEN", "checks": {"pass": 1, "fail": 1, "pending": 0, "skipping": 0}, "mergeStateStatus": "DIRTY",
                "reviewDecision": "CHANGES_REQUESTED", "at": time.time(), "ok_at": time.time(), "error": None}
        tempo_dash.LIVE_FILE.write_text(json.dumps({URL.format(7): look}))
        t = tempo_dash.tasks([str(self.root)], 24)[0]
        self.assertEqual((t["section"], t["reason"]), ("needs", "done, with PR #7: CI red, conflict, changes requested"))
        self.assertIs(t["pr_live"][URL.format(7)]["unverified"], False)
        look.update(ok_at=time.time() - 3600)
        tempo_dash.LIVE_FILE.write_text(json.dumps({URL.format(7): look}))
        self.assertIs(tempo_dash.tasks([str(self.root)], 24)[0]["pr_live"][URL.format(7)]["unverified"], True)
        self.assertTrue(d.exists())

    def test_a_conflicting_pr_whose_merge_state_is_unknown_reads_as_a_conflict(self):
        look = {"state": "OPEN", "checks": {"pass": 1, "fail": 0, "pending": 0, "skipping": 0}, "mergeStateStatus": "UNKNOWN",
                "mergeable": "CONFLICTING", "reviewDecision": None}
        self.assertEqual(tempo_dash.pr_trouble(look), ["conflict"])
        self.assertEqual(tempo_dash.pr_trouble({**look, "mergeable": "MERGEABLE"}), [])

    def test_list_cli(self):
        make_task(self.root / ".tempo" / "T-1", waiting="esc-1.md", status="WAITING-ON-JORGE", title="One")
        (self.root / ".tempo" / "T-1" / "notes.md").write_text("x")
        cache = self.tmp / "cache"
        r = script("tempo_dash.py", "list", "--root", self.root, cache=cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[:2], ["NEEDS YOU", "  T-1  root  BUILD/WAITING-ON-JORGE  One  -- waiting on you: esc-1.md"])
        body = json.loads(script("tempo_dash.py", "list", "--json", "--lite", "--hours", "0", "--root", self.root, cache=cache).stdout)
        self.assertEqual(set(body), {"now", "host", "tasks", "unreadable"})
        t = body["tasks"][0]
        self.assertEqual((set(t), t["files"], t["procs"], t["section"]), (KEYS, [], [], "needs"))
        full = json.loads(script("tempo_dash.py", "list", "--json", "--root", self.root, cache=cache).stdout)
        self.assertIn("notes.md", full["tasks"][0]["files"])
        self.assertFalse((cache / "pr-live.json").exists())  # list never calls gh

    def test_only_roots_leaves_out_the_tasks_other_repos_registered(self):
        make_task(self.root / ".tempo" / "T-1", title="here")
        other = make_task(self.tmp / "elsewhere" / ".tempo" / "T-1", status="WAITING-ON-JORGE", waiting="esc-1.md",
                          title="there")
        cache = self.tmp / "cache"
        dirs = lambda *a: [t["dir"] for t in json.loads(script("tempo_dash.py", "list", "--json", "--hours", "0", *a,
                                                                 "--root", self.root, cache=cache).stdout)["tasks"]]
        self.assertEqual(sorted(dirs()), sorted([str(other), str(self.root / ".tempo" / "T-1")]))
        self.assertEqual(dirs("--only-roots"), [str(self.root / ".tempo" / "T-1")])
        r = script("tempo_dash.py", "list", "--only-roots", cache=cache)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--only-roots needs --root", r.stderr)


class LivePrs(Base):
    """Q10: gh only when a page or the panel asks, only for open PRs, at most every 120 s per PR, never a write."""

    def setUp(self):
        super().setUp()
        sys.modules.pop("tempo_ci", None)
        import tempo_ci
        self.calls = []

        def snap(targets, workers=4):
            self.calls.append([p for _, p in targets])
            return {"prs": {p: dict(self.answer.get(p) or {"error": "gh: HTTP 502"}) for _, p in targets}}
        patch = mock.patch.object(tempo_ci, "snapshot", snap)
        patch.start()
        self.addCleanup(patch.stop)
        self.answer = {}

    def ok(self, **kw):
        return {"state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "reviewDecision": None,
                "checks": {"pass": 2, "fail": 0, "pending": 0, "skipping": 0}, "red": [], "error": None, **kw}

    def test_no_open_pr_no_gh_call(self):
        make_task(self.root / ".tempo" / "T-1", status="DONE", stage="DONE", prs=[{"url": URL.format(1), "state": "MERGED"}])
        make_task(self.root / ".tempo" / "T-2")
        self.serve()
        status, body, _ = self.get("/api/prs")
        self.assertEqual((status, json.loads(body)["prs"], json.loads(body)["asked"]), (200, [], 0))
        self.tasks()
        self.assertEqual(self.calls, [])
        self.assertFalse(tempo_dash.LIVE_FILE.exists())

    def test_merge_order_cache_and_unverified(self):
        lib, app, app2, web = "https://github.com/o/lib/pull/3", URL.format(8), URL.format(9), "https://github.com/o/web/pull/1"
        make_task(self.root / ".tempo" / "T-1", status="DONE", stage="DONE", prs=[
            {"url": app2, "repo": "o/app", "number": 9, "depends_on": [app]},
            {"url": app, "repo": "o/app", "number": 8, "depends_on": [lib]},
            {"url": lib, "repo": "o/lib", "number": 3, "state": "OPEN"},
            {"url": URL.format(2), "repo": "o/app", "number": 2, "state": "MERGED"}])
        make_task(self.root / ".tempo" / "T-2", prs=[{"url": web, "repo": "o/web", "number": 1}])
        self.answer = {app: self.ok(checks={"pass": 1, "fail": 1, "pending": 0, "skipping": 0}, red=["unit"]),
                       lib: self.ok(), app2: self.ok(mergeStateStatus="BEHIND")}
        self.serve()
        status, body, r = self.get("/api/prs")
        data = json.loads(body)
        self.assertEqual((status, r.getheader("Content-Type")), (200, "application/json"))
        # merge order: what a PR depends on comes first; grouped by repo; indented under a base in the same repo
        self.assertEqual([(x["url"], x["depth"], x["task"]) for x in data["prs"]],
                         [(lib, 0, "T-1"), (app, 0, "T-1"), (app2, 1, "T-1"), (web, 0, "T-2")])
        rows = {x["url"]: x for x in data["prs"]}
        self.assertEqual((rows[app]["trouble"], rows[app2]["trouble"], rows[lib]["trouble"]), (["CI red"], ["behind its base"], []))
        self.assertEqual((rows[web]["unverified"], rows[web]["live"]["error"], rows[lib]["unverified"]), (True, "gh: HTTP 502", False))
        self.assertEqual((data["asked"], data["answered"]), (4, 3))
        self.assertEqual(sorted(self.calls[0]), sorted([lib, app, app2, web]))
        self.get("/api/prs")
        self.assertEqual(len(self.calls), 1)  # within 120 s: the cached look, no gh call
        self.assertEqual(self.tasks()["T-1"]["section"], "needs")  # the task list reads the cache, never gh
        cache = json.loads(tempo_dash.LIVE_FILE.read_text())
        for u in cache:
            cache[u]["at"] -= 200
        tempo_dash.LIVE_FILE.write_text(json.dumps(cache))
        self.answer = {}  # gh stops answering: the last good look stays, marked
        rows = {x["url"]: x for x in json.loads(self.get("/api/prs")[1])["prs"]}
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((rows[lib]["live"]["state"], rows[lib]["live"]["error"], rows[lib]["unverified"]), ("OPEN", "gh: HTTP 502", True))

    def test_prs_cli(self):
        make_task(self.root / ".tempo" / "T-1", prs=[{"url": URL.format(4), "repo": "o/app", "number": 4}])
        self.answer = {URL.format(4): self.ok(state="MERGED")}
        lines = tempo_dash.prs_lines(tempo_dash.prs_body([str(self.root)]))
        self.assertEqual(lines, ["  o/app#4  T-1  MERGED  green 2  pending 0  red 0  (recorded OPEN: /tempo:cleanup records it)",
                                 "PRS: 1 open, 1 answered by GitHub"])
        # GitHub said MERGED: once that look is stale it is not asked about again, nor counted open, though
        # state.json still records it OPEN (only /tempo:cleanup writes that)
        cache = json.loads(tempo_dash.LIVE_FILE.read_text())
        for u in cache:
            cache[u].update(at=cache[u]["at"] - 200, error="gh: HTTP 502")
        tempo_dash.LIVE_FILE.write_text(json.dumps(cache))
        calls = len(self.calls)
        body = tempo_dash.prs_body([str(self.root)], hours=0)
        self.assertEqual((body["prs"], body["asked"], len(self.calls)), ([], 0, calls))


class ReviewAudit(Base):
    """The chip reads the audit `tempo_state.py reviews <dir> --head H --record` keeps in state.json (`review_audit`:
    at, head, result OK|ACCEPTED|FAIL, missing, unreviewed). It never runs the command: that needs --head and git, and
    exits 1 on the very FAIL the chip shows."""

    def audit(self, **a):
        return {"at": "2026-12-17T10:00:00+01:00", "head": "abc123", "result": "FAIL", "missing": [], "unreviewed": [], **a}

    def test_the_chip_reads_the_recorded_audit_and_never_runs_it(self):
        make_task(self.root / ".tempo" / "NONE", stage="QA")
        make_task(self.root / ".tempo" / "FAIL", stage="QA", review_audit=self.audit(
            missing=["r1 security (no review file)", "r2 correctness (no agent start wrote it)"]))
        make_task(self.root / ".tempo" / "HEAD", stage="SHIP", review_audit=self.audit(
            unreviewed=["src/a.py", "src/b.py", "src/c.py", "src/d.py"]))
        make_task(self.root / ".tempo" / "OK", stage="QA", review_audit=self.audit(result="OK"))
        make_task(self.root / ".tempo" / "ACC", stage="QA", review_audit=self.audit(result="ACCEPTED", missing=["r1 spec (no review file)"]))
        ran = []

        def run(args, **kw):
            ran.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(tempo_dash.subprocess, "run", run):
            for lite in (False, True):  # the page, `list` and the panel all show it: it is a state.json read
                got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 24, lite)}
                self.assertNotIn("reviews_missing", got["NONE"])
                self.assertEqual(got["FAIL"]["reviews_missing"], ["r1 security (no review file)", "r2 correctness (no agent start wrote it)"])
                self.assertIn({"text": "review not run: r1 security (no review file)", "needs": False}, got["FAIL"]["issues"])
                self.assertEqual(got["HEAD"]["reviews_missing"],
                                 ["4 files changed since the newest reviewed head (src/a.py, src/b.py, src/c.py, ...)"])
                self.assertEqual((got["OK"]["reviews_missing"], got["ACC"]["reviews_missing"]), ([], []))
                self.assertFalse([i for i in got["ACC"]["issues"] if i["text"].startswith("review not run")])
        self.assertFalse([a for a in ran if "reviews" in a])

    def test_a_malformed_audit_breaks_nothing(self):
        make_task(self.root / ".tempo" / "T-1", stage="QA", review_audit="FAIL")
        make_task(self.root / ".tempo" / "T-2", stage="QA", review_audit={"result": "FAIL", "missing": None})
        got = {t["task"]: t for t in tempo_dash.tasks([str(self.root)], 24)}
        self.assertNotIn("reviews_missing", got["T-1"])
        self.assertEqual(got["T-2"]["reviews_missing"], [])


class JudgeTest(unittest.TestCase):
    def test_dropped_is_done(self):
        st = {"status": "DROPPED", "stage": "BUILD", "dropped": {"why": "done in PR #9"},
              "followups": [{"id": "F-1", "status": "OPEN"}], "prs": [{"url": "https://github.com/o/a/pull/9"}]}
        looks = {"https://github.com/o/a/pull/9": {"state": "OPEN", "mergeStateStatus": "DIRTY"}}
        crit = {"met": 0, "total": 2, "unmet": ["AC-1"]}
        section, reason, issues = tempo_dash.judge(st, False, crit, looks, ["R1"])
        self.assertEqual((section, reason), ("done", "dropped: done in PR #9"))
        self.assertTrue(issues)
        self.assertFalse(any(i["needs"] for i in issues))
        self.assertEqual(tempo_dash.judge({"status": "DROPPED", "stage": "PLANNED"}, None, None, {})[:2], ("done", "dropped: "))

    def test_session_gone_reason(self):
        self.assertEqual(tempo_dash.judge({"status": "RUNNING", "stage": "BUILD"}, False, None, {})[:2],
                         ("needs", "session gone: resume or drop it"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    def test_markdown_never_nests_a_link_in_an_href(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.rindex("</script>")]
        cut = js.index("function md(")  # the renderer and its helpers are plain functions above the DOM code
        probe = js[:js.index("\n(function", cut)] if "\n(function" in js[cut:] else js
        hostile = ["http://a/[d](http://b/onmouseover=x//)", "http://a/`c`", "[x](javascript:alert(1))",
                   "<img src=x onerror=alert(1)>"]
        f = Path(tempfile.mkdtemp()) / "probe.js"  # a file, not -e: Windows caps a command line at 32K
        self.addCleanup(shutil.rmtree, f.parent)
        f.write_text(probe + ";\nconsole.log(JSON.stringify(" + json.dumps(hostile) + ".map(md)))", encoding="utf-8")
        out = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr[-600:])
        for html in json.loads(out.stdout):
            self.assertNotRegex(html, r'<a href="[^"]*<')
            self.assertNotRegex(html, r"<img|href=\"javascript:")

    def test_report_only_flows_show_no_review_and_end_without_a_pr(self):
        """/tempo:qa and /tempo:investigate open no PR and review nothing: DONE without a PR is finished, not owed."""
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.rindex("</script>")]
        cut = js.index("function md(")
        probe = js[:js.index("\n(function", cut)] if "\n(function" in js[cut:] else js
        tasks = {
            "qa_running": {"state": {"flow": "QA", "stage": "QA", "status": "RUNNING"}},
            "qa_done": {"state": {"flow": "QA", "stage": "DONE", "status": "DONE"}, "results": {"qa-r1.md": "FAIL"}},
            "inv_running": {"state": {"flow": "INV", "stage": "INVESTIGATE", "status": "RUNNING"}},
            "inv_done": {"state": {"flow": "INV", "stage": "DONE", "status": "DONE"}},
            "feature": {"state": {"flow": "FEATURE", "stage": "BUILD", "status": "RUNNING"}},
        }
        f = Path(tempfile.mkdtemp()) / "probe.js"
        self.addCleanup(shutil.rmtree, f.parent)
        f.write_text(probe + ";\nconst T = " + json.dumps(tasks) + ";\nconsole.log(JSON.stringify(Object.fromEntries("
                     "Object.entries(T).map(([k, t]) => [k, {col: columnOf(t), rows: verdictRows(t)}]))))", encoding="utf-8")
        out = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr[-600:])
        got = json.loads(out.stdout)
        self.assertEqual({k: v["col"] for k, v in got.items()},
                         {"qa_running": "qa", "qa_done": "done", "inv_running": "plan", "inv_done": "done", "feature": "build"})
        for k in ("qa_running", "qa_done", "inv_running", "inv_done"):
            self.assertNotIn(">R1<", got[k]["rows"], k)  # no review round owed
        self.assertIn(">QA<", got["qa_running"]["rows"])
        self.assertIn("r1 FAIL", got["qa_done"]["rows"])
        self.assertEqual(got["inv_done"]["rows"], "")
        self.assertIn(">R1<", got["feature"]["rows"])  # a feature still owes its first review


def run_js(code):
    """Run page code ending in one string expression with node, or with macOS's own JavaScript (osascript), else None."""
    d = Path(tempfile.mkdtemp())
    try:
        f = d / "probe.js"
        if shutil.which("node"):
            f.write_text(code + ";\nconsole.log(RESULT)", encoding="utf-8")
            r = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8")
        elif notify_standin.real_tool("osascript"):
            f.write_text(code + ";\nRESULT", encoding="utf-8")
            r = subprocess.run([notify_standin.real_tool("osascript"), "-l", "JavaScript", str(f)], capture_output=True, text=True, encoding="utf-8")
        else:
            return None
        if r.returncode:
            raise AssertionError(r.stderr[-600:])
        return r.stdout.strip() or None
    finally:
        shutil.rmtree(d, ignore_errors=True)


class PageDropped(unittest.TestCase):
    def test_dropped_column_and_chip(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        out = run_js(js + "\nvar RESULT = JSON.stringify([['BUILD', 'DROPPED'], ['PLANNED', 'DROPPED'], ['BUILD', 'DROPPED']].map(a => "
                     "[columnOf({state: {stage: a[0], status: a[1]}}), statusChip(a[1])]).concat([[columnOf({state: {stage: 'BUILD', status: 'FAILED'}})]]))")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        got = json.loads(out)
        for col, chip in got[:3]:
            self.assertEqual(col, "done")
            self.assertIn('class="chip off"', chip)
            self.assertIn("dropped", chip)
            self.assertNotIn("bad", chip)
        self.assertEqual(got[3], ["done"])  # FAILED is an ended status too: a task dropped from it reads done, not failed


class PageResume(unittest.TestCase):
    def test_the_resume_line_names_the_task_folder_and_where_to_run_it(self):
        """The page lists every repo's tasks, a T-NNN id repeats across repos, and two checkouts can share a folder name
        (#180): its /tempo:resume line names the task folder, which cannot be ambiguous, and the folder to run it in."""
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("/tempo:resume ${esc(t.task)}", page)
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        out = run_js(js + "\nvar RESULT = JSON.stringify([resumeCmd({task: 'T-7', checkout: 'app', dir: '/x/app/.tempo/T-7/'}), "
                     "resumeCmd({task: 'T-7', checkout: 'app', dir: '/x/<b>/.tempo/T-7'}), resumeCmd({task: 'T-7', checkout: 'app', dir: ''}), "
                     "resumeCmd({tag: 'c', task: 'C-1', dir: '/app/.tempo/C-1'}, {parentOf: new Map([['c', {tag: 'p', task: 'W-1', dir: '/ws/.tempo/W-1'}]])})])")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        full, hostile, bare, child = json.loads(out)
        self.assertEqual(full, '<code class="cmd">/tempo:resume /x/app/.tempo/T-7</code> <span class="dim">in a session in</span> '
                               '<span class="mono">/x/app</span>')
        self.assertNotIn("<b>", hostile)
        self.assertEqual(bare, '<code class="cmd">/tempo:resume T-7</code>')
        # a workspace child is driven through its parent (resume 6.1)
        self.assertEqual(child, '<code class="cmd">/tempo:resume /ws/.tempo/W-1</code> <span class="dim">in a session in</span> '
                                '<span class="mono">/ws</span> <span class="dim">(its parent W-1 runs it)</span>')


class PagePrs(unittest.TestCase):
    def test_open_prs_strip_and_chips(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        rows = {"asked": 2, "answered": 1, "prs": [
            {"url": "https://github.com/o/a/pull/7", "repo": "o/a", "depth": 0, "task": "T-1", "tag": "aaaaaaaaaaaa", "base": "main",
             "live": {"state": "OPEN", "checks": {"pass": 2}, "ok_at": 100}, "unverified": False},
            {"url": "https://github.com/o/a/pull/8", "repo": "o/a", "depth": 1, "task": "<b>", "tag": "aaaaaaaaaaaa",
             "live": {"error": "HTTP 502"}, "unverified": True}]}
        task = {"criteria": {"file": "qa-r1.md", "met": 2, "total": 3, "unmet": ["AC-2 FAIL"]},
                "issues": [{"text": "criteria 2/3", "needs": True}, {"text": "follow-up F-1 ready", "needs": True},
                           {"text": "review not run: r1 security", "needs": False}]}
        out = run_js(js + "\nvar RESULT = JSON.stringify([renderPrs(" + json.dumps(rows) + ", {off: 0}), renderPrs({prs: []}, {}), "
                     "critChip(" + json.dumps(task) + "), issueChips(" + json.dumps(task) + ", true), issueChips(" + json.dumps(task) + ", false), "
                     "liveChips({state: 'OPEN', checks: {fail: 1}, red: ['unit'], mergeStateStatus: 'BEHIND', reviewDecision: 'CHANGES_REQUESTED'}, 'PR #7'), "
                     "liveChips({state: 'MERGED'}, ''), String(openPrs({prs: [{url: 'a', state: 'CLOSED'}, {url: 'b'}]}).length), "
                     "String(openPrs({pr: 'u'}).length), "
                     "liveChips({state: 'OPEN', checks: {pass: 1}, mergeStateStatus: 'UNKNOWN', mergeable: 'CONFLICTING'}, 'PR #7'), "
                     "liveChips({state: 'OPEN', checks: {pass: 1}, mergeStateStatus: 'BEHIND', mergeable: 'MERGEABLE'}, 'PR #7')])")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        strip, empty, crit, done, running, red, merged, n1, n2, conflicting, behind = json.loads(out)
        self.assertIn("1/2 answered by GitHub", strip)
        self.assertLess(strip.index("pull/7"), strip.index("pull/8"))
        self.assertIn('padding-left:18px"><span class="dim">↳</span>', strip)  # depth 1: under its base
        self.assertIn('title="gh: HTTP 502">○ unverified', strip)
        self.assertIn("&lt;b&gt;", strip)
        self.assertNotIn("<b>", strip)
        self.assertEqual(empty, "")
        self.assertIn("AC 2/3", crit)
        self.assertIn('title="not met: AC-2 FAIL"', crit)
        self.assertNotIn("criteria 2/3", done)  # the AC chip says it
        self.assertIn("✗ follow-up F-1 ready", done)
        self.assertIn("△ review not run: r1 security", done)
        self.assertEqual(running, '<span class="chip warn">△ review not run: r1 security</span>')
        for want in ("PR #7 CI red", "behind base", "changes requested"):
            self.assertIn(want, red)
        self.assertIn("merged", merged)
        self.assertEqual((n1, n2), ("1", "1"))
        self.assertIn("conflict", conflicting)  # mergeable CONFLICTING shows a conflict chip while the merge state is UNKNOWN
        self.assertNotIn("behind", conflicting)
        self.assertIn("behind base", behind)
        self.assertNotIn("conflict", behind)


# The body of /api/campaigns in the shape tempo_campaign.status_body gives (the campaign contract, section 5), trimmed.
def campaign_body(task_dir="/repo/.tempo/AV-101"):
    def node(nid, status, wave, **extra):
        return {"id": nid, "key": nid, "ticket": nid, "title": f"Node {nid}", "flow": "feature", "lane": "M", "heavy": False,
                "weight": 2, "wave": wave, "status": status, "reason": "", "waits_on": [], "blocked_by": None, "retries": 0,
                "task": nid, "task_dir": f"/repo/.tempo/{nid}", "stage": "BUILD", "prs": [], "question": None, "started": None,
                "ended": None, "minutes": None, "usd": None, "estimate_hours": 2.0, "on_critical_path": False, **extra}
    return {"version": 1, "at": 1765000000.0, "campaigns": [{
        "id": "av-42", "title": "AV <sprint> 42", "repo": "/repo", "plan": "/repo/.tempo/campaigns/av-42/plan.json",
        "plan_md": "/repo/.tempo/campaigns/av-42/plan.md", "summary": None, "state": "RUNNING", "reason": "",
        "hold": "memory: 6% free (min 10)", "started": 1764990000.0, "ended": None, "elapsed_hours": 2.8,
        "counts": {"total": 4, "done": 1, "running": 1, "waiting": 1, "needs_you": 2, "pending": 1, "ready": 0, "failed": 0,
                   "blocked_by": 0, "skipped": 1},
        "progress": 0.5, "weight": {"used": 4, "max": 6}, "fleet": {"busy": 2, "cap": 3}, "usd": None,
        "caps": {"max_usd": None, "max_hours": None}, "eta": None, "eta_hours": None, "critical_path": ["AV-100", "AV-101"],
        "waves": [[node("AV-100", "DONE", 0, on_critical_path=True,
                        prs=[{"url": "https://github.com/o/r/pull/12", "state": "OPEN", "ci": "green"}])],
                  [node("AV-101", "WAITING", 1, task_dir=task_dir, question=task_dir + "/esc-1.md",
                        waits_on=[{"id": "AV-100", "kind": "after-pr", "met": True, "why": ""}]),
                   node("AV-102", "PENDING", 1, waits_on=[{"id": "AV-100", "kind": "after-merge", "met": False,
                                                           "why": "waits for your merge"}])]],
        "needs_you": [
            {"node": "AV-101", "key": "AV-101", "kind": "question", "text": "AV-101 waits at GATE-SPEC",
             "question": task_dir + "/esc-1.md", "pr": None,
             "actions": [{"label": "Answer", "fill": "/tempo:campaign answer av-42 AV-101 "}]},
            {"node": "AV-100", "key": "AV-100", "kind": "merge", "text": "AV-102 waits for your merge of PR #12", "question": None,
             "pr": "https://github.com/o/r/pull/12",
             "actions": [{"label": "Resume", "fill": "/tempo:campaign resume av-42 AV-100"}]}]}]}


class Campaigns(Base):
    """/api/campaigns and `campaigns` hand on tempo_campaign.status_body; a missing or broken engine never breaks the page."""

    def engine(self, status_body):
        fake = type(sys)("tempo_campaign")
        fake.status_body = status_body
        patch = mock.patch.dict(sys.modules, {"tempo_campaign": fake})
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_endpoint_and_the_cli_give_the_engine_body(self):
        asked = []
        self.engine(lambda cid=None, hours=24: asked.append((cid, hours)) or campaign_body())
        self.serve()
        status, body, r = self.get("/api/campaigns?hours=6")
        self.assertEqual((status, r.getheader("Content-Type")), (200, "application/json"))
        self.assertEqual(json.loads(body), campaign_body())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(tempo_dash.main(["campaigns", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue()), campaign_body())
        self.assertEqual(asked, [(None, 6.0), (None, 24.0)])

    def test_a_missing_or_broken_engine_gives_no_campaign_and_why(self):
        def broken(cid=None, hours=24):
            raise ValueError("bad record")
        with mock.patch.dict(sys.modules, {"tempo_campaign": None}):  # an import that fails
            missing = tempo_dash.campaigns_body()
        self.engine(broken)
        for body, why in ((missing, "ModuleNotFoundError"), (tempo_dash.campaigns_body(), "ValueError: bad record")):
            self.assertEqual((body["version"], body["campaigns"]), (1, []))
            self.assertIn("tempo_campaign: " + why, body["error"])
        self.serve()
        status, body, _ = self.get("/api/campaigns")
        self.assertEqual((status, json.loads(body)["campaigns"]), (200, []))

    def test_records_that_wait_are_an_error_of_the_body_too(self):
        self.engine(lambda cid=None, hours=24: campaign_body())
        waits = tempo_state.NotImported("fleet, 1 old files: run x")
        with mock.patch.object(tempo_state, "require_import", side_effect=waits):
            body = tempo_dash.campaigns_body()
        self.assertEqual(body["campaigns"], [])
        self.assertIn("NotImported: fleet, 1 old files", body["error"])

    def test_the_page_shows_a_campaign_that_cannot_be_read(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        entry = {"id": "av-9", "state": "UNREADABLE", "unreadable": "bad row", "reason": "bad row"}
        out = run_js(js + "\nvar RESULT = JSON.stringify([renderCampaigns({campaigns: [" + json.dumps(entry) + "]}, [])])")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        [html] = json.loads(out)
        for word in ("av-9", "unreadable", "bad row"):
            self.assertIn(word, html)
        self.assertNotIn("undefined", html)

    def test_the_text_is_what_tempo_campaign_status_prints(self):
        fake = self.tmp / "tempo_campaign.py"
        fake.write_text("import sys\nprint('CAMPAIGN: av-42  RUNNING  args ' + ' '.join(sys.argv[1:]))\n")
        with mock.patch.object(tempo_dash, "CAMPAIGN_SCRIPT", fake):
            self.assertEqual(tempo_dash.campaigns_text(6), ("CAMPAIGN: av-42  RUNNING  args status --hours 6", 0))
        with mock.patch.object(tempo_dash, "CAMPAIGN_SCRIPT", self.tmp / "gone.py"):
            self.assertEqual(tempo_dash.campaigns_text(), ("CAMPAIGN: none (tempo_campaign.py is missing)", 0))


class PageCampaigns(unittest.TestCase):
    def test_needs_first_then_waves_and_a_question_opens_in_its_task(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        task = {"tag": "aaaaaaaaaaaa", "task": "AV-101", "dir": "/repo/.tempo/AV-101", "files": ["esc-1.md"]}
        out = run_js(js + "\nvar RESULT = JSON.stringify([renderCampaigns(" + json.dumps(campaign_body()) + ", [" + json.dumps(task) + "]), "
                     "renderCampaigns(" + json.dumps(campaign_body()) + ", []), renderCampaigns(null, []), "
                     "renderCampaigns({campaigns: [], error: 'tempo_campaign: ImportError'}, []), hhmm(null)])")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        listed, unlisted, none, broken, eta = json.loads(out)
        self.assertEqual((none, broken, eta), ("", "", "–"))
        self.assertIn("&lt;sprint&gt;", listed)
        self.assertNotIn("<sprint>", listed)
        self.assertIn('aria-label="50% done"><i style="width:50%">', listed)  # done and skipped count, as progress does
        self.assertIn("2/4", listed)
        self.assertIn("w4/6", listed)
        self.assertIn("held: memory: 6% free (min 10)", listed)
        # NEEDS YOU before the waves, in the engine's order
        self.assertLess(listed.index("Needs you · 2"), listed.index("Wave 0"))
        self.assertLess(listed.index("AV-101 waits at GATE-SPEC"), listed.index("AV-102 waits for your merge"))
        self.assertIn('data-open="aaaaaaaaaaaa" data-qfile="esc-1.md"', listed)
        self.assertNotIn("data-qfile", unlisted)
        self.assertIn("/repo/.tempo/AV-101/esc-1.md", unlisted)
        self.assertIn('<code class="cmd">/tempo:campaign answer av-42 AV-101 </code>', listed)
        self.assertIn('data-copy="/tempo:campaign answer av-42 AV-101 "', listed)
        self.assertIn("run in a session in</span> <span class=\"mono\">/repo</span>", listed)
        # waves as columns of node chips: status, key, PR and CI, what a node still waits on
        self.assertLess(listed.index("Wave 0"), listed.index("Wave 1"))
        self.assertIn('<div class="node crit">', listed)
        self.assertIn("PR #12</a><span class=\"chip ok\">✓ ci green</span>", listed)
        self.assertIn("waits AV-100: waits for your merge", listed)
        self.assertNotIn("waits AV-100</span>", listed)  # a met edge is not shown

    def test_a_usage_limit_shows_its_window_percentage_and_reset_and_the_usage_reading(self):
        page = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
        js = page[page.index("<script>") + 8:page.index("if (typeof module !== 'undefined')")]
        at = 1765000000.0
        limited = campaign_body()
        limited["campaigns"][0].update(
            state="LIMIT", reason="usage five_hour 96% (max 95); resumes at 15:00",
            limit={"window": "five_hour", "used_pct": 96.4, "resets_at": at + 4320, "reason": "usage five_hour 96% (max 95); resumes at 15:00",
                   "source": "usage", "since": at - 600},
            usage={"state": "fresh", "age_s": 120.0, "seven_day": None,
                   "five_hour": {"used_pct": 96.4, "resets_at": at + 4320, "age_s": 120.0, "source": "statusline"}})
        paused = campaign_body()
        paused["campaigns"][0].update(
            state="PAUSED", reason="paused by you",
            limit={"window": "account", "used_pct": None, "resets_at": at + 3 * 86400 + 7200, "reason": "account usage limit",
                   "source": "fleet", "since": at},
            usage={"state": "stale", "age_s": 1320.0, "five_hour": None,
                   "seven_day": {"used_pct": 59.0, "resets_at": None, "age_s": 1320.0, "source": "stream"}})
        # RUNNING on a stale reading: one node at a time only when the supervisor says admission applies the rule
        slow = campaign_body()
        slow["campaigns"][0]["usage"] = {**paused["campaigns"][0]["usage"], "one_at_a_time": True}
        free = campaign_body()
        free["campaigns"][0]["usage"] = {**paused["campaigns"][0]["usage"], "one_at_a_time": False}
        far = campaign_body()
        far["at"] = at
        far["campaigns"][0]["eta"] = at + 21 * 3600
        near = campaign_body()
        near["at"] = at
        near["campaigns"][0]["eta"] = at + 3600
        out = run_js(js + "\nvar RESULT = JSON.stringify([renderCampaigns(" + json.dumps(limited) + ", []), renderCampaigns("
                     + json.dumps(paused) + ", []), renderCampaigns(" + json.dumps(campaign_body()) + ", []), hhmm("
                     + str(at + 4320) + "), whenAt(" + str(at + 4320) + ", " + str(at) + "), renderCampaigns("
                     + json.dumps(slow) + ", []), renderCampaigns(" + json.dumps(free) + ", []), renderCampaigns("
                     + json.dumps(far) + ", []), renderCampaigns(" + json.dumps(near) + ", [])])")
        if out is None:
            self.skipTest("no JavaScript engine (node or osascript)")
        lim, pau, plain, reset, when, slow, free, far_html, near_html = json.loads(out)
        self.assertIn("usage 7d 59% · read 22 min ago: unknown now, one node at a time</span>", slow)
        self.assertIn("usage 7d 59% · read 22 min ago: unknown now</span>", free)
        self.assertRegex(far_html, r"ETA (Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d\d [A-Z][a-z]{2} \d\d:\d\d ·")  # 20 h or more ahead
        self.assertRegex(near_html, r"ETA \d\d:\d\d ·")
        self.assertEqual(when, reset)  # within 20 hours: the time of day only
        self.assertIn('<span class="chip warn"', lim)
        self.assertIn(f"5h window 96% · resets {reset} (in 1h 12m)", lim)
        self.assertIn("resumes by itself", lim)
        self.assertIn(f"usage 5h 96% @{reset} · read 2 min ago", lim)
        self.assertNotIn("unknown now", lim)
        # PAUSED: the limit it would wait on, days away, with the weekday; a stale reading says the use is unknown
        self.assertIn("limit holds too", pau)
        self.assertRegex(pau, r"account usage limit · resets (Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d\d [A-Z][a-z]{2} \d\d:\d\d \(in 3d 2h\)")
        self.assertNotIn("resumes by itself", pau)
        # (admission does not run while PAUSED: no one-at-a-time rule to tell of)
        self.assertIn("usage 7d 59% · read 22 min ago: unknown now</span>", pau)
        # no limit and no reading: no line
        self.assertNotIn('class="need limit"', plain)


class StartStop(Base):
    def test_start_status_stop(self):
        cache = self.tmp / "cache"
        with socket.socket() as s:  # a free port; never the default one, which a real dashboard may hold
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        def dash(*args, **env):
            r = script("tempo_dash.py", *args, cache=cache, **env)
            if args[0] == "start":
                end_with(self, cache)
            return r

        self.addCleanup(dash, "stop")
        self.assertEqual(dash("status").stdout, "DASH: not running\n")
        line = f"DASH: http://127.0.0.1:{port}/\n"
        r = dash("start", "--port", port, "--root", self.root, TEMPO_TAG="abcdefabcdef", TEMPO_SVC="x")
        self.assertEqual((r.returncode, r.stdout), (0, line), r.stderr)
        rec = json.loads((cache / "dash.json").read_text())
        self.assertEqual((rec["port"], rec["roots"]), (port, [str(self.root)]))
        proc = tempo_procs.snapshot()[rec["pid"]]
        self.assertIn("tempo_dash.py serve", proc["command"])
        self.assertEqual(tempo_procs.marks(proc), {"tag": None, "owner": 0, "svc": None, "run": None})  # no task's process
        self.assertEqual((dash("start", "--port", port).stdout, dash("status").stdout), (line, line))
        self.assertEqual(json.loads((cache / "dash.json").read_text())["pid"], rec["pid"])  # nothing new started
        self.assertEqual(dash("stop").stdout, "DASH: stopped\n")
        self.assertEqual(dash("status").stdout, "DASH: not running\n")
        for _ in range(50):
            if not tempo_procs.alive(rec["pid"]):
                break
            time.sleep(0.1)
        self.assertFalse(tempo_procs.alive(rec["pid"]))

    def test_start_refuses_a_taken_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            r = script("tempo_dash.py", "start", "--port", s.getsockname()[1], cache=self.tmp / "cache")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("taken by something else", r.stderr)
        self.assertFalse((self.tmp / "cache" / "dash.json").exists())


class Owners(Base):
    """`owners`: the pids of the live Claude sessions that registered a task."""

    def claude(self, *pids):
        patch = mock.patch.object(tempo_procs, "is_claude", lambda pid, table: pid in pids)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_live_claude_sessions_that_registered_the_task(self):
        d = make_task(self.root / ".tempo" / "T-001")
        other = make_task(self.root / ".tempo" / "T-002")
        nobody = make_task(self.root / ".tempo" / "T-003")
        mine, parent, plain, ended = os.getpid(), os.getppid(), 1, 999999999
        state_seed.seed_session(mine, [d, other, d])  # a folder named twice
        state_seed.seed_session(parent, [d])
        state_seed.seed_session(plain, [d, nobody])  # runs, but is no Claude session
        state_seed.seed_session(ended, [nobody])
        sessions = self.tmp / "cache" / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "4242.json").write_text("{not a list")  # an older TEMPO's, broken: nothing waits for it
        self.claude(mine, parent, ended)
        self.serve()
        got = self.tasks()
        self.assertEqual({t: got[t]["owners"] for t in got},
                         {"T-001": sorted([mine, parent]), "T-002": [mine], "T-003": []})
        self.assertEqual({t: got[t]["alive"] for t in got}, {"T-001": True, "T-002": True, "T-003": False})

    def test_a_session_that_registers_after_a_look_is_in_the_next_one(self):
        d = make_task(self.root / ".tempo" / "T-001")
        self.claude(os.getpid())
        self.serve()
        self.assertEqual(self.tasks()["T-001"]["owners"], [])
        state_seed.seed_session(os.getpid(), [d])
        self.assertEqual(self.tasks()["T-001"]["owners"], [os.getpid()])

    def test_a_task_whose_session_ended_is_said_to_have_none(self):
        d = make_task(self.root / ".tempo" / "T-001")
        state_seed.seed_session(os.getpid(), [d])
        start = tempo_state.sessions()[0]["start"]
        tempo_state.end_session(os.getpid(), start)
        self.claude(os.getpid())
        self.serve()
        t = self.tasks()["T-001"]
        self.assertEqual((t["owners"], t["alive"]), ([], False))

    def test_no_session_gives_an_empty_list(self):
        make_task(self.root / ".tempo" / "T-001")
        self.serve()
        t = self.tasks()["T-001"]
        self.assertEqual((t["owners"], t["alive"]), ([], None))

    @unittest.skipIf(sys.platform == "win32", "needs a process that can be named claude")
    def test_list_lite_prints_them(self):
        d, cache = make_task(self.root / ".tempo" / "T-001"), self.tmp / "cache"
        session = subprocess.Popen([str(self.tmp / "claude"), "60"], executable=shutil.which("sleep"))
        self.addCleanup(session.wait)
        self.addCleanup(session.kill)
        state_seed.seed_session(session.pid, [d], cache=cache)
        r = script("tempo_dash.py", "list", "--json", "--lite", "--root", self.root, "--only-roots", cache=cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["tasks"][0]["owners"], [session.pid])


class StoreEnv(Base):
    def test_the_server_keeps_the_variables_that_name_the_store(self):
        kept = {"TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_CHECKOUT_STORE": "1",
                "XDG_CONFIG_HOME": str(self.tmp / "xdg")}
        with mock.patch.dict(os.environ, {**kept, "TEMPO_TAG": "abc", "TEMPO_OWNER": "4"}), \
                mock.patch.object(tempo_dash, "RECORD", self.tmp / "cache" / "dash.json"), \
                mock.patch.object(tempo_dash, "answers", return_value=False), \
                mock.patch.object(tempo_dash.tempo_os, "spawn") as spawn, \
                contextlib.redirect_stderr(io.StringIO()):
            spawn.return_value.poll.return_value = 1
            self.assertEqual(tempo_dash.start(4399, []), 1)
        args, env = spawn.call_args[0][0], spawn.call_args[1]["env"]
        self.assertEqual(args[0], sys.executable)
        self.assertEqual({k: env.get(k) for k in kept}, kept)
        self.assertEqual([k for k in env if k.startswith("TEMPO_") and k not in kept], [])

    def test_the_campaign_lines_start_no_import(self):
        with mock.patch.object(tempo_dash.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            tempo_dash.campaigns_text(0)
        self.assertEqual(run.call_args[1]["env"]["TEMPO_NO_IMPORT"], "1")


class Unreadable(Base):
    def test_a_state_that_cannot_be_read_is_named(self):
        d = make_task(self.root / ".tempo" / "T-001")
        state_seed.break_state(d)
        self.serve()
        data = json.loads(self.get("/api/tasks")[1])
        self.assertEqual((data["tasks"], [u["dir"] for u in data["unreadable"]]), ([], [str(d)]))
        self.assertIn("a stored value cannot be read", data["unreadable"][0]["why"])

    def test_a_failed_process_listing_leaves_the_list_readable(self):
        good = make_task(self.root / ".tempo" / "T-001")
        broken = make_task(self.root / ".tempo" / "T-002")
        state_seed.break_state(broken)
        out = io.StringIO()
        with mock.patch.object(tempo_procs, "snapshot", side_effect=RuntimeError("no process table")), \
                contextlib.redirect_stdout(out):
            code = tempo_dash.main(["list", "--root", str(self.root), "--only-roots"])
        self.assertEqual(code, 0)
        self.assertIn(f"UNREADABLE: {good}  (RuntimeError: no process table)", out.getvalue())
        self.assertIn(f"UNREADABLE: {broken}  (a stored value cannot be read", out.getvalue())

    def test_a_task_is_read_while_another_process_writes(self):
        make_task(self.root / ".tempo" / "T-001")
        with tempo_state._backend().write():
            body = tempo_dash.tasks_body([str(self.root)], 0, registered=False)
        self.assertEqual(([t["task"] for t in body["tasks"]], body["unreadable"]), (["T-001"], []))


class Serving(unittest.TestCase):
    """Which recorded command line is a dashboard server."""

    def serving(self, command, port=4321):
        with mock.patch.object(tempo_os, "WINDOWS", True), \
                mock.patch.object(tempo_procs, "snapshot", return_value={7: {"command": command}}):
            return tempo_dash.serving({"pid": 7, "port": port})

    def test_the_printed_line_is_matched_as_text(self):
        yes = ["python3 /x/tempo_dash.py serve --port 4321", "python3 /x/tempo_dash.py --port 4321 serve",
               "python3.12 /x/tempo_dash.py serve --root /r --port 4321", "python3 /x/tempo_dash.py --port=4321 serve",
               "/usr/bin/python3 /Users/a b/tempo_dash.py serve --port 4321 --root /my repos/x",
               "/lib/Python.app/Contents/MacOS/Python /x/tempo_dash.py serve --port 4321",
               r'''"C:\Program Files\Py 3\python.exe" "C:\a b\tempo_dash.py" serve --port "4321" --root "C:\my r"''',
               "python3 /x/tempo_dash.py serve --port 4321 --root /d/Repos -hosting",
               "python3 /x/tempo_dash.py --root=/d/my repos serve --port 4321",
               "python3 /x/tempo_dash.py serve --root /d/a -- b --port 4321",
               "python3 /x/tempo_dash.py --po 4321 serve", "python3 /x/tempo_dash.py serve --port 4321 --root /a --port 1"]
        no = ["vim /x/tempo_dash.py", "tail -f /x/tempo_dash.py serve", "pgrep -f tempo_dash.py serve --port 4321",
              "python3 /x/tempo_dash.py list --port 4321", "python3 /x/tempo_dash.py list --port 4321 --root /a serve b",
              "python3 /x/tempo_dash.py start --port 4321 --root /a serve b",
              "python3 /x/tempo_dash.py --root=/a/serve/b list --port 4321",
              "python3 /x/victim_tempo_dash.py serve --port 4321", "python3 /x/tempo_dash.py.bak serve --port 4321",
              "python3 /x/tempo_dash.py serve --port 4322", "python3 /x/tempo_dash.py serve --port 43210",
              "python3 /x/tempo_dash.py serve", "python3 /x/tempo_dash.py serve --port x", ""]
        for command in yes:
            with self.subTest(command):
                self.assertTrue(self.serving(command))
        for command in no:
            with self.subTest(command):
                self.assertFalse(self.serving(command))
        self.assertTrue(self.serving("python3 /x/tempo_dash.py serve", port=4310))  # the port it names none of
        self.assertTrue(self.serving("python3 /x/tempo_dash.py serve --root /a --port 1/x", port=4310))


class OldServer(Base):
    """`start` replaces a server of another plugin version or script path."""

    def setUp(self):
        super().setUp()
        self.cache = self.tmp / "cache"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.addCleanup(self.dash, "stop")

    def env(self):
        return {**os.environ, "TEMPO_CACHE": str(self.cache), "TEMPO_OWNER": "0", "TEMPO_NOTIFY": "0"}

    def dash(self, *args, scripts=SCRIPTS):
        r = subprocess.run([sys.executable, str(scripts / "tempo_dash.py"), *map(str, args)], capture_output=True,
                           text=True, env=self.env())
        if args[0] == "start":
            end_with(self, self.cache)
        return r

    def serve_by_hand(self, *args, scripts=SCRIPTS):
        """A server of this test run by `serve`, once it has recorded itself and answers."""
        p = subprocess.Popen([sys.executable, str(scripts / "tempo_dash.py"), *map(str, args)],
                             stdout=subprocess.PIPE, text=True, env=self.env())
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        self.assertTrue(p.stdout.readline().startswith("DASH: "))  # printed once it listens and has its record
        return p

    def copy(self):
        """The scripts of this plugin at another path."""
        plugin = self.tmp / "old" / "plugin"
        for part in ("skills/orchestrator/scripts", ".claude-plugin"):
            shutil.copytree(SCRIPTS.parents[2] / part, plugin / part, ignore=shutil.ignore_patterns("__pycache__"))
        return plugin / "skills" / "orchestrator" / "scripts"

    def known(self, p):
        """status, start and stop take the server `p` for the running one."""
        line = f"DASH: http://127.0.0.1:{self.port}/\n"
        self.assertEqual(self.dash("status").stdout, line)
        r = self.dash("start", "--port", self.port)
        self.assertEqual((r.returncode, r.stdout), (0, line), r.stderr)
        self.assertIsNone(p.poll())
        self.assertEqual(json.loads((self.cache / "dash.json").read_text())["pid"], p.pid)
        self.assertEqual(self.dash("stop").stdout, "DASH: stopped\n")
        self.assertEqual(p.wait(10), -signal.SIGTERM if sys.platform != "win32" else 1)

    def test_a_server_run_by_serve_is_known(self):
        for argv in (["serve", "--root", self.root, "--port", self.port], [f"--port={self.port}", "serve"]):
            with self.subTest(argv):
                self.known(self.serve_by_hand(*argv))

    def test_a_start_with_a_root_that_looks_like_an_option(self):
        root = self.tmp / "Repos -hosting"
        root.mkdir()
        line = f"DASH: http://127.0.0.1:{self.port}/\n"

        def start():
            r = self.dash("start", "--port", self.port, "--root", root)
            self.assertEqual((r.returncode, r.stdout), (0, line), r.stderr)
            return json.loads((self.cache / "dash.json").read_text())

        start()
        self.assertEqual(self.dash("status").stdout, line)
        self.assertEqual(self.dash("stop").stdout, "DASH: stopped\n")
        old = self.start(scripts=self.copy())
        new = start()
        self.assertEqual(new["script"], str(SCRIPTS.resolve() / "tempo_dash.py"))
        self.assertNotEqual(new["pid"], old["pid"])
        self.assertTrue(self.ended(old["pid"]))

    def test_a_server_of_another_path_run_by_serve_is_replaced(self):
        p = self.serve_by_hand("serve", "--root", self.root, "--port", self.port, scripts=self.copy())
        new = self.start()
        self.assertEqual(new["script"], str(SCRIPTS.resolve() / "tempo_dash.py"))
        self.assertNotEqual(new["pid"], p.pid)
        p.wait(10)

    def start(self, **kw):
        r = self.dash("start", "--port", self.port, "--root", self.root, **kw)
        self.assertEqual((r.returncode, r.stdout), (0, f"DASH: http://127.0.0.1:{self.port}/\n"), r.stderr)
        return json.loads((self.cache / "dash.json").read_text())

    def ended(self, pid):
        for _ in range(100):
            if not tempo_procs.alive(pid):
                return True
            time.sleep(0.05)
        return False

    def test_the_record_names_the_script_and_the_version(self):
        rec = self.start()
        manifest = json.loads((SCRIPTS.parents[2] / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual((rec["script"], rec["version"]),
                         (str(SCRIPTS.resolve() / "tempo_dash.py"), manifest["version"]))
        self.assertEqual(self.start()["pid"], rec["pid"])  # its own server is left running

    def test_a_server_of_another_path_is_replaced(self):
        old = self.start(scripts=self.copy())
        new = self.start()
        self.assertEqual(new["script"], str(SCRIPTS.resolve() / "tempo_dash.py"))
        self.assertNotEqual(new["pid"], old["pid"])
        self.assertTrue(self.ended(old["pid"]))

    def test_a_record_of_another_version_or_without_one_is_replaced(self):
        for change in ({"version": "0.0.1"}, {"version": None, "script": None}):  # None: as 0.53.1 wrote it
            with self.subTest(change):
                old = self.start()
                rec = {k: v for k, v in {**old, **change}.items() if v is not None}
                (self.cache / "dash.json").write_text(json.dumps(rec))
                new = self.start()
                self.assertNotEqual(new["pid"], old["pid"])
                self.assertTrue(self.ended(old["pid"]))

    def test_an_old_server_on_another_port_is_stopped_too(self):
        old = self.start()
        (self.cache / "dash.json").write_text(json.dumps({**old, "version": "0.0.1"}))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.assertNotEqual(self.start()["pid"], old["pid"])
        self.assertTrue(self.ended(old["pid"]))


@unittest.skipIf(sys.platform == "win32", "POSIX signals")
class NothingElseIsStopped(Base):
    """`start` and `stop` signal only a `tempo_dash.py serve` on the recorded port while that port answers."""

    def setUp(self):
        super().setUp()
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        self.addCleanup(self.dash, "stop")

    dash, env = OldServer.dash, OldServer.env

    def port_of(self, held):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        if held:  # another program answers there
            s.listen(64)
            self.addCleanup(s.close)
            return s.getsockname()[1]
        with s:
            return s.getsockname()[1]

    def process(self, code, *argv):
        """A process of this test whose command line ends with argv; it has printed once, so it is set up."""
        p = subprocess.Popen([sys.executable, "-c", code + "; print(flush=True); time.sleep(60)", *map(str, argv)],
                             stdout=subprocess.PIPE)
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        p.stdout.readline()
        return p

    def record(self, pid, port):
        (self.cache / "dash.json").write_text(json.dumps({"pid": pid, "port": port, "roots": []}))

    def cases(self, port):
        script = self.tmp / "tempo_dash.py"
        return {"an editor": [script], "tail -f": ["tail", "-f", script], "list": [script, "list", "--json"],
                "a server of another port": [script, "serve", "--port", port + 1],
                "a longer port": [script, "serve", "--port", f"{port}0"]}

    def test_start_leaves_a_process_that_only_names_the_file(self):
        for held in (False, True):
            port = self.port_of(held)
            for name, argv in self.cases(port).items():
                with self.subTest(name, held=held):
                    p = self.process("import time", *argv)
                    self.record(p.pid, port)
                    r = self.dash("start", "--port", port)
                    self.assertIsNone(p.poll())
                    if held:
                        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
                        self.assertIn("taken by something else", r.stderr)
                        self.assertFalse((self.cache / "dash.json").exists())
                    else:
                        self.assertEqual(r.returncode, 0, r.stderr)
                        self.assertNotEqual(json.loads((self.cache / "dash.json").read_text())["pid"], p.pid)
                        self.dash("stop")

    def test_start_leaves_a_server_command_whose_port_does_not_answer(self):
        port = self.port_of(held=False)
        p = self.process("import time", self.tmp / "tempo_dash.py", "serve", "--port", port)
        self.record(p.pid, port)
        self.assertEqual(self.dash("start", "--port", port).returncode, 0)
        self.assertIsNone(p.poll())

    def test_one_that_ignores_the_first_signal_beside_a_foreign_port_holder_survives(self):
        port = self.port_of(held=True)
        p = self.process("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)",
                         self.tmp / "tempo_dash.py")
        self.record(p.pid, port)
        r = self.dash("start", "--port", port)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIsNone(p.poll())

    def test_the_process_is_looked_at_again_before_the_forced_kill(self):
        port = self.port_of(held=True)
        became = "import os, sys; os.execv(sys.executable, [sys.executable, '-c', 'import time; time.sleep(60)'])"
        p = self.process(f"import signal, time; signal.signal(signal.SIGTERM, lambda *a: exec({became!r}))",
                         self.tmp / "tempo_dash.py", "serve", "--port", port)
        self.record(p.pid, port)
        r = self.dash("start", "--port", port)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIsNone(p.poll())

    def test_stop_and_status_leave_it_too(self):
        port = self.port_of(held=True)
        for name, argv in self.cases(port).items():
            with self.subTest(name):
                p = self.process("import time", *argv)
                self.record(p.pid, port)
                self.assertEqual(self.dash("status").stdout, "DASH: not running\n")
                self.assertEqual(self.dash("stop").stdout, "DASH: not running\n")
                self.assertIsNone(p.poll())
                self.assertFalse((self.cache / "dash.json").exists())

    def test_a_server_of_0_53_1_is_stopped(self):
        repo = Path(__file__).resolve().parents[3]
        old = self.tmp / "old"
        old.mkdir()
        got = subprocess.run(["git", "-C", str(repo), "archive", "-o", str(old / "a.tar"), "8913df2",
                              "plugins/tempo/skills/orchestrator/scripts"], capture_output=True)
        if got.returncode:
            self.skipTest("this checkout does not have the commit of 0.53.1")
        shutil.unpack_archive(str(old / "a.tar"), old)
        port = self.port_of(held=False)
        r = self.dash("start", "--port", port, scripts=old / "plugins/tempo/skills/orchestrator/scripts")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.cache / "dash.json").read_text())
        self.assertNotIn("script", rec)
        self.assertEqual(self.dash("start", "--port", port).returncode, 0)
        self.assertNotEqual(json.loads((self.cache / "dash.json").read_text())["pid"], rec["pid"])
        self.assertTrue(OldServer.ended(self, rec["pid"]))
        self.dash("stop")
        scripts = old / "plugins/tempo/skills/orchestrator/scripts"
        for argv in (["serve", "--root", self.root, "--port", port], [f"--port={port}", "serve"]):
            with self.subTest(argv):
                p = OldServer.serve_by_hand(self, *argv, scripts=scripts)
                self.assertEqual(self.dash("status").stdout, f"DASH: http://127.0.0.1:{port}/\n")
                self.assertEqual(self.dash("start", "--port", port).returncode, 0)
                p.wait(10)
                self.assertNotEqual(json.loads((self.cache / "dash.json").read_text())["pid"], p.pid)
                self.dash("stop")


class PageWithAStubEngine(unittest.TestCase):
    """GH-216: the notifier QA puts tests/notify_standin.py's recording `osascript` stub first on PATH, with no node.
    The stub prints nothing and exits 0, so it is no JavaScript engine: the page tests skip, they do not error."""

    def test_page_tests_skip_when_the_only_osascript_is_the_recording_stub(self):
        self.maxDiff = None
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import notify_standin
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        notify_standin.write_stubs(str(tmp / "bin"), str(tmp / "stubs.jsonl"))
        cases = [PageResume("test_the_resume_line_names_the_task_folder_and_where_to_run_it"),
                 PagePrs("test_open_prs_strip_and_chips"),
                 PageCampaigns("test_needs_first_then_waves_and_a_question_opens_in_its_task"),
                 PageCampaigns("test_a_usage_limit_shows_its_window_percentage_and_reset_and_the_usage_reading")]
        result = unittest.TestResult()
        with mock.patch.dict(os.environ, {"PATH": str(tmp / "bin")}):  # the stub first, and no node anywhere
            self.assertIsNone(shutil.which("node"))
            self.assertEqual(shutil.which("osascript"), str(tmp / "bin" / "osascript"))
            unittest.TestSuite(cases).run(result)
        errors = [f"{t.id()}: {tb.strip().splitlines()[-1]}" for t, tb in result.errors + result.failures]
        self.assertEqual(errors, [], "page tests errored instead of skipping with a stub osascript and no node")
        self.assertEqual(len(result.skipped), 4)


class NotUtf8(Base):
    def test_a_byte_that_is_not_utf8_in_its_command_does_not_hide_it(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            self.check(s.getsockname()[1])

    def check(self, port):
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "tempo_dash.py", "serve", "--port",
                              str(port), "caf\udce9"], stdin=subprocess.PIPE)
        self.addCleanup(p.communicate)
        rec = {"pid": p.pid, "port": port}
        record = self.tmp / "dash.json"
        record.write_text(json.dumps(rec))
        with mock.patch.object(tempo_dash, "RECORD", record):
            self.assertEqual(tempo_dash.recorded(), rec)


if __name__ == "__main__":
    unittest.main()
