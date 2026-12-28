"""Tests for tempo_python.py: finding a fixed Python, the Python record, and starting again on it.

Run: python3 -m unittest discover -s <plugin>/tests -v
The interpreters are stand-ins: shell scripts that answer the question `find` asks, or that start this Python with a
mark a sitecustomize.py reads to report the SQLite of an affected one. Every test has a machine file of its own.
"""
import contextlib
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

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_db  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402

POSIX = os.name != "nt"
SITE = """import os, sqlite3
if not os.environ.get("STANDIN_FIXED"):
    sqlite3.sqlite_version_info = (3, 51, 0)
    sqlite3.sqlite_version = "3.51.0"
"""


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-python-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "work").mkdir()
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"),
            "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json"),
            "TEMPO_CACHE": str(self.tmp / "cache"), "UV_PYTHON_INSTALL_DIR": str(self.tmp / "uv"),
            "PATH": str(self.tmp / "bin")})
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME", "TEMPO_PYTHON_SWITCH"):
            os.environ.pop(name, None)
        places = mock.patch.object(tempo_python, "FIXED_PLACES", (str(self.tmp / "fixed"),))
        places.start()
        self.addCleanup(places.stop)
        cwd = os.getcwd()
        os.chdir(self.tmp / "work")
        self.addCleanup(os.chdir, cwd)
        self.record_file = self.tmp / "machine" / "python.json"

    def script(self, path, body):
        path = self.tmp / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def fake(self, path, sqlite="3.53.0", version="3.12.1", exe=None):
        """An interpreter that only answers the question, and notes that it was asked."""
        answer = json.dumps({"version": [int(x) for x in version.split(".")],
                             "sqlite": [int(x) for x in sqlite.split(".")],
                             "exe": str(exe or self.tmp / path)})
        return self.script(path, f"echo \"$0\" >> '{self.tmp}/asked'\necho '{answer}'\n")

    def asked(self):
        f = self.tmp / "asked"
        return f.read_text(encoding="utf-8").split() if f.exists() else []

    def write_record(self, path, sqlite="3.53.0"):
        self.record_file.parent.mkdir(parents=True, exist_ok=True)
        self.record_file.write_text(json.dumps({"path": str(path), "sqlite": sqlite}), encoding="utf-8")

    def read_record(self):
        return json.loads(self.record_file.read_text(encoding="utf-8")) if self.record_file.exists() else None


@unittest.skipUnless(POSIX, "shell stand-ins")
class Find(Case):
    def test_the_places_and_their_order(self):
        order = [self.fake("bin/python3"), self.fake("uv/cpython-3.12/bin/python3"), self.fake("fixed/python3.11")]
        for first in order:
            with self.subTest(first=str(first)):
                self.assertEqual(tempo_python.find(), {"path": str(first), "sqlite": "3.53.0"})
                first.unlink()
        self.assertIsNone(tempo_python.find())

    def test_the_record_comes_first(self):
        self.fake("bin/python3")
        recorded = self.fake("own/python3")
        self.write_record(recorded)
        self.assertEqual(tempo_python.find()["path"], str(recorded))
        self.assertEqual(tempo_python.find(skip=str(recorded))["path"], str(self.tmp / "bin" / "python3"))

    def test_an_affected_or_old_or_broken_one_is_passed_over(self):
        self.script("bin/python3", "exit 1\n")
        self.fake("bin/python", sqlite="3.51.0")
        self.fake("bin/python3.9", version="3.8.0")
        self.script("bin/python3.10", "echo not json\n")
        good = self.fake("bin/python3.19", sqlite="3.50.7")
        self.assertEqual(tempo_python.find(), {"path": str(good), "sqlite": "3.50.7"})

    def test_a_virtual_environment_is_recorded_as_its_base(self):
        base = self.fake("base/python3")
        self.fake("bin/python3", exe=base)
        self.assertEqual(tempo_python.find()["path"], str(base))

    def test_a_repo_cannot_supply_the_python(self):
        (self.tmp / "work" / ".git").mkdir()
        (self.tmp / "work" / "sub").mkdir()
        os.chdir(self.tmp / "work" / "sub")
        self.fake("work/tools/python3")
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "python3").symlink_to(self.tmp / "work" / "tools" / "python3")
        os.environ["PATH"] = os.pathsep.join([str(self.tmp / "work" / "tools"), str(self.tmp / "bin"), "relative"])
        self.fake("work/sub/relative/python3")
        self.assertIsNone(tempo_python.find())
        self.assertEqual(self.asked(), [])

    def test_the_home_folder_and_those_above_it_skip_nothing(self):
        home = self.tmp / "above" / "home"
        python = self.fake("above/home/.local/share/uv/python/cpython-3.12/bin/python3")
        (home / "sub").mkdir()
        found = {"path": str(python), "sqlite": "3.53.0"}
        os.environ["HOME"] = str(home)
        os.environ.pop("UV_PYTHON_INSTALL_DIR")
        for folder in (home, self.tmp / "above", Path("/")):
            with self.subTest(folder=str(folder)):
                os.chdir(folder)
                self.assertEqual(tempo_python.find(), found)
        (home / ".git").mkdir()  # a home folder that is a repo
        for folder in (home, home / "sub"):
            with self.subTest(repo=str(folder)):
                os.chdir(folder)
                self.assertEqual(tempo_python.find(), found)
        inside = self.fake("above/home/sub/tools/python3")
        os.environ["PATH"] = str(inside.parent)  # inside the plain subfolder, which is the working folder
        self.assertEqual(tempo_python.find(), found)
        (self.tmp / "above" / ".git").mkdir()  # a repo that holds the home folder
        os.chdir(self.tmp / "above")
        self.assertIsNone(tempo_python.find())
        os.environ["HOME"] = "home"  # not absolute: it lifts no skip
        (self.tmp / "above" / ".git").rmdir()
        os.environ["UV_PYTHON_INSTALL_DIR"] = str(home / ".local" / "share" / "uv" / "python")
        os.environ["PATH"] = str(self.tmp / "bin")
        os.chdir(self.tmp / "above")
        self.assertIsNone(tempo_python.find())

    def test_the_search_ends_at_its_limit(self):
        self.script("bin/python3", "exec /bin/sleep 30\n")
        self.fake("bin/python")
        self.assertIsNone(tempo_python.find(limit=0.3))

    def test_this_python_answers_the_question(self):
        os.environ["PATH"] = os.path.dirname(sys.executable)
        found = tempo_python.find()
        self.assertFalse(tempo_python.affected(tuple(map(int, found["sqlite"].split(".")))))
        self.assertTrue(os.path.isfile(found["path"]))


class Record(Case):
    def test_what_is_read(self):
        self.assertIsNone(tempo_python.record())
        self.write_record("/x/python3")
        self.assertEqual(tempo_python.record(), {"path": "/x/python3", "sqlite": "3.53.0"})
        for bad in ("{", "[1]", '{"path": 1}', "{}"):
            self.record_file.write_text(bad, encoding="utf-8")
            self.assertIsNone(tempo_python.record())

    def test_it_lies_beside_the_machine_file(self):
        self.assertEqual(tempo_python.record_file(), tempo_procs.machine_file().with_name("python.json"))
        os.environ.pop("TEMPO_MACHINE_FILE")
        self.assertEqual(tempo_python.record_file(), tempo_procs.machine_file().with_name("python.json"))
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "xdg")
        self.assertEqual(tempo_python.record_file(), tempo_procs.machine_file().with_name("python.json"))

    def open_store(self):
        tempo_db.open_backend({"backend": "sqlite", "location": str(self.tmp / "tempo.db")}).migrate()

    def test_an_open_records_the_running_python(self):
        self.open_store()
        running = self.read_record()
        self.assertTrue(os.path.isfile(running["path"]))
        self.assertEqual(os.path.realpath(running["path"]),
                         os.path.realpath(getattr(sys, "_base_executable", sys.executable)))
        self.write_record(self.tmp / "gone" / "python3")
        self.open_store()
        self.assertEqual(self.read_record(), running)
        self.write_record(__file__)  # one that is there stays
        self.open_store()
        self.assertEqual(self.read_record()["path"], __file__)

    def test_a_refused_checkout_writes_none(self):
        os.environ.pop("TEMPO_CACHE")
        with mock.patch.object(tempo_python, "checkout", lambda leases=False: self.tmp):
            self.open_store()
        self.assertIsNone(self.read_record())


@unittest.skipUnless(POSIX, "execv and shell stand-ins")
class Switch(Case):
    DRIVER = """import json, os, sys
sys.path.insert(0, sys.argv[1])
import tempo_python
if os.environ.get("PLACES"):
    tempo_python.FIXED_PLACES = (os.environ["PLACES"],)
answer = tempo_python.switch(**json.loads(os.environ.get("SWITCH", "{}")))
print(json.dumps({"answer": answer, "pid": os.getpid(), "args": sys.argv[2:], "cwd": os.getcwd(),
                  "stdin": sys.stdin.read() if answer else "",
                  "marks": [k for k in ("TEMPO_PYTHON_SWITCH", "__PYVENV_LAUNCHER__") if k in os.environ]}))
sys.exit(7 if answer else 3)
"""

    def setUp(self):
        super().setUp()
        (self.tmp / "site").mkdir()
        (self.tmp / "site" / "sitecustomize.py").write_text(SITE, encoding="utf-8")
        (self.tmp / "driver.py").write_text(self.DRIVER, encoding="utf-8")
        self.starts = self.tmp / "starts"
        self.fixed = self.interpreter("fixed/python3", True)
        self.bad = self.interpreter("own/affected", False)

    def interpreter(self, path, fixed, says_fixed=None):
        """This Python, noted each time it starts, fixed or affected by what the sitecustomize reads. Asked with -I it
        answers for itself."""
        mark = "export STANDIN_FIXED=1" if fixed else "unset STANDIN_FIXED"
        answer = json.dumps({"version": list(sys.version_info[:3]),
                             "sqlite": [3, 53, 0] if (fixed if says_fixed is None else says_fixed) else [3, 51, 0],
                             "exe": str(self.tmp / path)})
        return self.script(path, f"if [ \"$1\" = -I ]; then echo '{answer}'; exit 0; fi\n"
                                 f"echo '{path}' >> '{self.starts}'\n{mark}\nexec '{sys.executable}' \"$@\"\n")

    def drive(self, *args, stdin="", switch=None, places=True):
        env = {**os.environ, "PYTHONPATH": str(self.tmp / "site"), "__PYVENV_LAUNCHER__": sys.executable,
               "SWITCH": json.dumps(switch or {}), "PLACES": str(self.tmp / "fixed") if places else ""}
        env.pop("STANDIN_FIXED", None)
        if not places:
            env["PLACES"] = str(self.tmp / "nothing")
        p = subprocess.Popen([sys.executable, str(self.tmp / "driver.py"), str(SCRIPTS), *args], env=env,
                             cwd=str(self.tmp / "work"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(stdin, timeout=60)
        return p, out, err

    def started(self):
        return self.starts.read_text(encoding="utf-8").split() if self.starts.exists() else []

    def test_a_fixed_python_goes_on(self):
        with mock.patch.object(tempo_python.sqlite3, "sqlite_version_info", (3, 53, 0)), \
                mock.patch.object(os, "execv", side_effect=AssertionError("started again")):
            os.environ["TEMPO_PYTHON_SWITCH"] = "1:x"
            self.assertTrue(tempo_python.switch())
        self.assertNotIn("TEMPO_PYTHON_SWITCH", os.environ)

    def test_the_first_interpreter_is_kept_and_not_inherited(self):
        with mock.patch.object(tempo_python.sqlite3, "sqlite_version_info", (3, 53, 0)):
            os.environ["TEMPO_PYTHON_FIRST"] = "/first/python"
            self.assertTrue(tempo_python.switch())
        self.assertEqual(tempo_python.first, "/first/python")
        self.assertNotIn("TEMPO_PYTHON_FIRST", os.environ)

    def test_a_start_again_names_the_interpreter_it_came_from(self):
        self.write_record(self.fixed)
        seen = []
        with mock.patch.object(tempo_python.sqlite3, "sqlite_version_info", (3, 51, 0)), \
                mock.patch.object(tempo_python.sqlite3, "sqlite_version", "3.51.0"), \
                mock.patch.object(os, "execv", side_effect=lambda *a: seen.append(os.environ["TEMPO_PYTHON_FIRST"])
                                  or sys.exit(0)), self.assertRaises(SystemExit):
            tempo_python.switch()
        self.assertEqual(seen, [sys.executable])
        for name in ("TEMPO_PYTHON_SWITCH", "TEMPO_PYTHON_FIRST"):
            os.environ.pop(name, None)

    def test_only_words_before_a_command_ask_for_help(self):
        for words, asks in ((["--help"], True), (["show", "-h"], True), (["show", "T-001"], False),
                            (["--task", "d", "--", "git", "--help"], False)):
            with self.subTest(words=words), mock.patch.object(sys, "argv", ["x.py", *words]):
                self.assertEqual(tempo_python.helps(), asks)

    def test_it_starts_again_with_the_same_process_arguments_folder_stdin_and_exit_code(self):
        self.write_record(self.fixed)
        p, out, err = self.drive("one", "two words", stdin="input\n")
        self.assertEqual(p.returncode, 7, err)
        got = json.loads(out)
        self.assertEqual(got, {"answer": True, "pid": p.pid, "args": ["one", "two words"],
                               "cwd": str(self.tmp / "work"), "stdin": "input\n", "marks": []})
        self.assertEqual(self.started(), ["fixed/python3"])

    def test_without_a_record_it_searches_and_writes_one(self):
        for record in (None, self.tmp / "gone" / "python3"):
            with self.subTest(record=record):
                self.starts.unlink(missing_ok=True)
                self.record_file.unlink(missing_ok=True)
                if record:
                    self.write_record(record)
                p, out, err = self.drive(stdin="x")
                self.assertEqual(p.returncode, 7, err)
                self.assertEqual(self.read_record(), {"path": str(self.fixed), "sqlite": "3.53.0"})
                self.assertEqual(self.started(), ["fixed/python3"])

    def test_a_record_that_is_gone_or_cannot_be_started_is_searched_past(self):
        plain = self.tmp / "own" / "not-executable"
        plain.write_text("#!/bin/sh\n", encoding="utf-8")
        garbage = self.tmp / "own" / "garbage"
        garbage.write_bytes(b"\x00\x01 no program")
        garbage.chmod(0o755)
        lost = self.script("own/lost", "")
        lost.write_text("#!/nowhere/python\n", encoding="utf-8")
        for record in (self.tmp / "gone", plain, garbage, lost):
            with self.subTest(record=record.name):
                self.starts.unlink(missing_ok=True)
                self.write_record(record)
                p, out, err = self.drive(stdin="x")
                self.assertEqual(p.returncode, 7, err)
                self.assertEqual(self.read_record()["path"], str(self.fixed))
                self.assertEqual(self.started(), ["fixed/python3"])

    def test_an_affected_record_is_searched_past_once(self):
        self.write_record(self.bad)
        p, out, err = self.drive(stdin="x")
        self.assertEqual(p.returncode, 7, err)
        self.assertEqual(self.started(), ["own/affected", "fixed/python3"])
        self.assertEqual(self.read_record()["path"], str(self.fixed))

    def test_never_more_than_two_starts(self):
        self.interpreter("fixed/python3", False, says_fixed=True)  # says it is fixed, and is not
        self.write_record(self.bad)
        p, out, err = self.drive(stdin="x")
        self.assertEqual(p.returncode, 5, out + err)
        self.assertEqual(len(self.started()), 2)
        self.assertIn("3.51.0", err)

    def test_none_found_exits_5_with_one_line_and_reads_no_stdin(self):
        p, out, err = self.drive(places=False, stdin="x")
        self.assertEqual((p.returncode, out), (5, ""), err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        p, out, err = self.drive(places=False, switch={"required": False})
        self.assertEqual(p.returncode, 3, err)
        self.assertFalse(json.loads(out)["answer"])

    def test_without_a_search_only_the_record_counts(self):
        p, out, err = self.drive(switch={"search": False, "required": False})
        self.assertFalse(json.loads(out)["answer"], err)
        self.assertEqual(self.started(), [])
        self.write_record(self.fixed)
        p, out, err = self.drive(switch={"search": False}, stdin="x")
        self.assertEqual(p.returncode, 7, err)

    def test_a_refused_checkout_starts_again_and_writes_no_record(self):
        copy = self.tmp / "copy" / "plugins" / "tempo" / "skills" / "orchestrator" / "scripts"
        copy.mkdir(parents=True)
        shutil.copy(SCRIPTS / "tempo_python.py", copy)
        (self.tmp / "copy" / ".git").mkdir()
        os.environ.pop("TEMPO_CACHE")
        env = {**os.environ, "PYTHONPATH": str(self.tmp / "site"), "PLACES": str(self.tmp / "fixed")}
        r = subprocess.run([sys.executable, "-B", str(self.tmp / "driver.py"), str(copy)], env=env, input="x",
                           cwd=str(self.tmp / "work"), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 7, r.stderr)
        self.assertEqual(self.started(), ["fixed/python3"])
        self.assertIsNone(self.read_record())

    def test_a_hook_runs_on_the_recorded_python(self):
        hook = self.tmp / "hook.py"
        hook.write_text("import sys\nprint('got ' + sys.stdin.read())\nsys.exit(2)\n", encoding="utf-8")
        with mock.patch.object(sys, "argv", [str(hook)]):
            self.assertIsNone(tempo_python.rerun_hook("{}"))
            for bad in (self.bad, self.tmp / "gone"):
                self.write_record(bad)
                self.assertIsNone(tempo_python.rerun_hook("{}"))
            self.write_record(self.fixed)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(tempo_python.rerun_hook('{"a": 1}'), 2)
            self.assertEqual(out.getvalue(), 'got {"a": 1}\n')
            hook.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
            self.assertIsNone(tempo_python.rerun_hook("{}"))
            hook.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")  # died with no answer: not answered
            self.assertIsNone(tempo_python.rerun_hook('{"b": 1}'))
            os.environ["TEMPO_PYTHON_SWITCH"] = "2:"
            self.assertIsNone(tempo_python.rerun_hook("{}"))


@unittest.skipUnless(POSIX, "shell stand-ins")
class NoneFound(Case):
    def line(self):
        with mock.patch.object(tempo_python.sqlite3, "sqlite_version", "3.51.0"):
            line = tempo_python.refusal()
        self.assertNotIn("\n", line)
        for said in (sys.executable, "3.51.0", "3.51.3", "3.50.7", "3.44.6", "3.9"):
            self.assertIn(said, line)
        return line

    def tool(self, name):
        self.script(f"bin/{name}", f"echo ran >> '{self.tmp}/ran'\n")

    def test_uv(self):
        self.tool("uv")
        self.tool("brew")
        self.assertIn("`uv python install 3.12`", self.line())
        self.fake("uv/cpython-3.12.1-x/bin/python3", sqlite="3.51.0")
        self.assertIn("`uv python upgrade 3.12`", self.line())
        self.assertFalse((self.tmp / "ran").exists())

    def test_brew(self):
        self.tool("brew")
        self.assertIn("`brew install python`", self.line())
        self.fake("bin/python3", sqlite="3.51.0")  # beside brew: Homebrew's own
        self.assertIn("`brew upgrade python sqlite`", self.line())
        self.assertFalse((self.tmp / "ran").exists())

    def test_neither(self):
        line = self.line()
        self.assertIn("https://docs.astral.sh/uv/", line)
        self.assertIn("`uv python install 3.12`", line)


if __name__ == "__main__":
    unittest.main()
