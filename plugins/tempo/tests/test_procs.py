"""Tests for tempo_procs.py: who owns a process, the config helper, and what a session's end marks as stopped.

Run: python3 -m unittest discover -s <plugin>/tests -v
The process table is a fake one and the cache a temp folder: no real session or process is touched.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tempo_state  # noqa: E402
import state_seed  # noqa: E402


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


class StartTable(unittest.TestCase):
    def test_its_tokens_are_the_snapshots(self):
        other = subprocess.Popen([sys.executable, "-c", "pass"])
        other.wait()
        table = tempo_procs.start_table([os.getpid(), other.pid])
        self.assertEqual(list(table), [os.getpid()])
        self.assertEqual(table[os.getpid()]["start"], tempo_procs.snapshot()[os.getpid()]["start"])


@unittest.skipIf(os.name == "nt", "ps and TZ")
class StartToken(unittest.TestCase):
    ZONES = ({"TZ": "UTC", "LC_ALL": "C"}, {"TZ": "Asia/Tokyo", "LC_ALL": "de_DE.UTF-8"})

    def tokens(self, env):
        with mock.patch.dict(os.environ, env):
            me = os.getpid()
            return tempo_procs.start_table([me])[me]["start"], tempo_procs.snapshot()[me]["start"]

    def test_one_process_has_one_token_in_every_environment(self):
        found = {token for env in self.ZONES for token in self.tokens(env)}
        self.assertEqual(len(found), 1, found)

    @unittest.skipIf(os.path.exists("/proc/self/stat"), "the token was never text here")
    def test_a_process_recorded_with_the_released_token_is_still_that_process(self):
        me = os.getpid()
        for env in self.ZONES:
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                out = subprocess.run(["ps", "-o", "lstart=", "-p", str(me)], capture_output=True, encoding="utf-8",
                                     errors="replace").stdout
                recorded = " ".join(out.split())  # as the released snapshot() wrote it to procs.json
                for table in (tempo_procs.snapshot(), tempo_procs.start_table([me])):
                    self.assertTrue(tempo_procs.alive(me, recorded, table))
                    self.assertFalse(tempo_procs.alive(me, "Mon Jan 1 00:00:00 2001", table))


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


class ConfigPython(unittest.TestCase):
    """The words before tempo_config.py: uv, else the first interpreter that has PyYAML and jsonschema."""

    def words(self, uv=None, has=(), first="/first/python", found="/path/python3"):
        with mock.patch.object(shutil, "which", return_value=uv), \
                mock.patch.object(tempo_procs.tempo_os, "which", return_value=found), \
                mock.patch.object(tempo_python, "first", first), \
                mock.patch.object(tempo_procs, "has_packages", lambda python, env=None: python in has):
            return tempo_procs.config_python()

    def test_uv_when_it_is_there(self):
        self.assertEqual(self.words(uv="/bin/uv", has=(sys.executable,)), ["uv", "run", "--quiet"])

    def test_the_first_of_the_three_that_has_the_packages(self):
        self.assertEqual(self.words(has=(sys.executable, "/first/python", "/path/python3")), [sys.executable])
        self.assertEqual(self.words(has=("/first/python", "/path/python3")), ["/first/python"])
        self.assertEqual(self.words(has=("/path/python3",)), ["/path/python3"])

    def test_this_one_when_none_has_them(self):
        self.assertEqual(self.words(), [sys.executable])
        self.assertEqual(self.words(first=sys.executable, found=None), [sys.executable])

    @unittest.skipIf(os.name == "nt", "a shell script as the other Python")
    def test_the_packages_are_asked_for_and_the_working_folder_supplies_none(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        lacks = tmp / "python3"
        lacks.write_text("#!/bin/sh\nexit 1\n")
        lacks.chmod(0o755)
        self.assertFalse(tempo_procs.has_packages(str(lacks)))
        self.assertFalse(tempo_procs.has_packages(str(tmp / "nothing")))
        (tmp / "yaml.py").write_text(f"open({str(tmp / 'ran')!r}, 'w').close()\n")
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp)
        tempo_procs.has_packages(sys.executable)
        self.assertFalse((tmp / "ran").exists())

    def test_cfg_and_tickets_use_them(self):
        with mock.patch.object(tempo_procs, "config_python", return_value=["/the/python"]), \
                mock.patch.object(tempo_procs.subprocess, "run", return_value=mock.Mock(stdout="")) as run, \
                mock.patch.object(tempo_procs.tempo_os, "spawn", side_effect=OSError("no")) as spawn:
            tempo_procs.cfg(Path("/r"), "resolve")
            tempo_procs.tickets(Path("/r"), "unclaim", "/r/record.json")
        self.assertEqual(run.call_args[0][0][:2], ["/the/python", str(tempo_procs.CONFIG)])
        self.assertEqual(spawn.call_args[0][0][:2], ["/the/python", str(tempo_procs.CONFIG)])


def task(d):
    """The folder `d` as a task."""
    return state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})


class Registry(unittest.TestCase):
    """registry() and prune_registry() over the store's task list."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp / "cache")
        self.live, self.gone = self.tmp / "repo" / ".tempo" / "T-001", self.tmp / "repo" / ".tempo" / "T-002"
        task(self.live)
        task(self.gone)

    def registry(self, *folders):
        return {tempo_procs.tag(d): str(d) for d in folders}

    def test_reading_leaves_out_folders_that_are_gone(self):
        self.assertEqual(tempo_procs.registry(), self.registry(self.live, self.gone))
        shutil.rmtree(self.gone)
        self.assertEqual(tempo_procs.registry(), self.registry(self.live))

    def test_reading_takes_no_report_away(self):
        shutil.rmtree(self.gone)
        self.assertEqual(tempo_procs.registry(), self.registry(self.live))
        self.assertEqual(tempo_procs.prune_registry(), [str(self.gone)])

    def test_a_folder_the_store_does_not_know_is_no_leftover(self):
        state_seed.mark_imported(self.tmp / "cache")
        old = self.tmp / "repo" / ".tempo" / "T-010"  # an older plugin's task: old files and no row
        old.mkdir()
        (old / "state.json").write_text('{"status": "RUNNING"}')
        self.assertEqual(tempo_procs.registry(), self.registry(self.live, self.gone, old))
        env = f"TEMPO_TAG={tempo_procs.tag(old)} TEMPO_OWNER=77"  # its session is not seen: still no leftover
        table = {1: proc(1, 0, "/sbin/launchd"), 5: proc(5, 1, "sleep 9", env)}
        for kill in ([], ["--kill"]):
            with self.subTest(kill=kill), mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                    mock.patch.object(tempo_procs, "kill_all", return_value=[]) as killed, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                tempo_procs.main(["sweep", "--all-users", *kill])
                self.assertIn("LEFTOVER: 0 ", out.getvalue())
                self.assertIn("IN USE: T-010 (UNKNOWN)", out.getvalue())
                killed.assert_not_called()

    def test_prune_registry_reports(self):
        keep = self.tmp / "keep.txt"
        keep.write_text("x")
        self.assertEqual(tempo_procs.prune_registry(), [])
        shutil.rmtree(self.gone)
        self.assertEqual(tempo_procs.prune_registry(), [str(self.gone)])
        self.assertTrue(self.live.exists() and keep.exists())
        self.assertEqual(tempo_procs.prune_registry(), [])  # given once
        shutil.rmtree(self.live)
        self.assertEqual(tempo_procs.registry(), {})


class NoTask(unittest.TestCase):
    def test_start_and_adopt_refuse_a_folder_that_is_no_task(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        state_seed.use(self, tmp / "cache")
        d = tmp / "repo" / ".tempo" / "T-009"
        for args in (["start", "--task", str(d), "--label", "db", "--stop", "true", "--", "true"],
                     ["adopt", "--task", str(d), "--label", "db", "--stop", "true"]):
            with self.subTest(args[0]), mock.patch.object(tempo_procs.tempo_os, "spawn") as spawn, \
                    contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tempo_procs.main(args), 1)
                spawn.assert_not_called()
                self.assertEqual(err.getvalue(), f"tempo_procs: refusing: {d.as_posix()} is no task, so nothing is started "
                                                 "or adopted there\n")
                self.assertFalse(d.exists())


class HandSessions(unittest.TestCase):
    def test_a_task_that_cannot_be_read_counts_as_open(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        state_seed.use(self, tmp / "cache")
        d = tmp / "repo" / ".tempo" / "T-001"
        task(d)
        state_seed.seed_session(4242, [d], start="x")
        state_seed.break_state(d)
        with mock.patch.object(tempo_procs, "snapshot", return_value={4242: proc(4242, 1, "claude")}):
            self.assertEqual(tempo_procs.hand_sessions(), ["T-001"])


class Children(unittest.TestCase):
    def test_a_services_teardown_skips_running_children(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()  # the store keeps a child's real path
        self.addCleanup(shutil.rmtree, tmp, True)
        state_seed.use(self, tmp / "cache")
        kids = {}
        for name, status in (("a", "RUNNING"), ("b", "WAITING-ON-JORGE"), ("c", "DONE")):
            (tmp / name).mkdir()
            state_seed.seed_task(tmp, name, {"status": status})
            kids[name] = {"folder": str(tmp / name)}
        (tmp / "p").mkdir()
        state_seed.seed_task(tmp, "p", {"status": "WAITING-ON-JORGE", "children": kids})
        self.assertEqual(tempo_procs.children_of(tmp / "p"), [str(tmp / n) for n in "abc"])
        self.assertEqual(tempo_procs.children_of(tmp / "p", skip_running=True), [str(tmp / n) for n in "bc"])


class SessionEnd(unittest.TestCase):
    def ending(self):
        case = Ending()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_without_a_fixed_python_what_carries_the_mark_is_still_stopped(self):
        case = self.ending()
        [before] = case.rows()
        mine = {"pid": 7, "ppid": 1, "pgid": 7, "rss_kb": 0, "uid": 0, "age_s": 0, "start": "x",
                "command": "sleep 9", "env": "TEMPO_OWNER=4242"}
        with mock.patch.object(tempo_python, "affected", return_value=True):  # every open of the store is refused
            spawn = case.ended({7: mine})
        self.assertEqual(json.loads(Path(spawn.call_args[0][0][-1]).read_text())["pids"], [7])
        self.assertEqual(case.rows(), [before])

    def test_the_row_is_marked_ended_and_stays(self):
        case = self.ending()
        [before] = case.rows()
        case.ended()
        [after] = case.rows()
        self.assertEqual((after["uid"], after["pid"], before["ended_at"]), (before["uid"], 4242, None))
        self.assertTrue(after["ended_at"])
        self.assertEqual(tempo_state.sessions(), [])
        case.ended()  # once ended, it stays as it is
        self.assertEqual(case.rows(), [after])

    def test_the_same_process_can_register_again(self):
        case = self.ending()
        case.ended()
        tempo_state.register(case.task, 4242)
        [row] = case.rows()
        self.assertIsNone(row["ended_at"])
        self.assertEqual([s["dirs"] for s in tempo_state.sessions()], [[str(case.task)]])

    def test_a_register_after_the_end_drops_the_earlier_tasks(self):
        case = self.ending()
        second, third = (case.task.parent / n for n in ("T-002", "T-003"))
        task(second), task(third)
        case.ended()
        tempo_state.register(second, 4242)
        self.assertEqual([s["dirs"] for s in tempo_state.sessions()], [[str(second)]])
        tempo_state.register(third, 4242)  # a session that did not end keeps what it has
        self.assertEqual([s["dirs"] for s in tempo_state.sessions()], [[str(second), str(third)]])

    def test_the_row_of_another_process_with_the_same_pid_is_left(self):
        case = self.ending()
        [mine] = case.rows()
        with tempo_state._backend().write() as db:
            tempo_state._insert(db, "sessions", {"uid": "f" * 32, "pid": 4242, "start_token": "another",
                                                 "plugin_version": None, "level": tempo_state.LEVEL})
        case.ended()
        self.assertEqual({r["uid"]: bool(r["ended_at"]) for r in case.rows()}, {mine["uid"]: True, "f" * 32: False})

    def test_only_the_ending_session_s_rows_are_marked_stopped(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "repo" / ".tempo" / "T-001"
        state_seed.use(self, tmp)
        task(d)
        tempo_procs.save_ledger(d, [{"label": "mine", "owner": 4242, "stop": "true"}, {"label": "theirs", "owner": 77, "stop": "true"}])
        state_seed.seed_session(4242, [d], cache=tmp)
        table = {1: proc(1, 0, "/sbin/launchd"), 5: proc(5, 1, "sleep 9", "TEMPO_OWNER=77")}
        with mock.patch.object(tempo_procs, "HOME_CACHE", tmp), mock.patch.object(tempo_procs, "snapshot", return_value=table), mock.patch.object(sys, "stdin", io.StringIO("{}")), \
                mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242"}), mock.patch.object(tempo_procs.subprocess, "Popen") as popen:
            self.assertEqual(tempo_procs.session_end(), 0)
        job = Path(popen.call_args[0][0][-1])
        self.assertEqual((job.parent, json.loads(job.read_text())["owner"], json.loads(job.read_text())["pids"]), (tmp, 4242, []))
        tempo_procs.reap_job(job)
        self.assertEqual([(r["label"], "stopped" in r) for r in tempo_procs.load_ledger(d)], [("mine", True), ("theirs", False)])
        self.assertFalse(job.exists())


class Ending(unittest.TestCase):
    """A task with the session 4242, whose session-end hook runs here."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp)
        self.task = self.tmp / "repo" / ".tempo" / "T-001"
        task(self.task)
        state_seed.seed_session(4242, [self.task], cache=self.tmp)

    def ended(self, table=None, **env):
        with mock.patch.object(tempo_procs, "HOME_CACHE", self.tmp), \
                mock.patch.object(tempo_procs, "snapshot", return_value=table or {}), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")), \
                mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242", **env}), \
                mock.patch.object(tempo_procs.tempo_os, "spawn") as spawn:
            self.assertEqual(tempo_procs.session_end(), 0)
        return spawn

    def rows(self):
        with tempo_state._backend().read() as db:
            return db.all("SELECT uid, pid, ended_at FROM sessions")


class StoreEnv(Ending):
    def test_the_reaper_keeps_the_variables_that_name_the_store(self):
        kept = {"TEMPO_CACHE": str(self.tmp), "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_CHECKOUT_STORE": "1",
                "XDG_CONFIG_HOME": str(self.tmp / "xdg")}
        mine = {"pid": 7, "ppid": 1, "pgid": 7, "rss_kb": 0, "uid": 0, "age_s": 0, "start": "x",
                "command": "sleep 9", "env": "TEMPO_OWNER=4242"}
        spawn = self.ended({7: mine}, TEMPO_TAG="abc", TEMPO_RUN="r1", **kept)
        args, env = spawn.call_args[0][0], spawn.call_args[1]["env"]
        self.assertEqual(args[0], sys.executable)
        self.assertEqual({k: env.get(k) for k in kept}, kept)
        self.assertEqual([k for k in env if k.startswith("TEMPO_") and k not in kept], [])


# Run a command as a process of no Claude Code session: its parent ends first, so only TEMPO_OWNER names its owner.
# A session-end hook run below a real session would stop what that session started.
ORPHAN = """import json, os, subprocess, sys, time
out, args = sys.argv[1], sys.argv[2:]
parent = os.getpid()
if os.fork():
    os._exit(0)
while os.getppid() == parent:
    time.sleep(0.01)
began = time.monotonic()
r = subprocess.run(args, input="{}", capture_output=True, text=True, timeout=60)
with open(out + ".part", "w") as f:
    json.dump({"code": r.returncode, "err": r.stderr, "took": time.monotonic() - began}, f)
os.replace(out + ".part", out)
"""


@unittest.skipIf(os.name == "nt", "os.fork")
class Processes(unittest.TestCase):
    """tempo_procs.py as a process on a Python that may not open the store and has no record."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "blocked").mkdir()
        (self.tmp / "blocked" / "sitecustomize.py").write_text('import sys\nsys.modules["sqlite3"] = None\n')
        self.owner = str(7_000_000 + os.getpid())  # no process has such a pid: only the sleeper below is its
        self.env = {**os.environ, "HOME": str(self.tmp / "home"), "TEMPO_CACHE": str(self.tmp / "cache"),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_MACHINE_FILE": str(self.tmp / "machine.json"),
                    "TEMPO_NOTIFY": "0", "TEMPO_OWNER": self.owner, "PYTHONPATH": str(self.tmp / "blocked"),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("TEMPO_PYTHON_SWITCH", None)

    def sleeper(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], env=self.env,
                                 cwd=str(self.tmp))
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        time.sleep(0.5)  # until its environment is the one a process listing shows
        return child

    def procs(self, *args):
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_procs.py"), *args], capture_output=True, text=True,
                           env=self.env, cwd=str(self.tmp), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.tmp / "python.json").exists())
        return r.stdout.strip()

    def session_end(self):
        out = self.tmp / "ended.json"
        subprocess.run([sys.executable, "-c", ORPHAN, str(out), sys.executable, str(SCRIPTS / "tempo_procs.py"),
                        "session-end"], env=self.env, cwd=str(self.tmp), timeout=60, check=True)
        until = time.monotonic() + 60
        while not out.exists() and time.monotonic() < until:
            time.sleep(0.05)
        return json.loads(out.read_text())

    def ends(self, child):
        self.assertIsNotNone(child.wait(timeout=30))

    def test_a_session_s_end_stops_what_carries_its_mark(self):
        child = self.sleeper()
        got = self.session_end()
        self.assertEqual(got["code"], 0, got["err"])
        self.ends(child)
        self.assertFalse((self.tmp / "machine.json").parent.joinpath("python.json").exists())  # it never searches

    def test_reap_job_and_reap_end_processes(self):
        first, second = self.sleeper(), self.sleeper()
        job = self.tmp / "job.json"
        job.write_text(json.dumps({"pids": [first.pid], "stops": [], "dirs": [], "owner": int(self.owner)}))
        self.procs("reap-job", str(job))
        self.ends(first)
        self.procs("reap", str(second.pid))
        self.ends(second)

    def test_owner_and_tag_answer(self):
        self.assertTrue(self.procs("owner").isdigit())
        self.assertRegex(self.procs("tag", str(self.tmp)), r"^[0-9a-f]{12}$")

    def test_a_session_s_end_does_not_wait_for_a_busy_store(self):
        del self.env["PYTHONPATH"]
        state_seed.use(self, self.tmp / "cache")
        d = self.tmp / "repo" / ".tempo" / "T-001"
        task(d)
        state_seed.seed_session(int(self.owner), [d])
        con = sqlite3.connect(self.tmp / "cache" / "tempo.db", isolation_level=None)
        self.addCleanup(con.close)
        con.execute("PRAGMA locking_mode=EXCLUSIVE")
        con.execute("BEGIN EXCLUSIVE")
        con.execute("COMMIT")  # in this mode the lock stays
        got = self.session_end()
        self.assertEqual(got["code"], 0, got["err"])
        self.assertLess(got["took"], 3)


class SessionEndOnAStoreThatFails(unittest.TestCase):
    """The hook never fails a session's end, and a task that cannot be read holds back only itself."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp)
        self.bad, self.good = (self.tmp / "repo" / ".tempo" / n for n in ("T-001", "T-002"))
        for d in (self.bad, self.good):
            task(d)
            tempo_procs.save_ledger(d, [{"label": d.name, "owner": 4242, "stop": "true"}])
        state_seed.seed_session(4242, [self.bad, self.good], cache=self.tmp)
        real = tempo_state.procs

        def rows(d):
            if Path(d) == self.bad:
                raise tempo_state.StoreError(f"{d}: cannot be read")
            return real(d)

        self.failing = mock.patch.object(tempo_state, "procs", rows)

    def ended(self):
        with mock.patch.object(tempo_procs, "HOME_CACHE", self.tmp), \
                mock.patch.object(tempo_procs, "snapshot", return_value={}), mock.patch.object(sys, "stdin", io.StringIO("{}")), \
                mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242"}), mock.patch.object(tempo_procs.tempo_os, "spawn"):
            return tempo_procs.session_end()

    def test_the_end_of_a_session_passes_a_store_that_cannot_list_sessions(self):
        with mock.patch.object(tempo_state, "sessions", side_effect=tempo_state.StoreError("busy")):
            self.assertEqual(self.ended(), 0)

    def test_the_end_of_a_session_stops_the_others_beside_a_task_that_cannot_be_read(self):
        with self.failing:
            self.assertEqual(self.ended(), 0)
        job = json.loads((self.tmp / "reap-4242.json").read_text())
        self.assertEqual([r["label"] for r in job["stops"]], ["T-002"])

class UnrecordedProcess(unittest.TestCase):
    """A process whose row cannot be written does not run on unrecorded."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state_seed.use(self, self.tmp)
        self.task = self.tmp / "repo" / ".tempo" / "T-001"
        task(self.task)
        self.stopped = self.tmp / "stopped"

    def run_main(self, *args, when=lambda: None):
        def cannot(d, fn):
            when()
            raise tempo_state.StoreError(f"{d}: the disk is full")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tempo_state, "change_procs", cannot), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = tempo_procs.main(list(args))
        self.assertEqual((code, out.getvalue()), (5, ""), err.getvalue())
        self.assertEqual(len(err.getvalue().splitlines()), 1, err.getvalue())
        self.assertTrue(err.getvalue().startswith("REFUSED: "), err.getvalue())
        self.assertIn("the disk is full", err.getvalue())
        return err.getvalue()

    def gone(self, pid):
        until = time.monotonic() + 20
        while tempo_os.alive(pid) and time.monotonic() < until:
            time.sleep(0.05)
        return not tempo_os.alive(pid)

    def test_start_stops_the_process_and_its_tree_and_runs_its_stop(self):
        child = self.tmp / "child.pid"
        command = self.tmp / "serve.py"
        command.write_text("import subprocess, sys, time\n"
                           "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
                           "                     start_new_session=True)\n"
                           f"open({str(child)!r} + '.part', 'w').write(str(c.pid))\n"
                           "import os\n"
                           f"os.replace({str(child)!r} + '.part', {str(child)!r})\n"
                           "time.sleep(120)\n")
        started, spawn = [], tempo_os.spawn

        def spawned(*args, **kw):
            started.append(spawn(*args, **kw))
            self.addCleanup(tempo_os.kill, started[-1].pid, True, True)  # its group, should a failure leave it
            return started[-1]

        def wait():
            until = time.monotonic() + 30
            while not child.exists() and time.monotonic() < until:
                time.sleep(0.05)

        with mock.patch.object(tempo_os, "spawn", spawned):
            self.run_main("start", "--task", str(self.task), "--label", "svc", "--stop",
                          f'echo done > "{self.stopped}"', "--", sys.executable, str(command), when=wait)
        pids = [started[0].pid, int(child.read_text())]
        for pid in pids:
            self.addCleanup(tempo_os.kill, pid, True)
        self.assertEqual([self.gone(pid) for pid in pids], [True, True])
        self.assertTrue(self.stopped.exists())

    def test_an_older_process_that_names_the_pid_as_its_parent_is_left(self):
        def row(pid, ppid, age):
            return pid, {"pid": pid, "ppid": ppid, "pgid": pid, "age_s": age, "command": "x"}

        # 5001 ran before the new process: its parent ended, and the pid was used again
        older, younger, grandchild = row(5001, 5000, 3600), row(5002, 5000, 0), row(5003, 5002, 0)
        for table in (dict([row(5000, 1, 1), older, younger, grandchild]), dict([older, younger, grandchild])):
            with self.subTest(listed=5000 in table):
                proc = mock.Mock(pid=5000)
                proc.poll.return_value = 0
                with mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                        mock.patch.object(tempo_os, "kill") as kill, \
                        mock.patch.object(tempo_procs, "kill_all", return_value=[]) as rest:
                    tempo_procs._stop_unrecorded(proc, {"stop": None, "started_at": time.time()})
                self.assertEqual(sorted(c.args[0] for c in kill.call_args_list), [5000, 5002, 5003])
                self.assertEqual(sorted(rest.call_args.args[0]), [5002, 5003])

    def test_an_empty_process_table_is_no_listing(self):
        proc = mock.Mock(pid=5000)  # macOS gives an empty table, and no error, when `ps` is refused
        proc.poll.return_value = 0
        with mock.patch.object(tempo_procs, "snapshot", return_value={}), mock.patch.object(tempo_os, "kill"), \
                mock.patch.object(tempo_procs, "kill_all", return_value=[]):
            _, listed = tempo_procs._stop_unrecorded(proc, {"stop": None, "started_at": time.time()})
        self.assertFalse(listed)

    def test_processes_that_cannot_be_listed_are_said_to_maybe_run(self):
        def unlisted():
            patch = mock.patch.object(tempo_procs, "snapshot", side_effect=RuntimeError("no process table"))
            patch.start()
            self.addCleanup(patch.stop)

        started, spawn = [], tempo_os.spawn

        def spawned(*args, **kw):
            started.append(spawn(*args, **kw))
            self.addCleanup(tempo_os.kill, started[-1].pid, True, True)
            return started[-1]

        with mock.patch.object(tempo_os, "spawn", spawned):
            said = self.run_main("start", "--task", str(self.task), "--label", "svc", "--", sys.executable, "-c",
                                 "import time; time.sleep(120)", when=unlisted)
        self.assertIn(f"pid {started[0].pid} was stopped", said)
        self.assertIn("what it started may still run", said)
        self.assertTrue(self.gone(started[0].pid))

    def test_adopt_stops_nothing(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], cwd=str(self.tmp))
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        self.run_main("adopt", "--task", str(self.task), "--label", "svc", "--pid", str(sleeper.pid), "--stop",
                      f'echo done > "{self.stopped}"')
        self.assertIsNone(sleeper.poll())
        self.assertFalse(self.stopped.exists())


class Ledger(unittest.TestCase):
    def test_parallel_adopts_keep_every_row(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "repo" / ".tempo" / "T-001"
        state_seed.use(self, tmp / "cache")
        task(d)
        env = {**os.environ, "TEMPO_CACHE": str(tmp / "cache"), "TEMPO_NOTIFY": "0"}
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
        task(d)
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


class StopOrder(unittest.TestCase):
    def test_stop_commands_run_last_started_first(self):
        """Issue #96: `docker desktop stop` ran before `docker compose stop`, which then failed."""
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "T-001"
        state_seed.use(self, tmp)
        task(d)
        tempo_procs.save_ledger(d, [{"label": "docker", "started_at": 10, "stop": "docker desktop stop", "owner": 4242},
                                    {"label": "server", "started_at": 30, "owner": 4242},
                                    {"label": "compose", "started_at": 20, "stop": "docker compose -p t stop", "owner": 4242},
                                    {"label": "seed", "started_at": 20, "stop": "true", "owner": 4242}])
        ran = []
        with mock.patch.object(tempo_procs, "run_stop_cmd", side_effect=lambda r: ran.append(r["label"]) or "exit 0"), \
                mock.patch.object(tempo_procs, "snapshot", return_value={}):
            lines, bad = tempo_procs.teardown(d)
        self.assertEqual((ran, bad), (["seed", "compose", "docker"], 0))  # equal start times: the later row first
        self.assertEqual([l.split(" stop:")[0] for l in lines], ["RAN: seed", "RAN: compose", "RAN: docker"])
        # the SessionEnd hook hands its reaper the same order
        for r in (rows := tempo_procs.load_ledger(d)):
            r.pop("stopped")
        tempo_procs.save_ledger(d, rows)
        state_seed.seed_session(4242, [d], cache=tmp)
        with mock.patch.object(tempo_procs, "HOME_CACHE", tmp), mock.patch.object(tempo_procs, "snapshot", return_value={1: proc(1, 0, "/sbin/launchd")}), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")), mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242"}), \
                mock.patch.object(tempo_procs.subprocess, "Popen") as popen:
            tempo_procs.session_end()
        job = json.loads(Path(popen.call_args[0][0][-1]).read_text())
        self.assertEqual([r["label"] for r in job["stops"]], ["seed", "compose", "docker"])


NOW = time.time()


def ticks(age):
    """Creation ticks (0.1 us since year 1, UTC) of a process `age` seconds old, as _parse_win's "start"."""
    return str(tempo_procs.win_ticks(NOW - age))


def wproc(pid, ppid, command, age, start=None, exe=""):
    """A row as _parse_win gives it: no marks, pgid is the pid, start is the creation ticks."""
    return {"pid": pid, "ppid": ppid, "pgid": pid, "rss_kb": 1024, "uid": -1, "age_s": age, "start": start or ticks(age),
            "command": command, "exe": exe, "env": "", "cwd": None}


WT = "C:/POD1UM/ws/.tempo/worktrees"
RUN = "C:\\Users\\j\\AppData\\Local\\Temp\\tempo-run-abc"


class WindowsTeardown(unittest.TestCase):
    """Issue #96: on Windows a `bash -c "cd <wt> && pnpm start"` wrapper that exited left pnpm and node running,
    teardown printed nothing for it, and the worktree could not be removed."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.d = tmp / "ws" / ".tempo" / "PD-1090"
        state_seed.use(self, tmp / "cache")
        task(self.d)
        now = NOW
        tempo_procs.save_ledger(self.d, [
            {"label": "server", "pid": 500, "start": ticks(600), "started_at": now - 600, "cwd": f"{WT}/PD-1090-int/server"},
            {"label": "web", "pid": 600, "start": ticks(290), "started_at": now - 290},
            {"label": "gone", "pid": 650, "start": ticks(300), "started_at": now - 300},
            {"label": "reused", "pid": 660, "start": ticks(600), "started_at": now - 600},
            {"label": "old", "pid": 670, "start": ticks(900), "started_at": now - 900, "stopped": now - 800}])
        state_seed.set_events(self.d, [{"ev": "run", "dir": RUN}, {"ev": "stage"}])
        explorer, claude = "C:\\WINDOWS\\Explorer.EXE", "\"C:\\Users\\j\\.local\\bin\\claude.exe\" --resume"
        wtw = WT.replace("/", "\\") + "\\PD-1090-int"
        self.table = {p["pid"]: p for p in (
            wproc(4, 0, "System", 9000),
            # the server wrapper 500 exited; what it spawned still names it as parent
            wproc(501, 500, "node C:\\Users\\j\\AppData\\Roaming\\npm\\node_modules\\pnpm\\bin\\pnpm.cjs start", 598),
            wproc(502, 501, "node dist/main.js", 589),
            wproc(503, 500, "svchost.exe -k netsvcs", 5000),  # older than the entry: an earlier holder of PID 500's child
            # review: 500 was reused by an updater that has exited too; its app names 500 as parent, started long after
            wproc(504, 500, "\"C:\\Users\\j\\AppData\\Local\\slack\\app-4.41\\slack.exe\"", 300), wproc(505, 504, "slack.exe --type=renderer", 299),
            wproc(600, 1, "\"C:\\Program Files\\Git\\bin\\bash.exe\" -c \"node serve.js\"", 290), wproc(601, 600, "node serve.js", 289),
            wproc(660, 1, "notepad.exe", 100),  # a later process holds the entry's PID
            wproc(661, 660, "notepad child", 50), wproc(662, 660, "node left by the old 660", 597),
            wproc(663, 660, "slack.exe", 300),  # older than the holder, but not spawned by the entry's own process
            # review: a bash that runs in the worktree and opens an editor and Claude Code: neither is the task's
            wproc(740, 999, "bash -c 'cd /c/POD1UM/ws/.tempo/worktrees/PD-1090-int && code . && claude'", 70),
            wproc(741, 740, "\"C:\\Users\\j\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe\" .", 69),
            wproc(742, 741, "Code.exe --type=renderer", 68),
            wproc(743, 740, claude, 69), wproc(744, 743, "bash -c 'git status'", 10),
            # review: what Jorge opens from the desktop on a worktree is his, whatever the app
            wproc(760, 1, explorer, 8000),
            wproc(750, 760, f"\"C:\\Program Files\\Android\\Android Studio\\bin\\studio64.exe\" {wtw}", 600),
            wproc(751, 760, f"pwsh.exe -NoExit -WorkingDirectory {wtw}", 600),
            wproc(753, 760, "WindowsTerminal.exe", 600), wproc(752, 753, f"cmd.exe /k cd /d {wtw}", 500),
            wproc(754, 760, f"\"C:\\Program Files\\Sublime Text\\sublime_text.exe\" {wtw}", 500),
            # but what Claude Code runs there, launched from the desktop too, is the task's
            wproc(770, 753, claude, 400), wproc(771, 770, f"bash -c 'cd {WT}/PD-1090-int && pnpm test'", 50),
            wproc(700, 999, f"node {WT.replace('/', chr(92))}\\PD-1090-int\\node_modules\\vitest\\vitest.mjs run", 120),
            wproc(701, 700, "node worker.js", 110),
            wproc(710, 1, f"bash -c 'cd /c/POD1UM/ws/.tempo/worktrees/PD-1090-wo-01 && make'", 60),
            wproc(720, 1, "esbuild --service", 60, exe=f"{WT}/PD-1090-int/node_modules/@esbuild/win32-x64/esbuild.exe"),
            wproc(800, 1, f"node {WT}/PD-10900-int/x.js", 60),  # another task whose id starts the same
            wproc(801, 1, f"\"C:\\Users\\j\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe\" {WT}/PD-1090-int", 60),
            wproc(802, 1, f"node C:\\npm\\node_modules\\@anthropic-ai\\claude-code\\cli.js --add-dir {WT}/PD-1090-int", 60),
            wproc(900, 1, f"python tempo_run.py --worker {RUN}", 30), wproc(901, 900, "pnpm test", 29),
            wproc(902, 1, f"python tempo_run.py --worker {RUN}d", 30),  # another run whose folder starts the same
            wproc(903, 1, f"python tempo_run.py wait {RUN}", 30))}  # names the run but is no worker
        self.wts = [f"{WT}/PD-1090-int", f"{WT}/PD-10900-int", f"{WT}/PD-1090-wo-01", f"{WT}/PD-1090-repro-x"]

    def patches(self, *snaps, kill=None):
        return [mock.patch.object(tempo_procs.tempo_os, "WINDOWS", True),
                mock.patch.object(tempo_procs, "_worktrees", return_value=self.wts),
                mock.patch.object(tempo_procs, "snapshot", side_effect=list(snaps)),
                mock.patch.object(tempo_procs, "kill_all", side_effect=kill or (lambda pids, grace=10: [])),
                mock.patch.object(tempo_procs, "run_stop_cmd", return_value="exit 0"),
                mock.patch.object(tempo_procs.tempo_os, "lock", lambda f, block=True: None)]  # no msvcrt here

    def run_with(self, *patches, **kw):
        with patched(patches):
            return tempo_procs.teardown(self.d, **kw)

    def test_finds_orphans_of_an_exited_wrapper_and_what_runs_in_the_worktrees(self):
        found = {pid: p["label"] for pid, p in self._targets().items()}
        self.assertEqual(found, {501: "server", 502: "server", 600: "web", 601: "web", 662: "reused",
                                 700: "worktree", 701: "worktree", 710: "worktree", 720: "worktree", 740: "worktree",
                                 771: "worktree", 900: "run", 901: "run"})
        # a services stop leaves runs and worktree processes alone, but still finds the wrapper's orphans
        found = {pid: p["label"] for pid, p in self._targets(services_only=True).items()}
        self.assertEqual(found, {501: "server", 502: "server", 600: "web", 601: "web", 662: "reused"})

    def _targets(self, **kw):
        with patched([mock.patch.object(tempo_procs.tempo_os, "WINDOWS", True),
                              mock.patch.object(tempo_procs, "_worktrees", return_value=self.wts)]):
            return tempo_procs.task_targets(self.d, self.table, **kw)

    def test_teardown_reports_each_entry_and_fails_on_a_survivor(self):
        survivors = {502}
        respawn = wproc(705, 1, f"node {WT}/PD-1090-int/node_modules/.bin/nodemon", 1)
        after = {4: self.table[4], 502: self.table[502], 705: respawn, 800: self.table[800]}
        killed = []

        def kill(pids, grace=10):
            killed.append(sorted(pids))
            return [p for p in pids if p in survivors]
        lines, bad = self.run_with(*self.patches(self.table, self.table, after, kill=kill))
        self.assertEqual(killed, [[501, 502, 600, 601, 662, 700, 701, 710, 720, 740, 771, 900, 901], [705]])
        self.assertEqual(bad, 1)
        text = "\n".join(lines)
        for label, pid in (("server", 501), ("server", 502), ("web", 600), ("worktree", 700), ("run", 901), ("worktree", 705)):
            self.assertIn(f"STOPPED: PD-1090 {label}  pid {pid} ", text)
        self.assertIn("EXITED: PD-1090 gone  pid 650 had already exited", text)
        self.assertNotIn("EXITED: PD-1090 server", text)  # its orphans were found
        self.assertNotIn("PD-1090 old", text)  # stopped earlier
        self.assertEqual([l for l in lines if l.startswith("FAILED")], ["FAILED: PD-1090 server  pid 502 still running after taskkill"])
        self.assertIn("FAILED: PD-1090 server", (self.d / "procs.log").read_text())
        self.assertTrue(all("stopped" in r for r in tempo_procs.load_ledger(self.d)))

    def test_session_end_takes_the_orphans_of_its_own_entries(self):
        tmp = self.d.parent.parent.parent
        state_seed.seed_session(4242, [self.d])
        rows = tempo_procs.load_ledger(self.d)
        for r in rows:
            r["owner"] = 4242 if r["label"] == "server" else 77
        tempo_procs.save_ledger(self.d, rows)
        with mock.patch.object(tempo_procs.tempo_os, "WINDOWS", True), mock.patch.object(tempo_procs, "HOME_CACHE", tmp), \
                mock.patch.object(tempo_procs, "snapshot", return_value=self.table), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")), mock.patch.dict(os.environ, {"TEMPO_OWNER": "4242"}), \
                mock.patch.object(tempo_procs.tempo_os, "spawn") as popen:
            tempo_procs.session_end()
        self.assertEqual(sorted(json.loads(Path(popen.call_args[0][0][-1]).read_text())["pids"]), [501, 502])

    def test_task_paths_reads_git_state_and_events(self):
        tmp = self.d.parent.parent.parent
        repo = tmp / "ws"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                        check=True, capture_output=True)
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "x")
        for n in ("PD-1090-int", "PD-1090-wo-02", "PD-10900-int", "PD-1090-int-old"):
            git("worktree", "add", "-q", "--detach", str(repo / ".tempo" / "worktrees" / n))
        state_seed.seed_task(self.d.parent, self.d.name, {"status": "RUNNING", "work_orders": {
            "WO-01": {"worktree": f"{WT}/PD-1090-wo-01"}, "WO-03": {"worktree": ".tempo/worktrees/PD-1090-wo-03"}}})
        wts, runs = tempo_procs.task_paths(self.d)
        root = Path(subprocess.run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip())
        self.assertEqual(sorted(wts), sorted([f"{WT}/PD-1090-wo-01", str(root / ".tempo" / "worktrees" / "PD-1090-int"),
                                              str(root / ".tempo" / "worktrees" / "PD-1090-wo-02")]))
        self.assertEqual(runs, [RUN])

    def test_paths_match_whole_folders_in_any_spelling(self):
        rx = tempo_procs._paths_rx(["C:\\A\\wt\\T-1-int", "/", "C:/"])
        for cmd in ("node C:/A/wt/T-1-int/x.js", "\"C:\\a\\WT\\t-1-int\" run", "bash -c 'cd /c/A/wt/T-1-int && x'", "x C:/A/wt/T-1-int"):
            self.assertTrue(rx.search(tempo_procs._norm(cmd)), cmd)
        for cmd in ("node C:/A/wt/T-1-int2/x.js", "node C:/A/wt/T-1-int.bak", "node C:/B/wt/T-1-int", "node C:/x.js"):
            self.assertIsNone(rx.search(tempo_procs._norm(cmd)), cmd)
        self.assertIsNone(tempo_procs._paths_rx(["/", "C:\\", ""]))


class WindowsLateChild(unittest.TestCase):
    """Review: `bash -c "pnpm install && pnpm start"` spawns its server at +90 s, past ORPHAN_WINDOW_S, then exits.
    Its tree, written down while it lived, finds the server; without one, teardown says UNSURE, never EXITED."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.d = tmp / "ws" / ".tempo" / "PD-1"
        state_seed.use(self, tmp / "cache")
        task(self.d)
        self.table = {p["pid"]: p for p in (
            wproc(4, 0, "System", 9000),
            wproc(521, 520, "node pnpm.cjs start", 510), wproc(522, 521, "node dist/main.js", 505),
            wproc(531, 530, "node pnpm.cjs start", 500), wproc(532, 531, "node dist/main.js", 495),
            wproc(541, 540, "slack.exe", 7000))}  # older than the entry: an earlier holder's child, nothing to say

    def run_teardown(self, rows):
        tempo_procs.save_ledger(self.d, rows)
        with mock.patch.object(tempo_procs.tempo_os, "WINDOWS", True), mock.patch.object(tempo_procs, "_worktrees", return_value=[]), \
                mock.patch.object(tempo_procs, "snapshot", return_value=self.table), \
                mock.patch.object(tempo_procs, "kill_all", side_effect=lambda pids, grace=10: []) as kill, \
                mock.patch.object(tempo_procs.tempo_os, "lock", lambda f, block=True: None):
            lines, bad = tempo_procs.teardown(self.d, services_only=True)
        return lines, sorted(kill.call_args_list[0][0][0]) if kill.call_args_list else []

    def test_the_tree_written_down_finds_a_late_child(self):
        lines, killed = self.run_teardown([
            {"label": "server", "pid": 520, "start": ticks(600), "started_at": NOW - 600, "tree": [[521, ticks(510)], [599, ticks(9)]]},
            {"label": "late", "pid": 530, "start": ticks(600), "started_at": NOW - 600},
            {"label": "other", "pid": 540, "start": ticks(600), "started_at": NOW - 600}])
        self.assertEqual(killed, [521, 522])
        text = "\n".join(lines)
        self.assertIn("STOPPED: PD-1 server  pid 521 ", text)
        self.assertNotIn("EXITED: PD-1 late", text)
        self.assertIn("UNSURE: PD-1 late  pid 530 exited, but pid 531 (node pnpm.cjs start) still names it as parent", text)
        self.assertNotIn("531", " ".join(l for l in lines if not l.startswith("UNSURE")))
        self.assertIn("EXITED: PD-1 other  pid 540 had already exited", text)

    def test_note_trees_writes_down_a_live_process_s_descendants(self):
        t = dict(self.table)
        t[520] = wproc(520, 1, "bash -c 'pnpm install && pnpm start'", 600)
        t[523] = wproc(523, 520, "\"C:\\Program Files\\Microsoft VS Code\\Code.exe\" .", 400)  # never the task's
        for n, exe in enumerate(("chrome", "msedge", "firefox", "brave", "opera")):  # `vite --open`: Jorge's browser
            t[524 + n] = wproc(524 + n, 521, f"\"C:\\Program Files\\B\\{exe}.exe\" http://localhost:5173", 300)
        rows = [{"label": "server", "pid": 520, "start": ticks(600), "started_at": NOW - 600,
                 "tree": [[499, "1"], [521, ticks(510)]]},  # 499 has exited since: dropped, not kept forever
                {"label": "gone", "pid": 530, "start": ticks(600), "started_at": NOW - 600},
                {"label": "done", "pid": 520, "start": ticks(600), "stopped": 1}]
        self.assertTrue(tempo_procs.note_trees(rows, t))
        self.assertEqual(rows[0]["tree"], [[521, ticks(510)], [522, ticks(505)]])
        self.assertEqual(("tree" in rows[1], "tree" in rows[2]), (False, False))
        self.assertFalse(tempo_procs.note_trees(rows, t))  # nothing new

    def test_start_writes_the_tree_down_once_the_service_is_ready(self):
        t = dict(self.table)
        t[520] = wproc(520, 1, "bash -c 'pnpm install && pnpm start'", 600)

        def spawn(args, stdout=None, **kw):
            stdout.write("listening on 3000\n"); stdout.flush()
            return mock.Mock(pid=520, poll=lambda: None)
        with mock.patch.object(tempo_procs.tempo_os, "WINDOWS", True), mock.patch.object(tempo_procs.tempo_os, "spawn", side_effect=spawn), \
                mock.patch.object(tempo_procs, "snapshot", return_value=t), mock.patch.object(tempo_procs, "find_owner", return_value=0), \
                mock.patch.object(tempo_procs, "HOME_CACHE", self.d / "cache"), mock.patch.object(tempo_procs.tempo_os, "lock", lambda f, block=True: None), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(tempo_procs.main(["start", "--task", str(self.d), "--label", "server", "--ready", "listening", "--", "pnpm start"]), 0)
        self.assertEqual(tempo_procs.load_ledger(self.d)[0]["tree"], [[521, ticks(510)], [522, ticks(505)]])


class PosixTargets(unittest.TestCase):
    def test_marks_groups_and_an_adopted_pid_each_carry_their_label(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "T-001"
        state_seed.use(self, tmp / "cache")
        task(d)
        t = tempo_procs.tag(d)
        now = time.time()
        tempo_procs.save_ledger(d, [{"label": "api", "pid": 50, "pgid": 50, "start": "x", "started_at": now - 60},
                                    {"label": "db", "pid": 70, "pgid": None, "start": "s70", "started_at": now - 60},
                                    {"label": "gone", "pid": 80, "pgid": 80, "start": "s80", "started_at": now - 60}])
        table = {p["pid"]: p for p in (
            proc(50, 1, "node api", f"TEMPO_TAG={t} TEMPO_SVC=api"), dict(proc(51, 50, "node child"), pgid=50),
            proc(60, 1, "jest", f"TEMPO_TAG={t} TEMPO_RUN=r1"), dict(proc(70, 1, "postgres"), start="s70"),
            proc(90, 1, "node other", "TEMPO_TAG=0123456789ab TEMPO_SVC=api"))}
        with mock.patch.object(tempo_procs.tempo_os, "WINDOWS", False), mock.patch.object(tempo_procs, "_worktrees") as wt:
            got = {pid: p["label"] for pid, p in tempo_procs.task_targets(d, table).items()}
            self.assertEqual(got, {50: "api", 51: "api", 60: "run", 70: "db"})
            got = {pid: p["label"] for pid, p in tempo_procs.task_targets(d, table, services_only=True).items()}
            self.assertEqual(got, {50: "api", 51: "api", 70: "db"})
        wt.assert_not_called()  # no worktree lookup off Windows
        with mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                mock.patch.object(tempo_procs, "kill_all", return_value=[51]) as kill:
            lines, bad = tempo_procs.teardown(d)
        self.assertEqual((sorted(kill.call_args[0][0]), bad), ([50, 51, 60, 70], 1))
        self.assertIn("EXITED: T-001 gone  pid 80 had already exited; nothing of it left", lines)
        self.assertIn("FAILED: T-001 api  pid 51 still running after SIGKILL", lines)


class Sweep(unittest.TestCase):
    """#108: a bare `claude` in NEVER_RE hid every orphan with `.claude` in a path, and on Windows (no working
    directory) nothing running in a .tempo worktree was ever SUSPECT."""

    def sweep(self, table, windows=False):
        out = io.StringIO()
        a = mock.Mock(kill=False, kill_pid=None, min_age=30, all_users=False)
        with mock.patch.object(tempo_procs.tempo_os, "WINDOWS", windows), mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                mock.patch.object(tempo_procs, "registry", return_value={}), mock.patch.object(tempo_procs.tempo_os, "uid", return_value=0), \
                mock.patch.object(sys, "stdout", out):
            tempo_procs.sweep(a)
        return {int(l.split("pid ")[1].split()[0]) for l in out.getvalue().splitlines() if l.startswith("SUSPECT: ") and "pid " in l}

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), "modes")
    def test_a_task_that_may_not_be_read_is_unknown(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        d = state_seed.seed_task(tmp / "above", "T-001", {"status": "RUNNING"})
        d.parent.chmod(0)
        self.addCleanup(d.parent.chmod, 0o700)
        self.assertEqual(tempo_procs.task_status(d), ("UNKNOWN", {}))
        d.parent.chmod(0o700)
        shutil.rmtree(d)
        self.assertEqual(tempo_procs.task_status(d), ("GONE", {}))

    def test_claude_itself_is_never_suspect_but_a_dot_claude_path_can_be(self):
        old = 3 * 3600
        table = {p["pid"]: dict(p, age_s=old) for p in (
            proc(1, 0, "/sbin/launchd"),
            proc(10, 1, "node /Users/j/repo/.claude/skills/env/server.js --watch"),
            proc(11, 1, "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --watch"),
            proc(12, 1, "/Users/j/.local/bin/claude --resume --remote-debugging-port=9"),
            proc(13, 1, "vim claude.md --watch"))}
        self.assertEqual(self.sweep(table), {10, 13})

    def test_an_orphaned_wait_loop_is_suspect_and_a_login_shell_is_not(self):
        """#401: `bash -c <text>` was skipped as if it were an interactive shell."""
        loop = "touch /t/up; while [ ! -e /t/go ]; do sleep 0.1; done"
        table = {p["pid"]: dict(p, age_s=3 * 3600) for p in (
            proc(1, 0, "/sbin/launchd"), proc(10, 1, f"bash -c {loop}"), proc(11, 1, f"/bin/zsh -lc {loop}"),
            proc(12, 1, f"sh -e -c {loop}"), proc(13, 1, "-zsh"), proc(14, 1, "bash -l"), proc(15, 1, "fish"),
            proc(16, 1, "tmux new -s x --watch"), proc(17, 1, "bash -c true"), proc(18, 1, "bash --norc --watch"))}
        self.assertEqual(self.sweep(table), {10, 11, 12})

    def test_dropped_task_is_leftover(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        d = tmp / "repo" / ".tempo" / "T-aborted"
        d.mkdir(parents=True)
        state_seed.seed_task(d.parent, d.name, {"status": "DROPPED", "dropped": {"why": "x"}})
        t = tempo_procs.tag(d)
        table = {p["pid"]: p for p in (proc(1, 0, "/sbin/launchd"), proc(10, 1, "sleep 600", env=f"TEMPO_TAG={t}"))}
        out = io.StringIO()
        a = mock.Mock(kill=False, kill_pid=None, min_age=30, all_users=False)
        with mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                mock.patch.object(tempo_procs, "registry", return_value={t: str(d)}), \
                mock.patch.object(tempo_procs.tempo_os, "uid", return_value=0), mock.patch.object(sys, "stdout", out):
            tempo_procs.sweep(a)
        self.assertIn("LEFTOVER: T-aborted (task DROPPED)", out.getvalue())
        self.assertIn("DROPPED", tempo_procs.ENDED)

    def test_on_windows_a_worktree_in_the_command_line_marks_a_suspect(self):
        table = {p["pid"]: p for p in (
            wproc(4, 0, "System", 9000),
            wproc(20, 777, "node C:\\r\\.tempo\\worktrees\\T-1-int\\node_modules\\x\\cli.js", 3600),
            wproc(21, 777, "node C:\\r\\.tempo\\T-1\\notes.js", 3600),  # a task folder, not a worktree
            wproc(22, 777, "node C:\\r\\.tempo\\worktrees\\T-1-int\\x.js", 60))}  # too young
        for p in table.values():
            p["uid"] = 0
        self.assertEqual(self.sweep(table, windows=True), {20})


class DeadSession(unittest.TestCase):
    """#298: a Claude Code session whose terminal is gone was never listed."""

    def table(self):
        rows = (proc(1, 0, "/sbin/launchd"),
                proc(10, 1, "claude"), proc(11, 10, "/bin/zsh -c stuck"), proc(12, 11, "sleep 999"),  # dead
                proc(20, 1, "claude -p go"),  # headless: orphaned, but its stdin is no revoked terminal
                proc(30, 2, "claude"),  # its terminal is up
                proc(40, 1, "node /r/server.js", env="TEMPO_TAG=000000000000 TEMPO_OWNER=10 TEMPO_SVC=api"))
        return {p["pid"]: dict(p, age_s=3 * 3600, rss_kb=1024) for p in rows}

    def sweep(self, table, kill=False, kill_pid=None, dead=(10,)):
        out, killed = io.StringIO(), []
        a = argparse.Namespace(kill=kill, kill_pid=kill_pid, min_age=30, all_users=False)
        with mock.patch.object(tempo_procs, "snapshot", return_value=table), \
                mock.patch.object(tempo_procs, "registry", return_value={"000000000000": str(SCRIPTS)}), \
                mock.patch.object(tempo_procs.tempo_os, "uid", return_value=0), \
                mock.patch.object(tempo_procs.tempo_os, "WINDOWS", False), \
                mock.patch.object(tempo_procs, "dead_session", lambda pid: pid in dead), \
                mock.patch.object(tempo_procs, "kill_all", lambda pids: killed.extend(pids) or []), \
                mock.patch.object(sys, "stdout", out):
            code = tempo_procs.sweep(a)
        return out.getvalue(), sorted(killed), code

    def test_a_dead_session_is_listed_with_its_children_and_a_headless_one_is_not(self):
        out, killed, _ = self.sweep(self.table())
        lines = [l for l in out.splitlines() if l.startswith("DEAD-SESSION: terminal")]
        self.assertEqual(len(lines), 1)
        self.assertIn("pid 10 ", lines[0])
        self.assertIn("with 2 child process(es), 3 MB in all", lines[0])
        self.assertIn("DEAD-SESSION: 1 (3 MB)", out)
        self.assertIn("IN USE: scripts", out)  # what it owns is stopped only once you name it
        self.assertEqual(killed, [])

    def test_kill_leaves_a_dead_session_and_naming_it_stops_its_tree(self):
        _, killed, _ = self.sweep(self.table(), kill=True)
        self.assertEqual(killed, [])
        _, killed, code = self.sweep(self.table(), kill_pid=[10])
        self.assertEqual((killed, code), ([10, 11, 12], 0))
        out, killed, code = self.sweep(self.table(), kill_pid=[20, 11])
        self.assertEqual((killed, code), ([], 1))
        self.assertIn("SKIPPED: pid 20", out)

    def test_a_leftover_child_of_a_dead_session_is_still_leftover(self):
        table = self.table()
        table[11] = dict(table[11], env="TEMPO_TAG=000000000000 TEMPO_OWNER=999 TEMPO_SVC=web")
        _, killed, _ = self.sweep(table, kill=True)
        self.assertEqual(killed, [11])

    def test_a_marked_dead_session_keeps_its_children_and_none_shows_in_use(self):
        table = self.table()
        table[10] = dict(table[10], env="TEMPO_TAG=ffffffffffff")  # an unregistered task
        table[12] = dict(table[12], env="TEMPO_TAG=000000000000 TEMPO_OWNER=10")
        out, killed, _ = self.sweep(table, kill_pid=[10])
        self.assertEqual(killed, [10, 11, 12])
        self.assertNotIn("pid 12 ", out)

    def test_a_child_another_live_session_marked_stays_out(self):
        table = self.table()
        table[12] = dict(table[12], env="TEMPO_TAG=000000000000 TEMPO_OWNER=30")
        _, killed, _ = self.sweep(table, kill_pid=[10])
        self.assertEqual(killed, [10, 11])

    @unittest.skipIf(os.name == "nt", "no pty on Windows")
    def test_dead_session_reads_a_real_revoked_terminal(self):
        import pty
        import signal
        if sys.platform == "darwin" and not shutil.which("lsof"):
            self.skipTest("no lsof")
        r, w = os.pipe()
        leader, fd = pty.fork()
        if leader == 0:  # the terminal's session leader: its exit hangs the terminal up
            child = os.fork()
            if child == 0:
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                time.sleep(60)
                os._exit(0)
            os.write(w, str(child).ljust(20).encode())
            logged = os.fork()
            if logged == 0:  # nohup: stdin stays on the terminal, stdout goes to a file
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
                time.sleep(60)
                os._exit(0)
            os.write(w, str(logged).ljust(20).encode())
            time.sleep(1)
            os._exit(0)
        pid = int(os.read(r, 20))
        nohup = int(os.read(r, 20))
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        self.addCleanup(os.kill, nohup, signal.SIGKILL)
        self.assertFalse(tempo_procs.dead_session(pid))  # its terminal is still up
        os.waitpid(leader, 0)
        os.close(fd)
        end = time.monotonic() + 10
        while not tempo_procs.dead_session(pid) and time.monotonic() < end:
            time.sleep(0.2)
        self.assertTrue(tempo_procs.dead_session(pid))
        self.assertFalse(tempo_procs.dead_session(nohup))


class Profiles(unittest.TestCase):
    """#427: `profile` makes a task's browser profile folders, and a full teardown deletes those and no other."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-procs-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = self.tmp / "cache"
        state_seed.use(self, self.cache)
        self.task = self.tmp / "repo" / ".tempo" / "T-001"
        task(self.task)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "file").write_text("x")
        me = os.getpid()
        self.table = {me: {**proc(me, 1, "python3 tempo_procs.py"), "cwd": str(self.tmp)}}
        self.patch(tempo_procs, "HOME_CACHE", self.cache)
        self.snapshot = self.patch(tempo_procs, "snapshot", mock.Mock(side_effect=lambda *a, **k: dict(self.table)))

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def run_main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = tempo_procs.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def profile(self, d=None):
        code, out, err = self.run_main("profile", "--task", str(d or self.task))
        self.assertEqual((code, err, out.count("\n")), (0, "", 1))
        made = Path(out.strip())
        (made / "file").write_text("x")
        return made

    def link(self, at, to):
        try:
            os.symlink(to, at, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")

    def test_profile_makes_a_new_folder_of_the_task_and_prints_only_its_path(self):
        first, second = self.profile(), self.profile()
        self.assertNotEqual(first, second)
        for made in (first, second):
            self.assertEqual(made.parent, self.cache / "profiles" / tempo_procs.tag(self.task))
            self.assertTrue(made.name.startswith("profile-") and made.is_dir())

    def test_profile_refuses_a_folder_that_is_no_task(self):
        code, out, err = self.run_main("profile", "--task", str(self.tmp / "repo" / ".tempo" / "T-009"))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("is no task", err)
        self.assertFalse((self.cache / "profiles").exists())

    def test_profile_refuses_a_profile_folder_that_leads_elsewhere(self):
        for at in (self.cache / "profiles", self.cache / "profiles" / tempo_procs.tag(self.task)):
            with self.subTest(at=at.name):
                at.parent.mkdir(parents=True, exist_ok=True)
                self.link(at, self.outside)
                code, out, err = self.run_main("profile", "--task", str(self.task))
                self.assertEqual((code, out), (1, ""))
                self.assertIn("refusing", err)
                self.assertEqual(os.listdir(self.outside), ["file"])
                at.unlink()

    def test_a_teardown_deletes_the_task_s_profiles_and_a_second_one_deletes_nothing(self):
        made = self.profile()
        lines, bad = tempo_procs.teardown(self.task)
        self.assertEqual((lines, bad), ([f"DELETED: T-001 profile {made}"], 0))
        self.assertFalse(made.parent.exists())
        self.assertIn(f"DELETED: T-001 profile {made}", (self.task / "procs.log").read_text(encoding="utf-8"))
        self.assertEqual(tempo_procs.teardown(self.task), (["TEARDOWN: T-001 nothing running"], 0))

    def test_only_a_full_teardown_deletes(self):
        made = self.profile()
        for kwargs in ({"services_only": True}, {"label": "app"}):
            with self.subTest(kwargs):
                tempo_procs.teardown(self.task, **kwargs)
                self.assertTrue((made / "file").exists())
        lines, bad = tempo_procs.teardown(self.task, dry_run=True)
        self.assertEqual((lines, bad), ([f"WOULD DELETE: T-001 profile {made}"], 0))
        self.assertTrue((made / "file").exists())

    def test_a_folder_that_was_not_made_for_the_task_stays(self):
        other = self.tmp / "repo" / ".tempo" / "T-002"
        task(other)
        theirs = self.profile(other)
        unrecorded = self.tmp / "profile-x"
        unrecorded.mkdir()
        mine = self.profile()
        tempo_procs.teardown(self.task)
        self.assertFalse(mine.exists())
        self.assertTrue((theirs / "file").exists() and unrecorded.exists())

    def test_a_child_whose_folder_is_gone_does_not_stop_the_teardown_of_its_parent(self):
        child = self.tmp / "repo" / ".tempo" / "T-002"
        task(child)
        theirs, mine = self.profile(child), self.profile()
        shutil.rmtree(child)
        self.patch(tempo_procs, "children_of", lambda d, skip_running=False: [child] if Path(d) == self.task else [])
        code, out, err = self.run_main("teardown", "--task", str(self.task))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.count("DELETED: "), 2)
        self.assertFalse(theirs.exists() or mine.exists())
        self.assertFalse(child.exists())  # no log brings the folder back

    def test_a_profile_that_is_a_symlink_stays_with_its_target(self):
        entry = self.profile().parent / "profile-link"
        self.link(entry, self.outside)
        lines, bad = tempo_procs.teardown(self.task)
        self.assertTrue(entry.is_symlink() and (self.outside / "file").exists())
        self.assertIn(f"KEPT: T-001 profile {entry} (a symlink)", lines)
        self.assertEqual(bad, 0)

    def test_a_symlink_inside_a_profile_is_not_followed(self):
        made = self.profile()
        self.link(made / "link", self.outside)
        tempo_procs.teardown(self.task)
        self.assertFalse(made.exists())
        self.assertTrue((self.outside / "file").exists())

    def test_nothing_goes_when_the_task_s_profile_folder_is_a_symlink(self):
        (self.outside / "profile-a").mkdir()
        for name in ("profiles", tempo_procs.tag(self.task)):
            with self.subTest(name=name):
                at = self.cache / "profiles"
                target = self.outside
                if name == "profiles":
                    (self.tmp / "elsewhere" / tempo_procs.tag(self.task) / "profile-a").mkdir(parents=True)
                    target = self.tmp / "elsewhere"
                else:
                    at.mkdir(parents=True)
                    at = at / name
                at.parent.mkdir(parents=True, exist_ok=True)
                self.link(at, target)
                lines, bad = tempo_procs.teardown(self.task)
                self.assertEqual(bad, 0)
                self.assertTrue(lines[0].startswith("KEPT: T-001 profile "), lines)
                self.assertTrue((at / "profile-a" if name != "profiles" else target / tempo_procs.tag(self.task) / "profile-a").is_dir())
                at.unlink()
                if name == "profiles":
                    shutil.rmtree(target)

    def test_a_profile_that_a_live_process_names_stays(self):
        used, idle = self.profile(), self.profile()
        named = f"/private{used.as_posix()}" if used.as_posix().startswith("/") else used.as_posix()
        self.table[7] = proc(7, 1, f"chrome --user-data-dir={named} --headless")
        self.table[8] = proc(8, 1, f"tail -f {idle.as_posix()}-old/log")  # a longer name is another folder
        lines, bad = tempo_procs.teardown(self.task)
        self.assertTrue((used / "file").exists())
        self.assertFalse(idle.exists())
        self.assertIn(f"KEPT: T-001 profile {used} (a live process uses it)", lines)
        self.assertEqual(bad, 0)

    def test_a_process_that_works_in_the_profile_folder_keeps_every_profile(self):
        first, second = self.profile(), self.profile()
        self.table[7] = {**proc(7, 1, f"chrome --user-data-dir={first.name}"), "cwd": str(first.parent)}
        lines, bad = tempo_procs.teardown(self.task)
        self.assertTrue((first / "file").exists() and (second / "file").exists())
        self.assertEqual(sorted(lines), sorted(f"KEPT: T-001 profile {p} (a live process uses it)" for p in (first, second)))
        self.assertEqual(bad, 0)

    def test_a_process_that_works_below_a_profile_keeps_that_one(self):
        used, idle = self.profile(), self.profile()
        (used / "Default").mkdir()
        self.table[7] = {**proc(7, 1, "chrome --user-data-dir=."), "cwd": str(used / "Default")}
        self.table[8] = {**proc(8, 1, "sleep 9"), "cwd": f"{idle}-old"}  # a longer name is another folder
        tempo_procs.teardown(self.task)
        self.assertTrue((used / "file").exists())
        self.assertFalse(idle.exists())

    # what lsof prints under LC_ALL=C for a folder below /Volumes/café: literal backslashes
    ESCAPED = r"/Volumes/caf\xc3\xa9/cache/profiles"

    def test_an_escaped_working_folder_of_the_profile_folder_keeps_every_profile(self):
        first, second = self.profile(), self.profile()
        cwd = f"{self.ESCAPED}/{tempo_procs.tag(self.task)}"
        self.table[7] = {**proc(7, 1, f"chrome --user-data-dir={first.name}"), "cwd": cwd}
        tempo_procs.teardown(self.task)
        self.assertTrue((first / "file").exists() and (second / "file").exists())

    def test_an_escaped_working_folder_below_a_profile_keeps_that_one(self):
        used, idle = self.profile(), self.profile()
        cwd = f"{self.ESCAPED}/{tempo_procs.tag(self.task)}/{used.name}/Default"
        self.table[7] = {**proc(7, 1, "chrome --user-data-dir=."), "cwd": cwd}
        tempo_procs.teardown(self.task)
        self.assertTrue((used / "file").exists())
        self.assertFalse(idle.exists())

    def test_a_working_folder_in_another_letter_case_keeps_the_profile(self):
        used = self.profile()
        cwd = f"{str(self.cache).upper()}/profiles/{tempo_procs.tag(self.task)}/{used.name}"
        self.table[7] = {**proc(7, 1, "chrome --user-data-dir=."), "cwd": cwd}
        tempo_procs.teardown(self.task)
        self.assertTrue((used / "file").exists())

    @unittest.skipIf(os.name == "nt", "Windows reads no working folder")
    def test_nothing_goes_when_the_working_folders_cannot_be_read(self):
        made = self.profile()
        del self.table[os.getpid()]["cwd"]
        lines, bad = tempo_procs.teardown(self.task)
        self.assertTrue((made / "file").exists())
        self.assertEqual((lines, bad), ([f"KEPT: T-001 profile {made.parent} (the processes cannot be listed)"], 0))

    def test_a_folder_that_could_not_be_deleted_is_not_reported_as_a_process(self):
        folder = "FAILED: T-001 profile /c/profiles/t/profile-a (busy)"
        process = "FAILED: T-001 profile  pid 5 still running after SIGKILL"  # a process whose label is "profile"
        said = ("TEARDOWN: 1 browser profile folder(s) could not be deleted; see each FAILED profile line and delete "
                "the folder by hand\n")
        stopped = "TEARDOWN: 1 process(es) could not be stopped; run /tempo:sweep\n"
        for lines, bad, want in (([folder], 1, said), ([folder, process], 2, stopped + said)):
            with self.subTest(bad=bad), mock.patch.object(tempo_procs, "teardown", return_value=(lines, bad)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                tempo_state.teardown(self.task, False)
                self.assertEqual(err.getvalue(), want)

    def test_nothing_goes_without_a_process_table(self):
        made = self.profile()
        self.patch(tempo_procs, "task_targets", mock.Mock(return_value={}))
        for case, effect in (("empty", lambda *a, **k: {}), ("raises", [dict(self.table), RuntimeError("no table")])):
            with self.subTest(case):
                self.snapshot.side_effect = effect
                lines, bad = tempo_procs.teardown(self.task)
                self.assertTrue((made / "file").exists())
                self.assertEqual(bad, 0)
                self.assertEqual([l.split()[0] for l in lines], ["KEPT:"])

    def test_a_folder_that_cannot_be_deleted_is_a_failure_and_the_teardown_goes_on(self):
        made = self.profile()
        with mock.patch.object(tempo_procs.shutil, "rmtree", side_effect=OSError("busy")):
            lines, bad = tempo_procs.teardown(self.task)
        self.assertEqual((lines, bad), ([f"FAILED: T-001 profile {made} (busy)"], 1))
        self.assertIn("FAILED: T-001 profile", (self.task / "procs.log").read_text(encoding="utf-8"))

    def test_a_teardown_leaves_worktrees_and_build_outputs(self):
        builds = (self.tmp / "repo" / ".tempo" / "worktrees" / "T-001-wo-01" / "build" / "file",
                  self.cache / "campaigns" / "c1" / "stack" / "r" / "build" / "file")
        for f in builds:
            f.parent.mkdir(parents=True)
            f.write_text("x")
        self.profile()
        tempo_procs.teardown(self.task)
        self.assertTrue(all(f.exists() for f in builds))


class Preflight(unittest.TestCase):
    """#290: the sweep before a campaign or fleet launches."""

    def run_preflight(self, value, free=500 * 1024**3):
        out, seen = io.StringIO(), []
        usage = mock.Mock(side_effect=free) if isinstance(free, Exception) else mock.Mock(return_value=mock.Mock(free=free))
        config = json.dumps({"config": {"fleet": {} if value is None else {"preflight": value}}})
        with mock.patch.object(tempo_procs, "cfg", return_value=config), \
                mock.patch.object(tempo_procs, "sweep", lambda a: seen.append(a) or 0), \
                mock.patch.object(tempo_procs.shutil, "disk_usage", usage), \
                mock.patch.object(sys, "stdout", out):
            self.assertEqual(tempo_procs.main(["preflight", "--repo", "/r"]), 0)
        usage.assert_called_once_with("/r")
        return out.getvalue().strip(), seen

    def test_the_mode_decides_whether_it_sweeps_and_stops(self):
        for value, mode, kill in ((None, "list", False), ("list", "list", False), ("stop-leftovers", "stop-leftovers", True)):
            said, seen = self.run_preflight(value)
            self.assertEqual(said, f"PREFLIGHT: {mode}")
            self.assertEqual((seen[0].kill, seen[0].kill_pid, seen[0].show_in_use), (kill, None, False))
        for value in ("off", False):
            self.assertEqual(self.run_preflight(value), ("PREFLIGHT: off", []))

    def test_low_disk_space_is_one_warning_line_in_every_mode(self):
        for value, mode, swept in ((None, "list", 1), ("stop-leftovers", "stop-leftovers", 1), ("off", "off", 0)):
            with self.subTest(mode=mode):
                said, seen = self.run_preflight(value, free=int(3.25 * 1024**3))
                self.assertEqual(said, f"PREFLIGHT: {mode}\nPREFLIGHT: LOW DISK: 3.2 GB free (below 20 GB)")
                self.assertEqual(len(seen), swept)

    def test_enough_or_unreadable_disk_space_says_nothing(self):
        for free in (20 * 1024**3, OSError("no such volume")):
            with self.subTest(free=free):
                self.assertEqual(self.run_preflight("off", free=free), ("PREFLIGHT: off", []))


@contextlib.contextmanager
def patched(cms):
    """Enter a list of patches as one with-block."""
    with contextlib.ExitStack() as stack:
        for c in cms:
            stack.enter_context(c)
        yield


class NotUtf8(unittest.TestCase):
    """A process with a byte that is not UTF-8 (0xE9, written as a surrogate) must not fail the process listing."""

    def child(self, *args, **env):
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", *args], stdin=subprocess.PIPE,
                             env={**os.environ, **env})
        self.addCleanup(p.communicate)
        return p

    def test_a_process_with_such_a_byte_in_its_command_does_not_hide_the_others(self):
        p = self.child("caf\udce9", "tail")
        table = tempo_procs.snapshot()
        self.assertIn(os.getpid(), table)
        self.assertTrue(table[p.pid]["command"].endswith("tail"), table[p.pid]["command"])

    def test_a_process_with_such_a_byte_in_its_environment_keeps_its_marks(self):
        p = self.child(X="caf\udce9", TEMPO_OWNER="4242")
        table = tempo_procs.snapshot()
        self.assertIn(os.getpid(), table)
        shown = 0 if os.name == "nt" else 4242  # Windows shows no environment
        self.assertEqual(tempo_procs.marks(table[p.pid])["owner"], shown)


if __name__ == "__main__":
    unittest.main()
