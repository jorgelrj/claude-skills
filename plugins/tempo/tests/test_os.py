"""Tests for tempo_os.py and the Windows process table: the parts that run on any machine.

Run: python3 -m unittest discover -s <plugin>/tests -v
Locks, kills and detach on Windows itself are only checked on a Windows machine.
"""
import ntpath
import os
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402

HOLD = "import sys, time; sys.path.insert(0, sys.argv[1]); import tempo_os; f = open(sys.argv[2], 'a+'); " \
       "tempo_os.lock(f); print('held', flush=True); time.sleep(30)"


class Primitives(unittest.TestCase):
    def test_a_held_lock_refuses_a_second_holder_and_its_text_stays_readable(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "heavy-0.lock"
            path.write_text("WO-01 | pid 1\n", encoding="utf-8")
            p = subprocess.Popen([sys.executable, "-c", HOLD, str(SCRIPTS), str(path)], stdout=subprocess.PIPE, text=True)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline().strip(), "held")
            with open(path, "a+", encoding="utf-8") as f:
                with self.assertRaises(OSError):
                    tempo_os.lock(f, block=False)
                f.seek(0)
                self.assertEqual(f.read(), "WO-01 | pid 1\n")
            p.kill(); p.wait()
            with open(path, "a+", encoding="utf-8") as f:
                tempo_os.lock(f, block=False)  # free once the holder is gone

    def test_alive_never_harms_what_it_probes(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertTrue(tempo_os.alive(p.pid))
        self.assertTrue(tempo_os.alive(p.pid))  # on Windows os.kill(pid, 0) would have ended it
        tempo_os.kill(p.pid, force=True)
        p.wait(10)
        self.assertFalse(tempo_os.alive(p.pid))
        self.assertFalse(tempo_os.alive("x"))


class Flush(unittest.TestCase):
    def setUp(self):
        self.file = tempfile.TemporaryFile()
        self.addCleanup(self.file.close)

    @unittest.skipIf(os.name == "nt", "fcntl")
    def test_macos_empties_the_drives_cache_too(self):
        calls = []
        with mock.patch.object(tempo_os.sys, "platform", "darwin"), \
                mock.patch.object(tempo_os.fcntl, "F_FULLFSYNC", 51, create=True), \
                mock.patch.object(tempo_os.fcntl, "fcntl", lambda *a: calls.append(a)), \
                mock.patch.object(tempo_os.os, "fsync", lambda fd: calls.append("fsync")):
            tempo_os.flush(self.file.fileno())
        self.assertEqual(calls, [(self.file.fileno(), 51)])

    @unittest.skipIf(os.name == "nt", "fcntl")
    def test_a_file_system_without_it_and_other_systems_use_fsync(self):
        def refused(*a):
            raise OSError("not here")

        for platform in ("darwin", "linux"):
            calls = []
            with self.subTest(platform), mock.patch.object(tempo_os.sys, "platform", platform), \
                    mock.patch.object(tempo_os.fcntl, "F_FULLFSYNC", 51, create=True), \
                    mock.patch.object(tempo_os.fcntl, "fcntl", refused), \
                    mock.patch.object(tempo_os.os, "fsync", calls.append):
                tempo_os.flush(self.file.fileno())
            self.assertEqual(calls, [self.file.fileno()])


class CommandLines(unittest.TestCase):
    def test_posix_powershell_and_cmd(self):
        words = ["python", "/a b/it's.py", "db", "use", "--repo", "/r $x"]
        with mock.patch.object(tempo_os, "WINDOWS", False):
            [(shell, line)] = tempo_os.command_lines(words)
        self.assertEqual((shell, shlex.split(line)), ("POSIX", words))
        with mock.patch.object(tempo_os, "WINDOWS", True):
            self.assertEqual(tempo_os.command_lines(words), [
                ("PowerShell", "python '/a b/it''s.py' db use --repo '/r $x'"),
                ("cmd.exe", 'python "/a b/it\'s.py" db use --repo "/r $x"')])
            # a program that has to be quoted takes PowerShell's call operator
            [(_, powershell), (_, cmd)] = tempo_os.command_lines(["C:\\Program Files\\python.exe", "-V"])
            self.assertEqual(powershell, "& 'C:\\Program Files\\python.exe' -V")
            self.assertEqual(cmd, '"C:\\Program Files\\python.exe" -V')


class GitBash(unittest.TestCase):
    def test_finds_bash_from_each_git_layout_and_never_the_wsl_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "Git"
            for rel in ("bin/bash.exe", "usr/bin/bash.exe", "cmd/git.exe", "mingw64/bin/git.exe"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).touch()
            for git in ("cmd/git.exe", "mingw64/bin/git.exe"):
                with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.dict(os.environ, {"CLAUDE_CODE_GIT_BASH_PATH": ""}), \
                        mock.patch.object(tempo_os.shutil, "which", lambda n, g=git: str(root / g) if n == "git" else None):
                    self.assertEqual(tempo_os.git_bash(), os.path.join(str(root), "bin", "bash.exe"), git)
            wsl = lambda n: "C:\\Windows\\System32\\bash.exe" if n == "bash" else None
            with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.dict(os.environ, {"CLAUDE_CODE_GIT_BASH_PATH": ""}), \
                    mock.patch.object(tempo_os.shutil, "which", wsl):
                self.assertIsNone(tempo_os.git_bash())
        if not tempo_os.WINDOWS:
            self.assertEqual(tempo_os.shell("echo hi"), ["bash", "-c", "echo hi"])  # POSIX: as before


class WindowsTable(unittest.TestCase):
    def test_parses_the_powershell_lines(self):
        now = 63_900_000_000.0  # seconds since year 1
        text = ("4\t0\t155648\t0\t\tSystem\r\n"
                f"812\t4\t52428800\t{int((now - 90) * 1e7)}\tC:\\Users\\a b\\.local\\bin\\claude.exe\t\"C:\\Users\\a b\\.local\\bin\\claude.exe\" --resume\r\n"
                f"900\t812\t2048\t{int((now - 5) * 1e7)}\t\tpython  tempo_run.py\twith a tab\r\n"
                "garbage line\r\n")
        t = tempo_procs._parse_win(text, now)
        self.assertEqual(sorted(t), [4, 812, 900])
        self.assertEqual((t[812]["ppid"], t[812]["pgid"], t[812]["rss_kb"], t[812]["age_s"]), (4, 812, 51200, 90))
        self.assertEqual((t[812]["exe"], t[4]["exe"]), ("C:\\Users\\a b\\.local\\bin\\claude.exe", ""))
        self.assertEqual(t[900]["command"], "python  tempo_run.py\twith a tab")
        self.assertIn("ExecutablePath", tempo_procs.WIN_PS)
        self.assertEqual(t[4]["age_s"], 0)
        self.assertTrue(tempo_procs.is_claude(812, t))
        self.assertEqual(tempo_procs.find_owner(t, 900), 812)

    def test_claude_on_windows_and_posix_but_not_a_mention(self):
        table = {i: {"command": c} for i, c in enumerate([
            "C:\\Users\\x\\.local\\bin\\claude.exe", "\"C:\\Program Files\\nodejs\\node.exe\" C:\\npm\\node_modules\\@anthropic-ai\\claude-code\\cli.js",
            "/usr/local/bin/claude --resume", "claude", "vim claude.md", "C:\\tools\\claudette.exe"])}
        self.assertEqual([tempo_procs.is_claude(i, table) for i in table], [True, True, True, True, False, False])


class WindowsJobName(unittest.TestCase):
    """#108: the job was named by PID alone, so a later process with a reused PID reached the old job's leftovers."""

    def test_the_name_carries_the_start_time_and_kill_opens_only_that_one(self):
        self.assertNotEqual(tempo_os._job_name(42, 1), tempo_os._job_name(42, 2))
        self.assertTrue(tempo_os._job_name(42, 1).startswith("Local\\tempo-42-"))
        opened = []
        k32 = mock.Mock()
        k32.OpenJobObjectW.side_effect = lambda access, inherit, name: opened.append(name) or 0
        with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.object(tempo_os, "_k32", return_value=k32), \
                mock.patch.object(tempo_os, "_created", return_value=777), mock.patch.object(tempo_os.subprocess, "run") as run:
            tempo_os.kill(42)
            self.assertEqual(opened, [tempo_os._job_name(42, 777)])
            self.assertEqual(run.call_args[0][0], ["taskkill", "/PID", "42", "/T", "/F"])
            opened.clear()
            with mock.patch.object(tempo_os, "_created", return_value=None):  # gone, or not ours to read: no job by PID alone
                tempo_os.kill(42)
            self.assertEqual(opened, [])
        self.assertEqual(tempo_os.job_pids(None), [])


@unittest.skipUnless(tempo_os.WINDOWS, "job objects are Windows only")
class WindowsJob(unittest.TestCase):
    def test_kill_reaches_a_grandchild_whose_parent_has_exited(self):
        """Git Bash's fork and exec leave such orphans; taskkill /T cannot see them, the spawn's job can."""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "pid"
            mid = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                   f"open({str(f)!r}, 'w').write(str(p.pid))")
            top = f"import subprocess, sys, time; subprocess.run([sys.executable, '-c', {mid!r}]); time.sleep(60)"
            a = tempo_os.spawn([sys.executable, "-c", top])
            for _ in range(100):
                if f.exists() and f.read_text():
                    break
                time.sleep(0.1)
            orphan = int(f.read_text())
            self.assertTrue(tempo_os.alive(orphan))
            tempo_os.kill(a.pid)
            time.sleep(0.5)
            self.assertEqual((tempo_os.alive(a.pid), tempo_os.alive(orphan)), (False, False))


class WindowsCommand(unittest.TestCase):
    """#144: on Windows an argument list runs through Git Bash, so a .bat or .cmd program (flutter, pnpm) starts."""

    def test_one_line_runs_through_bash_and_a_list_as_itself_off_windows(self):
        with mock.patch.object(tempo_os, "WINDOWS", False):
            self.assertEqual(tempo_os.command(["flutter test"]), ["bash", "-c", "flutter test"])
            self.assertEqual(tempo_os.command(["flutter", "test"]), ["flutter", "test"])

    def test_windows_quotes_a_list_for_git_bash_or_finds_the_program_with_pathext(self):
        with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.object(tempo_os, "git_bash", return_value="C:\\Git\\bin\\bash.exe"):
            self.assertEqual(tempo_os.command(["flutter", "test", "C:\\a b\\t.dart", "--name", "it's"]),
                             ["C:\\Git\\bin\\bash.exe", "-c", "flutter test 'C:\\a b\\t.dart' --name 'it'\"'\"'s'"])
            self.assertEqual(tempo_os.command(["flutter test"]), ["C:\\Git\\bin\\bash.exe", "-c", "flutter test"])
        # the paths PATHEXT answers are Windows paths, so they are judged by Windows rules
        windows_os = types.SimpleNamespace(**{**vars(os), "path": ntpath})
        with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.object(tempo_os, "git_bash", return_value=None), \
                mock.patch.object(tempo_os, "os", windows_os), \
                mock.patch.object(tempo_os.shutil, "which", side_effect=lambda p: {"pnpm": "C:\\n\\pnpm.CMD"}.get(p)):
            self.assertEqual(tempo_os.command(["pnpm", "test"]), ["C:\\n\\pnpm.CMD", "test"])
            self.assertEqual(tempo_os.command(["nope", "x"]), ["nope", "x"])  # not found: spawn names it


class WindowsScriptLines(unittest.TestCase):
    """#174: the scripts that run a config's shell lines use Git Bash, never the bare `bash` that is WSL's launcher."""

    def test_a_cfg_path_from_git_bash_becomes_a_windows_path(self):
        line = "uv run --quiet '/c/Users/a b/tempo_config.py' /cache/x"
        with mock.patch.object(tempo_os, "WINDOWS", True):
            self.assertEqual(tempo_os.split(line), ["uv", "run", "--quiet", "C:/Users/a b/tempo_config.py", "/cache/x"])
        with mock.patch.object(tempo_os, "WINDOWS", False):
            self.assertEqual(tempo_os.split(line)[3], "/c/Users/a b/tempo_config.py")

    def test_teardown_lines_run_through_git_bash(self):
        import tempo_branches
        done = types.SimpleNamespace(returncode=0, stdout="(cd /w && docker compose down)\n", stderr="")
        with mock.patch.object(tempo_os, "WINDOWS", True), mock.patch.object(tempo_os, "git_bash", return_value="C:\\Git\\bin\\bash.exe"), \
                mock.patch.object(tempo_branches.subprocess, "run", return_value=done) as run:
            self.assertIsNone(tempo_branches.run_teardown("/r", "uv run /c/p/tempo_config.py", "/w"))
        self.assertEqual(run.call_args_list[0].args[0][:4], ["uv", "run", "C:/p/tempo_config.py", "teardown"])
        self.assertEqual(run.call_args_list[1].args[0], ["C:\\Git\\bin\\bash.exe", "-c", "(cd /w && docker compose down)"])

    def test_no_script_calls_a_bare_bash(self):
        for p in sorted((SCRIPTS.parents[2] / "skills").rglob("*.py")):
            if p.name != "tempo_os.py":
                self.assertNotRegex(p.read_text(encoding="utf-8"), r"""\[\s*["']bash["']\s*,""", p.name)


class WindowsMemory(unittest.TestCase):
    """#143: total and free memory from GlobalMemoryStatusEx, on a simulated kernel32."""

    def test_memory_reads_the_status_struct(self):
        import ctypes

        class Kernel32:
            def __init__(self, ok):
                self.ok = ok

            def GlobalMemoryStatusEx(self, ref):
                st = ref._obj
                assert st.length == ctypes.sizeof(st)
                st.total, st.avail = 32 * 2 ** 30, 5 * 2 ** 30 + 123
                return self.ok
        with mock.patch.object(tempo_os, "WINDOWS", True), \
                mock.patch.object(ctypes, "WinDLL", lambda name: Kernel32(1), create=True):
            self.assertEqual(tempo_os.memory(), (32768, 5120))
        with mock.patch.object(tempo_os, "WINDOWS", True), \
                mock.patch.object(ctypes, "WinDLL", lambda name: Kernel32(0), create=True):
            self.assertIsNone(tempo_os.memory())
        with mock.patch.object(tempo_os, "WINDOWS", False):
            self.assertIsNone(tempo_os.memory())


if __name__ == "__main__":
    unittest.main()
