"""Tests for tempo_procs.py: who owns a process, the config helper, and what a session's end marks as stopped.

Run: python3 -m unittest discover -s <plugin>/tests -v
The process table is a fake one and the cache a temp folder: no real session or process is touched.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_procs  # noqa: E402


def proc(pid, ppid, command, env=""):
    return {"pid": pid, "ppid": ppid, "pgid": pid, "rss_kb": 0, "uid": 0, "age_s": 0, "start": "x", "command": command, "env": env}


class Owner(unittest.TestCase):
    def test_a_claude_ancestor_beats_the_inherited_mark(self):
        table = {p["pid"]: p for p in (
            proc(1, 0, "/sbin/launchd"), proc(10, 1, "claude"), proc(20, 10, "/bin/zsh -c tempo_run.py"),
            proc(30, 20, "python3 tempo_run.py --worker x"), proc(40, 30, "node /x/claude-code/cli.js -p go"),
            proc(50, 40, "python3 tempo_state.py"), proc(60, 1, "python3 tempo_run.py --worker y"), proc(70, 60, "bash -c t"))}
        with mock.patch.dict(os.environ, {"TEMPO_OWNER": "999"}):
            self.assertEqual(tempo_procs.find_owner(table, 30), 10)  # the session above, not the mark
            self.assertEqual(tempo_procs.find_owner(table, 50), 40)  # a session started under a run: the nearest one
            self.assertEqual(tempo_procs.find_owner(table, 70), 999)  # a detached worker: only the mark is left
        with mock.patch.dict(os.environ):
            os.environ.pop("TEMPO_OWNER", None)
            self.assertEqual(tempo_procs.find_owner(table, 70), 0)


class Cfg(unittest.TestCase):
    def test_cfg_runs_the_config_script_with_uv_or_this_python(self):
        done = mock.Mock(stdout="{}")
        for uv, how in (("/bin/uv", ["uv", "run", "--quiet"]), (None, [sys.executable])):
            with mock.patch.object(shutil, "which", return_value=uv), \
                    mock.patch.object(tempo_procs.subprocess, "run", return_value=done) as run:
                self.assertEqual(tempo_procs.cfg(Path("/r"), "resolve", "--format", "json"), "{}")
            self.assertEqual(run.call_args[0][0], [*how, str(tempo_procs.CONFIG), "--repo", str(Path("/r")), "resolve", "--format", "json"])
            self.assertTrue(run.call_args[1]["check"] and run.call_args[1]["timeout"])
        self.assertTrue(tempo_procs.CONFIG.is_file())


class Registry(unittest.TestCase):
    def test_reading_drops_records_of_folders_that_are_gone(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        live, gone = tmp / "repo" / ".tempo" / "T-001", tmp / "repo" / ".tempo" / "T-002"
        live.mkdir(parents=True)
        gone.mkdir(parents=True)
        with mock.patch.object(tempo_procs, "REGISTRY", tmp / "tasks"):
            tempo_procs.register(live)
            tempo_procs.register(gone)
            (tmp / "tasks" / "junk.json").write_text("not json")
            shutil.rmtree(gone)
            self.assertEqual(tempo_procs.registry(), {tempo_procs.tag(live): str(live.resolve())})
            self.assertFalse((tmp / "tasks" / f"{tempo_procs.tag(gone)}.json").exists())
            self.assertTrue((tmp / "tasks" / "junk.json").exists())  # unreadable: skipped, not deleted


class Children(unittest.TestCase):
    def test_a_services_teardown_skips_running_children(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        kids = {}
        for name, status in (("a", "RUNNING"), ("b", "WAITING-ON-JORGE"), ("c", "DONE")):
            (tmp / name).mkdir()
            (tmp / name / "state.json").write_text(json.dumps({"status": status}))
            kids[name] = {"folder": str(tmp / name)}
        (tmp / "p").mkdir()
        (tmp / "p" / "state.json").write_text(json.dumps({"status": "WAITING-ON-JORGE", "children": kids}))
        self.assertEqual(tempo_procs.children_of(tmp / "p"), [str(tmp / n) for n in "abc"])
        self.assertEqual(tempo_procs.children_of(tmp / "p", skip_running=True), [str(tmp / n) for n in "bc"])


class SessionEnd(unittest.TestCase):
    def test_only_the_ending_session_s_rows_are_marked_stopped(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "repo" / ".tempo" / "T-001"
        d.mkdir(parents=True)
        tempo_procs.save_ledger(d, [{"label": "mine", "owner": 4242, "stop": "true"}, {"label": "theirs", "owner": 77, "stop": "true"}])
        (tmp / "sessions").mkdir()
        (tmp / "sessions" / "4242.json").write_text(json.dumps([str(d)]))
        table = {1: proc(1, 0, "/sbin/launchd"), 5: proc(5, 1, "sleep 9", "TEMPO_OWNER=77")}
        with mock.patch.object(tempo_procs, "HOME_CACHE", tmp), mock.patch.object(tempo_procs, "SESSIONS", tmp / "sessions"), \
                mock.patch.object(tempo_procs, "snapshot", return_value=table), mock.patch.object(sys, "stdin", io.StringIO("{}")), \
                mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242"}), mock.patch.object(tempo_procs.subprocess, "Popen") as popen:
            self.assertEqual(tempo_procs.session_end(), 0)
        job = Path(popen.call_args[0][0][-1])
        self.assertEqual((job.parent, json.loads(job.read_text())["owner"], json.loads(job.read_text())["pids"]), (tmp, 4242, []))
        tempo_procs.reap_job(job)
        self.assertEqual([(r["label"], "stopped" in r) for r in tempo_procs.load_ledger(d)], [("mine", True), ("theirs", False)])
        self.assertFalse(job.exists())


class Ledger(unittest.TestCase):
    def test_parallel_adopts_keep_every_row(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "repo" / ".tempo" / "T-001"
        d.mkdir(parents=True)
        env = {**os.environ, "TEMPO_CACHE": str(tmp / "cache")}
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / "tempo_procs.py"), "adopt", "--task", str(d), "--label",
                                   f"svc{i}", "--stop", "true"], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                 for i in range(12)]
        errs = [p.communicate(timeout=60)[1] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 12, errs)
        self.assertEqual(sorted(r["label"] for r in tempo_procs.load_ledger(d)), sorted(f"svc{i}" for i in range(12)))
        self.assertEqual(list(d.glob("*.tmp")), [])

    def test_teardown_keeps_a_row_added_while_it_ran(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "T-001"
        d.mkdir()
        tempo_procs.save_ledger(d, [{"label": "old", "started_at": 1, "stop": "true"}])
        late = {"label": "late", "started_at": 9e12}

        def stop_cmd(row):  # a start lands while the stop command runs
            tempo_procs.save_ledger(d, tempo_procs.load_ledger(d) + [late])
            return "exit 0"
        with mock.patch.object(tempo_procs, "run_stop_cmd", side_effect=stop_cmd), \
                mock.patch.object(tempo_procs, "snapshot", return_value={}):
            tempo_procs.teardown(d)
        self.assertEqual([(r["label"], "stopped" in r) for r in tempo_procs.load_ledger(d)], [("old", True), ("late", False)])


    def test_a_machine_wide_stop_command_is_refused(self):
        for cmd in ("docker compose down", "docker-compose -f x.yml down -v", "adb emu kill", "cd x && docker compose stop"):
            self.assertTrue(tempo_procs.unscoped_stop(cmd), cmd)
        for cmd in (None, "docker compose -p t1 down", "docker compose --project-name t1 down", "COMPOSE_PROJECT_NAME=t1 docker compose down",
                    "adb -s emulator-5556 emu kill", "kill 123", "docker compose up"):
            self.assertIsNone(tempo_procs.unscoped_stop(cmd), cmd)
        d = Path(tempfile.mkdtemp(prefix="tempo-procs-test-"))
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(tempo_procs.main(["adopt", "--task", str(d), "--label", "db", "--stop", "docker compose down"]), 2)
            self.assertEqual(tempo_procs.main(["start", "--task", str(d), "--label", "db", "--stop", "adb emu kill", "--", "true"]), 2)
        self.assertEqual(tempo_procs.load_ledger(d), [])


if __name__ == "__main__":
    unittest.main()
