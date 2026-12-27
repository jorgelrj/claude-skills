"""Tests for tempo_run.py (the heavy slot it decides, KILLED, run-end events, `stop`) and the kill-by-name guard
in hooks/guard_spawn.py.

Run: python3 -m unittest discover -s <plugin>/tests -v
Everything happens in temp folders, with TEMPO_CACHE pointed at one.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "orchestrator" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tempo_run  # noqa: E402  (in this process: its pure functions, and wait() on a run folder made by hand)
import tempo_os  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # session_owner.py
from session_owner import register  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_seed  # noqa: E402
import tempo_state  # noqa: E402

# The command strings of pod1um's .tempo/config.yaml, as `tempo_config.py resolve` prints them.
POD = {"commands": {"test": "cd flutter-client && melos run test",
                    "test_one": "cd {package} && flutter test {tests}",
                    "build": "cd flutter-client && melos run analyze", "typecheck": None,
                    "lint": "cd flutter-client && dart format --output=none --set-exit-if-changed modules/core apps "
                            "&& melos run i18n:check"},
       "targets": [{"name": "web", "command": "cd flutter-client && melos run test:web:full",
                    "scoped_command": "cd {package} && flutter test --platform chrome {tests}", "advisory": True}]}
NPM = {"commands": {"test": "npm test", "test_one": None, "lint": "npm run lint"}, "targets": []}
APP = "cd flutter-client/apps/coach"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tempo-run-test-")).resolve()
        state_seed.use(self, self.tmp / "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "TEMPO_CACHE": str(self.tmp / "cache"), "TEMPO_OWNER": "0", "TMPDIR": str(self.tmp),
                    "TEMPO_LOCK_DIR": str(self.tmp / "locks"), "TEMPO_NOTIFY": "0",
                    "TEMPO_HEAVY_MAX_LOAD": "0"}  # a heavy run here never waits on the machine's real load (class Load fakes it)

    def run_py(self, path, *args, stdin=None, **env):
        return subprocess.run([sys.executable, str(path), *map(str, args)], capture_output=True, text=True,
                              input=stdin, env={**self.env, **env})


    def task(self, config=None):
        d = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        if config:
            (d.parent / "config.yaml").write_text(config)
            subprocess.run(["git", "init", "-q", str(self.tmp / "repo")], check=True)  # tempo_config.py reads a git repo's config
        return d

    def events(self, d, ev="run-end"):
        rows = tempo_state.events(d)
        return [e for e in rows if e["ev"] == ev]


class NotRecorded(Base):
    def test_a_run_goes_on_when_its_task_cannot_be_recorded(self):
        d = self.task()
        (d / ".task").write_text("a task this store does not know\n")
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "x", "--", "true")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Heavy(Base):
    def test_the_config_decides_the_slot_for_the_commands_it_knows(self):
        always, never, flag = (True, True), (False, False), (False, True)  # the result without and with --heavy
        for cfg, cmd, want in (
                (POD, "cd flutter-client && melos run test", always),
                (POD, 'export FVM_HOME="/x y"; cd flutter-client && melos run test', always),
                (POD, "cd flutter-client && melos run test 2>&1 | tail -40", always),
                (POD, "cd /w/flutter-client && melos run test 2>&1 | tee out.log | tail -5", always),
                (POD, "cd flutter-client && melos run test:web:full", always),
                (POD, "cd flutter-client && fvm exec melos run test", always),  # the launcher agents add
                (POD, f"{APP} && fvm flutter test test/a_test.dart", never),
                (POD, "cd flutter-client && melos run test && melos run analyze", always),  # a suite in front of a cheap tail
                (POD, f"cd flutter-client && melos run test && cd apps/coach && flutter test test/a_test.dart", always),
                (POD, "cd flutter-client && melos run test:web:full && melos run i18n:check", always),
                (POD, f"{APP} && flutter test test/a_test.dart", never),
                (POD, f"{APP} && flutter test test/a_test.dart test/b_test.dart 2>&1 | tail -40", never),
                (POD, f"{APP} && flutter test --platform chrome test/a_test.dart", flag),  # the scoped Chrome line
                (POD, f"{APP} && flutter test", always),  # a whole test folder: no test file (#143)
                (POD, "cd pkg && fvm flutter test", always),
                (POD, f"{APP} && flutter test test/", always),
                (POD, f"{APP} && flutter test test/widgets ./test 2>&1 | tail -40", always),
                (POD, f"{APP} && flutter test -j 4 test/", always),
                (POD, f"{APP} && flutter test -j 4", always),
                (POD, f"{APP} && flutter test --platform chrome", always),  # the scoped Chrome line, whole folder
                (POD, f"{APP} && flutter test test/a_test.dart test/widgets/", flag),  # a file and a folder
                (POD, f"{APP} && flutter test -j 4 test/a_test.dart", flag),  # a file behind an option
                (POD, f"{APP} && flutter test test/a_test.dart:12", never),
                (POD, f"{APP} && flutter testx", flag),
                (POD, POD["commands"]["lint"], never),
                (POD, POD["commands"]["build"], flag),
                (POD, f"{APP} && flutter build web", flag),
                (NPM, "npm test", always),
                (NPM, 'export CI="1"; npm test', always),
                (NPM, "npx jest a.test.ts", flag),
                (NPM, "npm run lint", never),
                ({}, "npm test", flag)):
            got = tuple(tempo_run.decide_heavy([cmd], f, cfg) for f in (False, True))
            self.assertEqual(got, want, cmd)
        self.assertIs(tempo_run.decide_heavy(["python3", "/x/tempo_integrate.py", "d", "--extra", "cd a && npm test"], True, NPM), False)
        self.assertIs(tempo_run.decide_heavy(["npm", "test"], False, NPM), True)  # an argument list, not a shell line
        self.assertIs(tempo_run.decide_heavy(["flutter", "test", "-j", "4"], False, POD), True)
        local = {"commands": {"test_one": "pytest {tests}", "test_local": "pytest -m 'not ci' {tests}"}}
        self.assertEqual([tempo_run.decide_heavy([c], False, local) for c in (
            "pytest", "pytest tests/", "pytest tests/test_a.py::test_b", "pytest -m 'not ci'", "pytest -m 'not ci' tests/test_a.py")],
            [True, True, False, True, False])

    def test_only_a_task_with_a_readable_config_overrides_the_flag(self):
        d = self.task("version: 1\ncommands:\n  test: echo suite\n  lint: echo lint\n")

        def heavy(*args):
            before = set(self.tmp.glob("tempo-run-*"))
            r = self.run_py(SCRIPTS / "tempo_run.py", *args)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            (run,) = set(self.tmp.glob("tempo-run-*")) - before
            opts = json.loads((run / "opts.json").read_text())
            timeouts.append(opts["timeout"])
            return opts["heavy"]

        timeouts = []
        self.assertIs(heavy("--heavy", "--", "echo lint"), True)  # no --task: the flag, as before
        self.assertIs(heavy("--timeout", "60", "--", "echo lint"), False)
        self.assertEqual(timeouts, [10800, 60])  # a run with no --timeout still ends, after 3 hours
        self.assertIs(heavy("--", "echo suite"), False)
        (d.parent / "config.yaml").write_text("commands: [")
        self.assertIs(heavy("--task", d, "--heavy", "--", "echo lint"), True)  # a config that cannot be read: the flag
        (d.parent / "config.yaml").write_text("version: 1\ncommands:\n  test: echo suite\n  lint: echo lint\n")
        if not shutil.which("uv"):
            try:
                import jsonschema, yaml  # noqa: F401
            except ImportError:
                self.skipTest("tempo_config.py needs uv, or PyYAML and jsonschema")
        self.assertIs(heavy("--task", d, "--heavy", "--", "echo lint"), False)
        self.assertIs(heavy("--task", d, "--", "echo suite"), True)
        self.assertEqual([e["heavy"] for e in self.events(d, "run")], [True, False, True])


class BeforeRun(Base):
    def repo(self):
        main = self.tmp / "repo"
        git = lambda *a: subprocess.run(["git", "-C", str(main), *a], check=True, capture_output=True)
        main.mkdir()
        git("init", "-q"); git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        git("worktree", "add", "-q", "--detach", str(self.tmp / "wt"))
        (self.tmp / "wt" / "sub").mkdir()
        return main, self.tmp / "wt"

    def test_steps_run_at_a_worktree_root_and_never_in_the_main_checkout(self):
        main, wt = self.repo()
        steps = ["touch swept", "exit 3"]
        self.assertEqual(tempo_run.before_run(steps, wt / "sub"), ["BEFORE RUN: exit 3: exit 3"])
        self.assertTrue((wt / "swept").exists())
        self.assertEqual(tempo_run.before_run(steps, main), [])
        self.assertFalse((main / "swept").exists())
        self.assertEqual(tempo_run.before_run(steps, self.tmp), [])  # outside git
        self.assertEqual(tempo_run.before_run([], wt), [])

    def test_a_task_run_sweeps_first_and_names_a_failed_step(self):
        main, wt = self.repo()
        if not shutil.which("uv"):
            try:
                import jsonschema, yaml  # noqa: F401
            except ImportError:
                self.skipTest("tempo_config.py needs uv, or PyYAML and jsonschema")
        d = main / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        (d.parent / "config.yaml").write_text("version: 1\nworktree:\n  before_run:\n    - rm -f stray\n    - exit 4\n")
        (wt / "stray").write_text("x")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), "--task", str(d), "--max", "0", "--",
                            "test ! -e stray"], cwd=wt, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("BEFORE RUN: exit 4: exit 4", r.stdout)
        self.assertIn(" clean", r.stdout)  # TREE is taken after the sweep

    def test_a_task_run_names_a_config_it_cannot_resolve(self):
        main, wt = self.repo()
        d = main / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        (d.parent / "config.yaml").write_text("version: 1\nworktree:\n  before_run: [touch ran]\nnot_a_key: 1\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), "--task", str(d), "--max", "0", "--",
                            "test ! -e ran"], cwd=wt, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CONFIG: not resolved, so env, worktree.before_run and limits are skipped: ", r.stdout)


def needs_config(test):
    """Skip when tempo_config.py cannot run here (no uv, and no PyYAML or jsonschema)."""
    if not shutil.which("uv"):
        try:
            import jsonschema, yaml  # noqa: F401
        except ImportError:
            return unittest.skip("tempo_config.py needs uv, or PyYAML and jsonschema")(test)
    return test


class Env(BeforeRun):
    """#157: a run sees the toolchain the config's commands see, and the tree's own tool folders."""

    def test_the_prefix_is_the_one_tempo_config_cmd_prints(self):
        env = {"PATH": "${HOME}/.local/share/fnm/aliases/default/bin:${PATH}", "Q": 'a "b" `c` \\d'}
        cfgdir = PLUGIN / "skills" / "config" / "scripts"
        code = ("import sys; sys.argv = ['x']; sys.path.insert(0, %r); import tempo_config; "
                "print(tempo_config.env_prefix(%r), end='')" % (str(cfgdir), env))
        runner = ["uv", "run", "--quiet", "--with", "pyyaml", "--with", "jsonschema", "python"] if shutil.which("uv") else [sys.executable]
        r = subprocess.run([*runner, "-c", code], capture_output=True, text=True)
        if r.returncode:
            self.skipTest("tempo_config.py cannot be imported here: " + r.stderr[-200:])
        self.assertEqual(tempo_run.env_prefix(env), r.stdout)
        self.assertEqual(tempo_run.env_prefix({}), "")

    def test_with_env_exports_the_env_once_then_puts_tool_folders_first(self):
        env = {"A": "1"}
        pre = tempo_run.env_prefix(env)
        self.assertEqual(tempo_run.with_env(["pnpm", "x"], {}, []), ["pnpm", "x"])  # nothing to add: unchanged
        self.assertEqual(tempo_run.with_env(["pnpm", "run", "a b"], env, []), [pre + "pnpm run 'a b'"])
        self.assertEqual(tempo_run.with_env([pre + "melos run test"], env, []), [pre + "melos run test"])  # from `cmd`: once
        self.assertEqual(tempo_run.with_env(["flutter test"], {}, [Path("/w/.fvm/flutter_sdk/bin")]),
                         ['export PATH="/w/.fvm/flutter_sdk/bin:$PATH"; flutter test'])

    @unittest.skipIf(shutil.which("bash") is None, "needs bash")
    def test_tool_folders_come_before_a_path_entry_of_the_config_env(self):
        # review of PR 160: a line from `cmd` already starts with the env; the tool folders went before it, so its own
        # `export PATH="<config>:$PATH"` put the config's entries ahead of node_modules/.bin and the pinned SDK
        env = {"PATH": "/cfg/bin:$PATH"}
        pre = tempo_run.env_prefix(env)
        tools = [Path("/w/node_modules/.bin"), Path("/w/.fvm/flutter_sdk/bin")]
        for line in (pre + 'echo "$PATH"', 'echo "$PATH"'):
            out = tempo_run.with_env([line], env, tools)
            self.assertEqual(out[0].count(pre), 1, out)
            got = subprocess.run(["bash", "-c", out[0]], capture_output=True, text=True).stdout.strip().split(":")
            self.assertEqual(got[:3], ["/w/node_modules/.bin", "/w/.fvm/flutter_sdk/bin", "/cfg/bin"], (line, out))

    def test_tool_folders_are_the_tree_s_own(self):
        main, wt = self.repo()
        pkg = wt / "server" / "src"
        for d in ("node_modules/.bin", "server/node_modules/.bin", "server/src", "flutter-client/.fvm/flutter_sdk/bin"):
            (wt / d).mkdir(parents=True)
        (self.tmp / "node_modules" / ".bin").mkdir(parents=True)  # above the tree: never
        nm = lambda *p: wt.joinpath(*p, "node_modules", ".bin")
        fvm = wt / "flutter-client" / ".fvm" / "flutter_sdk" / "bin"
        self.assertEqual(tempo_tool(pkg, wt), [nm("server"), nm(), fvm])
        self.assertEqual(tempo_tool(wt, wt), [nm(), fvm])
        (wt / "server" / ".fvm" / "flutter_sdk" / "bin").mkdir(parents=True)  # the nearest pin wins
        self.assertEqual(tempo_tool(pkg, wt)[-1], wt / "server" / ".fvm" / "flutter_sdk" / "bin")
        self.assertEqual(tempo_tool(self.tmp / "nogit", None), [])

    @needs_config
    def test_a_task_run_gets_the_config_env_and_the_tree_s_tools(self):
        main, wt = self.repo()
        d = main / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        (d.parent / "config.yaml").write_text(
            "version: 1\nenv:\n  PATH: ${env:HOME}/tempo-test-bin:${env:PATH}\n  TEMPO_T: from config\n"
            "worktree:\n  env:\n    TEMPO_W: wt\n  before_run:\n    - test \"$TEMPO_W\" = wt\n")
        bin_ = wt / "node_modules" / ".bin"
        bin_.mkdir(parents=True)
        (bin_ / "tempo-tool").write_text("#!/bin/sh\necho tool ran\n")
        (bin_ / "tempo-tool").chmod(0o755)
        r = subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), "--task", str(d), "--max", "0", "--",
                            "sh", "-c", 'echo "T=$TEMPO_T W=${TEMPO_W:-unset} P=$PATH"; tempo-tool'],
                           cwd=wt, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("BEFORE RUN", r.stdout)  # the step saw worktree.env
        self.assertIn("T=from config W=unset P=" + str(bin_.resolve()) + ":" + os.environ["HOME"] + "/tempo-test-bin:", r.stdout)
        self.assertIn("tool ran", r.stdout)


def tempo_tool(where, top):
    return [p.resolve() for p in tempo_run.tool_dirs(where, top)]


class Tree(BeforeRun):
    """#157: an integrator's check ran in the main checkout, so its TREE named the wrong commit."""

    def test_a_task_run_in_the_main_checkout_with_task_worktrees_is_refused(self):
        main, wt = self.repo()
        d = main / ".tempo" / "T-001"
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        run = lambda cwd, *a: subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), "--task", str(d), *a,
                                              "--max", "0", "--", "pwd"], cwd=cwd, capture_output=True, text=True, env=self.env)
        self.assertEqual(run(main).returncode, 0)  # no worktree of this task yet
        subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "--detach", str(self.tmp / "T-001-int")], check=True)
        r = run(main)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith(f"WRONG TREE: {main.as_posix()} is the main checkout"), r.stdout)
        self.assertIn("T-001-int", r.stdout)
        self.assertEqual(len(self.events(d, "run")), 1)  # nothing ran
        r = run(main, "--in", self.tmp / "T-001-int")  # from the wrong folder, run in the right tree
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"  AT: {(self.tmp / 'T-001-int').as_posix()}", r.stdout.splitlines()[1])
        self.assertIn(str(self.tmp / "T-001-int"), r.stdout.split("TAIL:")[1])
        self.assertEqual(run(self.tmp, "--in", main).returncode, 0)  # the main checkout on purpose
        self.assertEqual(run(wt).returncode, 0)  # another linked worktree is not the main checkout
        r = run(main, "--in", self.tmp / "missing")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no such folder", r.stderr)


class Lock(Base):
    def test_runs_with_the_same_lock_never_overlap(self):
        out = self.tmp / "order.txt"
        cmd = f"echo in >> {out}; sleep 1; echo out >> {out}"
        runs = [subprocess.Popen([sys.executable, str(SCRIPTS / "tempo_run.py"), "--lock", "qa-tools", "--max", "0", "--", cmd],
                                 env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for _ in range(3)]
        res = [r.communicate(timeout=60) for r in runs]
        self.assertEqual([r.returncode for r in runs], [0] * 3, res)
        self.assertEqual(out.read_text().split(), ["in", "out"] * 3)
        self.assertIsNone(tempo_state.leased("run:qa-tools"))
        self.assertFalse((self.tmp / "locks" / "qa-tools.lock").exists())


class Leases(Base):
    """Heavy slots are leases in the store: one slot here, so a second heavy run waits."""

    def start(self, label, command, scripts=SCRIPTS, **env):
        out = tempfile.TemporaryFile("w+", dir=self.tmp)
        env = {k: v for k, v in {**self.env, **env}.items() if v is not None}
        proc = subprocess.Popen([sys.executable, str(scripts / "tempo_run.py"), "--heavy", "--slots", "1", "--label", label,
                                 "--max", "0", "--", command], env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, cwd=self.tmp)

        def said():
            out.seek(0)
            return out.read()

        def end():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            out.close()

        self.addCleanup(end)
        return proc, said

    def until(self, check, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.1)
        self.fail("it did not happen")

    def holding(self, name="first", **env):
        """A heavy run that holds the slot until the file `go` is there."""
        up = self.tmp / f"up-{name}"
        run = self.start(name, f"touch {up}; while [ ! -e {self.tmp}/go ]; do sleep 0.1; done", **env)
        self.until(up.exists)
        return run

    def states(self):
        return [p.read_text(encoding="utf-8") for p in self.tmp.glob("tempo-run-*/state")]

    def waiting(self, holder):
        self.until(lambda: any(s.startswith("waiting for a slot: " + holder) for s in self.states()))

    def test_a_second_run_waits_and_names_the_holder(self):
        first, _ = self.holding()
        second, said = self.start("second", "echo ran")
        self.waiting("first | pid ")
        self.assertIsNone(second.poll())
        (self.tmp / "go").touch()
        self.assertEqual((first.wait(timeout=60), second.wait(timeout=60)), (0, 0), said())
        self.assertIn("WAITED FOR: first | pid ", said())

    def test_a_killed_isolated_holder_frees_the_slot(self):
        first, _ = self.holding(TEMPO_CACHE=str(self.tmp / "isolated"))
        second, said = self.start("second", f"touch {self.tmp}/ran")
        self.waiting("first | pid ")
        with mock.patch.dict(os.environ, self.env):
            holder = tempo_state.leased("heavy:0")["pid"]
        killed = time.monotonic()
        os.kill(holder, 9)
        self.until((self.tmp / "ran").exists, 30)
        self.assertLess(time.monotonic() - killed, 5)
        (self.tmp / "go").touch()  # the command the dead worker left
        self.assertEqual(second.wait(timeout=60), 0, said())

    def test_an_old_lock_file_counts(self):
        (self.tmp / "locks").mkdir()
        with open(self.tmp / "locks" / "heavy-0.lock", "a+") as old:  # as a run of an older version holds it
            tempo_os.lock(old)
            run, said = self.start("new", f"touch {self.tmp}/ran")
            self.waiting("another run")
            self.assertFalse((self.tmp / "ran").exists())
        self.assertEqual(run.wait(timeout=60), 0, said())
        self.assertTrue((self.tmp / "ran").exists())

    def test_a_checkout_with_a_cache_has_its_own_slots(self):
        copies = {}
        for name in ("installed", "checkout"):
            for part in (".claude-plugin", "skills/orchestrator/scripts"):
                shutil.copytree(PLUGIN / part, self.tmp / name / "plugins" / "tempo" / part,
                                ignore=shutil.ignore_patterns("__pycache__"))
            copies[name] = self.tmp / name / "plugins" / "tempo" / "skills" / "orchestrator" / "scripts"
        (self.tmp / "checkout" / ".git").mkdir()
        home = {"HOME": str(self.tmp / "home"), "USERPROFILE": str(self.tmp / "home"), "TEMPO_LOCK_DIR": None,
                "TEMPO_CHECKOUT_STORE": None, "TEMPO_MACHINE_FILE": str(self.tmp / "machine" / "machine.json")}
        first, _ = self.holding(scripts=copies["installed"], **{**home, "TEMPO_CACHE": None})
        store = self.tmp / "home" / ".tempo" / "tempo.db"
        files = lambda: [(p.name, p.read_bytes()) for p in sorted(store.parent.glob("tempo.db*")) if p.suffix != ".db-shm"]
        before = files()
        second, said = self.start("second", "echo ran", scripts=copies["checkout"],
                                  **{**home, "TEMPO_CACHE": str(self.tmp / "scratch")})
        self.assertEqual(second.wait(timeout=60), 0, said())
        self.assertIsNone(first.poll())
        self.assertEqual(files(), before)
        self.assertTrue((self.tmp / "scratch" / "tempo.db").is_file())
        (self.tmp / "go").touch()
        first.wait(timeout=60)

    def test_a_lease_store_that_cannot_be_read_ends_the_run(self):
        (self.tmp / "locks").mkdir()
        (self.tmp / "locks" / "tempo.db").write_bytes(b"no store" * 100)
        run, said = self.start("x", f"touch {self.tmp}/ran")
        self.assertEqual(run.wait(timeout=60), 127, said())
        self.assertIn("CANNOT START: ", said())
        self.assertFalse((self.tmp / "ran").exists())


class Killed(Base):
    KEYS = {"at", "ev", "id", "exit", "seconds", "waited", "load_wait", "load1", "killed", "leftovers", "head", "clean"}

    def test_a_kill_from_outside_prints_killed_and_every_run_logs_its_end(self):
        d = self.task()
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "dies", "--", "kill -9 $$")
        self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
        first, second = r.stdout.splitlines()[:2]
        self.assertEqual(first, "KILLED: signal 9. Stopped from outside, not a test failure. Run it again once.")
        self.assertTrue(second.startswith("RUN: dies  EXIT: 137  "), second)
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "term", "--", "sh -c 'kill -15 $$'; exit $?")
        self.assertEqual((r.returncode, r.stdout[:18]), (143, "KILLED: signal 15."), r.stdout)
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "fails", "--", "exit 3")
        self.assertEqual((r.returncode, r.stdout[:21]), (3, "RUN: fails  EXIT: 3  "), r.stdout)
        ev = self.events(d)
        self.assertEqual([(e["exit"], e["killed"], e["leftovers"]) for e in ev], [(137, True, 0), (143, True, 0), (3, False, 0)])
        self.assertEqual([set(e) for e in ev], [self.KEYS] * 3)
        self.assertEqual([e["id"] for e in ev], [e["id"] for e in self.events(d, "run")])
        self.assertIsInstance(ev[0]["load1"], type(None) if sys.platform == "win32" else float)  # no load average there

    def run_dir(self, d, cmd, pid=None):
        """A run folder as main() leaves it for the worker."""
        run = self.tmp / "tempo-run-made"
        run.mkdir()
        (run / "opts.json").write_text(json.dumps({
            "label": "made", "log": str(run / "out.log"), "heavy": False, "slots": 1, "tail": 5, "timeout": None,
            "cmd": [cmd], "cwd": str(self.tmp), "started": 0, "task": str(d), "pid": pid}))
        return run

    def test_a_dead_worker_is_reported_as_killed_once_and_its_command_is_stopped(self):
        d = self.task()
        gone = subprocess.Popen(["true"])
        gone.wait()
        run = self.run_dir(d, "true", gone.pid)
        (run / "command").write_text("4321 12.5 777")  # what the worker wrote when it started the command: PID, time, creation ticks
        out = io.StringIO()
        with mock.patch.object(tempo_run, "reap_leftovers", return_value=(["orphan (1 MB)"], [])) as reap, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual([tempo_run.wait(run, 1), tempo_run.wait(run, 1)], [1, 1])
        reap.assert_called_once_with(run.name, None, worker=gone.pid, started=0, command=(4321, "777"))
        first, second = out.getvalue().splitlines()[:2]
        self.assertEqual(first, "KILLED: signal unknown. Stopped from outside, not a test failure. Run it again once.")
        self.assertTrue(second.startswith("RUN: made  EXIT: 1  WORKER DIED  LOG: "), second)
        self.assertEqual(out.getvalue().count("KILLED:"), 2)  # the second wait says the same
        self.assertEqual([(e["id"], e["exit"], e["killed"], e["leftovers"]) for e in self.events(d)], [(run.name, 1, True, 1)])

    def test_a_run_its_own_agent_stopped_is_not_killed(self):
        d = self.task()
        run = self.run_dir(d, "kill -9 $$")
        (run / "stopped").touch()  # what `stop` leaves before it kills; here the worker lives to write the summary
        r = self.run_py(SCRIPTS / "tempo_run.py", "--worker", run)
        self.assertEqual((r.returncode, (run / "code").read_text()), (0, "137"), r.stderr)
        self.assertTrue((run / "result.txt").read_text().startswith("RUN: made  EXIT: 137  "))
        self.assertEqual([(e["exit"], e["killed"]) for e in self.events(d)], [(137, False)])


class Load(Base):
    """A heavy run holding its slot waits while the machine is busy, up to a cap; scoped runs and a check set to 0 never wait."""

    class Clock:
        def __init__(self):
            self.t = 0.0

        def now(self):
            return self.t

        def sleep(self, s):
            self.t += s

    def wait(self, loads, room, free=None):
        c, seen = self.Clock(), []
        with mock.patch.object(tempo_run, "load1", side_effect=list(loads) + [loads[-1]] * 10000), \
                mock.patch.object(tempo_run, "cpus", return_value=10), \
                mock.patch.object(tempo_run, "free_mb", return_value=free):
            out = tempo_run.wait_for_room(room, seen.append, clock=c.now, sleep=c.sleep)
        return out, seen

    def test_it_waits_while_load_is_high_and_starts_when_it_drops(self):
        (secs, why, capped), seen = self.wait([20.0, 16.0, 9.0], {"max_load": 1.5, "wait_minutes": 20})
        self.assertEqual((secs, why, capped), (2 * tempo_run.POLL, "load 16.0 / 10 CPUs", False))
        self.assertEqual(seen, ["load 20.0 / 10 CPUs", "load 16.0 / 10 CPUs"])  # the STATE line while it waits

    def test_the_wait_ends_at_its_cap(self):
        (secs, why, capped), _ = self.wait([30.0], {"max_load": 1.5, "wait_minutes": 1})
        self.assertTrue(capped)
        self.assertEqual((secs, why), (60, "load 30.0 / 10 CPUs"))

    def test_memory_holds_it_too_and_zero_turns_each_check_off(self):
        (_, why, capped), _ = self.wait([1.0], {"max_load": 1.5, "min_free_mb": 2048, "wait_minutes": 1}, free=900)
        self.assertEqual((why, capped), ("memory 900 MB free, under 2048", True))
        for room in ({"max_load": 0, "min_free_mb": 0, "wait_minutes": 20}, {"max_load": 0}):
            self.assertEqual(self.wait([99.0], room, free=1), ((0, None, False), []))
        with mock.patch.object(tempo_run, "load1", return_value=None):  # Windows: no load average, slots only
            self.assertIsNone(tempo_run.busy({"max_load": 0.1}))

    def test_heavy_slots_come_from_the_env_then_the_config_then_the_cpus(self):
        with mock.patch.object(tempo_run.os, "cpu_count", return_value=12):
            self.assertEqual(tempo_run.default_slots({}, {}), 3)
            self.assertEqual(tempo_run.default_slots({"heavy_slots": 0}, {}), 3)  # 0: CPUs / 4
            self.assertEqual(tempo_run.default_slots({"heavy_slots": 2}, {}), 2)
            self.assertEqual(tempo_run.default_slots({"heavy_slots": 2}, {"TEMPO_HEAVY_SLOTS": "5"}), 5)
            self.assertEqual(tempo_run.default_slots({"heavy_slots": 2}, {"TEMPO_HEAVY_SLOTS": "x"}), 2)
        with mock.patch.object(tempo_run.os, "cpu_count", return_value=2):
            self.assertEqual(tempo_run.default_slots(), 1)  # at least one

    def test_settings_come_from_the_env_then_the_config_then_the_defaults(self):
        self.assertEqual(tempo_run.room_settings({}, {}), {"max_load": 1.5, "min_free_mb": 0, "wait_minutes": 20})
        limits = {"heavy_max_load": 3, "heavy_min_free_mb": 1024, "heavy_load_wait_minutes": 5}
        self.assertEqual(tempo_run.room_settings(limits, {}), {"max_load": 3, "min_free_mb": 1024, "wait_minutes": 5})
        env = {"TEMPO_HEAVY_MAX_LOAD": "0", "TEMPO_HEAVY_LOAD_WAIT_MINUTES": "x"}  # a bad value falls back to the config
        self.assertEqual(tempo_run.room_settings(limits, env), {"max_load": 0, "min_free_mb": 1024, "wait_minutes": 5})
        if sys.platform != "win32":
            self.assertIsInstance(tempo_run.free_mb(), int)

    def worker(self, heavy, room, loads):
        d = self.tmp / "repo" / ".tempo" / "T-001"
        d.exists() or self.task()
        run = self.tmp / f"tempo-run-{len(list(self.tmp.glob('tempo-run-*')))}"
        run.mkdir()
        opts = {"label": "suite", "log": str(run / "out.log"), "heavy": heavy, "slots": 1, "tail": 5, "timeout": None,
                "cmd": ["true"], "cwd": str(self.tmp), "started": 0, "task": str(d), "room": room}
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": self.env["TEMPO_CACHE"], "TEMPO_OWNER": "0"}), \
                mock.patch.dict(os.environ, {"TEMPO_LOCK_DIR": str(self.tmp / "locks")}), \
                mock.patch.object(tempo_run, "POLL", 1.1), \
                mock.patch.object(tempo_run, "cpus", return_value=10), \
                mock.patch.object(tempo_run, "load1", side_effect=loads), \
                mock.patch.object(tempo_run, "reap_leftovers", return_value=([], [])):
            tempo_run.worker(run, opts, opts["cmd"])
        return (run / "result.txt").read_text(), self.events(d)[-1]

    def test_the_summary_says_it_waited_for_load_with_a_slot_free(self):
        out, ev = self.worker(True, {"max_load": 1.5, "wait_minutes": 20}, [18.4, 3.0])
        self.assertIn("WAITED FOR: load 18.4 / 10 CPUs\n", out)
        self.assertNotIn("cap", out)
        self.assertRegex(out, r"EXIT: 0  TIME: \S+  WAITED: 0:01 ")
        self.assertEqual((ev["load_wait"], ev["waited"]), (1, 1))
        out, _ = self.worker(True, {"max_load": 1.5, "wait_minutes": 0.025}, [18.4] * 5)  # past the cap it starts anyway
        self.assertIn("WAITED FOR: load 18.4 / 10 CPUs, started at the 0:01 cap\n", out)
        for heavy, room in ((False, {"max_load": 1.5}), (True, {"max_load": 0})):  # a scoped run, a check turned off
            out, ev = self.worker(heavy, room, [])  # load1 is never read
            self.assertNotIn("WAITED FOR", out)
            self.assertEqual(ev["load_wait"], 0)

    def test_main_writes_the_config_settings_into_the_run(self):
        d = self.task("version: 1\nlimits:\n  heavy_max_load: 4\n  heavy_load_wait_minutes: 3\n")
        if not shutil.which("uv"):
            try:
                import jsonschema, yaml  # noqa: F401
            except ImportError:
                self.skipTest("tempo_config.py needs uv, or PyYAML and jsonschema")
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--", "true", TEMPO_HEAVY_MIN_FREE_MB="512",
                        TEMPO_HEAVY_MAX_LOAD="")  # empty: the config's value
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (run,) = self.tmp.glob("tempo-run-*")
        self.assertEqual(json.loads((run / "opts.json").read_text())["room"],
                         {"max_load": 4, "min_free_mb": 512, "wait_minutes": 3})


class Summary(Base):
    def run_in(self, cwd, cmd, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "tempo_run.py"), *map(str, args), "--", cmd], capture_output=True,
                              text=True, env=self.env, cwd=cwd)

    def test_tree_names_the_head_and_whether_the_tree_was_clean(self):
        repo = self.tmp / "git"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo,
                                        check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q"); (repo / "a.txt").write_text("a"); git("add", "."); git("commit", "-qm", "a")
        head = git("rev-parse", "HEAD")
        d = repo / ".tempo" / "T-001"  # the task folder inside the repo, not ignored: TEMPO's own files never dirty it
        state_seed.seed_task(d.parent, d.name, {"status": "RUNNING"})
        r = self.run_in(repo, "exit 0", "--task", d)
        at = f"  AT: {repo.as_posix()}"
        self.assertEqual(r.stdout.splitlines()[1], f"TREE: {head} clean{at}", r.stdout)
        self.assertEqual([(e["head"], e["clean"]) for e in self.events(d)], [(head, True)])
        (repo / "sub").mkdir()
        r = self.run_in(repo / "sub", "exit 0")  # a run in a subfolder still sees a change at the top
        self.assertEqual(r.stdout.splitlines()[1], f"TREE: {head} clean{at}", r.stdout)
        (repo / "a.txt").write_text("changed")
        r = self.run_in(repo / "sub", "exit 0")
        self.assertEqual(r.stdout.splitlines()[1], f"TREE: {head} dirty{at}", r.stdout)
        git("checkout", "a.txt")
        (repo / "new.txt").write_text("untracked")  # an untracked file makes the tree dirty
        r = self.run_in(repo, "exit 0")
        self.assertEqual(r.stdout.splitlines()[1], f"TREE: {head} dirty{at}", r.stdout)
        out = self.tmp / "nogit"
        out.mkdir()
        r = self.run_in(out, "exit 0")
        self.assertEqual(r.stdout.splitlines()[1], "TREE: none", r.stdout)

    def test_status_lists_the_task_runs(self):
        d = self.task()
        self.assertEqual(self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "status").stdout, "RUNS: NIL\n")
        self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "quick", "--", "exit 0")
        r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--label", "slow", "--max", "1", "--", "sleep 5")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.addCleanup(self.run_py, SCRIPTS / "tempo_run.py", "stop", r.stdout.split("ID: ")[1].split("  ")[0])
        out = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "status").stdout.splitlines()
        self.assertEqual([x.split()[0] for x in out], ["RUN:", "TREE:", "RUNNING:"], out)
        self.assertTrue(out[0].startswith("RUN: quick  EXIT: 0") and out[2].startswith("RUNNING: slow"), out)
        # `<run>` already carries --task (orchestrator 0.11.1), so `<run> --task <dir> status` names it twice
        twice = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--task", d, "status").stdout.splitlines()
        self.assertEqual([x.split()[0] for x in twice], ["RUN:", "TREE:", "RUNNING:"], twice)
        # a run whose worker is not spawned yet (no pid) is starting, not dead
        young = self.tmp / "tempo-run-young"
        young.mkdir()
        (young / "opts.json").write_text(json.dumps({"label": "young", "log": "x", "started": 0, "task": str(d)}))
        tempo_state.add_event(d, ev="run", dir=str(young))
        out = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "status").stdout
        self.assertIn("RUNNING: young  ID: ", out)
        self.assertIn("STATE: starting", out)
        self.assertFalse((young / "result.txt").exists())

    def test_failures_show_only_when_the_run_failed(self):
        line = "echo 'Exception in a log line'; echo 'a test named failed works'; exit"
        ok = self.run_in(self.tmp, f"{line} 0")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertNotIn("FAILURES", ok.stdout)
        self.assertIn("TAIL:", ok.stdout)
        bad = self.run_in(self.tmp, f"{line} 1")
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertIn("FAILURES: 2\nException in a log line\na test named failed works\n", bad.stdout)
        self.assertIn("FAILURES: NIL", self.run_in(self.tmp, "exit 1").stdout)


NOW = time.time()


def wproc(pid, ppid, command, age, start=None):
    """A row as tempo_procs._parse_win gives it: no marks, pgid is the pid, start is the creation ticks."""
    return {"pid": pid, "ppid": ppid, "pgid": pid, "rss_kb": 1024, "uid": -1, "age_s": age,
            "start": start or str(tempo_run.tempo_procs.win_ticks(NOW - age)), "command": command, "exe": "", "env": "", "cwd": None}


class WindowsReap(Base):
    """#108: on Windows the run's cleanup took only the command's direct children; a grandchild whose parent had
    exited lived on, though the command's job still held it."""

    def table(self, run):
        return {p["pid"]: p for p in (
            wproc(4, 0, "System", 9000),
            wproc(400, 1, f"python tempo_run.py --worker {run}", 60),
            wproc(301, 300, "node vitest.mjs", 50), wproc(310, 301, "node worker.js", 40),  # 300, the command, has exited
            wproc(302, 399, "esbuild --service", 45),  # its parent exited too: only the job knows it
            wproc(303, 399, "java GradleDaemon", 45),  # in the job, but a daemon kept until teardown
            wproc(304, 300, "svchost.exe", 5000),  # names PID 300 as parent but is older than the run: an earlier holder's
            wproc(305, 1, "node other.js", 30),
            wproc(306, 300, "slack.exe", 20), wproc(307, 400, "slack.exe", 20))}  # PIDs 300, 400 reused by an exited updater

    def test_the_reap_takes_the_command_s_orphans_and_its_job(self):
        run = self.tmp / "tempo-run-made"
        killed = []
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), \
                mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=self.table(run)), \
                mock.patch.object(tempo_run.tempo_os, "job_pids", return_value=[302, 303, 310, 999]) as members, \
                mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []):
            stopped, kept = tempo_run.reap_leftovers(run.name, mock.Mock(pid=300), started=NOW - 55, job="J")
        members.assert_called_once_with("J")
        self.assertEqual(sorted(killed), [301, 302, 310])
        self.assertEqual(([p["pid"] for p in kept], len(stopped)), ([303], 3))

    def test_a_dead_worker_s_command_and_its_children_are_found(self):
        run = self.tmp / "tempo-run-made"
        t = self.table(run)
        del t[400]
        t[300] = wproc(300, 400, "bash -c 'pnpm test'", 52)  # the worker died; its command lives on
        killed = []
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=t), \
                mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []):
            tempo_run.reap_leftovers(run.name, None, worker=400, started=NOW - 55)
        # 306 is a true child here (300 lives); not 307: its parent PID 400 is dead and it started long after the worker
        self.assertEqual(sorted(killed), [300, 301, 306, 310])
        # a heavy run waited for its slot: the command started long after the worker, as the worker wrote down
        killed.clear()
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=t), \
                mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []):
            tempo_run.reap_leftovers(run.name, None, worker=400, started=NOW - 900, command=(300, wproc(0, 0, "", 52)["start"]))
        self.assertEqual(sorted(killed), [300, 301, 306, 310])
        # without the note, a command started that long after its worker is not taken for the worker's
        killed.clear()
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=t), \
                mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []):
            tempo_run.reap_leftovers(run.name, None, worker=400, started=NOW - 900)
        self.assertEqual(killed, [])
        # GetProcessTimes counts 100 ns, the table's CreationDate only microseconds: a note 1-9 ticks above still matches
        for extra in (1, 9):
            killed.clear()
            note = str(int(t[300]["start"]) + extra)
            with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=t), \
                    mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []):
                tempo_run.reap_leftovers(run.name, None, worker=400, started=NOW - 900, command=(300, note))
            self.assertEqual(sorted(killed), [300, 301, 306, 310], extra)

    def test_start_ticks_keeps_the_table_s_microsecond_precision(self):
        table_start = 638000000000000120  # CreationDate ticks: a whole number of microseconds
        filetime = table_start + 7 - 504911232000000000  # GetProcessTimes: 100 ns, 7 past it
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_os, "_created", return_value=filetime), \
                mock.patch.object(tempo_run.tempo_os, "ctypes", mock.Mock(), create=True):
            self.assertEqual(tempo_run.tempo_os.start_ticks(mock.Mock(_handle=5)), table_start)

    def test_the_command_note_carries_its_real_creation_time(self):
        """Review: the note held the worker's clock before the spawn; now the command's own creation ticks."""
        run = self.tmp / "tempo-run-note"
        run.mkdir()
        self.assertIsNone(tempo_run.command_of(run))
        (run / "command").write_text("300 12.5 777")
        self.assertEqual(tempo_run.command_of(run), (300, "777"))
        (run / "command").write_text("300 12.5")  # POSIX, or the creation time could not be read
        self.assertEqual(tempo_run.command_of(run), (300, str(tempo_run.tempo_procs.win_ticks(12.5))))
        d = self.task()
        run = Killed.run_dir(self, d, "true")
        with mock.patch.object(tempo_run.tempo_os, "start_ticks", return_value=4242), mock.patch.object(tempo_run, "reap_leftovers", return_value=([], [])), \
                mock.patch.object(tempo_run, "run_end"):
            tempo_run.worker(run, json.loads((run / "opts.json").read_text()), ["true"])
        pid, _, created = (run / "command").read_text().split()
        self.assertEqual(created, "4242")

    def test_stop_takes_the_whole_tree_under_the_worker(self):
        d = self.task()
        run = Killed.run_dir(self, d, "pnpm test")
        t = self.table(run)
        t[300] = wproc(300, 400, "bash -c 'pnpm test'", 52)
        killed = []
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.tempo_procs, "snapshot", return_value=t), \
                mock.patch.object(tempo_run.tempo_procs, "kill_all", side_effect=lambda pids, grace=10: killed.extend(pids) or []), \
                contextlib.redirect_stdout(io.StringIO()):
            tempo_run.stop(run)
        # 310 is a grandchild: no process group holds it there. 306 and 307 are true children here: 300 and 400 live
        self.assertEqual(sorted(killed), [300, 301, 306, 307, 310, 400])


class Stop(Base):
    @unittest.skipIf(sys.platform == "win32", "uses pgrep; check 6 of the Windows handoff covers stop there")
    def test_stop_ends_only_its_own_run(self):
        mark = f"sleep 3{os.getpid() % 1000:03d}"  # a command line no other test or task uses
        d = self.task()
        runs = []
        for _ in range(2):
            r = self.run_py(SCRIPTS / "tempo_run.py", "--task", d, "--max", "1", "--", mark)
            self.assertEqual(r.returncode, 75, r.stderr)
            runs.append(r.stdout.split("ID: ")[1].split("  ")[0])
        self.addCleanup(self.run_py, SCRIPTS / "tempo_run.py", "stop", runs[1])
        pgrep = lambda: set(subprocess.run(["pgrep", "-f", mark], capture_output=True, text=True).stdout.split())
        before = pgrep()
        r = self.run_py(SCRIPTS / "tempo_run.py", "stop", runs[0])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STOPPED:", r.stdout)
        w = self.run_py(SCRIPTS / "tempo_run.py", "wait", runs[0], "--max", "1")
        self.assertEqual(w.returncode, 130, w.stdout)
        self.assertIn("EXIT: 130  STOPPED", w.stdout)
        self.assertNotIn("KILLED", w.stdout)  # its own agent stopped it: not a kill from outside
        self.assertEqual([(Path(runs[0]).name, 130, False)], [(e["id"], e["exit"], e["killed"]) for e in self.events(d)])
        after = pgrep()
        self.assertTrue(after and after < before, (before, after))  # its processes are gone, the other run's are alive
        self.assertEqual(self.run_py(SCRIPTS / "tempo_run.py", "wait", runs[1], "--max", "1").returncode, 75)
        self.assertIn("already ended", self.run_py(SCRIPTS / "tempo_run.py", "stop", runs[0]).stdout)
        self.assertEqual(self.run_py(SCRIPTS / "tempo_run.py", "stop", self.tmp / "nope").returncode, 2)


class WindowsStart(Base):
    """#143 and #144 on a simulated Windows: the memory check, and a command that cannot start."""

    def test_windows_reads_free_memory_so_the_memory_check_holds_a_heavy_run(self):
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.sys, "platform", "win32"), \
                mock.patch.object(tempo_run.tempo_os, "memory", return_value=(16384, 900)), \
                mock.patch.object(tempo_run, "load1", return_value=None):  # no load average there
            self.assertEqual(tempo_run.free_mb(), 900)
            self.assertEqual(tempo_run.busy({"max_load": 1.5, "min_free_mb": 2048}), "memory 900 MB free, under 2048")
            self.assertIsNone(tempo_run.busy({"max_load": 1.5, "min_free_mb": 512}))
        with mock.patch.object(tempo_run.tempo_os, "WINDOWS", True), mock.patch.object(tempo_run.sys, "platform", "win32"), \
                mock.patch.object(tempo_run.tempo_os, "memory", return_value=None):
            self.assertIsNone(tempo_run.free_mb())

    def worker(self, cmd, **patches):
        d = self.task()
        run = self.tmp / "tempo-run-made"
        run.mkdir()
        opts = {"label": "made", "log": str(run / "out.log"), "heavy": False, "slots": 1, "tail": 5, "timeout": None,
                "cmd": cmd, "cwd": str(self.tmp), "started": 0, "task": str(d)}
        with mock.patch.dict(os.environ, {"TEMPO_CACHE": self.env["TEMPO_CACHE"], "TEMPO_OWNER": "0"}), \
                contextlib.ExitStack() as stack:
            for target, attr, value in patches.get("patches", []):
                stack.enter_context(mock.patch.object(target, attr, value))
            tempo_run.worker(run, opts, cmd)
        return run, self.events(d)

    def test_a_command_that_cannot_start_ends_with_127_not_a_dead_worker(self):
        run, ev = self.worker(["tempo-no-such-program", "test"])
        out = (run / "result.txt").read_text()
        self.assertTrue(out.startswith("RUN: made  EXIT: 127  "), out)
        self.assertIn("\nCANNOT START: tempo-no-such-program: ", out)
        self.assertNotIn("KILLED", out)
        self.assertEqual(((run / "code").read_text(), ev[-1]["exit"], ev[-1]["killed"]), ("127", 127, False))
        self.assertIn("tempo_run: CANNOT START: tempo-no-such-program", (run / "out.log").read_text())

    def test_windows_runs_an_argument_list_through_git_bash_and_names_what_it_cannot_start(self):
        os_ = tempo_run.tempo_os
        seen = []

        def spawn(args, **kw):
            seen.append(args)
            raise FileNotFoundError(2, "The system cannot find the file specified")
        run, _ = self.worker(["flutter", "test", "C:\\a b\\x_test.dart"], patches=[
            (os_, "WINDOWS", True), (os_, "git_bash", lambda: "C:\\Git\\bin\\bash.exe"), (os_, "spawn", spawn),
            (os_, "hold_job", lambda pid: None), (os_, "close_job", lambda job: None)])
        self.assertEqual(seen, [["C:\\Git\\bin\\bash.exe", "-c", "flutter test 'C:\\a b\\x_test.dart'"]])
        out = (run / "result.txt").read_text()
        self.assertIn("EXIT: 127", out)
        self.assertIn("CANNOT START: C:\\Git\\bin\\bash.exe: The system cannot find the file specified", out)


class Quiet(Base):
    """#145: a running command whose log has not grown for QUIET_MINUTES is named on the RUNNING line; nothing is stopped."""

    def running(self, state, idle, text="compiling\n00:12 +4: loading a_test.dart\n\n"):
        run = self.tmp / f"tempo-run-{state.replace(' ', '-')}-{idle}"
        run.mkdir()
        log = run / "out.log"
        log.write_text(text)
        os.utime(log, (time.time() - idle, time.time() - idle))
        (run / "state").write_text(state)
        (run / "opts.json").write_text(json.dumps({"label": "suite", "log": str(log), "started": time.time() - 900,
                                                   "pid": os.getpid()}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_run.time, "sleep"):
            self.assertEqual(tempo_run.wait(run, 0.001), 75)
        return out.getvalue()

    def test_a_quiet_log_is_named_with_its_last_line(self):
        out = self.running("running", 9 * 60 + 12)
        self.assertRegex(out, r"STATE: running  LOG QUIET: 9:1[23]  LAST: 00:12 \+4: loading a_test.dart\n$")
        self.assertTrue((self.tmp / "tempo-run-running-552" / "out.log").exists())  # nothing was stopped

    def test_a_growing_log_or_a_run_still_waiting_says_nothing(self):
        self.assertNotIn("LOG QUIET", self.running("running", 60))
        self.assertNotIn("LOG QUIET", self.running("waiting for a slot", 3600))
        self.assertNotIn("LOG QUIET", self.running("waiting for lock qa-tools", 3600))
        self.assertRegex(self.running("running", 3600, text=""), r"LOG QUIET: 60:0\d\n$")  # an empty log has no LAST
        with mock.patch.object(tempo_run, "QUIET_MINUTES", 0.5):
            self.assertIn("LOG QUIET: 1:0", self.running("running", 61))

    def test_a_log_that_grew_since_the_last_look_is_not_quiet_whatever_its_mtime(self):
        self.assertIn("LOG QUIET", self.running("running", 3600))  # the first look trusts the mtime
        (run,) = self.tmp.glob("tempo-run-running-3600")
        log = run / "out.log"
        with open(log, "a") as f:
            f.write("00:40 +9: a_test.dart\n")
        os.utime(log, (time.time() - 3600, time.time() - 3600))  # Windows may update the mtime late
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tempo_run.time, "sleep"):
            tempo_run.wait(run, 0.001)
        self.assertNotIn("LOG QUIET", out.getvalue())

    def test_every_agent_that_waits_is_told_what_log_quiet_means(self):
        waiting = [p for p in sorted((PLUGIN / "agents").glob("*.md")) if "<run> wait" in p.read_text()]
        self.assertEqual([p.stem for p in waiting], ["builder", "integrator", "qa", "reproducer"])
        for p in waiting:  # without the rule an agent keeps polling a hung run (#145)
            text = p.read_text()
            self.assertIn("`LOG QUIET: <m:ss>`", text, p.name)
            self.assertIn("`<run> stop <id>`", text, p.name)


# A `'` in a quoted `${...}` is plain text to zsh and, after a pattern operator, a quote to bash (#307, #257).
# DENY and PASS join the deny and allow lists of the flag and rm tests; PRE, HIT, SUF and INERT are combined.
DENY = [
    """echo "${p//'/_}"; for j in ${(f)J}; do echo 'x' "$j"; done""",
    """n="${n//'/}"; for j in ${(f)J}; do echo "$j"; done; echo 'done'""",
    """echo "${p%'}" ${(f)P} 'x'""",
    """n="${n#'}"; echo ${(f)J} 'x'""",
    """echo "${q:-/'${(f)P}'}" """,
    """echo "$(echo "${q%'}")" ${(f)P} 'z'""",
    """echo "${p%'"x'"}" ${(f)P} 'z'""",
    """n="${n//'/}"; echo ${(f)J}; m="${m//'/}" """,
    """D=/x; n="${n//'/}"; o="$(rm -rf "$D")"; echo 'done'""",
    """D=/x; n="${p//'/_}"; o="$(rm -rf "$D")"; echo 'x'""",
    """D=/x; n="${p//'/_}"; rm -rf "$D"; echo 'x'""",
    """n="${n//'/}"; D=/x; rm -rf "$D"; m="${m//'/}" """,
    """D=/x; n="${p#'"'}"; rm -rf "$D"; echo 'x'""",
    """D=/x; n="${p%"'"}"; rm -rf "$D"; echo 'x'""",
    """D=/x; echo ${q:- #}; rm -rf "$D" """,
    """D=/x; ls (#i)x; rm -rf "$D" """,
]
PASS = [
    """echo "${p#'"'}" '${(f)P}'""",
    """echo "${n//'/}" '${(f)P}'""",
    """echo "${p%"'"}" '${(f)P}'""",
    """echo "${q:-/'a'}" '${(f)P}'""",
    """echo "${n//'/}" # ${(f)P}""",
    """D=/x; echo "${n//'/}" 'rm -rf $D'""",
    """D=/x; n="${n//'/}"; echo '; rm -rf $D'""",
    """D=/x; echo "$D"; ls # rm -rf $D""",
]
PRE = [
    """n="${n//'/}" """, """n="${n%'}" """, """n="${n#'"'}" """, """n="${n%"'"}" """,
    """n="${n:-it's}" """, """n="${n:-/'a'}" """, """n="${y:-"it's"}" """, """n="${y:-"a # b"}" """,
    """n="$(tr -d '"' < f)" """, """n="`tr -d '"' < f`" """, """n=${y:- #}""", """n="${n//'/}"; m="${m//'/}" """,
    """echo "it's" # it's\n:""", """echo $'it\\'s "'""", """echo it\\'s \\\"""", """ls (#i)x""",
    """cat <<'E'\nit's "\nE\n:""", """cat <<E\nit's "\nE\n:""",
]
HIT = ["echo ${(f)P}", 'echo "${(f)P}"', 'echo "$(echo ${(f)P})"', 'rm -rf "$D"', "rm -rf ${D}",
       'o="$(rm -rf "$D")"', "trap 'rm -rf $D' EXIT", 'for f in $(ls); do rm "$f"; done']
SUF = ["", "; echo 'done'", '; echo "it\'s"', """; m="${m//'/}" """, """; m="${m#'"'}" """, " # it's"]
INERT = ["echo '${(f)P}'", "echo '; rm -rf $D'", "echo hi # ${(f)P} ; rm -rf $D", "rm -rf /tmp/x"]


class Guard(Base):
    def hook(self, command, bg=False, **env):
        ti = {"command": command, "run_in_background": bg}
        r = self.run_py(PLUGIN / "hooks" / "guard_spawn.py", stdin=json.dumps({"tool_input": ti}), **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_kill_by_name_is_denied_only_in_a_tempo_session(self):
        self.assertEqual(self.hook('pkill -f "flutter_tester"'), "")  # no TEMPO session: the hook does nothing
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})
        for cmd in ('cd x && sed -n 1p f; pkill -f "flutter_tester" -n; pkill -f "tempo-run-abc"', "killall node",
                    "pkill -f tempo_run.py", 'kill -9 $(pgrep -f "flutter_tester")', "kill `pgrep node`",
                    "pgrep -f dart | xargs kill -9", "sudo pkill node", "true && killall Simulator",
                    "ps ax | grep x | xargs -n1 pkill -P", "(pkill -f x)", "echo $(pkill -f x)"):
            out = json.loads(self.hook(cmd, TEMPO_OWNER="4242"))["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "deny", cmd)
            self.assertIn("tempo_run.py stop <ID>", out["permissionDecisionReason"])
        for cmd in ("kill 1234", "grep -rn pkill .", "git log --grep killall", "cat notes.md | grep -c pkill", "ls pkill",
                    "git commit -m 'guard: deny pkill and killall'", "pgrep -fl flutter_tester", "kill $PID; pgrep -f x", "echo 'never pkill here'", "grep -rn pkillx .", "TEMPO_ALLOW_KILL=1 pkill -f mine",
                    "python3 tempo_run.py stop /tmp/tempo-run-abc"):
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)
        out = json.loads(self.hook("nohup sleep 9 &", TEMPO_OWNER="4242"))["hookSpecificOutput"]
        self.assertIn("outlives", out["permissionDecisionReason"])  # the detach guard still answers its own way
        # the orchestrator's stall watcher (SKILL 2.7.0) is the one background command it allows by name
        for cmd in ("python3 /p/tempo_state.py watch .tempo/T-001 --file /o", 'python3 "C:/My Home/tempo_state.py" watch d --file o',
                    "python3 /p/tempo_ci.py watch --pr 7 --repo /r --max 3600", "python3 /p/tempo_ci.py settle --pr 7 --pr 3 --repo /r --max 3600"):
            self.assertEqual(self.hook(cmd, bg=True, TEMPO_OWNER="4242"), "", cmd)
        self.assertIn("deny", self.hook("python3 /p/tempo_state.py log .tempo/T-001", bg=True, TEMPO_OWNER="4242"))
        amp, nh = chr(38), "no" + "hup"  # the watcher's name does not carry a second command or a detach past the guard
        for cmd in (f"python3 /p/tempo_state.py watch d --file o; sleep 99 {amp}", f"python3 /p/tempo_state.py watch d --file o; {nh} x",
                    f"sleep 99 {amp}{amp} python3 /p/tempo_state.py watch d --file o", f"python3 /p/tempo_state.py watch d --file o {amp}",
                    "python3 /p/tempo_ci.py collect --pr 7 --out o", "python3 /p/tempo_state.py settle d", f"python3 /p/tempo_ci.py settle --pr 7; {nh} x", f"python3 /p/tempo_ci.py watch --pr 7; {nh} x"):
            self.assertIn("deny", self.hook(cmd, bg=True, TEMPO_OWNER="4242"), cmd)

    def test_rm_through_an_unguarded_variable_is_denied_only_in_a_tempo_session(self):
        # Claude Code asks Jorge about these ("possibly-empty variable path"); the hook makes the agent rewrite them (#132).
        qa = 'R="python3 /p/tempo_run.py --task /t"; F=/w/.tempo/T-001/examples/fixture; rm -f $F/*.pdf; ls $F'
        self.assertEqual(self.hook(qa), "")  # no TEMPO session: the hook does nothing
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})
        deny = (qa, "bash -c 'F=/x; Q=/q; rm -f $F/*.pdf; { echo hi; } > $Q/a.txt'", "rm -rf ${D}/build",
                "cd /w && rm $1/x", "true && sudo rm -r $OUT/", "(rm -f $A/x)", "ls | xargs rm -f $B/", "rm -f \"${F:?}\"/a $G/b",
                "rm -rf \"$TMPDIR\"/x", "x=1\nrm -f $x/y", "rm -f ${F:-/tmp/x}/y",
                # the shapes Claude Code's parser reaches through (review of #133)
                "for f in a b; do rm -f $D/$f; done", "if true; then rm -f $F/x; fi", "{ rm -f $F/x; }", "! rm -f $F/x",
                "env rm -f $F/x", "time rm -f $F/x", "nice -n 5 rm -f $F/x", "exec rm -f $F/x", "F=1 rm -f $F/x",
                "/bin/rm -f $F/x", "\\rm -f $F/x", "command -p rm $F/x", "sudo -u x rm $F/x", "timeout 5 rm $F/x",
                "find . -name x -exec rm -f $F/{} \;", "bash -lc 'rm -f $F/x'", "sh -c \"rmdir $F/x\"", "rmdir $F/x",
                "echo $(rm -f $F/x)",
                # second review: a comment's apostrophe, a << that is no heredoc, \$ in a "..." script, eval, time -p
                "# don't keep the old pdfs\nrm -f $F/*.pdf", "F=/w/fix  # the fixture's folder\nrm -f $F/*.pdf",
                "cat <<< hello\nrm -f $F/x", "echo $((1<<b))\nrm -f $F/x", 'git commit -m "see <<EOF"\nrm -f $F/x',
                'bash -c "F=/x; rm -f \\$F/*.pdf"', 'eval "rm -f $F/x"', "eval 'rm -f $F/x'", "time -p rm -f $F/x",
                # third review: quotes the outer shell expands through, an ANSI-C string with an escaped quote
                "bash -c \"rm -f '$F'/x\"", "echo $'it\\'s'\nrm -f $F/x")
        for cmd in deny:
            out = json.loads(self.hook(cmd, TEMPO_OWNER="4242"))["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "deny", cmd)
            self.assertIn("literal absolute path", out["permissionDecisionReason"])
        # set in the same command: `:?` does not help, Claude Code follows the assignment (#307, #257)
        for cmd in ('F=/w/fixture; rm -f "${F:?}"/*.pdf; ls $F', 'D=$(mktemp -d) && rm -rf "${D:?}"',
                    'D=/x; rm -rf "$D"', "export D=/x; rm -rf ${D:?}/sub", 'D=/x rm -rf "$D"', 'D+=/x; rmdir "${D}"',
                    'local D=/x; rm "$D.txt"', 'typeset -r D=/x; rm "${D:-/y}"', 'declare D=/x; rm $D', 'readonly D=/x; rm $D',
                    'D=/x; for i in 1; do rm -f "${D:?}"; done', "D=/x; sh -c 'rm -rf \"$D\"'", "D=/x; eval 'rm -rf $D'",
                    'D=/x; find . -exec rm -f "$D" \\;', 'if true; then D=/x; fi; rm "$D"',
                    # inside a quoted substitution or a trap script
                    'D=/x; OUT="$(rm -rf "$D" 2>&1)"', 'D=/x; echo "`rm -rf $D`"', 'x="$(D=/x; rm -f "${D:?}")"',
                    'D=/x; echo "a $(echo "b $(rm -rf "$D/a b")")"', 'D=/x; cat <<EOF\n$(rm -rf $D)\nEOF',
                    'D=/x; trap \'rm -rf "${D:?}"\' EXIT; ls', 'D=/x; trap "rm -rf $D" EXIT', "D=/x; trap -- 'rm $D' INT",
                    # the zsh forms that put a sign between $ and the name
                    "D=/x; rm -rf ${=D}", "D=/x; rm -rf $=D", "D=/x; rm -rf ${~D}", "D=/x; rm -rf ${^D}", 'D=/x; rm "$~D"',
                    # a `for` variable over a list that is built from an expansion
                    'Q=/w; for f in "$Q"/*.txt; do rm -f "$f"; done', 'for f in $(ls); do rm -f "$f"; done',
                    'for f in `ls`; do rm -f "$f"; done', 'for f in a "$(ls)"; do rm -f "$f"; done',
                    'for f in /a $=L; do rm -f "$f"; done',
                    'for i in 1; do for f in a $(ls); do rm -f "$f"; done; done',
                    # a lone quote of either kind inside a quoted substitution does not swallow what follows
                    'D=/x; n="$(tr -d \'"\' < f)"; rm -rf "$D"', 'D=/x; n="$(sed \'s/"//g\' f)"; rm -rf "$D"',
                    'D=/x; n="`tr -d \'"\' < f`"; rm -rf "$D"', 'D=/x; n="${y:-"it\'s"}"; rm -rf "$D"',
                    'Q=/w; for p in a:b; do n="$(tr -d \'"\' < "$Q/${p%%:*}")"; f="$Q/x"; rm -f "${f:?}"; done',
                    # a nested zsh expansion, and the body of a `function NAME`
                    "D=/x/; rm -rf ${${D}%/}", 'D=/x; rm -rf "${${D:?}%/}"', "D=/x/; rm -rf ${=${~D}}",
                    'function cleanup { rm -rf "$D"; }; D=$(mktemp -d); trap cleanup EXIT; ls',
                    'function f { D=/x; rm -rf "$D"; }; f', 'function f { for x in $(ls); do rm -f "$x"; done; }; f',
                    *[c for c in DENY if "rm -rf" in c]):
            out = json.loads(self.hook(cmd, TEMPO_OWNER="4242") or "{}").get("hookSpecificOutput", {})
            self.assertEqual(out.get("permissionDecision"), "deny", cmd)
            self.assertIn("literal absolute path", out["permissionDecisionReason"])
            self.assertNotIn('"${NAME:?}"', out["permissionDecisionReason"])
        allow = ('rm -rf "${D:?}"', 'for f in /a /b; do rm -f "$f"; done', 'for f in \'$a\' b; do rm -f "$f"; done',
                 'for f in \\$a b; do rm -f "$f"; done', 'for f in *.txt; do rm -f "$f"; done; x=$(ls)',
                 'D=/x; echo \'$(rm -rf $D)\'', 'D=/x; echo "\\$(rm -rf $D)"', 'D=/x; git commit -m "$(cat <<\'EOF\'\nrm $D\nEOF\n)"',
                 "D=/x; trap - EXIT", 'trap \'rm -rf "${D:?}"\' EXIT', 'D=/x; echo "$(ls "$D")"', 'find . | while read -r f; do rm -f "$f"; done',
                 "F=1; rm -f /w/x/$F.pdf", 'D=/x; rm -rf "$DIR"', "D=/x; rm -f '$D'", 'echo D=1; rm -f "$D"',
                 'D=/x; TEMPO_ALLOW_RM=1 rm -rf "$D"', "rm -rf ${D:?unset}/build", "rm -f /w/fixture/*.pdf",
                 "echo $F; rm -f a.txt", "git commit -m 'drop the rm $F/x line'", "grep -rn 'rm -f $F' .", "ls $F | grep rm",
                 "npm run rm $X", "git rm --cached $F/x", "TEMPO_ALLOW_RM=1 rm -rf $F/x",
                 # the hook's own advice passes for every kind of parameter, so an agent cannot loop on it
                 'rm -f "${1:?}"/x', 'rm -f "${files[@]:?}"/x', 'rm -f "${$:?}"/x', 'rm -f "${F:?}/a"',
                 # not paths Claude Code flags: no slash after the variable, a literal, a redirect, a variable mid-path
                 'rm -rf "$DIR"', "rm -f 'report$1/x.pdf'", "rm -f /tmp/x.$$", "rm -f a.txt 2>$LOG/e", 'rm -f a.txt > "$OUT"/log',
                 "rm -f /w/x/$NAME.pdf",
                 # text that is not an rm: a quoted ; or |, a heredoc body
                 'git commit -m "step 1; rm $F/x"', "gh pr create --body 'cleanup | rm -f $F/x'",
                 "cat > s.sh <<'EOF'\nrm -f $F/x\nEOF\nls", "echo hi # step; rm -f $F/x", "echo a#b; ls")
        for cmd in allow + tuple(c for c in PASS if "rm -rf" in c):
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)

    def session(self):
        task = self.tmp / "repo" / ".tempo" / "T-001"
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        state_seed.seed_task(task.parent, task.name, {"status": "RUNNING"})
        register(self.tmp / "cache", [task], {**self.env, "TEMPO_OWNER": "4242"})

    def test_a_zsh_expansion_flag_is_denied_only_in_a_tempo_session(self):
        # Claude Code cannot read `${(f)VAR}` and stops with a permission prompt, under bypassPermissions too (#307).
        deny = ('echo "${(f)P}"', "echo ${(U)P}", "for j in ${(f)J}; do echo $j; done", 'echo "${(j:,:)P}"',
                "cat <<EOF\n${(f)P}\nEOF", "cat <<-EOF\n\tit's # ${(f)P}\n\tEOF", 'echo "$(echo "${(f)P}")"',
                "echo $(echo ${(f)P})", 'echo "# ${(f)P}"', "echo a#b $# ${(f)P}", "echo 'x' ${(f)P}",
                "echo \\' ${(f)P}", "# it's\necho ${(f)P}", "echo $((1<<b))\necho ${(f)P}",
                "cat <<'EOF'\nx\nEOF\necho ${(f)P}", "cat <<< x; echo ${(f)P}",
                # a zsh glob flag is not a comment, and hides nothing after it
                "P=$(ls); L=${P%% #*}; for j in ${(f)L}; do echo $j; done", "echo ${x:- #} ${(f)P}",
                'echo "${x:-"it\'s"}"; for j in ${(f)J}; do echo "$j"; done', 'echo "${x:-"a # b"}" ${(f)P}',
                "echo ${P#(} # c\necho ${(f)P}",
                "ls (#i)x; echo ${(f)P}", "ls *(#i)foo ${(f)P}", "ls *(#q.) ${(f)P}", "ls (#ia1)x ${(f)P}")
        allow = ("echo 'use ${(f)P} here'", "echo $'${(f)P}'", "echo \"$(echo '${(f)P}')\"", "# ${(f)P}",
                 "ls # ${(f)P}", "cat <<'EOF'\n${(f)P}\nEOF", 'cat <<"EOF"\n${(f)P}\nEOF', "cat <<\\EOF\n${(f)P}\nEOF",
                 "cat <<EOF\n\\${(f)P}\nEOF", "echo \\${(f)P}", 'echo "\\${(f)P}"', "echo ${=P}", "echo $=P",
                 'echo "${P[@]}"', "(# a comment ${(f)P}\necho x)", "(#i ${(f)P}\necho x)", "echo ${x} # ${(f)P}",
                 'echo "${x:-"a"}" \'${(f)P}\'', 'echo "${x:-it\'s}" \'${(f)P}\'', 'echo "${p#\'"\'}" \'${(f)P}\'', "")
        deny += tuple(c for c in DENY if "rm -rf" not in c)
        allow += tuple(c for c in PASS if "rm -rf" not in c)
        self.assertEqual(self.hook(deny[0]), "")  # no TEMPO session: the hook does nothing
        for cmd in allow:
            self.assertEqual(self.hook(cmd), "", cmd)
        self.session()
        for cmd, bg in [(c, False) for c in deny] + [(deny[0], True)]:
            out = json.loads(self.hook(cmd, bg=bg, TEMPO_OWNER="4242") or "{}").get("hookSpecificOutput", {})
            self.assertEqual(out.get("permissionDecision"), "deny", cmd)
            reason = out["permissionDecisionReason"]
            self.assertTrue(reason.startswith("TEMPO guard:"), reason)
            self.assertIn("while IFS= read -r", reason)
            self.assertIn("${(", reason)
        for cmd in allow:
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)

    def test_no_quoted_shape_hides_what_follows_it(self):
        spec = importlib.util.spec_from_file_location("guard_spawn", PLUGIN / "hooks" / "guard_spawn.py")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)

        def hit(c):
            return guard.zsh_flag(c) or guard.unguarded_rm(c)

        missed = [c for pre in PRE for h in HIT for suf in SUF if not hit(c := "D=/x; " + pre + "; " + h + suf)]
        self.assertEqual(missed, [], f"{len(missed)} let through")
        false = [c for pre in PRE for inert in INERT if hit(c := "D=/x; " + pre + "; " + inert)]
        self.assertEqual(false, [], f"{len(false)} denied for nothing")
        # the other checks take the same readings, and an escaped blank does not start a comment
        pre = """n="${n//'/}"; """
        self.assertTrue(guard.cd_rm_glob(pre + "cd r && rm -rf *; echo 'x'"))
        self.assertTrue(guard.var_command(pre + 'C="uv run x.py"; $C check; echo \'x\''))
        self.assertTrue(guard.unguarded_rm('D=/x; echo a\\ #b; rm -rf "$D"'))

    def test_a_session_whose_only_task_folder_is_gone_is_not_a_tempo_session(self):
        self.session()
        shutil.rmtree(self.tmp / "repo" / ".tempo" / "T-001")
        for cmd in ("echo ${(f)P}", "rm -rf $D/x", "killall node"):
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)

    def var_denied(self, cmd, **env):
        out = self.hook(cmd, **env)
        return bool(out) and "does not split a variable" in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]

    def test_a_variable_run_as_a_command_is_denied_when_it_names_a_tempo_script_or_in_a_tempo_session(self):
        # zsh does not split $C into words, so `C="uv run ..."; $C check` looks for a program named "uv run ..." (#176).
        # The orchestrator's first <cfg> call runs before any task is registered: a TEMPO script in the value is enough.
        issue = 'C="uv run --quiet /p/skills/config/scripts/tempo_config.py"; cd /r; $C ticket --repo /r'
        tempo = (issue, 'S="python3 /p/tempo_state.py"\n$S show .tempo/T-001', 'R="python3 /p/tempo_run.py --task /t"; $R --in /w -- npm test',
                 'declare -r C="uv run /p/tempo_config.py"; $C check')
        other = ('C="uv run x.py"; $C check', "C='uv run x.py'; ${C} check", 'C="uv run x.py" && "$C" check',
                 'export C="uv run x.py"; $C check', 'C="uv run x.py"; cd /r && $C check',
                 'C="uv run x.py"; for r in a b; do $C check $r; done', 'C="uv run x.py"; out=$($C check); echo $out',
                 'C="uv run x.py"; echo hi | $C check', 'C="uv run x.py"; if $C check; then echo ok; fi',
                 'C="uv run x.py"; time $C check', 'C="uv run x.py"; X=1 $C check', 'C=uv\\ run; $C x.py',
                 # the reviewer's shapes (#185): wrappers, groups, backticks, ANSI-C quotes, flags before the assignment, a trailing space
                 'C="uv run x"; sudo $C check', 'C="uv run x"; ( $C check )', 'C="uv run x"; { $C check; }', 'C="uv run x"; ! $C check',
                 'C="uv run x"; exec $C', 'C="uv run x"; echo y | xargs $C', 'C="uv run x"; env $C check', 'C="uv run x"; command $C check',
                 'typeset C="uv run x"; $C', 'declare -r C="uv run x"; $C', 'local -r C="uv run x"; $C', 'C="uv run x"; `$C check`',
                 "C=$'uv run x'; $C", 'C="uv "; $C run', 'GIT="git -C /tmp"; $GIT status', 'P="/usr/bin/python3 /p/x.py"; $P')
        for cmd in tempo:
            self.assertTrue(self.var_denied(cmd), cmd)
        for cmd in other:  # outside a TEMPO session only a TEMPO script is denied: under bash the rest would work
            self.assertEqual(self.hook(cmd), "", cmd)
        out = json.loads(self.hook(issue))["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("uv run --quiet /p/skills/config/scripts/tempo_config.py ticket --repo /r", out)  # the call written out in full
        self.assertNotIn("() {", out)  # no function: `git() { git -C /tmp "$@"; }` would call itself forever
        self.session()
        for cmd in tempo + other:
            self.assertTrue(self.var_denied(cmd, TEMPO_OWNER="4242"), cmd)
        self.assertNotIn("() {", self.hook('GIT="git -C /tmp"; $GIT status', TEMPO_OWNER="4242"))

    def test_a_variable_that_is_one_word_or_not_the_command_passes_in_a_tempo_session(self):
        self.session()
        tool = self.tmp / "My Tools" / "tool"
        tool.parent.mkdir()
        tool.write_text("")
        allow = ("uv run --quiet /p/tempo_config.py check --repo /r",
                 # the rewrites the orchestrator (0.5.1) and the reason give
                 'cfg() { uv run --quiet /p/tempo_config.py "$@"; }; cfg check', 'C="uv run x.py"; ${=C} check',
                 'C="uv run x.py"; eval "$C check"', 'C="uv run /p/tempo_config.py"; eval $C check',
                 # a variable that is not the command: an argument, a single word, one this command did not set
                 'R="python3 /p/tempo_run.py --task /t"; echo $R', "T=/abs/.tempo/T-001; python3 /p/tempo_state.py show $T",
                 "PY=/usr/bin/python3; $PY x.py", "$EDITOR notes.md", 'C="uv run x.py"\nC=uv\n$C x.py',
                 'C="uv run x.py" env | grep C', 'git commit -m "C=\\"a b\\"; $C x"', f'P="{tool}"; "$P" -v',
                 "python3 /p/tempo_state.py watch .tempo/T-001 --file /o",
                 # the reviewer's shapes (#185): spaces only inside an expansion, a path with a space, re-bound names, case patterns
                 'PY="$(command -v python3)"; $PY -V', 'PY="`command -v python3`"; $PY -V', 'PY=$(command -v python3); $PY -V',
                 'JAVA="$(/usr/libexec/java_home -v 17)/bin/java"; $JAVA -version',
                 'TOOL="$(git rev-parse --show-toplevel)/bin/tool"; "$TOOL" --help',
                 'NODE="${NVM_DIR:-$HOME/.nvm}/versions/node/v20/bin/node"; $NODE -v',
                 'BIN="$HOME/Library/Application Support/foo/bin/foo"; "$BIN" --version', 'B=~/"sp ace"/t; "$B"',
                 'A="x y"; while read -r A; do $A; done < f', 'A="x y"; read A < f; $A', 'A="x y"; for A in ls pwd; do $A; done',
                 'f() { local A="x y"; local A; $A; }', 'X="a b"; case "$1" in\n  $X) echo;;\nesac',
                 'X="a b"; case $1 in a) echo a;; esac',
                 'cat <<EOF\nC="uv run x"\n$C check\nEOF', "cat <<'EOF' > s.sh\nC=\"uv run x\"\n$C check\nEOF\nbash s.sh",
                 'C="uv run x"; echo "$C check"', "C=\"uv run x\"; echo '$C check'", 'C="uv run x"; # $C check',
                 'arr=(uv run x); "${arr[@]}" check', 'C="uv run x"; "${C[@]}" check', 'C="uv run x"; ${C:-ls} check',
                 'set -- uv run; "$@" x', "C=\"uv run x\"; env C=\"$C\" sh -c '$C check'", 'C="uv run x"; bash -c "$C check"',
                 'C="uv run x"; sudo -u root ls', 'C="a b"; printf "%s\\n" $C | xargs echo', 'f() { local c="ls -l"; echo $c; }; f',
                 'PATH="/opt/my tools/bin:$PATH" uv run x', 'MSG="hello world"; echo $MSG', 'C="ls -l"; [[ -n $C ]] && echo y',
                 'C="a b"; : $C', 'OPTS="-l -a"; ls $OPTS', 'CMD="ls -l"; watch -n1 $CMD', 'C="uv run x"; X=$C; echo $X',
                 'export A="x y" B=1; env | grep A', 'local x="a b"', 'X="a b"; [ "$X" ]',
                 "git commit -m \"$(cat <<'EOF'\nfix: C=\"a b\"; $C x\n\nIt's done\nEOF\n)\"")
        for cmd in allow:
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)
        self.assertEqual(self.hook("python3 /p/tempo_state.py watch .tempo/T-001 --file /o", bg=True, TEMPO_OWNER="4242"), "")

    def test_a_case_body_and_an_exported_or_absolute_value_are_still_checked(self):
        """Second review of #185: only a case pattern is skipped, never the branch body; `export C` keeps C's value; an
        absolute uv does not make a TEMPO call look like a path; the reason shows the value as the shell stores it."""
        tempo = ('C="uv run /p/tempo_config.py"; case "$1" in a) $C check;; esac',
                 'C="uv run /p/tempo_config.py"\ncase "$1" in\n  a)\n    $C check\n    ;;\n  b) ls;;\nesac',
                 'C="uv run /p/tempo_config.py"; case $1 in (a) ls;; b|c) $C check;; esac',
                 'C="uv run /p/tempo_config.py"; export C; $C check', 'C="uv run /p/tempo_config.py"; readonly C; $C check',
                 'C="/opt/homebrew/bin/uv run tempo_config.py"; $C check', '"C=/opt/my tools/uv run tempo_state.py"; true',
                 "C=$'uv run /p/tempo_config.py'; $C check", 'C="uv run /p/tempo_config.py"; exec $C')
        for cmd in tempo[:6] + tempo[7:]:
            self.assertTrue(self.var_denied(cmd), cmd)
        self.assertEqual(self.hook(tempo[6]), "")  # a quoted word, not an assignment
        reason = json.loads(self.hook(tempo[7]))["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("(uv run /p/tempo_config.py)", reason)
        self.assertIn("uv run /p/tempo_config.py check. ", reason)
        reason = json.loads(self.hook(tempo[8]))["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("instead: uv run /p/tempo_config.py. ", reason)
        reason = json.loads(self.hook('C="python3 $P/tempo_state.py"; $C show d'))["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("python3 $P/tempo_state.py show d", reason)  # an expansion stays as written
        self.session()
        for cmd in ('X="a b"; case "$1" in\n  $X) echo;;\nesac', 'X="a b"; case $1 in a) echo a;; esac',
                    'f() { local C="uv run x"; local C; $C; }', 'f() { typeset C="uv run x"; typeset C; $C; }'):
            self.assertEqual(self.hook(cmd, TEMPO_OWNER="4242"), "", cmd)
        self.assertTrue(self.var_denied('X="a b"; case "$1" in\n  y) $X;;\nesac', TEMPO_OWNER="4242"))

    def test_the_variable_check_cannot_switch_off_the_other_guards(self):
        """var_command fails open on its own: an error in it still leaves the kill guard to answer."""
        self.session()
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import guard_spawn\n"
                "def boom(c): raise RuntimeError('boom')\n"
                "guard_spawn.var_command = boom; sys.exit(guard_spawn.main())")
        r = subprocess.run([sys.executable, "-c", code, str(PLUGIN / "hooks")], capture_output=True, text=True,
                           input=json.dumps({"tool_input": {"command": "pkill -f x"}}), env={**self.env, "TEMPO_OWNER": "4242"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pkill and killall", r.stdout)


if __name__ == "__main__":
    unittest.main()
