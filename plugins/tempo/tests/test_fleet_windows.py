"""Windows launch and encoding (issue #253), beside test_fleet_windows_repro.py: the first message with double
quotes, the fallback terminal's own launch file, `_exec` itself, and output that is not valid UTF-8. Windows is
simulated as there; no real session, terminal or fleet is touched.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet as F  # noqa: E402  (modules only: unittest would run their classes here too)
import test_fleet_windows_repro as W  # noqa: E402

tempo_fleet, tc = F.tempo_fleet, W.tc
REQUEST = 'show "two words" and a\\"b, then C:\\dir with space\\'


class WindowsLaunch(F.Base):
    CLAUDE = W.FleetOnWindows.CLAUDE
    windows = W.FleetOnWindows.windows
    powershell = W.FleetOnWindows.powershell
    launched = W.FleetOnWindows.launched
    native_args = staticmethod(W.FleetOnWindows.native_args)

    def record(self, key="K-1", **fields):
        return super().record(key, **{"request": REQUEST, **fields})

    def test_a_request_with_double_quotes_reaches_claude_unchanged(self):
        for route in ("hc run", "herdr space", "tmux"):
            with self.subTest(route=route):
                key, argv, env = self.launched(route)
                seen, screen = self.powershell(argv, env)
                self.assertIsNotNone(seen, screen)
                self.assertIn(tempo_fleet.first_message(tempo_fleet.load(key)), seen["argv"])
                self.assertIn(REQUEST, seen["argv"][0])

    def test_the_fallback_terminal_has_its_own_launch_file_and_session_id(self):
        self.herdr_up()
        (self.fake / "hc.json").write_text(json.dumps({"next": 1, "terms": {}, "sent": [], "label_fails": True}))
        rec = self.record("K-1")
        with self.windows():
            rec = tempo_fleet.launch(rec)
        first = json.loads(tempo_fleet.log_path("K-1", "launch.json").read_text(encoding="utf-8"))
        second = json.loads(tempo_fleet.log_path("K-1", "launch2.json").read_text(encoding="utf-8"))
        sid = lambda spec: spec["argv"][spec["argv"].index("--session-id") + 1]  # noqa: E731
        self.assertNotEqual(sid(first), sid(second))
        self.assertEqual(rec["runs"][-1]["session_id"], sid(second))
        self.assertEqual(self.hc()["terms"][rec["terminal"]]["argv"][-1],
                         str(tempo_fleet.log_path("K-1", "launch2.json")))

    def test_the_posix_launch_is_unchanged(self):
        rec = tempo_fleet.launch(self.record("K-1"))
        argv = self.hc()["terms"][rec["terminal"]]["argv"]
        self.assertEqual(argv[0], "env")
        self.assertIn("claude", argv)

    def test_exec_returns_the_childs_exit_code_and_127_for_a_missing_program(self):
        spec = self.tmp / "spec.json"
        for argv, code, said in (([F.PY, "-c", "import os, sys; sys.exit(int(os.environ['CODE']))"], 7, ""),
                                 (["no-such-program-here"], 127, "no-such-program-here")):
            with self.subTest(code=code):
                spec.write_text(json.dumps({"argv": argv, "env": {"CODE": "7"}}), encoding="utf-8")
                out = self.fleet("_exec", spec, code=code)
                self.assertIn(said, out)


HOSTILE = '/tempo:bug --auto a" & x & "b'
# the two forms npm writes: a node script, and a package that ships a program
NPM_JS = ('@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n\r\n'
          'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n  SET "_prog=node"\r\n)\r\n\r\n'
          'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
          '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n')
NPM_EXE = ('@ECHO off\r\nCALL :find_dp0\r\n'
           '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n')


class Lookup(unittest.TestCase):
    """What `_exec` starts on Windows: from PATH folders only, never through cmd.exe."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-lookup-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cwd, self.bin = self.tmp / "checkout", self.tmp / "npm"
        self.cwd.mkdir()
        self.bin.mkdir()
        old = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, old)

    def put(self, path, text="x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def exec(self, path=None, args=(HOSTILE, "--settings", '{"a": "x | y"}')):
        """(exit code, argv started or None, stderr) of `_exec` on Windows."""
        spec = self.put(self.tmp / "spec.json", json.dumps({"argv": ["claude", *args], "env": {}}))
        err = io.StringIO()
        with mock.patch.dict(os.environ, PATH=os.pathsep.join(path or [str(self.bin)])), \
                mock.patch.object(tempo_fleet.tempo_os, "WINDOWS", True), \
                mock.patch.object(tempo_fleet.subprocess, "Popen") as popen, \
                mock.patch.object(tempo_fleet.signal, "signal"), contextlib.redirect_stderr(err):
            popen.return_value.wait.return_value = 0
            code = tempo_fleet.exec_launch(spec)
        started = popen.call_args.args[0] if popen.called else None
        return code, started, err.getvalue()

    def assert_kept(self, started, head):
        self.assertEqual(started, [*head, HOSTILE, "--settings", '{"a": "x | y"}'])
        self.assertFalse([x for x in head if x.lower().endswith((".cmd", ".bat"))])

    def test_an_npm_shim_of_a_program_runs_the_program(self):
        exe = self.put(self.bin / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
        self.put(self.bin / "claude.cmd", NPM_EXE)
        code, started, err = self.exec()
        self.assertEqual(code, 0, err)
        self.assert_kept(started, [str(exe)])

    def test_an_npm_shim_of_a_script_runs_node_on_it(self):
        js = self.put(self.bin / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js")
        self.put(self.bin / "claude.cmd", NPM_JS)
        node = self.put(self.tmp / "nodejs" / "node.exe")
        code, started, err = self.exec([str(self.bin), str(node.parent)])
        self.assertEqual(code, 0, err)
        self.assert_kept(started, [str(node), str(js)])
        beside = self.put(self.bin / "node.exe")
        self.assert_kept(self.exec([str(self.bin), str(node.parent)])[1], [str(beside), str(js)])

    def test_a_shim_that_cannot_be_read_starts_nothing(self):
        for name, text in (("no target", "@echo off\r\nclaude-real %*\r\n"), ("target gone", NPM_EXE),
                           ("no node", NPM_JS), ("another suffix", '"%dp0%\\x.ps1" %*')):
            with self.subTest(name):
                self.put(self.bin / "claude.cmd", text)
                self.put(self.bin / "x.ps1")
                if name == "no node":
                    self.put(self.bin / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js")
                code, started, err = self.exec()
                self.assertEqual((code, started), (127, None), err)
                self.assertIn(f"{self.bin / 'claude.cmd'} would run through cmd.exe", err)

    def test_the_current_directory_is_never_searched(self):
        for name in ("claude.cmd", "claude.exe"):
            self.put(self.cwd / name)
        self.put(self.cwd / "sub" / "claude.exe")
        real = self.put(self.bin / "claude.exe")
        entries = [str(self.cwd), ".", "", "sub", str(self.cwd / "sub"), f'"{self.bin}"']
        code, started, err = self.exec(entries)
        self.assertEqual((code, started[0]), (0, str(real)), err)
        real.unlink()
        code, started, err = self.exec(entries)
        self.assertEqual((code, started), (127, None))
        self.assertIn("tempo_fleet: claude is not on PATH", err)


class Headless(F.Base):
    """The headless backend finds claude as `_exec` does, and never in the worker's checkout."""
    windows = W.FleetOnWindows.windows

    def start(self, folders):
        """The record after a Windows headless launch with PATH `folders`, and the spawn mock."""
        rec = self.record(backend="headless", request=HOSTILE)
        with mock.patch.dict(os.environ, PATH=os.pathsep.join(map(str, folders))), self.windows(), \
                mock.patch.object(tempo_fleet.tempo_os, "spawn") as spawn, \
                contextlib.redirect_stderr(io.StringIO()):
            os.chdir(self.fake)  # the supervisor's folder is not the worker's
            spawn.return_value.pid = 4242
            rec = tempo_fleet.launch(rec)
        return rec, spawn

    def put(self, path, text="x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_claude_in_the_checkout_is_never_started(self):
        self.put(self.repo / "claude.exe")
        self.put(self.repo / "tools" / "claude.exe")
        real = self.put(self.tmp / "npm" / "claude.exe")
        rec, spawn = self.start([self.repo, self.repo / "tools", real.parent])
        self.assertEqual(spawn.call_args.args[0][0], str(real), rec["reason"])

    def test_an_npm_shim_starts_its_program_with_the_request_unchanged(self):
        npm = self.tmp / "npm"
        exe = self.put(npm / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
        self.put(npm / "claude.cmd", NPM_EXE)
        rec, spawn = self.start([npm])
        argv = spawn.call_args.args[0]
        self.assertEqual(argv[0], str(exe), rec["reason"])
        self.assertIn(tempo_fleet.first_message(rec), argv)

    def test_a_refused_shim_stalls_the_worker_and_spawns_nothing(self):
        self.put(self.tmp / "npm" / "claude.cmd", "@echo off\r\nclaude-real %*\r\n")
        rec, spawn = self.start([self.tmp / "npm"])
        self.assertEqual(rec["status"], "STALLED")
        self.assertIn("launch failed", rec["reason"])
        self.assertIn("cmd.exe", rec["reason"])
        spawn.assert_not_called()


class CurrentDirectory(unittest.TestCase):
    """On Windows no program is taken from the current directory by its bare name."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-cwd-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)

    def run_main(self, mod):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            mod.main(["--help"])

    def test_both_scripts_tell_windows_to_skip_the_current_directory(self):
        for mod in (tempo_fleet, tc):
            for windows, want in ((False, None), (True, "1")):
                with self.subTest(mod=mod.__name__, windows=windows):
                    os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                    with mock.patch.object(tempo_fleet.tempo_os, "WINDOWS", windows):
                        self.run_main(mod)
                    self.assertEqual(os.environ.get("NoDefaultCurrentDirectoryInExePath"), want)

    def test_a_hit_in_the_current_directory_is_not_returned(self):
        other = self.tmp.parent / (self.tmp.name + "-bin")
        other.mkdir()
        self.addCleanup(shutil.rmtree, other, True)
        (other / "herdr-app.exe").write_text("x")
        for hit in (str(self.tmp / "herdr-app.exe"), os.path.join(".", "herdr-app.exe")):
            for path, want in ((str(other), str(other / "herdr-app.exe")), ("", None)):
                with self.subTest(hit=hit, path=path), mock.patch.dict(os.environ, PATH=path), \
                        mock.patch.object(tempo_fleet.tempo_os, "WINDOWS", True), \
                        mock.patch.object(shutil, "which", return_value=hit):
                    self.assertEqual(tempo_fleet.tempo_os.which("herdr-app"), want)

    def prepare(self, prefix, base):
        """(PATH entries, sys.executable) after prepare_env in the environment `prefix`, and the PATH before."""
        python = str(prefix / "bin" / "python")
        path = os.pathsep.join([str(prefix / "bin"), str(self.tmp)])
        os.environ.update(VIRTUAL_ENV=str(self.tmp / "my" / ".venv"), PATH=path)
        with mock.patch.object(sys, "prefix", str(prefix)), mock.patch.object(sys, "executable", python), \
                mock.patch.object(sys, "_base_executable", str(base), create=True):
            tempo_fleet.tempo_os.prepare_env()
            used = sys.executable
        self.assertEqual(os.environ["VIRTUAL_ENV"], str(self.tmp / "my" / ".venv"))
        return os.environ["PATH"].split(os.pathsep), used, path.split(os.pathsep), python

    def test_the_throwaway_environment_of_uv_tool_run_is_not_passed_on(self):
        base = self.tmp / "installed" / "python3"
        path, used, _, _ = self.prepare(self.tmp / "cache" / "archive-v0" / "abc123", base)
        self.assertEqual((path, used), ([str(self.tmp)], str(base)))

    def test_an_activated_environment_stays(self):
        path, used, before, python = self.prepare(self.tmp / "my" / ".venv", self.tmp / "installed" / "python3")
        self.assertEqual((path, used), (before, python))

    def test_git_bash_is_not_taken_from_the_current_directory(self):
        for name in ("bash.exe", "git.exe"):
            (self.tmp / name).write_text("x")
        os.environ.pop("CLAUDE_CODE_GIT_BASH_PATH", None)
        tempo_os = tempo_fleet.tempo_os
        with mock.patch.dict(os.environ, PATH=""), mock.patch.object(tempo_os, "WINDOWS", True), \
                mock.patch.object(shutil, "which", lambda name, **k: str(self.tmp / f"{name}.exe")):
            found = [tempo_os.git_bash(), tempo_os.shell("x")[0], tempo_os.command(["bash", "b"])[0]]
        for program in found:
            self.assertFalse(str(program).startswith(str(self.tmp)), found)


@unittest.skipUnless(shutil.which("uv"), "uv is not on PATH")
class UvToolRun(unittest.TestCase):
    """The uv command of /tempo:fleet and /tempo:campaign runs nothing the folder holds."""

    def command(self, name):
        """The argv the command file gives for `<name>` when uv is on PATH."""
        md = (F.PLUGIN / "commands" / "campaign.md").read_text(encoding="utf-8")
        words = re.search(rf"`<{name}>` is `(uv [^`]+)`", md)[1].split()
        return [shutil.which("uv"), *words[1:-1], str(F.SCRIPTS / Path(words[-1]).name)]

    def test_nothing_in_the_folder_runs(self):
        tmp = Path(tempfile.mkdtemp(prefix="tempo-uv-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        repo, marker = tmp / "repo", tmp / "marker"
        venv.create(repo / ".venv", with_pip=False)
        write = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"
        (next((repo / ".venv").glob("lib/python*/site-packages")) / "x.pth").write_text(write + "\n")
        (repo / "uv.toml").write_text("not toml [[[\n")
        named = repo / "named-python"
        named.write_text(f"#!{F.PY}\n{write}\n")
        named.chmod(0o755)
        (repo / ".python-version").write_text(f"{named}\n")
        (repo / "sub").mkdir()
        subprocess.run([str(repo / ".venv" / "bin" / "python"), "-c", "pass"], check=True)
        self.assertTrue(marker.exists(), "the .pth line does not work")
        marker.unlink()
        env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
        env["TEMPO_CACHE"] = str(tmp / "cache")
        for name in ("fleet", "campaign"):
            for cwd in (repo, repo / "sub"):
                with self.subTest(name, cwd=cwd.name):
                    env["UV_CACHE_DIR"] = tempfile.mkdtemp(dir=tmp)
                    marker.unlink(missing_ok=True)
                    r = subprocess.run([*self.command(name), "--help"], cwd=cwd, env=env, capture_output=True,
                                       text=True, timeout=120)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertFalse(marker.exists(), r.stderr)


class InvalidBytes(F.Base):
    BAD = b"ok \x8f\xff end\n"
    cp1252 = W.FleetOnWindows.cp1252

    def script(self, path):
        path.write_text(f"#!{F.PY}\nimport sys\nsys.stdout.buffer.write({self.BAD!r})\n")
        path.chmod(0o755)
        return path

    def test_a_terminal_with_invalid_bytes_is_read_without_raising(self):
        rec = self.record(terminal="t1")
        self.script(self.bin / "hc")
        with self.cp1252(), mock.patch.object(tempo_fleet.Hc, "info", lambda *a, **k: {"state": "live"}):
            self.assertIn("ok \ufffd\ufffd end", tempo_fleet.Hc().read(rec))

    def test_the_ci_watch_reads_invalid_bytes(self):
        d = self.task("K-1")
        self.state("set", d, "--stage", "CI-WAIT", "--pr", "https://github.com/o/r/pull/7", "--next",
                   "CI-WAIT: watch PR 7")
        ci = self.tmp / "ci.py"
        ci.write_text("import sys\nsys.stdout.buffer.write(b'RED: \\x8f failed\\n')\n")
        rec = self.record(backend="headless", status="CI-WAIT", task="T-001", task_dir=str(d))
        with self.cp1252(), mock.patch.object(tempo_fleet, "CI_PY", ci):
            tempo_fleet.ci_step(rec, tempo_fleet.task_state(rec))
        self.assertIn("RED: \ufffd failed", tempo_fleet.load("K-1").get("pending") or "")

    def test_the_campaign_reads_fleet_with_invalid_bytes(self):
        import os
        os.environ["TEMPO_CAMPAIGN_FLEET"] = str(self.script(self.tmp / "fleet.py"))
        with self.cp1252():
            r = tc.fleet("status")
        self.assertEqual((r.returncode, r.stdout), (0, "ok \ufffd\ufffd end\n"))

    def test_repo_ok_names_the_encoding(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(kw)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(tc.subprocess, "run", run):
            self.assertTrue(tc.repo_ok(self.repo))
        self.assertEqual((seen.get("encoding"), seen.get("errors")), ("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
