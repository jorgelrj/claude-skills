"""Tests for run_tests.py: which tests a change picks, and that no failure, crash or hang is lost."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_tests  # noqa: E402


class Pick(unittest.TestCase):
    def picked(self, paths):
        with mock.patch.object(run_tests, "changed_paths", return_value=paths):
            return run_tests.pick("origin/develop")

    def test_prompt_and_doc_changes_pick_the_fast_tests(self):
        for path in ("plugins/tempo/agents/builder.md", "plugins/tempo/commands/fleet.md", "plugins/tempo/README.md",
                     "plugins/tempo/docs/install.md", "plugins/tempo/skills/orchestrator/SKILL.md",
                     "plugins/tempo/CHANGELOG.md", "plugins/tempo/modes/builder-fix.md"):
            chosen, fast, _ = self.picked([path])
            self.assertEqual((chosen, fast), (run_tests.FAST, True), path)

    def test_a_script_change_picks_only_matching_tests(self):
        chosen, fast, _ = self.picked(["plugins/tempo/hooks/reorient.py"])
        self.assertFalse(fast)
        self.assertIsNotNone(chosen)
        self.assertIn("test_reorient", chosen)
        self.assertNotIn("test_stack", chosen)

    def test_a_test_file_change_picks_that_test_file(self):
        chosen, fast, _ = self.picked(["plugins/tempo/tests/test_stack.py"])
        self.assertEqual((chosen, fast), (["test_stack"], False))

    def test_a_script_and_doc_change_picks_matching_tests_and_fast_modules(self):
        chosen, fast, _ = self.picked(["plugins/tempo/skills/orchestrator/scripts/tempo_stack.py",
                                       "plugins/tempo/docs/install.md"])
        self.assertFalse(fast)
        self.assertIsNotNone(chosen)
        self.assertIn("test_stack", chosen)
        self.assertIn("test_agents", chosen)

    def made_up(self, **files):
        """`run_tests` on a made-up plugin: `test_*` files in tests/, the others in hooks/."""
        root = Path(tempfile.mkdtemp(prefix="tempo-pick-test-"))
        self.addCleanup(shutil.rmtree, root, True)
        for folder in ("tests", "hooks"):
            (root / folder).mkdir()
        for name, text in files.items():
            (root / ("tests" if name.startswith("test_") else "hooks") / f"{name}.py").write_text(text, encoding="utf-8")
        for name, value in (("PLUGIN", root), ("TESTS", root / "tests")):
            patch = mock.patch.object(run_tests, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_script_change_follows_an_import_inside_a_function_but_not_through_a_hub(self):
        lazy = "def f():\n    import changed\n"
        self.made_up(changed="", user=lazy, hub=lazy, test_changed="import changed\n", test_user="import user\n",
                     test_a="import hub\n", test_b="import hub\n", test_c="import hub\n")
        self.assertEqual(self.picked(["plugins/tempo/hooks/changed.py"])[0], ["test_changed", "test_user"])

    def test_a_test_file_change_picks_the_test_files_that_import_from_it(self):
        self.made_up(test_base="", test_top="from test_base import x\n", test_in="def f():\n    import test_base\n",
                     test_other="")
        self.assertEqual(self.picked(["plugins/tempo/tests/test_base.py"])[0], ["test_base", "test_in", "test_top"])

    def test_anything_else_picks_every_test(self):
        doc = "plugins/tempo/docs/install.md"
        for path in ("plugins/tempo/tests/run_tests.py", "plugins/tempo/tests/state_seed.py",
                     "plugins/tempo/hooks/hooks.json", "plugins/tempo/hooks/notes.md", "plugins/tempo/tests/x.md",
                     "plugins/tempo/.claude-plugin/plugin.json", "plugins/tempo/skills/config/schema/a.json",
                     "plugins/tempo/skills/artifact-templates/templates/repro.md",
                     "plugins/tempo/skills/docs/templates/adr.md", "plugins/tempo/docs/diagram.svg",
                     "plugins/tempo/new.md", "plugins/other/docs/a.md", ".github/workflows/x.yml", "README.md",
                     "plugins/tempo/docs/../hooks/a.md"):
            chosen, fast, _ = self.picked([doc, path])
            self.assertEqual((chosen, fast), (None, False), path)

    def test_no_change_or_no_answer_from_git_picks_every_test(self):
        self.assertEqual(self.picked([])[:2], (None, False))
        self.assertEqual(self.picked(None)[:2], (None, False))

    def test_a_base_git_does_not_know_picks_every_test(self):
        self.assertIsNone(run_tests.changed_paths("no-such-ref"))


class Runner(unittest.TestCase):
    """The runner copied beside a few made-up test files."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tempo-runner-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "tests").mkdir()
        (self.root / "tmp").mkdir()
        shutil.copy(HERE / "run_tests.py", self.root / "tests")
        rule = Path("skills") / "orchestrator" / "scripts" / "tempo_python.py"
        (self.root / rule).parent.mkdir(parents=True)
        shutil.copy(HERE.parent / rule, self.root / rule)
        self.env = {**os.environ, "TMPDIR": str(self.root / "tmp"), "TEMP": str(self.root / "tmp"),
                    "TMP": str(self.root / "tmp"), "PIDFILE": str(self.root / "pids")}

    def write(self, name, text):
        (self.root / "tests" / f"{name}.py").write_text(text, encoding="utf-8")

    def command(self, *args):
        return [sys.executable, str(self.root / "tests" / "run_tests.py"), *args]

    def run_on(self, *args, **files):
        for name, body in files.items():
            self.write(name, "import os, time, unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                             f"        {body}\n")
        r = subprocess.run(self.command(*args), env=self.env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
        return r.returncode, r.stdout + r.stderr


class Run(Runner):
    def test_every_test_passes(self):
        code, out = self.run_on(test_a="pass", test_b="self.skipTest('no')")
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 2 tests", out)
        self.assertIn("OK, 1 skipped", out)

    def test_every_failure_crash_and_import_error_is_reported(self):
        code, out = self.run_on(test_a="self.fail('first one')", test_b="os._exit(0)", test_c="raise KeyError('two')",
                                test_d="pass\n\nimport no_such_module")
        self.assertEqual(code, 1, out)
        for said in ("first one", "KeyError: 'two'", "test_b: CRASH: exit 0 and no result", "no_such_module",
                     "FAILED (4 problems)"):
            self.assertIn(said, out)

    def test_a_hung_file_times_out(self):
        code, out = self.run_on("--timeout", "3", test_a="time.sleep(60)", test_b="pass")
        self.assertEqual(code, 1, out)
        self.assertIn("test_a: TIMEOUT after 3s", out)
        self.assertIn("ok   test_b", out)

    def test_a_file_skipped_for_a_missing_dependency_fails_and_says_why(self):
        why = "the config tests did not run: uv is not installed and yaml cannot be imported (pip install pyyaml jsonschema)"
        self.write("test_a", "import unittest\n\n\n@unittest.skip(" + repr(why) + ")\nclass T(unittest.TestCase):\n"
                             "    def test_x(self):\n        pass\n\n    def test_y(self):\n        pass\n")
        code, out = self.run_on()
        self.assertEqual(code, 1, out)
        self.assertIn(f"2 skipped: {why}", out)
        self.assertIn("MISSING DEPENDENCY", out)
        self.assertNotIn("Install uv", out)  # uv may be there and have failed to fetch: the reasons say which

    def test_any_other_skip_is_named_and_passes(self):
        code, out = self.run_on(test_a="self.skipTest('no lsof')", test_b="self.skipTest('no lsof')")
        self.assertEqual(code, 0, out)
        self.assertIn("2 skipped: no lsof", out)

    def test_a_test_may_print_a_character_the_console_cannot(self):
        self.env["PYTHONIOENCODING"] = "cp1252"
        code, out = self.run_on(test_a="print('\\u2713')")
        self.assertEqual(code, 0, out)

    def test_a_job_finds_the_users_own_packages(self):
        self.env.pop("PYTHONUSERBASE", None)
        self.env["HOME"] = str(self.root / "me")
        base = subprocess.run([sys.executable, "-c", "import site; print(site.getuserbase())"], env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()
        code, out = self.run_on(test_a=f"self.assertEqual(os.environ.get('PYTHONUSERBASE'), {base!r})")
        self.assertEqual(code, 0, out)

    def test_a_character_the_console_cannot_print_does_not_lose_the_report(self):
        self.env["PYTHONIOENCODING"] = "cp1252"
        code, out = self.run_on(test_a="self.fail('arrow \\u2192 here')")
        self.assertEqual(code, 1, out)
        self.assertIn("arrow ? here", out)
        self.assertIn("Ran 1 tests", out)
        self.assertIn("FAILED (1 problems)", out)

    def test_timings_show_summed_slow_all_and_write_json(self):
        out_json = self.root / "timings.json"
        code, out = self.run_on("--slow", "1", "--timings-json", str(out_json),
                                test_a="time.sleep(0.05)", test_b="pass")
        self.assertEqual(code, 0, out)
        self.assertIn("summed):", out)
        self.assertIn("Slowest 1 tests:", out)
        self.assertIn("test_a.T.test_x", out)
        data = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertIn("wall", data)
        self.assertIn("summed", data)
        self.assertEqual(data["tests"][0][0], "test_a.T.test_x")
        self.assertEqual(len(data["tests"]), 2)
        code, out = self.run_on("--timings", test_a="pass", test_b="pass")
        self.assertEqual(code, 0, out)
        self.assertIn("All tests:", out)
        self.assertIn("test_a.T.test_x", out)
        self.assertIn("test_b.T.test_x", out)


class Affected(Runner):
    """On a Python whose SQLite has the WAL-reset bug no job starts, and the line says how to run the tests."""

    def on(self, version, *args):
        code = ("import runpy, sqlite3, sys; sqlite3.sqlite_version_info = %r; sys.argv = sys.argv[1:]; "
                "runpy.run_path(sys.argv[0], run_name='__main__')" % (version,))
        self.write("test_a", "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n")
        command = self.command(*args)
        r = subprocess.run([command[0], "-c", code, *command[1:]], env=self.env, capture_output=True, text=True,
                           timeout=120)
        return r.returncode, r.stdout, r.stderr

    def test_it_exits_2_and_prints_the_documented_command(self):
        command = "uv run --with pyyaml --with jsonschema python plugins/tempo/tests/run_tests.py"
        self.assertIn(f"\n{command}\n", (HERE.parent / "docs" / "install.md").read_text(encoding="utf-8"))
        for args in ((), ("test_a",), ("--part", "1/1"), ("--changed",)):
            code, out, err = self.on((3, 51, 0), *args)
            self.assertEqual(code, 2, out + err)
            self.assertIn(command, err)
            self.assertIn("3.51.0", err)
            self.assertNotIn("jobs", out)

    def test_it_runs_on_a_fixed_one(self):
        code, out, err = self.on((3, 50, 7), "test_a")
        self.assertEqual(code, 0, out + err)


class Parts(Runner):
    """`--part K/N` runs one of N parts of the chosen files."""

    NAMES = ("test_a", "test_b", "test_c", "test_ci")

    def setUp(self):
        super().setUp()
        self.env["RAN"] = str(self.root / "ran.txt")

    def suite(self, name, tests, body="pass", top=""):
        """A test file of `tests` tests, each of which notes its id in $RAN."""
        self.write(name, "import os, unittest\n\n\nclass T(unittest.TestCase):\n    pass\n\n\n"
                         "def note(self):\n    with open(os.environ['RAN'], 'a') as f:\n"
                         f"        f.write(self.id() + '\\n')\n    {body}\n\n\n{top}"
                         f"for i in range({tests}):\n    setattr(T, f'test_{{i}}', note)\n")

    def ran(self):
        p = self.root / "ran.txt"
        ids = p.read_text().split() if p.exists() else []
        p.unlink(missing_ok=True)
        return sorted(ids)

    def test_the_parts_run_every_test_once(self):
        for name in self.NAMES:
            self.suite(name, 5 if name == "test_ci" else 2)  # SLICES cuts test_ci in 3
        each = []
        for k in (1, 2, 3):
            code, out = self.run_on("--part", f"{k}/3")
            self.assertEqual(code, 0, out)
            each += self.ran()
        code, out = self.run_on()
        self.assertEqual(code, 0, out)
        whole = self.ran()
        self.assertEqual(len(whole), 11)
        self.assertEqual(sorted(each), whole)

    def test_a_part_fails_on_a_failing_test_and_on_a_lost_one(self):
        # test_ci comes first, as SLICES names it: part 1 of 2 is test_ci and test_b, part 2 is test_a
        self.suite("test_a", 1, body="self.fail('in part two')")
        self.suite("test_b", 1)
        self.suite("test_ci", 5)
        code, out = self.run_on("--part", "2/2")
        self.assertEqual(code, 1, out)
        self.assertIn("in part two", out)
        code, out = self.run_on("--part", "1/2")
        self.assertEqual(code, 0, out)
        self.suite("test_ci", "5 - ('ci-1' in os.environ['TEMPO_CACHE'])")  # its slice 1 loads one test fewer
        code, out = self.run_on("--part", "1/2")
        self.assertEqual(code, 1, out)
        self.assertIn("its slices ran", out)

    def test_the_parts_of_the_real_suite_are_the_whole_suite(self):
        def listed(*args):
            r = subprocess.run([sys.executable, str(HERE / "run_tests.py"), *args, "--list"], capture_output=True,
                               text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout.split()

        whole = sorted(listed())
        for n in range(1, 5):
            names = [x for k in range(1, n + 1) for x in listed("--part", f"{k}/{n}")]
            self.assertEqual(sorted(names), whole, n)

    def test_a_part_that_cannot_be_is_refused(self):
        self.suite("test_a", 1)
        for args in (("--part", "0/3"), ("--part", "4/3"), ("--part", "x"), ("test_a", "--part", "2/2"),
                     ("--part", "1/1", "--changed")):
            code, out = self.run_on(*args)
            self.assertEqual(code, 2, (args, out))
            self.assertEqual(self.ran(), [], args)


class UvScripts(Runner):
    """The environments of the scripts that name their own packages are built before the jobs, which share uv's cache
    but not its lock: built by several jobs at once in an empty cache, they break each other."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "ran.txt"
        self.env["RAN"] = str(self.log)
        (self.root / "scripts").mkdir()
        self.script = self.root / "scripts" / "tool.py"
        self.script.write_text("#!/usr/bin/env python3\n# /// script\n# dependencies = []\n# ///\n", encoding="utf-8")
        (self.root / "scripts" / "mentions.py").write_text('BLOCK = "# /// script"\n', encoding="utf-8")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        for name in ("test_a", "test_b", "test_c"):
            self.write(name, "import os, unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                             "        with open(os.environ['RAN'], 'a') as f:\n            f.write('test\\n')\n")

    def uv(self, sync):
        """A stand-in for uv: `sync` is what `uv sync` does, any other command answers nothing."""
        stub = self.bin / "uv"
        stub.write_text('#!/bin/sh\n[ "$1" = sync ] || exit 0\necho "$*" >> "$RAN"\n' + sync + "\n", encoding="utf-8")
        stub.chmod(0o755)

    def lines(self):
        return self.log.read_text().splitlines()

    def test_each_is_built_once_before_the_first_job(self):
        self.uv("sleep 1\necho built >> \"$RAN\"")
        code, out = self.run_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines(), [f"sync --quiet --script {self.script}", "built", "test", "test", "test"])

    def test_a_build_that_fails_is_said_and_every_test_still_runs(self):
        self.uv("echo no network >&2\nexit 2")
        code, out = self.run_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[1:], ["test", "test", "test"])
        self.assertIn("uv did not build the environment of tool.py, the tests go on: no network", out)

    def test_a_path_that_cannot_be_read_is_passed_over(self):
        (self.root / "scripts" / ".#tool.py").symlink_to("someone@host.123")  # an editor's lock on an unsaved file
        (self.root / "scripts" / "folder.py").mkdir()
        self.uv("exit 0")
        code, out = self.run_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines(), [f"sync --quiet --script {self.script}", "test", "test", "test"])

    def test_without_uv_nothing_is_built_and_every_test_still_runs(self):
        self.env["PATH"] = os.pathsep.join(d for d in self.env["PATH"].split(os.pathsep)
                                           if d and not shutil.which("uv", path=d))
        code, out = self.run_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines(), ["test", "test", "test"])


class Reads(Runner):
    """A full run fails when a prompt or doc file is read by something FAST does not name."""

    def setUp(self):
        super().setUp()
        (self.root / "docs").mkdir()
        (self.root / "docs" / "x.md").write_text("x\n", encoding="utf-8")
        self.read = "(Path(__file__).parents[1] / 'docs' / 'x.md').read_text()"

    def test_a_read_in_setupclass_is_the_classs_not_the_last_tests(self):
        self.write("test_campaign", "import unittest\nfrom pathlib import Path\n\n\n"
                                    "class Docs(unittest.TestCase):\n    def test_x(self):\n        pass\n\n\n"
                                    "class Zed(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n"
                                    f"        cls.text = {self.read}\n\n    def test_x(self):\n        pass\n")
        code, out = self.run_on()
        self.assertEqual(code, 1, out)
        self.assertIn("test_campaign.Zed reads docs/x.md", out)

    def test_a_read_at_import_in_a_file_fast_names_only_in_part(self):
        self.write("test_campaign", f"import unittest\nfrom pathlib import Path\nTEXT = {self.read}\n\n\n"
                                    "class Docs(unittest.TestCase):\n    def test_x(self):\n        pass\n")
        code, out = self.run_on()
        self.assertEqual(code, 1, out)
        self.assertIn("test_campaign reads docs/x.md", out)


class Outsiders(Runner):
    """The sweep ends what a job started, never a process that only mentions the job's folder or sits in it."""

    def test_a_process_that_only_names_the_job_or_works_in_it_survives(self):
        self.write("test_a", "import json, os, time, unittest\n\n\nclass T(unittest.TestCase):\n"
                             "    def test_x(self):\n"
                             "        marks = [f'{k}={v}' for k, v in os.environ.items() if k.startswith('TEMPO_TEST_JOB')]\n"
                             "        with open(os.environ['PIDFILE'] + '.part', 'w') as f:\n"
                             "            json.dump([os.path.dirname(os.environ['HOME']), marks], f)\n"
                             "        os.rename(os.environ['PIDFILE'] + '.part', os.environ['PIDFILE'])\n"
                             "        end = time.time() + 60\n"
                             "        while not os.path.exists(os.environ['PIDFILE'] + '.go') and time.time() < end:\n"
                             "            time.sleep(0.05)\n")
        with open(self.root / "out.txt", "w", encoding="utf-8") as out:
            run = subprocess.Popen(self.command(), env=self.env, stdout=out, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: run.poll() is None and run.kill())
        told, end = self.root / "pids", time.monotonic() + 60
        while time.monotonic() < end and not told.exists():
            time.sleep(0.05)
        folder, marks = json.loads(told.read_text())
        sleep = [sys.executable, "-c", "import time; time.sleep(120)"]
        log = os.path.join(folder, "log.txt")
        cwd = os.path.join(folder, "tmp")
        outsiders = {
            "names the log": subprocess.Popen([*sleep, log]),
            "names the job's own mark": subprocess.Popen([*sleep, folder, *marks]),
            "works in the folder": subprocess.Popen(sleep, cwd=cwd, env={**os.environ, "PWD": cwd}),
            "has the log in another variable": subprocess.Popen(sleep, env={**os.environ, "WATCHED": log}),
        }
        for proc in outsiders.values():
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
        time.sleep(0.5)  # let each one become the program it was started as
        (self.root / "pids.go").write_text("")
        self.assertEqual(run.wait(90), 0, (self.root / "out.txt").read_text())
        time.sleep(0.2)
        self.assertEqual([what for what, proc in outsiders.items() if proc.poll() is not None], [])


@unittest.skipIf(os.name == "nt", "POSIX signals and sessions")
class Stopped(Runner):
    """No process a stopped job started stays alive, the detached ones included."""

    HANG = ("import os, subprocess, sys, time, unittest\n\n\nclass T(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        sleep = [sys.executable, '-c', 'import time; time.sleep(120)']\n"
            "        pids = [subprocess.Popen(sleep, start_new_session=own).pid for own in (False, True)]\n"
            "        with open(os.environ['PIDFILE'] + '.part', 'w') as f:\n"
            "            f.write(' '.join(map(str, pids)))\n"
            "        os.rename(os.environ['PIDFILE'] + '.part', os.environ['PIDFILE'])\n"
            "        time.sleep(120)\n")

    def setUp(self):
        super().setUp()
        self.write("test_a", self.HANG)
        self.addCleanup(lambda: [self.alive(p) and os.kill(p, signal.SIGKILL) for p in self.pids()])

    def pids(self):
        try:
            return [int(x) for x in (self.root / "pids").read_text().split()]
        except OSError:
            return []

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def assert_gone(self):
        self.assertEqual(len(self.pids()), 2)
        end = time.monotonic() + 10
        while time.monotonic() < end and any(map(self.alive, self.pids())):
            time.sleep(0.05)
        self.assertEqual([p for p in self.pids() if self.alive(p)], [])

    def test_at_a_timeout(self):
        code, out = self.run_on("--timeout", "8")
        self.assertEqual(code, 1, out)
        self.assertIn("TIMEOUT", out)
        self.assert_gone()

    def test_when_the_runner_is_told_to_stop(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) == signal.SIG_IGN:  # the runner leaves an ignored signal ignored
                continue
            with self.subTest(sig=sig.name):
                (self.root / "pids").unlink(missing_ok=True)
                proc = subprocess.Popen(self.command(), env=self.env, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
                self.addCleanup(lambda p=proc: p.poll() is None and p.kill())
                end = time.monotonic() + 60
                while time.monotonic() < end and not self.pids():
                    time.sleep(0.05)
                proc.send_signal(sig)
                self.assertEqual(proc.wait(30), 130)
                self.assert_gone()
                self.assertEqual(list((self.root / "tmp").glob("tt-*")), [])


if __name__ == "__main__":
    unittest.main()
